"""Fast sampling for Kronos.

Kronos/model/kronos.py re-reads the whole price history for every sampled path at every forecast step.
This does the same maths with the repeated work removed:
  - the history is read once for all paths, and remembered (a key/value cache), so a step only processes the newest bar
  - once history + forecast outgrows max_context, dropping the oldest bar changes everything after it, so the window is
    read again at each step; the real history in it is the same for every path, so that part is still read only once
"""
import sys
from pathlib import Path

import numpy as np
import torch
import torch.nn.functional as F

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "Kronos"))
from model.kronos import Kronos, KronosTokenizer, calc_time_stamps, sample_from_logits

COLUMNS = ["open", "high", "low", "close", "volume", "amount"]


def load_kronos(model_id, tokenizer_id, device=None):
    """Returns (model, tokenizer) ready to forecast. Uses weights/<name> when it is there, so nothing is fetched."""
    if device is None:
        device = "cuda:0" if torch.cuda.is_available() else "mps" if torch.backends.mps.is_available() else "cpu"

    def load(cls, name):
        local = ROOT / "weights" / Path(name).name
        source = local if (local / "model.safetensors").is_file() else name
        # eval() matters: without it dropout stays on, which adds noise and degrades every forecast.
        return cls.from_pretrained(source).eval().to(device)

    model, tokenizer = load(Kronos, model_id), load(KronosTokenizer, tokenizer_id)
    if device != "cpu":
        model.half()                    # half precision: about twice as fast on a GPU, same forecasts
    return model, tokenizer


class _Rotary:
    """Rotary position table for every position up front, so a bar can be encoded on its own."""

    def __init__(self, dim, length, like):
        # Always worked out in float32: rounding the angles to half precision would blur the positions.
        inv_freq = 1.0 / (10000 ** (torch.arange(0, dim, 2, device=like.device).float() / dim))
        angles = torch.outer(torch.arange(length, device=like.device).float(), inv_freq)
        angles = torch.cat((angles, angles), dim=-1)
        self.cos, self.sin = angles.cos().to(like.dtype), angles.sin().to(like.dtype)

    def __call__(self, x, start):
        cos, sin = (t[start:start + x.shape[-2]] for t in (self.cos, self.sin))
        a, b = x.chunk(2, dim=-1)
        return x * cos + torch.cat((-b, a), dim=-1) * sin


class _Memory:
    """Keys and values one attention layer has seen. History read once (batch of 1) is copied to every path."""

    def __init__(self, paths, length):
        self.paths, self.length = paths, length
        self.k = self.v = None

    def add(self, k, v, start):
        if self.k is None:
            shape = (self.paths, k.shape[1], self.length, k.shape[3])
            self.k, self.v = k.new_empty(shape), v.new_empty(shape)
        end = start + k.shape[2]
        self.k[:, :, start:end], self.v[:, :, start:end] = k, v
        return self.k[:, :, :end], self.v[:, :, :end]


def _split(attn, proj, x):
    return proj(x).view(x.shape[0], x.shape[1], attn.n_heads, attn.head_dim).transpose(1, 2)


def _merge(attn, x):
    return attn.out_proj(x.transpose(1, 2).flatten(2))


def _self_attention(attn, x, memory, rotary, start):
    q = rotary(_split(attn, attn.q_proj, x), start)
    k = rotary(_split(attn, attn.k_proj, x), start)
    v = _split(attn, attn.v_proj, x)
    seen_k, seen_v = memory.add(k, v, start)
    new = x.shape[1]
    if start == 0:                                      # nothing remembered yet
        out = F.scaled_dot_product_attention(q, k, v, is_causal=True)
    elif new == 1:                                      # the newest bar may look at everything before it
        out = F.scaled_dot_product_attention(q, seen_k, seen_v)
    else:                                               # several bars: each looks at itself and what came before it
        mask = torch.ones(new, start + new, dtype=torch.bool, device=x.device).tril(start)
        out = F.scaled_dot_product_attention(q, seen_k, seen_v, attn_mask=mask)
    return _merge(attn, out)


