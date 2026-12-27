"""Price bars: the arrays every other module works on, and the trading calendar read from them."""
from dataclasses import dataclass, replace
from datetime import datetime, timezone

import numpy as np

FIELDS = ("time", "utc", "open", "high", "low", "close", "volume", "spread")
WEEK = 7 * 86400


@dataclass(frozen=True)
class Bars:
    """Equal-length arrays, oldest bar first."""
    time: np.ndarray                    # bar open in seconds on the file's own clock: what the chart shows and Kronos reads
    utc: np.ndarray                     # the same moment in true UTC, for sessions and overnight funding
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    volume: np.ndarray
    spread: np.ndarray                  # in price units, NaN where the file has none
    step: int                           # seconds per bar
    symbol: str = ""

    def __len__(self):
        return len(self.time)

    def part(self, start, end):
        return replace(self, **{name: getattr(self, name)[start:end] for name in FIELDS})

    def cut(self, end):
        """The first `end` bars: what was known when bar `end - 1` closed."""
        return self.part(0, end)


def future_times(times, steps, step_s):
    """Next `steps` timestamps (seconds). Weekday/time slots that never trade in the history (weekends) are skipped."""
    def slot(t):
        d = datetime.fromtimestamp(t, timezone.utc)
        return d.weekday(), d.hour, d.minute
    seen = {slot(t) for t in times}
    skip_closed = times[-1] - times[0] >= 8 * 86400      # need over a week of history to know when the market is closed
    out, t = [], int(times[-1])
    for _ in range(steps * 20 + WEEK // step_s):          # at least a week, so a short forecast can cross a weekend
        t += step_s
        if not skip_closed or slot(t) in seen:
            out.append(t)
            if len(out) == steps:
                return out
    raise ValueError("Could not lay out the forecast times.")
