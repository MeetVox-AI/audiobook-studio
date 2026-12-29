"""Resuming from the saved plan, correcting single sentences, pronunciation, the queue (fake engine, no models)."""

from __future__ import annotations

import dataclasses
import json
import threading
import time

import numpy as np
import pytest
import soundfile as sf

from audiobook_engine import cli, fixes, jobplan, jobs, paths, pipeline
from audiobook_engine.cache import ChunkCache
from audiobook_engine.models import Cover
from audiobook_engine.pipeline import Cancelled
from audiobook_engine.qa.verify import Verifier, other_language
from audiobook_engine.textproc.normalize import Rules
from audiobook_engine.tts.base import VoiceChoice
from audiobook_engine.tts.kokoro import SPEC as KOKORO

from .test_pipeline import (  # noqa: F401 - fixtures
    SR, FakeEngine, FakeVerifier, _use, _with_verifier, engine, file_digest, isolated_home, job_dir_for,
    make_book, opts, run, speech,
)

BAD = "bakery opened its blue shutters"


class SeededEngine(FakeEngine):
    """Reads differently for every seed, like the sampling engines."""

    def __init__(self):
        super().__init__(dataclasses.replace(KOKORO, deterministic=False))

    def synthesize(self, texts, voice, lang, speed=1.0, seed=None):
        out = super().synthesize(texts, voice, lang, speed, seed)
        return [speech(a.size / SR, seed) for a in out] if seed is not None else out


@pytest.fixture
def flagged(tmp_path, monkeypatch):
    """A finished audiobook with one flagged passage: (job folder, book, engine, result)."""
    eng = _use(monkeypatch, SeededEngine())
    _with_verifier(monkeypatch, FakeVerifier(lambda text, n: BAD in text))
    book = make_book(tmp_path, monkeypatch)
    result, _ = run(book, opts(verify=True))
    return job_dir_for(book, opts(verify=True)), book, eng, result


def rebuild(jd):
    events = []
    return pipeline.resume(jd, events.append), events


def test_a_flagged_sentence_is_replaced_without_the_book_file(flagged):
    jd, book, eng, first = flagged
    [f] = fixes.listing(jd)["flagged"]
    assert fixes.listing(jd)["can_fix"] and BAD in f["text"]
    book.unlink()  # the EPUB was moved away
    events = []
    fixes.takes(jd, f["section"], f["chunk"], events.append)
    made = [e for e in events if e["event"] == "take"]
    assert [e["take"] for e in made] == [0, 1, 2, 3]  # 0: the reading in the audiobook now
    assert len({file_digest(fixes.Path(e["path"])) for e in made}) == 4
    assert fixes.use(jd, f["section"], f["chunk"], 2)["rebuild"]
    assert fixes.listing(jd)["flagged"][0]["state"] == "chosen"
    before, eng.calls[:] = file_digest(fixes.Path(first["output"])), []
    result, _ = rebuild(jd)
    assert result["output"] == first["output"] and result["flagged_chunks"] == 0 and not result["verification_problems"]
    assert file_digest(fixes.Path(result["output"])) != before
    assert not eng.calls  # nothing else was narrated again
    assert fixes.listing(jd)["flagged"] == []


def test_other_words_can_be_read_and_survive_converting_again(flagged, monkeypatch):
    jd, book, eng, _ = flagged
    [f] = fixes.listing(jd)["flagged"]
    done = fixes.takes(jd, f["section"], f["chunk"], lambda e: None, text="The baker opened at eight.", count=1)
    fixes.use(jd, f["section"], f["chunk"], 1)
    eng.calls.clear()
    run(book, opts(verify=True))  # the same book and settings from the start
    assert not [c for c in eng.calls if BAD in c]
    prep, _ = jobplan.load(jd)
    assert jobplan.find(prep, f["section"], f["chunk"]).text == done["text"]


def test_a_sentence_that_is_fine_is_no_longer_flagged(flagged):
    jd, _, _, _ = flagged
    [f] = fixes.listing(jd)["flagged"]
    assert not fixes.keep(jd, f["section"], f["chunk"])["rebuild"]
    assert fixes.listing(jd)["flagged"][0]["state"] == "kept"
    result, _ = rebuild(jd)
    assert result["flagged_chunks"] == 0


