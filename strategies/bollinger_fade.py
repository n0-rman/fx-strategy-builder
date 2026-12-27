"""Bets that a stretched price comes back: buys the first close below the lower Bollinger band, sells the first one above the
upper band, and leaves at the average in the middle. An example of a strategy in Python; it has not been shown to make money."""
import numpy as np

from terminal.engine import Signals
from terminal.expression import atr, sma, stdev
from terminal.strategy import Strategy


class BollingerFade(Strategy):
    params = {"length": [10, 15, 20, 25, 30], "width": [1.5, 2.0, 2.5, 3.0]}       # bars; standard deviations from the average
    defaults = {"length": 20, "width": 2.0}

    def warmup(self):
        return max(atr.first(14), sma.first(max(self.params["length"])) + 1)       # 1 more: `first` below looks one bar back

    def decide(self, bars, params, kronos):
        middle, band = sma(bars, params["length"]), params["width"] * stdev(bars, params["length"])
        first = lambda outside: outside & ~np.append(False, outside[:-1])
        return Signals(
            long=first(bars.close < middle - band), short=first(bars.close > middle + band),
            exit_long=bars.close >= middle, exit_short=bars.close <= middle,
            stop=2 * atr(bars, 14), target=np.nan)                                 # no fixed target: the middle band is the exit
