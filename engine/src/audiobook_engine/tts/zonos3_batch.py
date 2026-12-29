"""Batched decoding for ZONOS3-Mini: several passages share each decoding step.

mlx-audio 0.6.x generates one passage at a time, and on Apple Silicon most of a one-row step is overhead.
The backbone treats its rows independently except in two places (attention over the past, and the recurrent GDN
layers), so a step over B passages is a step over B rows with batched versions of those two. Everything else,
including the weights, the prompt and the sampling rule, is the library's own code and gives the same numbers:
see tests/test_zonos3_batch.py.

Slots are refilled as soon as a passage ends (continuous batching), so a long passage never holds up short ones.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator

import mlx.core as mx
import numpy as np
from mlx_audio.tts.models.zonos3 import backbone as _bb
from mlx_audio.tts.models.zonos3.gdn_kernel import gated_delta_step
from mlx_audio.tts.models.zonos3.generation import aligned_codes, condition_ids, delay_codes, output_audio

_SILENCE_FRAMES = 3      # generate()'s silence_prefill_frames
_SPEAKING_RATE = 15.193  # generate()'s speaking_rate at speed 1.0
_MAX_FRAMES = 2000       # generate()'s default budget
_KV_BLOCK = 256
_PAUSES_S = 0.6          # silence around a passage, whatever its length
SHORT_S = 7.0            # passages up to this long are told how fast to speak
# Measured on long passages, in UTF-8 bytes per second: letters outside the Latin alphabet take 2 or 3 bytes.
_NATURAL_RATE = {"ru": 24.9, "hi": 36.0, "ko": 20.0, "ar": 18.9}
_WINDOW = 96             # repetition window


def speaking_rate(text: str, speed: float, lang: str) -> float | None:
    """UTF-8 bytes per second to ask for; None leaves the pace to the model.

    With little text and no rate the model talks on: "The Harbour." became "The Harbour, Senbay." (extra words in
    a third of short titles, and in half of the short sentences of one cloned French voice). One rate for every
    length would cut short lines off, because most of their time is the pause around them.
    """
    natural = _NATURAL_RATE.get(lang, _SPEAKING_RATE)
    seconds = len(text.encode()) / natural
    if seconds <= SHORT_S:
        return speed * natural * seconds / (_PAUSES_S + seconds)
    return natural * speed if speed != 1.0 else None


def library_speed(text: str, speed: float, lang: str) -> float:
    """The `speed` that makes mlx-audio's generate() use the same speaking rate."""
    rate = speaking_rate(text, speed, lang)
    return 1.0 if rate is None else rate / _SPEAKING_RATE