def test_correcting_is_refused_when_the_narration_was_cleared(flagged):
    jd, _, _, _ = flagged
    ChunkCache(paths.home() / "cache" / "chunks").clear()
    got = fixes.listing(jd)
    assert not got["can_fix"] and "narrating the book again" in got["reason"]


def test_jobs_from_before_plans_say_what_to_do(flagged, capsys):
    jd, _, _, _ = flagged
    (jd / "plan.json").unlink()
    got = fixes.listing(jd)
    assert got["flagged"] and not got["can_fix"] and "Convert the book again" in got["reason"]
    assert cli.run_cli(["resume", jd.name, "--detach"]) == 1
    assert "earlier version" in json.loads(capsys.readouterr().out.strip().splitlines()[-1])["message"]


def test_a_narrator_that_never_varies_needs_other_words(tmp_path, monkeypatch, engine):  # noqa: F811
    book = make_book(tmp_path, monkeypatch, paragraphs=[["One single sentence that is long enough to be narrated alone."]])
    run(book, opts())
    jd = job_dir_for(book, opts())
    with pytest.raises(fixes.FixError, match="Change the text"):
        fixes.takes(jd, 0, 0, lambda e: None)
    assert fixes.takes(jd, 0, 0, lambda e: None, text="Another sentence, also long enough.")["takes"] == 1


def test_a_missing_reading_or_passage_is_reported(flagged):
    jd, _, _, _ = flagged
    with pytest.raises(fixes.FixError, match="no longer exists"):
        fixes.use(jd, 1, 0, 1)
    with pytest.raises(fixes.FixError, match="no passage"):
        fixes.takes(jd, 99, 0, lambda e: None)


def test_a_job_resumes_on_the_old_voice_after_the_voice_changed(tmp_path, monkeypatch):
    clip = tmp_path / "me.wav"
    sf.write(str(clip), speech(3, 1), SR)
    spec = dataclasses.replace(KOKORO, deterministic=False, supports_cloning=True)
    eng = _use(monkeypatch, FakeEngine(spec))
    monkeypatch.setattr(pipeline, "specs", lambda: {"kokoro": spec})
    book = make_book(tmp_path, monkeypatch)
    book_obj = pipeline.read_book(book)
    book_obj.cover = Cover(b"not an image", "image/png", "test")
    o = opts(voice=VoiceChoice(ref_audio=str(clip), ref_text="hi"))

    def stop(text):
        if len(eng.calls) == 3:
            raise Cancelled()

    eng.hook = stop
    with pytest.raises(Cancelled):
        run(book, o)
    [jd] = [d for d in paths.jobs_dir().iterdir()]
    argv = jobs.read_state(jd)["argv"]
    sf.write(str(clip), speech(3, 2), SR)  # "Change recording"
    book.unlink()
    eng.hook = None
    used = []
    original = eng.synthesize
    eng.synthesize = lambda t, voice, *a, **k: (used.append(voice), original(t, voice, *a, **k))[1]
    result, _ = rebuild(jd)
    assert not result["verification_problems"]
    assert {v.ref_audio for v in used} == {str(jd / "voice" / "me.wav")}
    assert len(eng.calls) - len(set(eng.calls)) == 1  # only the passage that was interrupted
    assert jobs.read_state(jd)["argv"] == argv and jobs.read_state(jd)["voice"] == "me"


def test_finished_chapters_can_be_heard_while_the_rest_is_narrated(tmp_path, monkeypatch, engine):  # noqa: F811
    playable = []

    def sink(ev):
        if ev["event"] == "chapter_ready":
            playable.append((ev["section"], sf.info(ev["path"]).duration, ev["seconds"]))

    pipeline.convert(make_book(tmp_path, monkeypatch), opts(), sink)
    assert [s for s, *_ in sorted(playable)] == [-1, 0, 1, 2]
    assert all(abs(d - s) < 0.1 for _, d, s in playable)