class _Decoder:
    """Feeds bars through Kronos one block at a time and returns the logits for the bar that follows."""

    def __init__(self, model, paths, length):
        self.model = model
        self.rotary = _Rotary(model.transformer[0].self_attn.head_dim, length, like=model.head.proj_s1.weight)
        self.memory = [_Memory(paths, length) for _ in model.transformer]
        self.cross_memory = _Memory(paths, length)
        self.seen = 0

    def forget(self):
        self.seen = 0

    def read(self, s1, s2, stamp):
        """Takes tokens for the next bar(s); returns s1 logits for the bar after them."""
        m = self.model
        x = m.embedding([s1, s2]) + m.time_emb(stamp)
        for block, memory in zip(m.transformer, self.memory):
            x = x + _self_attention(block.self_attn, block.norm1(x), memory, self.rotary, self.seen)
            x = x + block.ffn(block.norm2(x))
        x = m.norm(x)
        cross = m.dep_layer.cross_attn                  # Kronos applies no position encoding in this layer when sampling
        self.context = self.cross_memory.add(_split(cross, cross.k_proj, x), _split(cross, cross.v_proj, x), self.seen)
        self.seen += x.shape[1]
        self.last = x[:, -1:]
        return m.head(self.last)[:, -1]

    def second(self, s1):
        """s2 logits for the same bar, given its sampled s1 token."""
        m, cross = self.model, self.model.dep_layer.cross_attn
        q = _split(cross, cross.q_proj, m.embedding.emb_s1(s1))
        x = m.dep_layer.norm(self.last + _merge(cross, F.scaled_dot_product_attention(q, *self.context)))
        return m.head.cond_forward(x)[:, -1]


@torch.inference_mode()
def sample_paths(model, tokenizer, x, x_stamp, y_stamp, samples, max_context=512, T=1.0, top_p=0.9):
    """x: (bars, 6) normalised candles; stamps: (bars, 5) time features. Returns (samples, steps, 6), still normalised."""
    steps, bars = len(y_stamp), min(len(x), max_context)
    x, x_stamp = x[None], x_stamp[None]
    history = [t[:, -bars:] for t in tokenizer.encode(x, half=True)]
    stamps = torch.cat([x_stamp[:, -bars:], y_stamp[None]], dim=1)
    made = [t.new_empty(samples, steps) for t in history]          # sampled tokens, one row per path

    draw = lambda logits: sample_from_logits(logits.float(), temperature=T, top_k=0, top_p=top_p)[:, 0]
    decoder = _Decoder(model, samples, min(bars + steps, max_context))
    logits = decoder.read(*history, stamps[:, :bars]).expand(samples, -1)
    for i in range(steps):
        made[0][:, i] = draw(logits)
        made[1][:, i] = draw(decoder.second(made[0][:, i:i + 1]))
        end = bars + i + 1
        if i + 1 == steps:
            break
        if end <= max_context:
            logits = decoder.read(*(t[:, i:i + 1] for t in made), stamps[:, end - 1:end])
        else:
            first = end - max_context
            decoder.forget()
            if first < bars:
                decoder.read(*(t[:, first:] for t in history), stamps[:, first:bars])
            split = max(first, bars)
            logits = decoder.read(*(t[:, split - bars:i + 1] for t in made), stamps[:, split:end])

    tokens = [torch.cat([h.expand(samples, -1), m], dim=1)[:, -max_context:] for h, m in zip(history, made)]
    return tokenizer.decode(tokens, half=True)[:, -steps:]


def predict_paths(model, tokenizer, df, x_timestamp, y_timestamp, samples, max_context=512, T=1.0, top_p=0.9, clip=5):
    """Simulated futures as an array (samples, steps, 6) in COLUMNS order and real units."""
    df = df.assign(amount=df["volume"] * df[["open", "high", "low", "close"]].mean(axis=1))
    values = df[COLUMNS].to_numpy(np.float32)
    mean, std = values.mean(axis=0), values.std(axis=0) + 1e-5
    device = next(model.parameters()).device
    tensor = lambda a: torch.from_numpy(np.asarray(a, dtype=np.float32)).to(device)
    paths = sample_paths(model, tokenizer, tensor(np.clip((values - mean) / std, -clip, clip)),
                         tensor(calc_time_stamps(x_timestamp)), tensor(calc_time_stamps(y_timestamp)),
                         samples, max_context, T, top_p)
    return paths.cpu().numpy() * std + mean