class _BatchBackbone(_bb.Backbone):
    """The library's backbone with one row per passage. Shares the weights of `source`."""

    def __init__(self, source: _bb.Backbone):
        # Not Backbone.__init__: that would allocate a second set of weights.
        _bb.nn.Module.__init__(self)
        self.config = source.config
        self.params = source.params

    def _global_attention(self, x, layer, state):
        c, p = self.config, f"blk.{layer}."
        b, nh, nkv, hd = x.shape[0], c.n_heads, c.n_kv_heads, c.head_dim
        pos = state.position
        gate = mx.sigmoid(self._lin(p + "attn_gate", x))
        q = self._lin(p + "attn_q", x).reshape(b, nh, 1, hd)
        k = self._lin(p + "attn_k", x).reshape(b, nkv, 1, hd)
        v = self._lin(p + "attn_v", x).reshape(b, nkv, 1, hd)
        q = _bb._rms(q, None, c.qk_eps) * self.t[p + "attn_temp"][None, :, None, None]
        k = _bb._rms(k, None, c.qk_eps)
        q = mx.fast.rope(q, hd, traditional=True, base=c.rope_theta, scale=1.0, offset=pos)
        k = mx.fast.rope(k, hd, traditional=True, base=c.rope_theta, scale=1.0, offset=pos)
        keys, values = state.kv[layer]
        columns = mx.arange(keys.shape[2])[None]
        here = (columns == pos[:, None])[:, None, :, None]
        keys, values = mx.where(here, k, keys), mx.where(here, v, values)
        state.kv[layer] = (keys, values)
        mask = (columns <= pos[:, None])[:, None, None, :]
        out = mx.fast.scaled_dot_product_attention(q, keys, values, scale=hd**-0.5, mask=mask)[:, :, 0, :]
        return self._lin(p + "attn_output", (out * gate[:, :, None]).reshape(b, nh * hd))

    def _gdn(self, x, layer, state):
        c, p = self.config, f"blk.{layer}."
        H, S, K = c.gdn_heads, c.gdn_head_dim, c.gdn_kernel
        inner, b = H * S, x.shape[0]
        projection = self._lin(p + "gdn_in", x)
        qkv = projection[:, : 3 * inner]
        z = projection[:, 3 * inner : 4 * inner]
        a = projection[:, 4 * inner : 4 * inner + H]
        beta = mx.sigmoid(projection[:, 4 * inner + H : 4 * inner + 2 * H])
        sequence = mx.concatenate([state.conv_state[layer], qkv[:, :, None]], axis=2)  # [B, channels, K]
        weight = self.t[p + "gdn_conv.weight"]
        conv = sequence[:, :, 0] * weight[:, 0]
        for j in range(1, K):
            conv = conv + sequence[:, :, j] * weight[:, j]
        conv = _bb._silu(conv)
        state.conv_state[layer] = sequence[:, :, 1:]
        q, k, v = (conv[:, i * inner : (i + 1) * inner].reshape(b, H, S) for i in range(3))
        q = q * mx.rsqrt((q * q).sum(-1, keepdims=True) + 1e-6)
        k = k * mx.rsqrt((k * k).sum(-1, keepdims=True) + 1e-6)
        decay = mx.exp(-mx.exp(self.t[p + "gdn_A_log"]) * _bb._softplus(a + self.t[p + "gdn_dt_bias"]))
        recurrent, state.gdn_state[layer] = gated_delta_step(q * S**-0.5, k, v, decay, beta, state.gdn_state[layer])
        normalized = _bb._rms(recurrent, self.t[p + "gdn_norm.weight"], 1e-5)
        return self._lin(p + "attn_output", (normalized * _bb._silu(z.reshape(b, H, S))).reshape(b, inner))


def sample_rows(logits, c, *, steps, recent, temperature, top_k, top_p, repetition_penalty, repetition_codebooks=6):
    """generation.sample_row for a batch: logits [B, codebooks, vocab], steps [B], recent [B, window, codebooks]
    (unused places hold the pad id, which the penalty ignores)."""
    ids = mx.arange(logits.shape[-1])[None, None]
    codebooks = mx.arange(c.n_codebooks)
    invalid = (ids == c.audio_pad_id) | ((ids >= c.codebook_size) & (ids != c.eoa_id))
    invalid = invalid | ((ids == c.eoa_id) & (steps[:, None, None] < codebooks[None, :, None]))
    x = mx.where(invalid, -mx.inf, logits.astype(mx.float32))
    if repetition_penalty > 1:
        r = recent.transpose(0, 2, 1)  # [B, codebooks, window]
        valid = (r >= 0) & (r < c.codebook_size) & (codebooks[None, :, None] < repetition_codebooks)
        counts = mx.zeros(logits.shape, mx.int32).at[
            mx.arange(logits.shape[0])[:, None, None], codebooks[None, :, None],
            mx.clip(r, 0, logits.shape[-1] - 1)].add(valid.astype(mx.int32))
        x = mx.where(counts > 0, mx.where(x > 0, x / repetition_penalty, x * repetition_penalty), x)
    if temperature <= 0:
        return mx.argmax(x, axis=-1).astype(mx.int32)
    x = x / temperature
    if 0 < top_k < x.shape[-1]:
        # Only the top_k entries can be drawn: rank those instead of sorting the whole vocabulary.
        order = mx.argpartition(-x, kth=top_k - 1, axis=-1)[..., :top_k]
        kept = mx.take_along_axis(x, order, axis=-1)
        rank = mx.argsort(-kept, axis=-1)
        order, kept = mx.take_along_axis(order, rank, axis=-1), mx.take_along_axis(kept, rank, axis=-1)
    else:
        order = mx.argsort(-x, axis=-1)
        kept = mx.take_along_axis(x, order, axis=-1)
    probs = mx.softmax(kept, axis=-1)
    if 0 < top_p < 1:
        probs = mx.where(mx.cumsum(probs, axis=-1) - probs > top_p, 0.0, probs)
    drawn = mx.random.categorical(mx.log(probs))  # categorical normalises
    return mx.take_along_axis(order, drawn[..., None], axis=-1)[..., 0].astype(mx.int32)


