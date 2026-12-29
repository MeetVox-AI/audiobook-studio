"""Batched ZONOS3 decoding against mlx-audio's own one-at-a-time loop, with the real weights when installed."""

from __future__ import annotations

import subprocess
import sys

import numpy as np
import pytest

from audiobook_engine import modelstore
from audiobook_engine.tts import VoiceChoice, get_engine

TEXTS = ["Bonjour.", "On ne l'avait jamais vu ni à la Bourse, ni à la Banque.", "Il se leva, puis il partit."]


def _metal() -> bool:
    code = "import mlx.core as mx, sys; sys.exit(0 if mx.metal.is_available() else 1)"
    return subprocess.run([sys.executable, "-c", code], capture_output=True).returncode == 0


ready = pytest.mark.skipif(modelstore._local_dir(modelstore.assets("zonos3")[0]) is None or not _metal(),
                           reason="needs the ZONOS3-Mini weights and a GPU")


@pytest.fixture(scope="module")
def engine():
    e = get_engine("zonos3")
    e.load(VoiceChoice("gaspard"))
    return e


@ready
@pytest.mark.parametrize("batch", [1, 2])  # 2: a slot is refilled while another passage is under way
def test_without_randomness_the_audio_is_the_same_as_one_at_a_time(engine, batch):
    from audiobook_engine.tts.zonos3_batch import BatchDecoder, library_speed

    embedding = engine.model._embedding("gaspard", None, None)
    greedy = {"temperature": 0.0, "top_k": 80, "top_p": 0.69, "repetition_penalty": 2.4}
    together = dict(BatchDecoder(engine.model, batch).stream(TEXTS, embedding, lang="fr", speed=1.1, **greedy))
    assert sorted(together) == [0, 1, 2]
    for i, text in enumerate(TEXTS):
        alone = next(iter(engine.model.generate(text=text, voice="gaspard", lang_code="fr",
                                                speed=library_speed(text, 1.1, "fr"),
                                                text_normalization=False, **greedy))).audio
        assert together[i].size == alone.size
        assert np.abs(together[i] - np.asarray(alone)).max() < 1e-2


@ready
def test_the_sampler_draws_like_the_library(engine):
    """Same logits: the tokens the library can draw are the ones the batch sampler draws, equally often."""
    import mlx.core as mx
    from mlx_audio.tts.models.zonos3.generation import sample_row

    from audiobook_engine.tts.zonos3_batch import sample_rows

    c = engine.model.backbone.config
    mx.random.seed(3)
    logits = mx.random.normal((c.n_codebooks, c.audio_vocab)) * 3
    recent = mx.random.randint(0, 50, (96, c.n_codebooks))
    n = 1500
    rule = {"temperature": 0.75, "top_k": 80, "top_p": 0.69, "repetition_penalty": 2.4}
    ours = np.array(sample_rows(mx.broadcast_to(logits, (n, *logits.shape)), c, steps=mx.full((n,), 40),
                                recent=mx.broadcast_to(recent, (n, *recent.shape)), **rule))
    theirs = np.array(mx.stack([sample_row(logits, c, step=40, history=recent, has_audio_prefix=True, **rule)
                                for _ in range(n)]))
    for cb in range(c.n_codebooks):
        a, b = (np.bincount(x[:, cb], minlength=c.audio_vocab) / n for x in (ours, theirs))
        assert 0.5 * np.abs(a - b).sum() < 0.12  # total variation; two samples of 1500 differ by about 0.05


def test_short_text_is_told_how_fast_to_speak_and_long_text_is_not():
    """Without a rate the model goes on talking after a short title ("The Harbour, Senbay.")."""
    from audiobook_engine.tts.zonos3_batch import library_speed, speaking_rate

    rates = [speaking_rate("x" * n, 1.0, "en") for n in (4, 12, 30, 60, 100)]
    assert rates == sorted(rates) and rates[0] < 6 and 8 < rates[1] < 9 and 13 < rates[-1] < 15.193
    assert speaking_rate("x" * 200, 1.0, "en") is None and library_speed("x" * 200, 1.0, "en") == 1.0
    assert speaking_rate("x" * 200, 1.2, "en") == pytest.approx(15.193 * 1.2)
    assert speaking_rate("x" * 12, 1.2, "en") == pytest.approx(1.2 * rates[1])
    # Two bytes per Cyrillic letter: the same rate as English would halve the pace.
    assert speaking_rate("Он закрыл дверь.", 1.0, "ru") > 1.3 * speaking_rate("Он закрыл дверь.", 1.0, "en")


@ready
def test_short_titles_come_back_without_made_up_words(engine):
    import mlx.core as mx

    from audiobook_engine.tts.zonos3_batch import speaking_rate

    titles = ["The Harbour.", "The Letter.", "The Wheel.", "Homecoming.", "Low Tide.", "The Keeper."] * 2
    mx.random.seed(1)
    seconds = [a.size / engine.sample_rate for _, a in engine.stream(titles, VoiceChoice("thaddeus"), "en")]
    # Made-up words doubled the length: 2.5 s on average instead of 1.3 s.
    assert len(seconds) == len(titles) and max(seconds) < 2.2 and speaking_rate(titles[0], 1.0, "en")
