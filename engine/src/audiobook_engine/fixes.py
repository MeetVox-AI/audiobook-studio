"""Correct one sentence of a finished audiobook: hear other readings, choose one, put it in the book."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Callable

import numpy as np
import soundfile as sf

from . import jobplan, jobs
from .audio.validate import check_chunk
from .textproc.normalize import normalize_paragraph

Emit = Callable[[dict], None]
MAX_TAKES = 5


class FixError(RuntimeError):
    pass


def _synth(prep, emit: Emit):
    from .pipeline import Synthesizer, _make_verifier

    s = Synthesizer(prep.opts.engine, prep.opts.voice, prep.lang, prep.opts.speed, emit, rules=prep.opts.rules)
    s.verifier = _make_verifier(prep.opts, s.spec, prep.lang, emit)
    return s


def _load(job_dir: Path, section: int, chunk: int):
    prep, _book = jobplan.load(job_dir)
    c = jobplan.find(prep, section, chunk)
    if c is None:
        raise FixError(f"This audiobook has no passage {chunk} in section {section}.")
    return prep, c


def _folder(job_dir: Path, section: int, chunk: int) -> Path:
    return job_dir / "fixes" / f"{section}-{chunk}"


def _flagged(job_dir: Path) -> list[dict]:
    try:
        got = json.loads((job_dir / "flagged.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [f for f in got if isinstance(f, dict)] if isinstance(got, list) else []


def _mark(job_dir: Path, section: int, chunk: int, state: str) -> None:
    items = _flagged(job_dir)
    for f in items:
        if (f.get("section"), f.get("chunk")) == (section, chunk):
            f["state"] = state
    jobplan._write(job_dir / "flagged.json", json.dumps(items, indent=2, ensure_ascii=False))


def listing(job_dir: Path) -> dict:
    """The flagged passages with their full text, and whether the audiobook can still be corrected."""
    out = {"flagged": _flagged(job_dir), "can_fix": False, "reason": None}
    try:
        prep, _book = jobplan.load(job_dir)
    except jobplan.PlanMissing as exc:
        return {**out, "reason": str(exc)}
    titles = {p.index: p.title for p in prep.plans}
    for f in out["flagged"]:
        c = jobplan.find(prep, f.get("section"), f.get("chunk"))
        f["title"] = titles.get(f.get("section"))
        if c is not None:
            f["text"] = c.text
    s = _synth_for_keys(prep)
    missing = sum(not s.cache.has(s.key(c.text)) for p in prep.plans for c in p.chunks if any(x.isalnum() for x in c.text))
    if missing:
        return {**out, "reason": "The saved narration of this book was deleted to free space, so correcting a sentence "
                                 "would mean narrating the book again."}
    return {**out, "can_fix": True}


def _synth_for_keys(prep):
    from .pipeline import Synthesizer

    return Synthesizer(prep.opts.engine, prep.opts.voice, prep.lang, prep.opts.speed, lambda ev: None)


def takes(job_dir: Path, section: int, chunk: int, emit: Emit, text: str | None = None, count: int = 3) -> dict:
    """Read the passage again `count` times (with other words when `text` is given) into files to listen to."""
    prep, c = _load(job_dir, section, chunk)
    new = c.text
    if text is not None and text.strip() and text.strip() != c.text:
        new = normalize_paragraph(text.strip(), prep.lang, prep.opts.rules)
    if not any(ch.isalnum() for ch in new):
        raise FixError("There is nothing to read in this text.")
    folder = _folder(job_dir, section, chunk)
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob("*.wav"):
        old.unlink()
    synth = _synth(prep, emit)
    made = []

    def keep(number: int, audio: np.ndarray, sr: int, issues: list[str], score) -> None:
        path = folder / f"take-{number}.wav"
        sf.write(str(path), np.clip(audio, -1, 1), sr, subtype="PCM_16")
        take = {"event": "take", "take": number, "path": str(path), "seconds": round(audio.size / sr, 1),
                "issues": issues, "matches": None if score is None else not score.bad,
                "difference": None if score is None else round(score.cer, 3)}
        made.append(take)
        emit(take)

    current = synth.cached(c)
    if current is not None:
        keep(0, current, synth.sample_rate, synth.cache.issues(synth.key(c.text)), None)
    changed = c.__class__(**{**c.__dict__, "text": new})
    with jobs.gpu_lock(on_wait=lambda: emit({"event": "queued", "message": "A conversion is using the GPU; waiting."}),
                       short=True):
        synth.ensure_loaded()
        sr = synth.engine.sample_rate
        seen: list[np.ndarray] = []
        for audio in _readings(synth, changed, new != c.text, max(1, min(count, MAX_TAKES))):
            if not audio.size or any(a.size == audio.size and np.array_equal(a, audio) for a in seen):
                continue
            seen.append(audio)
            keep(len(seen), audio, sr, check_chunk(audio, sr, len(new), synth.native_speed, lang=prep.lang),
                 synth.check(new, audio, sr) if synth.verifier is not None else None)
    if not seen:
        raise FixError("This narrator reads the same words the same way every time. Change the text and try again.")
    jobplan._write(folder / "takes.json", json.dumps({"text": new}, ensure_ascii=False))
    result = {"event": "takes_done", "section": section, "chunk": chunk, "text": new, "takes": len(seen)}
    emit(result)
    return result


def _readings(synth, chunk, changed: bool, count: int):
    if synth.spec.deterministic:
        if changed:
            yield synth.engine.synthesize([chunk.text], synth.voice, synth.lang, synth.native_speed)[0]
        yield from synth._alternatives(chunk)
        return
    for n in range(count):
        yield synth.engine.synthesize([chunk.text], synth.voice, synth.lang, synth.native_speed, seed=101 + n)[0]


def use(job_dir: Path, section: int, chunk: int, take: int) -> dict:
    """Choose a reading. The audiobook changes when it is rebuilt ('resume')."""
    with jobs.job_lock(job_dir):
        prep, _c = _load(job_dir, section, chunk)
        folder = _folder(job_dir, section, chunk)
        try:
            text = json.loads((folder / "takes.json").read_text(encoding="utf-8"))["text"]
            audio, sr = sf.read(str(folder / f"take-{take}.wav"), dtype="float32")
        except (OSError, ValueError, KeyError, sf.SoundFileError) as exc:
            raise FixError("This reading no longer exists. Make new ones.") from exc
        if take == 0:
            return keep(job_dir, section, chunk, locked=True)
        s = _synth_for_keys(prep)
        k = s.key(text)
        s.cache.put(k, audio, sr, [])
        s.cache.put_qa(k, {"bad": False, "chosen": True})
        jobplan.edit(job_dir, section, chunk, text)
        _mark(job_dir, section, chunk, "chosen")
    return {"event": "done", "section": section, "chunk": chunk, "state": "chosen", "rebuild": True}


def keep(job_dir: Path, section: int, chunk: int, locked: bool = False) -> dict:
    """The person listened and the passage is fine as it is: stop flagging it."""
    if not locked:
        with jobs.job_lock(job_dir):
            return keep(job_dir, section, chunk, locked=True)
    prep, c = _load(job_dir, section, chunk)
    s = _synth_for_keys(prep)
    s.cache.put_issues(s.key(c.text), [])
    s.cache.put_qa(s.key(c.text), {"bad": False, "chosen": True})
    _mark(job_dir, section, chunk, "kept")
    return {"event": "done", "section": section, "chunk": chunk, "state": "kept", "rebuild": False}