def test_a_rebuild_does_not_wait_behind_other_books(flagged):
    jd, _, _, _ = flagged
    with jobs.gpu_lock():
        t = threading.Thread(target=rebuild, args=(jd,), daemon=True)
        t.start()
        t.join(30)
        assert not t.is_alive()


# --- pronunciation --------------------------------------------------------------------------------

def test_respelled_words_are_narrated_and_checked_as_the_real_word(tmp_path, monkeypatch, engine):  # noqa: F811
    expected = []

    class Hears(FakeVerifier):
        def check_many(self, texts, audios, sr):
            expected.extend(texts)
            return super().check_many(texts, audios, sr)

    _with_verifier(monkeypatch, Hears(lambda text, n: False))
    monkeypatch.setattr(pipeline, "normalize_section",
                        lambda paras, lang, head, title, rules=None: [rules.apply(p) for p in paras])
    run(make_book(tmp_path, monkeypatch), opts(verify=True, rules=Rules([("gull", "gull-uh", False)])))
    assert any("gull-uh cried" in c for c in engine.calls)
    assert any("A gull cried" in t for t in expected) and not any("gull-uh" in t for t in expected)


def test_say_is_validated_and_part_of_the_job(tmp_path, monkeypatch, engine):  # noqa: F811
    assert cli._rules(["Hermione = Her-my-oh-nee"]).replacements == [("Hermione", "Her-my-oh-nee", False)]
    assert cli._rules([]) is None
    for bad in ("Hermione", "=x", "Hermione= "):
        with pytest.raises(cli.OptionError):
            cli._rules([bad])
    book = make_book(tmp_path, monkeypatch)
    ids = {pipeline.prepare(book, opts(rules=r)).job_id for r in (None, cli._rules(["a=b"]), cli._rules(["a=c"]))}
    assert len(ids) == 3


# --- speech check of the other language -----------------------------------------------------------

def test_english_sentences_in_a_french_book_are_heard_as_english(monkeypatch):
    text = "All that we see or seem is but a dream within a dream, and that was the end of it."
    assert other_language(text, "fr") == "en" and other_language(text, "en") is None
    assert other_language("Il se leva et regarda la mer, puis il partit avec son frère.", "fr") is None
    assert other_language("New York, Wall Street.", "fr") is None and other_language(text, "de") is None
    v = Verifier("fr", backend="whisper")
    heard = {"fr": "Olga oui si ors ime bote a drime.", "en": text}
    monkeypatch.setattr(v, "transcribe", lambda audio: heard[v.lang])
    assert not v.check(text, np.ones(16000, np.float32), 16000).bad and v.lang == "fr"
    heard["en"] = "Something else entirely was said here."
    assert v.check(text, np.ones(16000, np.float32), 16000).bad  # wrong in both: still an error


# --- queue ----------------------------------------------------------------------------------------

def test_books_wait_in_order_and_previews_go_first(monkeypatch):
    monkeypatch.setattr(jobs, "QUEUE_POLL_S", 0.02)
    order, positions = [], {}

    def work(name, short):
        with jobs.gpu_lock(short=short, on_position=lambda n: positions.setdefault(name, []).append(n)):
            order.append(name)
            time.sleep(0.05)

    threads = []
    with jobs.gpu_lock():
        for name, short in (("book 1", False), ("book 2", False), ("book 3", False), ("preview", True)):
            t = threading.Thread(target=work, args=(name, short))
            t.start()
            threads.append(t)
            time.sleep(0.1)
    for t in threads:
        t.join(10)
    assert order == ["preview", "book 1", "book 2", "book 3"]
    assert positions["book 3"][0] == 3 and positions["book 3"][-1] == 1
    assert not list((paths.home() / "queue").iterdir())


def test_a_ticket_left_by_a_dead_process_blocks_nobody():
    (paths.home() / "queue").mkdir(parents=True)
    (paths.home() / "queue" / "0-00000000000000000001-1-1").touch()
    with jobs.gpu_lock():
        pass
    assert not list((paths.home() / "queue").iterdir())


