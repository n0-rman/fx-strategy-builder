"""Kronos forecasts as signals. Only past bars go in, every draw is seeded from its own inputs, every answer is remembered."""
import hashlib
from dataclasses import dataclass
from functools import lru_cache
from numbers import Integral, Real

import numpy as np
import pandas as pd
import torch

from fast_kronos import ROOT, predict_paths
from terminal.data import WEEK, future_times

CONTEXT = 512                           # bars Kronos-base can read at once, history and forecast together
CALENDAR = 4 * WEEK                     # the hours a market trades are read from this much recent history
COLUMNS = ["open", "high", "low", "close", "volume"]
WIDER = 2.3, 0.15                       # see `honest`


@dataclass(frozen=True)
class KronosSettings:
    history: int = 100                  # bars the model reads; more pulls every forecast towards the average price
    samples: int = 20                   # simulated futures per forecast; more give steadier signals but take longer
    seed: int = 0
    temperature: float = 1.0            # below 1 tamer futures, above 1 wilder ones
    top_p: float = 0.9                  # the least likely moves beyond this share are never drawn

    def __post_init__(self):
        for name, kind, low, high, hint in (
                ("history", Integral, 40, CONTEXT - 1, "100 bars is a good start."),
                ("samples", Integral, 10, 100, "20 is quick, 100 is steadier but takes twice as long."),
                ("seed", Integral, 0, 2**63 - 1, "Any number will do; another one shows how much is luck."),
                ("temperature", Real, 0.1, 2, "1 is normal."),
                ("top_p", Real, 0.1, 1, "0.9 is normal.")):
            value = getattr(self, name)
            if not isinstance(value, kind) or isinstance(value, bool) or not low <= value <= high:
                number = "whole number" if kind is Integral else "number"
                raise ValueError(f"Kronos {name} must be a {number} from {low} to {high}, not {value!r}. {hint}")

    def check(self, h):
        """Raises unless a forecast `h` bars ahead is possible with this history."""
        if not isinstance(h, Integral) or isinstance(h, bool) or h < 1:
            raise ValueError(f"Kronos looks a whole number of bars ahead, 1 or more, not {h!r}.")
        if self.history + h > CONTEXT:
            raise ValueError(f"Kronos reads at most {CONTEXT} bars, history and forecast together. With {self.history} bars of "
                             f"history it can look {CONTEXT - self.history} ahead, not {h}. Look less far or use less history.")

    def seconds(self, h):
        """About how long one forecast `h` bars ahead takes, measured on an M5. Only for the estimate a person sees."""
        return 0.02 + h * (0.0022 + 0.000094 * self.samples + 0.000007 * self.history)


@lru_cache
def fingerprint(model):
    """What a forecast depends on besides its inputs: sampling code, both sets of weights as loaded, device, torch version.
    It is part of every cache key, so a changed model never returns an old answer. Reading the weights takes half a second,
    so it is done once per process."""
    digest = hashlib.sha256()
    for file in (ROOT / "fast_kronos.py", *sorted((ROOT / "Kronos" / "model").glob("*.py"))):
        digest.update(file.read_bytes())
    for part in model:
        for name, values in part.state_dict().items():
            digest.update(f"{name} {values.dtype} {tuple(values.shape)}".encode() + values.cpu().numpy().tobytes())
    return f"{digest.hexdigest()[:16]} {next(model[0].parameters()).device.type} torch {torch.__version__}"


def honest(closes, last, h):
    """Simulated closes (paths, ...) `h` bars ahead, made into a range that holds the price as often as it says. Kronos does not
    know up from down, so the middle is put on the last price. And it pulls every path to the average of the bars it read: after
    a day its range stops growing, while real prices go on spreading with the root of the time. The range is widened by what it
    falls behind. Measured on half-hour bars of EURUSD from before July 2024, up to 240 bars ahead, with the settings above."""
    return last + np.sqrt(WIDER[0] + WIDER[1] * h) * (closes - np.median(closes, axis=0))