class _Slot:
    def __init__(self, index: int, prompt_rows: int, budget: int):
        self.index = index
        self.length = prompt_rows   # rows in the KV cache
        self.budget = budget
        self.step = 0
        self.eos: int | None = None


class BatchDecoder:
    """Continuous batching over one loaded mlx-audio ZONOS3 model."""

    def __init__(self, model, batch_size: int):
        self.model = model
        self.batch_size = batch_size
        self.backbone = _BatchBackbone(model.backbone)
        self.c = model.backbone.config
        self._compiled: dict = {}

    # -- prompt ---------------------------------------------------------------------------------

    def _prompt(self, text: str, embedding: np.ndarray, speed: float, lang: str):
        c = self.c
        rate = speaking_rate(text, speed, lang)
        buckets = condition_ids(c, values={"speaking_rate": rate} if rate is not None else None)
        tokens = self.model._tokenizer.encode(text)
        rows = mx.full((1 + c.condition_count + len(tokens), c.n_codebooks + 1), c.audio_pad_id, mx.int32)
        rows[:, -1] = c.text_vocab
        rows[1 + c.condition_count :, -1] = mx.array(tokens, mx.int32)
        silence = delay_codes(mx.broadcast_to(mx.array(c.silence_frame, mx.int32), (_SILENCE_FRAMES, c.n_codebooks)),
                              c.audio_pad_id, flush=False)
        rows = mx.concatenate([rows, mx.concatenate(
            [silence, mx.full((_SILENCE_FRAMES, 1), c.text_vocab, mx.int32)], axis=-1)])
        budget = min(_MAX_FRAMES, c.max_seqlen - len(rows))
        if budget <= 0:
            raise ValueError("the passage is too long for the model")
        state = _bb.LMState()
        logits = self.model.backbone(rows, state, speaker_rows={0: embedding},
                                     condition_rows={1 + i: v for i, v in enumerate(buckets)})[-1]
        return state, logits, silence, budget

    # -- one step over all slots ----------------------------------------------------------------

    def _step_fn(self, sampling: tuple):
        """(tokens to feed, position, step, recent, logits, state) -> next token, logits and state."""
        if sampling in self._compiled:
            return self._compiled[sampling]
        temperature, top_k, top_p, penalty = sampling
        c, backbone = self.c, self.backbone
        layers = range(c.n_layers)
        gdn = [i for i in layers if c.uses_gdn(i)]
        attn = [i for i in layers if not c.uses_gdn(i)]

        def step(logits, steps, recent, position, kv, gdn_state, conv_state):
            token = sample_rows(logits, c, steps=steps, recent=recent, temperature=temperature, top_k=top_k,
                                top_p=top_p, repetition_penalty=penalty)
            recent = mx.concatenate([recent[:, 1:], token[:, None]], axis=1)
            stop = mx.max(mx.where(token == c.eoa_id, mx.arange(c.n_codebooks)[None], -1), axis=1)
            state = _BatchState(position, dict(zip(attn, kv)), dict(zip(gdn, gdn_state)), dict(zip(gdn, conv_state)))
            row = mx.concatenate([token, mx.full((token.shape[0], 1), c.text_vocab, mx.int32)], axis=1)
            logits = _forward(backbone, row, state)
            return (token, stop, logits, recent, [state.kv[i] for i in attn],
                    [state.gdn_state[i] for i in gdn], [state.conv_state[i] for i in gdn])

        # The sampler draws from the global generator: it is state the compiled function reads and advances.
        fn = mx.compile(step, inputs=mx.random.state, outputs=mx.random.state)
        self._compiled[sampling] = (fn, attn, gdn)
        return self._compiled[sampling]

    # -- loop -----------------------------------------------------------------------------------

    def stream(self, texts: list[str], embedding: np.ndarray, *, lang: str, speed: float, temperature: float, top_k: int,
               top_p: float, repetition_penalty: float,
               on_step: Callable[[int], None] | None = None) -> Iterator[tuple[int, np.ndarray]]:
        """Yields (index in texts, audio) as passages finish: roughly, not exactly, in order."""
        c = self.c
        fn, attn, gdn = self._step_fn((temperature, top_k, top_p, repetition_penalty))
        decoder = self.model._load_decoder()
        gain = decoder.output_gain(None)
        queue = iter(range(len(texts)))
        slots: list[_Slot] = []
        tokens: dict[int, list] = {}
        logits = steps = recent = position = None
        kv: list = []
        gdn_state: list = []
        conv_state: list = []

        def rows_of(state, row_logits, silence, length, cap):
            pad = mx.full((_WINDOW - _SILENCE_FRAMES, c.n_codebooks), c.audio_pad_id, mx.int32)
            return (row_logits[None], mx.array([0]), mx.concatenate([pad, silence])[None], mx.array([length]),
                    [tuple(_fit(a[None], cap) for a in state.kv[i]) for i in attn],
                    [state.gdn_state[i][None] for i in gdn], [state.conv_state[i][None] for i in gdn])

        while True:
            # Fill free slots.
            while len(slots) < self.batch_size:
                index = next(queue, None)
                if index is None:
                    break
                state, row_logits, silence, budget = self._prompt(texts[index], embedding, speed, lang)
                slot = _Slot(index, state.position, budget)
                cap = _round_up(max([s.length for s in slots] + [slot.length]) + 1)
                if kv:
                    cap = max(cap, kv[0][0].shape[2])
                new = rows_of(state, row_logits, silence, slot.length, cap)
                if not slots:
                    logits, steps, recent, position, kv, gdn_state, conv_state = new
                else:
                    cat = lambda a, b: mx.concatenate([a, b], axis=0)  # noqa: E731
                    logits, steps, recent, position = (cat(a, b) for a, b in
                                                       zip((logits, steps, recent, position), new[:4]))
                    kv = [(cat(_fit(k, cap), nk), cat(_fit(v, cap), nv)) for (k, v), (nk, nv) in zip(kv, new[4])]
                    gdn_state = [cat(a, b) for a, b in zip(gdn_state, new[5])]
                    conv_state = [cat(a, b) for a, b in zip(conv_state, new[6])]
                mx.eval(logits, steps, recent, position, kv, gdn_state, conv_state)
                slots.append(slot)
                tokens[index] = [silence]
            if not slots:
                return

            need = max(s.length for s in slots) + 1
            if need > kv[0][0].shape[2]:
                cap = _round_up(need)
                kv = [(_fit(k, cap), _fit(v, cap)) for k, v in kv]
            token, stop, logits, recent, kv, gdn_state, conv_state = fn(
                logits, steps, recent, position, kv, gdn_state, conv_state)
            steps, position = steps + 1, position + 1
            mx.eval(token, stop, logits, recent, steps, position, kv, gdn_state, conv_state)
            if on_step:
                on_step(len(slots))

            finished: list[int] = []
            for row, (slot, column) in enumerate(zip(slots, stop.tolist())):
                tokens[slot.index].append(token[row : row + 1])
                t = _SILENCE_FRAMES + slot.step
                if column >= 0:
                    aligned = max(0, t - column)
                    slot.eos = aligned if slot.eos is None else min(slot.eos, aligned)
                slot.step += 1
                slot.length += 1
                if (slot.eos is not None and t >= slot.eos + c.n_codebooks - 1) or slot.step >= slot.budget:
                    finished.append(row)
            if not finished:
                continue
            done = [slots[r] for r in finished]
            keep = [r for r in range(len(slots)) if r not in finished]
            slots = [slots[r] for r in keep]
            if keep:
                take = mx.array(keep)
                logits, steps, recent, position = (a[take] for a in (logits, steps, recent, position))
                cap = _round_up(max(s.length for s in slots) + 1)
                kv = [(k[take][:, :, :cap], v[take][:, :, :cap]) for k, v in kv]
                gdn_state = [a[take] for a in gdn_state]
                conv_state = [a[take] for a in conv_state]
            else:
                kv = []
            for slot in done:
                history = mx.concatenate(tokens.pop(slot.index))
                codes = aligned_codes(history, c.n_codebooks, slot.eos)
                audio = output_audio(decoder.decode(codes), gain) if len(codes) else mx.zeros((0,))
                yield slot.index, np.asarray(audio, np.float32).reshape(-1)


