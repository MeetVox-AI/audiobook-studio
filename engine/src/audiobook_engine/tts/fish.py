"""Fish Audio S2 Pro (Fish Audio Research License, non-commercial) via mlx-audio.

Cloning only: without a reference clip the model picks a random speaker per
call, which would change voice between chunks. Verified against mlx-audio
0.5.8: ref_audio must be an mx.array at the model's 44.1 kHz rate, ref_text is
the clip transcript, and long text is chunked internally (chunk_length).
"""

from __future__ import annotations

import time
from collections.abc import Iterator

import numpy as np

from .base import EngineError, EngineSpec, VoiceChoice

CHECKPOINT = "mlx-community/fish-audio-s2-pro-8bit"
_NEEDS_CLIP = "Fish S2 Pro needs a reference clip (voice cloning) to keep one consistent voice."

SPEC = EngineSpec(
    id="fish",
    name="Fish Audio S2 Pro",
    checkpoint=CHECKPOINT,
    languages=("en", "fr"),
    license="Fish Audio Research License (non-commercial)",
    noncommercial=True,
    chunk_cap={"en": 400, "fr": 400},
    min_chunk=12,
    batch_size=1,
    supports_presets=False,
    supports_cloning=True,
    supports_speed=False,
    deterministic=False,
    download_gb=6.7,
    voices=[],
    notes="Highest-rated open model in blind tests. Clone-only: needs a 10-30 s reference clip with transcript. "
          "Speed on Apple Silicon is unpublished: run the benchmark first.",
)


# Passages decoded together by stream(). The library pads a batch to its longest passage, so passages of similar
# length are picked out of the next LOOKAHEAD ones.
STREAM_BATCH = 8
LOOKAHEAD = 32


def similar_lengths(texts: list[str], batch: int, lookahead: int) -> Iterator[list[int]]:
    """Indices of `texts` in groups of up to `batch`, near reading order, each of similar text length."""
    for start in range(0, len(texts), lookahead):
        window = sorted(range(start, min(start + lookahead, len(texts))), key=lambda i: (len(texts[i]), i))
        groups = [window[b:b + batch] for b in range(0, len(window), batch)]
        yield from sorted(groups, key=min)  # the earliest passage first, so the first chapter is not kept waiting


class FishEngine:
    spec = SPEC
    temperature = 0.7
    top_p = 0.7
    top_k = 30

    def __init__(self):
        self.model = None
        self._ref_cache: dict[str, object] = {}

    @property
    def sample_rate(self) -> int:
        return int(self.model.sample_rate) if self.model is not None else 44100

    def load(self, voice: VoiceChoice | None = None) -> float:
        if voice is not None and not voice.ref_audio:
            raise EngineError(_NEEDS_CLIP)  # before loading 6.7 GB that synthesize() would then refuse
        t0 = time.perf_counter()
        from mlx_audio.tts.utils import load_model

        self.model = load_model(CHECKPOINT)
        self._analyse_clips_once()
        self._decode_one_at_a_time()
        return time.perf_counter() - t0

    def _analyse_clips_once(self) -> None:
        """The library encodes the reference clip again for every passage; keep the result instead."""
        original, kept = getattr(self.model, "_prepare_reference_prompt", None), {}
        if original is None:
            return  # another mlx-audio: slower, but it works

        def once(ref_audio, ref_text):
            key = (id(ref_audio), ref_text)  # _ref() keeps the arrays alive, so an id is never reused
            if key not in kept:
                kept[key] = original(ref_audio, ref_text)
            return kept[key]

        object.__setattr__(self.model, "_prepare_reference_prompt", once)

    def _decode_one_at_a_time(self) -> None:
        """The library turns a whole batch into sound at once: 43 GB of memory for 4 passages, against 16 GB one by
        one (M4 Pro). This step is short, so nothing is lost by not batching it."""
        one = getattr(self.model, "_decode_codes", None)
        if one is None:
            return

        def each(codes_list):
            import mlx.core as mx

            out = []
            for codes in codes_list:
                audio = one(codes)
                mx.eval(audio)
                mx.clear_cache()
                out.append(audio)
            return out

        object.__setattr__(self.model, "_decode_codes_batch", each)

    def settings_fingerprint(self) -> str:
        return f"fish|{CHECKPOINT}|t{self.temperature}|k{self.top_k}|p{self.top_p}"

    def _ref(self, path: str):
        if path not in self._ref_cache:
            from mlx_audio.utils import load_audio

            self._ref_cache[path] = load_audio(path, sample_rate=self.sample_rate)
        return self._ref_cache[path]

    def synthesize(self, texts: list[str], voice: VoiceChoice, lang: str, speed: float = 1.0,
                   seed: int | None = None) -> list[np.ndarray]:
        if self.model is None:
            raise EngineError("Model not loaded")
        if not voice.ref_audio:
            raise EngineError(_NEEDS_CLIP)
        if seed is not None:
            import mlx.core as mx

            mx.random.seed(seed)
        ref = self._ref(voice.ref_audio)
        out = []
        for t in texts:
            # max_tokens left at the model default (1024): the codec frame rate is not
            # documented in the checkpoint config, and a wrong cap would truncate audio.
            parts = [np.asarray(r.audio, np.float32).reshape(-1)
                     for r in self.model.generate(text=t, ref_audio=ref, ref_text=voice.ref_text or "",
                                                  temperature=self.temperature, top_p=self.top_p, top_k=self.top_k,
                                                  chunk_length=400, verbose=False)]
            out.append(np.concatenate(parts) if parts else np.zeros(0, np.float32))
        return out

    def stream(self, texts: list[str], voice: VoiceChoice, lang: str,
               speed: float = 1.0) -> Iterator[tuple[int, np.ndarray]]:
        """(index, audio) for every text; passages of similar length are decoded together."""
        if self.model is None:
            raise EngineError("Model not loaded")
        if not voice.ref_audio:
            raise EngineError(_NEEDS_CLIP)
        ref = self._ref(voice.ref_audio)
        for idxs in similar_lengths(texts, STREAM_BATCH, LOOKAHEAD):
            pieces: dict[int, list[np.ndarray]] = {i: [] for i in idxs}
            for r in self.model.batch_generate(texts=[texts[i] for i in idxs], ref_audios=[ref] * len(idxs),
                                               ref_texts=[voice.ref_text or ""] * len(idxs),
                                               temperature=self.temperature, top_p=self.top_p, top_k=self.top_k,
                                               chunk_length=400, verbose=False):
                pieces[idxs[r.sequence_idx]].append(np.asarray(r.audio, np.float32).reshape(-1))
            for i in idxs:
                yield i, np.concatenate(pieces[i]) if pieces[i] else np.zeros(0, np.float32)