class Kronos:
    """Forecasts for one set of bars. `ret`, `prob_up` and `width` give one number per bar: NaN where `where` is false or the
    history is too short. `model` is (model, tokenizer) and `lock` the one the live forecaster holds while it uses them."""

    def __init__(self, bars, settings, cache, model, lock, on_progress=None):
        self.bars, self.settings, self.cache, self.model, self.lock = bars, settings, cache, model, lock
        self.on_progress = on_progress                  # called with (done, total) after each new forecast; may raise to stop
        self.fingerprint = fingerprint(model)
        self.first = settings.history - 1               # bars before this one are not asked about
        self.table = np.column_stack([getattr(bars, name) for name in COLUMNS])
        self.ends = {}                                  # (bar, h) -> simulated closes h bars ahead, already looked up
        self.hits = self.misses = 0                     # forecasts found in the cache, forecasts the model had to make

    def ret(self, h, where):
        """Median simulated close `h` bars ahead against the last close: 0.002 is +0.2%."""
        return self._measure(h, where, lambda ends, last: np.median(ends, axis=1) / last - 1)

    def prob_up(self, h, where):
        """Share of the simulated futures that are above the last close after `h` bars."""
        return self._measure(h, where, lambda ends, last: (ends > last[:, None]).mean(axis=1))

    def width(self, h, where):
        """Distance between the 10th and 90th percentile after `h` bars, as a share of the last close."""
        return self._measure(h, where, lambda ends, last: np.subtract(*np.percentile(ends, [90, 10], axis=1)) / last)

    def paths(self, i, h):
        """The simulated closes behind bar `i`, (samples, h). The model is only asked when the cache does not have them."""
        key = self.key(i, h)
        closes = self.cache.get(key)
        if closes is None:
            closes = self._simulate(i, h, key)
            self.cache.put(key, closes)
            self.misses += 1
        else:
            self.hits += 1
        return closes

    def key(self, i, h):
        """Hash of the model, the settings and exactly what the model is given, so different inputs never share an answer."""
        s = self.settings
        about = f"{self.fingerprint} {s.history} {h} {s.samples} {s.seed} {float(s.temperature)} {float(s.top_p)} "
        return hashlib.sha256(about.encode() + b"".join(part.tobytes() for part in self._inputs(i, h))).hexdigest()

    def _inputs(self, i, h):
        """All the model gets to see at the close of bar `i`: prices and volume, their times, and the times to forecast."""
        self.settings.check(h)
        first = i + 1 - self.settings.history
        if first < 0 or i >= len(self.bars):
            raise ValueError(f"Bar {i} does not have the {self.settings.history} bars of history Kronos reads.")
        past = self.bars.time[:i + 1]
        recent = past[np.searchsorted(past, past[-1] - CALENDAR, side="right"):]
        return self.table[first:i + 1], past[first:], np.array(future_times(recent.tolist(), h, self.bars.step), np.int64)

    def _simulate(self, i, h, key):
        prices, past, future = self._inputs(i, h)
        clock = lambda times: pd.Series(pd.to_datetime(times, unit="s"))
        # Kronos draws from torch's global random state, and so does the live forecaster. Inside the lock the state is set
        # aside, seeded from the key and put back, so neither side can change the other's numbers.
        with self.lock, torch.random.fork_rng():
            torch.manual_seed(int(key[:16], 16))
            paths = predict_paths(*self.model, pd.DataFrame(prices, columns=COLUMNS), clock(past), clock(future),
                                  samples=self.settings.samples, max_context=CONTEXT, T=self.settings.temperature,
                                  top_p=self.settings.top_p)
        return paths[:, :, 3].astype(np.float32)        # the close; the model also simulates open, high, low and volume

    def _measure(self, h, where, measure):
        self.settings.check(h)
        where = np.asarray(where)
        if where.dtype != bool or where.shape != (len(self.bars),):
            raise ValueError(f"`where` must hold one True or False per bar ({len(self.bars)}).")
        out, asked = np.full(len(self.bars), np.nan), np.flatnonzero(where)
        asked = asked[asked >= self.first]
        if len(asked):
            self._look_up([i for i in asked.tolist() if (i, h) not in self.ends], h)
            out[asked] = measure(np.array([self.ends[i, h] for i in asked.tolist()]), self.bars.close[asked])
        return out

    def _look_up(self, bars, h):
        """Fills `ends` for these bars: everything the cache has first, so the progress of the slow part has a true total."""
        missing = []
        for i in bars:
            closes = self.cache.get(self.key(i, h))
            if closes is None:
                missing.append(i)
            else:
                self.hits += 1
                self.ends[i, h] = closes[:, -1].astype(float)
        for done, i in enumerate(missing, 1):
            self.ends[i, h] = self.paths(i, h)[:, -1].astype(float)
            if self.on_progress:
                self.on_progress(done, len(missing))