class _BatchState:
    def __init__(self, position, kv, gdn_state, conv_state):
        self.position, self.kv, self.gdn_state, self.conv_state = position, kv, gdn_state, conv_state


def _round_up(n: int) -> int:
    return -(-n // _KV_BLOCK) * _KV_BLOCK


def _fit(a: mx.array, cap: int) -> mx.array:
    """[B, heads, capacity, dim] grown (zeros) or cut to `cap` columns."""
    have = a.shape[2]
    if have == cap:
        return a
    if have > cap:
        return a[:, :, :cap]
    return mx.concatenate([a, mx.zeros((a.shape[0], a.shape[1], cap - have, a.shape[3]), a.dtype)], axis=2)


def _forward(bb: _BatchBackbone, idx: mx.array, state: _BatchState) -> mx.array:
    """Backbone.__call__ for one new row per passage (no speaker or condition rows after the prompt)."""
    c = bb.config
    x = bb.t["audio_embd.0.weight"][idx[:, 0]]
    for cb in range(1, c.n_codebooks):
        x = x + bb.t[f"audio_embd.{cb}.weight"][idx[:, cb]]
    x = x + bb.t["text_embd.weight"][idx[:, c.n_codebooks]]
    x = _bb._rms(x, None, c.norm_eps)
    queries = bb.t["attnres_q.weight"]
    bank, scores = [], []

    def route(source, query):
        bank.append(source)
        scores.append(_bb._rms(source, None, c.norm_eps) @ queries.T)
        if len(bank) == 1:
            return source
        weights = mx.softmax(mx.stack([s[:, query] for s in scores]), axis=0)
        return (mx.stack(bank) * weights[:, :, None]).sum(axis=0)

    mixed = route(x, 0)
    for layer in range(c.n_layers):
        p = f"blk.{layer}."
        if layer:
            mixed = route(x, 2 * layer)
        attn_in = _bb._rms(mixed, bb.t[p + "attn_norm.weight"], c.norm_eps)
        attention = (bb._gdn if c.uses_gdn(layer) else bb._global_attention)(attn_in, layer, state)
        mixed = route(attention, 2 * layer + 1)
        x = bb._feed_forward(_bb._rms(mixed, bb.t[p + "ffn_norm.weight"], c.norm_eps), layer)
    mixed = route(x, 2 * c.n_layers)
    out = bb._lin("output", _bb._rms(mixed, bb.t["output_norm.weight"], c.norm_eps))
    out = out.reshape(idx.shape[0], c.n_codebooks, c.audio_vocab)
    return c.loss_softcap * mx.tanh(out / c.loss_softcap)
