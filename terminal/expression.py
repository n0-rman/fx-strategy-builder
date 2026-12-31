"""The rule language of YAML strategies, for example  ema(20) crosses_above ema(50) and kronos_return(12) > 0.002

Hand-written tokeniser and recursive descent: a rule can only combine what is listed here, it can never run code.

    rule:    part ("and" part)*  |  part ("or" part)*         mixing the two needs brackets
    part:    "not" part  |  sum [compare sum]                 compare: < <= > >= == != crosses_above crosses_below
    sum:     product (("+" | "-") product)*
    product: signed (("*" | "/") signed)*
    signed:  "-" signed  |  number  |  name  |  function(bars, ...)  |  "(" rule ")"

Most names and functions stand for a number at each bar. The shapes, such as inside_bar, are conditions by themselves.

Two things are settled here for every strategy:
  - a value that does not exist (warm-up, division by zero) is unknown, and a comparison with it is neither true nor false
  - Kronos is slow, so it is asked last, and only about bars where the rest of the rule leaves the answer open
"""
import difflib, re
from dataclasses import dataclass, replace
from functools import wraps
from typing import NamedTuple

import numpy as np
import pandas as pd

from terminal.signals import CONTEXT, KronosSettings

MAX_TEXT, MAX_DEPTH, MAX_BARS = 500, 20, 5000
# Arrays remembered per file. One of 62,000 bars takes 0.5 MB, so this is 150 MB at most. It holds every array of a full grid
# with two ranges, and those that hundreds of candidates of a search have in common, such as atr(14).
KEEP = 300


class ExpressionError(ValueError):
    """A rule that cannot be used. The message says what is wrong and what to write instead."""


# ---------- indicators ----------

def settles(first):
    """Marks an indicator: its values before bar `first(*numbers)` are hidden, and `indicator.first(*numbers)` tells the warm-up,
    which never gets shorter when a number gets larger. The first line of an indicator's text is what the editor says about it.
    Results are kept with the bars, so parameter sets share them and they are freed together."""
    def mark(work_out):
        @wraps(work_out)
        def indicator(bars, *numbers):
            known = vars(bars).setdefault("indicators", {})
            values = known.get((work_out, *numbers))
            if values is None:
                with np.errstate(all="ignore"):
                    values = np.array(work_out(bars, *numbers), float)
                values[:first(*numbers)] = np.nan
                values[np.isinf(values)] = np.nan
                values.flags.writeable = False          # shared, so nobody may change it
                if len(known) >= KEEP:
                    known.clear()
                known[work_out, *numbers] = values
            return values
        indicator.first = first
        return indicator
    return mark


# An average that smooths never quite forgets the first price of the file. It counts as settled once that weighs less than 0.3%:
# after 3n bars, or 6n with Wilder's smoothing. One that smooths another begins when that one has settled and takes as long again.
def smooth(values, n):
    return pd.Series(values).ewm(span=n, adjust=False).mean().to_numpy()


def wilder(values, n):
    return pd.Series(values).ewm(alpha=1 / n, adjust=False).mean().to_numpy()


def last(values, n):
    """The last n values at each bar, the current one included, ready for .mean(), .sum(), .max() and so on."""
    return pd.Series(values).rolling(n)


def before(values, n=1):
    """The values of n bars ago."""
    return pd.Series(values).shift(n)


def step(values):
    """The move since the bar before, 0 at the first bar."""
    return np.diff(values, prepend=values[:1])


def middle(bars):
    return (bars.high + bars.low) / 2


def typical_price(bars):
    return (bars.high + bars.low + bars.close) / 3


# ----- averages -----

@settles(lambda n: 3 * n)
def ema(bars, n):
    """Exponential average of the close, the same line the chart draws."""
    return smooth(bars.close, n)


@settles(lambda n: n - 1)
def sma(bars, n):
    """Average of the last n closes."""
    return last(bars.close, n).mean()


@settles(lambda n: n - 1)
def wma(bars, n):
    """Average of the last n closes in which the newest counts n times and the oldest once."""
    return np.convolve(bars.close, np.arange(n, 0, -1))[:len(bars)] / (n * (n + 1) / 2)


@settles(lambda n: 6 * n)
def smma(bars, n):
    """Average of the close with Wilder's smoothing, slower than ema with the same number."""
    return wilder(bars.close, n)


# ----- trend -----

def directional(bars, n, side):
    """Wilder's directional movement as a share of the true range: side 1 counts higher highs, side -1 lower lows."""
    move, other = (step(bars.high), -step(bars.low))[::side]
    return 100 * wilder(np.where((move > other) & (move > 0), move, 0), n) / atr(bars, n)


@settles(lambda n: 12 * n)
def adx(bars, n):
    """Strength of a trend in either direction, 0 to 100, after Wilder."""
    up, down = plus_di(bars, n), minus_di(bars, n)
    return wilder(100 * np.abs(up - down) / (up + down), n)


@settles(lambda n: 6 * n)
def plus_di(bars, n):
    """How much of the movement went to higher highs, 0 to 100, after Wilder."""
    return directional(bars, n, 1)


@settles(lambda n: 6 * n)
def minus_di(bars, n):
    """How much of the movement went to lower lows, 0 to 100, after Wilder."""
    return directional(bars, n, -1)


@settles(lambda fast, slow: 3 * max(fast, slow))
def macd(bars, fast, slow):
    """Fast exponential average of the close minus the slow one."""
    return ema(bars, fast) - ema(bars, slow)


@settles(lambda fast, slow, n: 3 * max(fast, slow) + 3 * n)
def macd_signal(bars, fast, slow, n):
    """Exponential average of the last values of macd, the line it is compared with."""
    return smooth(macd(bars, fast, slow), n)


@settles(lambda n: 9 * n + 1)
def trix(bars, n):
    """Move of a close that was smoothed three times, over one bar as a share: 0.0001 is +0.01%."""
    line = smooth(smooth(ema(bars, n), n), n)
    return line / before(line) - 1


@settles(lambda: 6 * 13 + 8)
def alligator_jaw(bars):
    """The slowest line of Williams' Alligator: smoothed average of 13 bar middles, 8 bars ago."""
    return before(wilder(middle(bars), 13), 8)


@settles(lambda: 6 * 8 + 5)
def alligator_teeth(bars):
    """The middle line of Williams' Alligator: smoothed average of 8 bar middles, 5 bars ago."""
    return before(wilder(middle(bars), 8), 5)


@settles(lambda: 6 * 5 + 3)
def alligator_lips(bars):
    """The fastest line of Williams' Alligator: smoothed average of 5 bar middles, 3 bars ago."""
    return before(wilder(middle(bars), 5), 3)


# ----- momentum -----

@settles(lambda n: 6 * n)
def rsi(bars, n):
    """Relative strength index, 0 to 100, with Wilder's smoothing."""
    move = step(bars.close)
    up, down = wilder(np.maximum(move, 0), n), wilder(np.maximum(-move, 0), n)
    return 100 * up / (up + down)


@settles(lambda n, slow: n + slow - 2)
def stochastic(bars, n, slow):
    """Lane's stochastic: where the close lies between the lowest low (0) and highest high (100) of n bars, averaged over slow."""
    low = last(bars.low, n).min()
    return last(100 * (bars.close - low) / (last(bars.high, n).max() - low), slow).mean()


@settles(lambda n, slow, d: n + slow + d - 3)
def stochastic_signal(bars, n, slow, d):
    """Average of the last d values of stochastic, the line it is compared with."""
    return last(stochastic(bars, n, slow), d).mean()


@settles(lambda n: n - 1)
def cci(bars, n):
    """Commodity channel index after Lambert: distance from the average price, measured in usual distances; mostly -100 to 100."""
    price = typical_price(bars)
    mean, away = last(price, n).mean().to_numpy(), np.zeros(len(bars))
    for ago in range(min(n, len(bars))):                # all windows at once would not fit in memory
        away[ago:] += np.abs(price[:len(bars) - ago] - mean[ago:])
    return (price - mean) / (.015 * away / n)


@settles(lambda n: n - 1)
def williams(bars, n):
    """Williams %R: how far the close is below the highest high of n bars, from 0 down to -100 at the lowest low."""
    high = last(bars.high, n).max()
    return -100 * (high - bars.close) / (high - last(bars.low, n).min())


@settles(lambda n: n)
def demarker(bars, n):
    """DeMarker: the share of higher highs in all higher highs and lower lows of n bars, 0 to 1."""
    up, down = (last(np.maximum(move, 0), n).sum() for move in (step(bars.high), -step(bars.low)))
    return up / (up + down)


@settles(lambda n: n)
def momentum(bars, n):
    """Move of the close over n bars in price units."""
    return bars.close - before(bars.close, n)


@settles(lambda n: n)
def change(bars, n):
    """Move of the close over n bars as a share: 0.002 is +0.2%, like kronos_return."""
    return bars.close / before(bars.close, n) - 1


@settles(lambda n: n + 2)
def rvi(bars, n):
    """Relative vigor index: how much of the bars' range lies between open and close, over n bars, -1 to 1."""
    body, span = (np.convolve(part, (1, 2, 2, 1))[:len(bars)] for part in (bars.close - bars.open, bars.high - bars.low))
    return last(body, n).sum() / last(span, n).sum()


@settles(lambda n: n + 5)
def rvi_signal(bars, n):
    """Weighted average of the last four values of rvi, the line it is compared with."""
    return np.convolve(rvi(bars, n), (1, 2, 2, 1))[:len(bars)] / 6


@settles(lambda: 33)
def awesome(bars):
    """Williams' Awesome Oscillator: average of the last 5 bar middles minus that of the last 34."""
    return last(middle(bars), 5).mean() - last(middle(bars), 34).mean()


@settles(lambda: 37)
def accelerator(bars):
    """Williams' Accelerator: awesome minus the average of its last 5 values."""
    return awesome(bars) - last(awesome(bars), 5).mean()


@settles(lambda n: 3 * n)
def bulls(bars, n):
    """Elder's bulls power: how far the high is above the exponential average."""
    return bars.high - ema(bars, n)


@settles(lambda n: 3 * n)
def bears(bars, n):
    """Elder's bears power: how far the low is above the exponential average, below 0 if it is under it."""
    return bars.low - ema(bars, n)


# ----- volatility -----

@settles(lambda n: 6 * n)
def atr(bars, n):
    """Average true range in price units, with Wilder's smoothing."""
    close = np.append(bars.close[:1], bars.close[:-1])
    return wilder(np.maximum(bars.high, close) - np.minimum(bars.low, close), n)


@settles(lambda n: n - 1)
def stdev(bars, n):
    """Standard deviation of the last n closes, as in Bollinger bands."""
    return last(bars.close, n).std(ddof=0)


# ----- volume: unknown where the last n bars had none -----

def with_volume(bars, n, values):
    return np.where(last(bars.volume, n).max() > 0, values, np.nan)


@settles(lambda n: n)
def mfi(bars, n):
    """Money flow index: like rsi, but every move counts as much as was traded, 0 to 100."""
    price = typical_price(bars)
    up, down = (last(np.where(side * step(price) > 0, price * bars.volume, 0), n).sum() for side in (1, -1))
    return 100 * up / (up + down)


@settles(lambda n: 3 * n)
def force(bars, n):
    """Elder's force index: move of the close times volume, as an exponential average."""
    return with_volume(bars, n, smooth(step(bars.close) * bars.volume, n))


@settles(lambda n: n)
def obv(bars, n):
    """On balance volume of the last n bars: the volume of rising closes minus that of falling ones."""
    return with_volume(bars, n, last(np.sign(step(bars.close)) * bars.volume, n).sum())


@settles(lambda n: n - 1)
def accumulation(bars, n):
    """Accumulation and distribution over n bars: volume counts fully for a close at the high, against for one at the low."""
    span = bars.high - bars.low                         # a bar without a range closed at both ends and counts for neither
    share = np.divide(2 * bars.close - bars.high - bars.low, span, out=np.zeros(len(bars)), where=span > 0)
    return with_volume(bars, n, last(share * bars.volume, n).sum())


@settles(lambda: 0)
def facilitation(bars):
    """Williams' market facilitation index: range of the bar in price units for each unit of volume."""
    return (bars.high - bars.low) / bars.volume


@settles(lambda n: n - 1)
def average_volume(bars, n):
    """Average volume of the last n bars."""
    return with_volume(bars, n, last(bars.volume, n).mean())


# ----- levels -----

@settles(lambda n: n)
def highest(bars, n):
    """Highest high of the n bars before this one, so `close > highest(20)` is a breakout."""
    return before(last(bars.high, n).max())


@settles(lambda n: n)
def lowest(bars, n):
    """Lowest low of the n bars before this one."""
    return before(last(bars.low, n).min())


def fractal(values):
    """The last value above the two before and the two after it. The two after it have to be over, so it is known that late."""
    top = before(values, 2)
    return top.where(np.logical_and.reduce([top > before(values, ago) for ago in (0, 1, 3, 4)])).ffill()


@settles(lambda: 4)
def fractal_high(bars):
    """The last high above the two highs before and the two after it, known two bars later."""
    return fractal(bars.high)


@settles(lambda: 4)
def fractal_low(bars):
    """The last low below the two lows before and the two after it, known two bars later."""
    return -fractal(-bars.low)


@settles(lambda: 1)
def prev_open(bars):
    """Open of the bar before this one."""
    return before(bars.open)


@settles(lambda: 1)
def prev_high(bars):
    """High of the bar before this one."""
    return before(bars.high)


@settles(lambda: 1)
def prev_low(bars):
    """Low of the bar before this one."""
    return before(bars.low)


@settles(lambda: 1)
def prev_close(bars):
    """Close of the bar before this one."""
    return before(bars.close)


# ----- shapes: 1 where the bar has it, 0 where it does not -----

@settles(lambda: 1)
def inside_bar(bars):
    """The bar lies inside the one before: a lower high and a higher low."""
    return (bars.high < before(bars.high)) & (bars.low > before(bars.low))


def pin(bars, tail):
    span = bars.high - bars.low
    return (span > 0) & (3 * tail >= 2 * span)


@settles(lambda: 0)
def pin_bar_up(bars):
    """The price fell and came back: at least two thirds of the bar are the tail below open and close."""
    return pin(bars, np.minimum(bars.open, bars.close) - bars.low)


@settles(lambda: 0)
def pin_bar_down(bars):
    """The price rose and came back: at least two thirds of the bar are the tail above open and close."""
    return pin(bars, bars.high - np.maximum(bars.open, bars.close))


@settles(lambda n: n - 1)
def narrow_range(bars, n):
    """The bar has the smallest range of the last n bars, after Crabel."""
    span = bars.high - bars.low
    return span < before(last(span, n - 1).min())


# ---------- words ----------

# {group: {word or indicator: (what it is measured in, a sensible comparison, the usual numbers)}}. Prices are compared with the
# close, a distance is a difference of prices, percent goes from 0 to 100, and other has a scale of its own.
TABLE = {
    "Prices": {"open": ("price", ""), "high": ("price", "> highest(20)"), "low": ("price", "< lowest(20)"),
               "close": ("price", "> open"), "volume": ("other", "> 1000")},
    "Time": {"hour": ("other", ">= 8"), "weekday": ("other", "< 5")},
    "Averages": {ema: ("price", "", 20), sma: ("price", "", 20), wma: ("price", "", 20), smma: ("price", "", 20)},
    "Trend": {adx: ("percent", "> 25", 14), plus_di: ("percent", "> minus_di(14)", 14),
              minus_di: ("percent", "> plus_di(14)", 14), macd: ("distance", "> 0", 12, 26),
              macd_signal: ("distance", "< macd(12, 26)", 12, 26, 9), trix: ("other", "> 0", 15),
              alligator_jaw: ("price", ""), alligator_teeth: ("price", ""), alligator_lips: ("price", "")},
    "Momentum": {rsi: ("percent", "< 30", 14), stochastic: ("percent", "< 20", 14, 3),
                 stochastic_signal: ("percent", "< stochastic(14, 3)", 14, 3, 3), cci: ("other", "< -100", 20),
                 williams: ("other", "< -80", 14), demarker: ("other", "< 0.3", 14), momentum: ("distance", "> 0", 10),
                 change: ("other", "> 0", 10), rvi: ("other", "> 0", 10), rvi_signal: ("other", "< rvi(10)", 10),
                 awesome: ("distance", "> 0"), accelerator: ("distance", "> 0"), bulls: ("distance", "> 0", 13),
                 bears: ("distance", "< 0", 13)},
    "Volatility": {atr: ("distance", "> 0.001", 14), stdev: ("distance", "> 0.001", 20)},
    "Volume": {mfi: ("percent", "< 20", 14), force: ("other", "> 0", 13), obv: ("other", "> 0", 20),
               accumulation: ("other", "> 0", 20), facilitation: ("other", "> 0.000001"),
               average_volume: ("other", "< volume", 20)},
    "Levels": {highest: ("price", "", 20), lowest: ("price", "> close", 20), fractal_high: ("price", ""),
               fractal_low: ("price", "> close"), prev_open: ("price", ""), prev_high: ("price", ""),
               prev_low: ("price", "> close"), prev_close: ("price", "")},
    "Shapes": {inside_bar: ("other", ""), pin_bar_up: ("other", ""), pin_bar_down: ("other", ""), narrow_range: ("other", "", 7)},
    "Kronos": {"kronos_return": ("other", "> 0", 12), "kronos_prob_up": ("other", "> 0.5", 12),
               "kronos_width": ("other", "> 0.005", 12)}}
SAYS = {"open": "First price of the bar.", "high": "Highest price of the bar.", "low": "Lowest price of the bar.",
        "close": "Last price of the bar, the one a signal is decided on.", "volume": "Volume of the bar, as in the price file.",
        "hour": "Hour in which the bar opens, 0 to 23, on the file's clock.",
        "weekday": "Day on which the bar opens, Monday is 1 and Sunday 7, on the file's clock.",
        "kronos_return": "Move that Kronos expects over the next n bars as a share: 0.002 is +0.2%.",
        "kronos_prob_up": "Share of the futures Kronos draws that are above the last close n bars ahead, 0 to 1.",
        "kronos_width": "How far apart Kronos's futures are n bars ahead, as a share of the price."}
INDICATORS = {f.__name__: f for words in TABLE.values() for f in words if callable(f)}
SHAPES = tuple(f.__name__ for f in TABLE["Shapes"])
KRONOS = {"kronos_return": "ret", "kronos_prob_up": "prob_up", "kronos_width": "width"}
FUNCTIONS = (*INDICATORS, *KRONOS)
PRICES = tuple(TABLE["Prices"])
CLOCK = {"hour": lambda t: t // 3600 % 24, "weekday": lambda t: (t // 86400 + 3) % 7 + 1}       # Monday = 1; day 0 was a Thursday
ARITHMETIC = {"+": np.add, "-": np.subtract, "*": np.multiply, "/": np.divide, "minus": np.negative}
COMPARE = {"<": np.less, "<=": np.less_equal, ">": np.greater, ">=": np.greater_equal, "==": np.equal, "!=": np.not_equal}
CROSS = ("crosses_above", "crosses_below")
WORDS = ("and", "or", "not", *CROSS)
RESERVED = {*FUNCTIONS, *PRICES, *CLOCK, *WORDS}
LEAST = {"stdev": 2, "cci": 2, "narrow_range": 2}       # with one bar there is nothing to compare; the others work from 1 on
BANDS = "{0}(20) + 2 * {1}(20) for the upper band and {0}(20) - 2 * {1}(20) for the lower one"
NICKNAMES = {"crossover": "crosses_above", "crossunder": "crosses_below", "crosses": "crosses_above or crosses_below",
             "cross": "crosses_above or crosses_below", "std": "stdev", "max": "highest", "min": "lowest", "ma": "sma or ema",
             "avg": "sma", "mean": "sma", "price": "close", "day": "weekday", "time": "hour", "kronos": "kronos_return",
             "pips": "a price distance: 0.0020 is 20 pips (yen pairs: 0.20)",
             "lwma": "wma", "rma": "smma", "di": "plus_di or minus_di", "dmi": "adx, plus_di or minus_di",
             "alligator": "alligator_jaw, alligator_teeth or alligator_lips", "signal": "macd_signal or stochastic_signal",
             "stoch": "stochastic", "wpr": "williams", "willr": "williams", "mom": "momentum", "roc": "change", "ao": "awesome",
             "ac": "accelerator", "vigor": "rvi", "ad": "accumulation", "bwmfi": "facilitation",
             "fractal": "fractal_high or fractal_low", "prev": "prev_open, prev_high, prev_low or prev_close",
             "inside": "inside_bar", "pin_bar": "pin_bar_up or pin_bar_down", "pinbar": "pin_bar_up or pin_bar_down",
             "nr4": "narrow_range(4)", "nr7": "narrow_range(7)", "donchian": "highest(20) and lowest(20)",
             **dict.fromkeys(("bb", "bollinger"), BANDS.format("sma", "stdev")), "keltner": BANDS.format("ema", "atr"),
             **dict.fromkeys(("envelope", "envelopes"), "sma(20) * 1.002 and sma(20) * 0.998"),
             **dict.fromkeys(("sar", "psar", "parabolic"), "ema or adx for the trend and trail, below manage, for the stop")}


def written(word, numbers):
    return f"{word}({', '.join(map(str, numbers))})" if numbers else word


def catalog():
    """Every word a rule can use, by group, with what the editor and the generator need to know about it. `typical` is a whole
    condition with the usual numbers."""
    out = []
    for group, words in TABLE.items():
        for key, (scale, compare, *usual) in words.items():
            word, says = (key.__name__, " ".join(key.__doc__.split())) if callable(key) else (key, SAYS[key])
            names = key.first.__code__.co_varnames if callable(key) else ["n"] * len(usual)       # as written behind settles
            low, high = LEAST.get(word, 1), CONTEXT - KronosSettings.history if word in KRONOS else MAX_BARS
            shown = written(word, usual)
            out.append({"word": word, "group": group, "says": says, "kind": "condition" if word in SHAPES else "number",
                        "args": [{"name": name, "default": n, "low": low, "high": high} for name, n in zip(names, usual)],
                        "scale": scale, "typical": shown if word in SHAPES else f"{shown} {compare}" if compare else
                        f"close > {shown}"})
    return out


# {word: the names of its numbers and their usual values} and {word: what to compare it with, if not with the close}
CALLS = {one["word"]: {arg["name"]: arg["default"] for arg in one["args"]} for one in catalog() if one["args"]}
TYPICAL = {getattr(key, "__name__", key): row[1] for words in TABLE.values() for key, row in words.items() if row[1]}


def suggest(word, known, nicknames):
    """What to write instead of a word nobody knows."""
    if word in nicknames:
        return f"Use {nicknames[word]}."
    close = " or ".join(difflib.get_close_matches(word, known, 2, .7))
    return f"Did you mean {close}?" if close else f"You can use: {', '.join(known)}."


# ---------- reading ----------

@dataclass(frozen=True)
class Node:
    """A piece of a rule. `args` holds the pieces it works on, or for value, name, param and call the plain number or words."""
    kind: str                                           # "number" or "condition"
    op: str                                             # value, name, param, call, minus, not, or the sign or word itself
    args: tuple
    text: str                                           # as written


class Token(NamedTuple):
    text: str
    kind: str                                           # number, word, sign or end
    start: int
    end: int


TOKEN = re.compile(r"\s*(?:(?P<number>(?:\d+\.?\d*|\.\d+)(?:e[-+]?\d+)?(?![\w.]))|(?P<word>[a-z_]\w*)"
                   r"|(?P<sign><=|>=|==|!=|[-+*/()<>,]))", re.ASCII)
# Text editors and web pages like to replace plain signs with prettier ones.
PLAIN = str.maketrans({"−": "-", "–": "-", "×": "*", "≤": "<=", "≥": ">=", "≠": "!=", "“": " ", "”": " ", "„": " "})
STRANGE = {"=": "To compare, write == or >=.", "&": 'Write "and".', "|": 'Write "or".', "!": 'Write "not".',
           "%": "Write 0.2% as 0.002.", "#": "A note after # belongs behind the closing quote.",
           ":": "hour is a whole number: hour >= 8.",
           "[": "Looking back with [ ] does not exist here. prev_open, prev_high, prev_low and prev_close are the bar before, "
                "change(1) is the move since the last close."}


def tokenise(text):
    tokens, at = [], 0
    while at < len(text):
        found = TOKEN.match(text, at)
        if not found:
            rest = text[at:].split()[0]
            raise ExpressionError(f'I can\'t read "{rest[:20]}". {STRANGE.get(rest[0], "")}'.strip())
        tokens.append(Token(found[found.lastgroup], found.lastgroup, *found.span(found.lastgroup)))
        at = found.end()
    return [*tokens, Token("", "end", at, at)]


def parse(text, kind, params=None, fixed=False):
    """Reads a rule. kind: "condition" (entries and exits) or "number" (stop and target). params: {name: values it can take}.
    fixed: only numbers and parameters may be used, no prices (target_r and require)."""
    text = " ".join(text.translate(PLAIN).lower().split())
    if not text:
        raise ExpressionError("This is empty.")
    if len(text) > MAX_TEXT:
        raise ExpressionError(f"This rule has {len(text):,} characters; the most is {MAX_TEXT}.")
    return Reader(text, params or {}, fixed).whole(kind)


class Reader:
    def __init__(self, text, params, fixed):
        self.text, self.params, self.fixed = text, params, fixed
        self.tokens, self.at, self.depth = tokenise(text), 0, 0

    def whole(self, kind):
        node = self.rule()
        if self.next.kind != "end":
            self.unexpected()
        if kind == "condition":
            return self.condition(node)
        if node.kind != "number":
            raise ExpressionError(f'"{node.text}" is a condition, but a number is needed here, for example '
                                  f'{"2" if self.fixed else "atr(14) * 1.5"}.')
        return node

    # ----- tokens -----

    @property
    def next(self):
        return self.tokens[self.at]

    def take(self, *wanted):
        if self.next.text in wanted:
            self.at += 1
            return self.tokens[self.at - 1].text

    def since(self, start):
        """The text from token `start` up to where the reader is now."""
        return self.text[self.tokens[start].start:self.tokens[self.at - 1].end]

    def unexpected(self):
        word, kind, *_ = self.next
        if kind == "word" and word not in RESERVED and word not in self.params:
            raise ExpressionError(f'I don\'t know "{word}". {suggest(word, WORDS, NICKNAMES)}')
        hint = {",": "Decimals need a point: 1.5, not 1,5.", ")": 'It has no opening "(".'}.get(
            word, "Something is missing between them, such as * or >." if kind != "sign" else "")
        raise ExpressionError(f'I did not expect "{word}" after "{self.since(0)}". {hint}'.strip())

    def deeper(self, read):
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise ExpressionError(f"More than {MAX_DEPTH} brackets, minus signs or nots inside each other.")
        node = read()
        self.depth -= 1
        return node

    # ----- numbers and conditions -----

    def number(self, node, sign):
        if node.kind == "condition":
            raise ExpressionError(f'"{node.text}" is a condition, but {sign} works on numbers. '
                                  "Join conditions with and, or, not.")
        return node

    def condition(self, node):
        if node.kind == "number":
            word = node.args[0] if node.op in ("call", "name") else ""
            example = f"{node.text} {TYPICAL[word]}" if word in TYPICAL else f"close > {node.text}"
            raise ExpressionError(f'"{node.text}" is a number, not a condition. Write, for example, {example}.')
        return node

    # ----- grammar, loosest first -----

    def rule(self):
        start, parts, joins = self.at, [self.part()], set()
        while join := self.take("and", "or"):
            joins.add(join)
            parts.append(self.part())
        if not joins:
            return parts[0]
        for part in parts:
            self.condition(part)
        if len(joins) == 2:
            raise ExpressionError('This mixes "and" with "or". Add brackets: (A or B) and C.')
        return Node("condition", joins.pop(), tuple(sorted(parts, key=asks_kronos)), self.since(start))

    def part(self):
        start = self.at
        if self.take("not"):
            return Node("condition", "not", (self.condition(self.deeper(self.part)),), self.since(start))
        left, sign = self.sum(), self.take(*COMPARE, *CROSS)
        if not sign:
            return left
        if self.fixed and sign in CROSS:
            raise ExpressionError(f'Only numbers and parameters can be used here, not "{sign}".')
        right = self.sum()
        if again := self.take(*COMPARE, *CROSS):
            raise ExpressionError(f"Compare two things at a time: {left.text} {sign} {right.text} and "
                                  f"{right.text} {again} {self.sum().text}.")
        node = Node("condition", sign, (self.number(left, sign), self.number(right, sign)), self.since(start))
        if sign in ("==", "!=") and any(n.op in ("call", "/") or (n.op == "name" and n.args[0] in PRICES) for n in walk(node)):
            raise ExpressionError(f"Prices and averages are almost never exactly equal, so {sign} only works with hour and "
                                  "weekday. Use >=, <= or crosses_above.")
        return node

    def sum(self):
        return self.chain(("+", "-"), self.product)

    def product(self):
        return self.chain(("*", "/"), self.signed)

    def chain(self, signs, read):
        start, left = self.at, read()
        while sign := self.take(*signs):
            right = read()
            left = Node("number", sign, (self.number(left, sign), self.number(right, sign)), self.since(start))
        return left

    def signed(self):
        start = self.at
        if self.take("-"):
            return Node("number", "minus", (self.number(self.deeper(self.signed), "-"),), self.since(start))
        if self.take("("):
            inner = self.deeper(self.rule)
            if not self.take(")"):
                if self.next.kind == "end":
                    raise ExpressionError('A bracket "(" is never closed.')
                self.unexpected()
            return inner
        return self.word()

    def word(self):
        word, kind, *_ = self.next
        if kind == "end":
            raise ExpressionError(f'Something is missing after "{self.tokens[self.at - 1].text}".')
        if kind == "sign" or word in WORDS:
            raise ExpressionError(f'A number, price or indicator is missing before "{word}".')
        start, self.at = self.at, self.at + 1
        if kind == "number":
            if not np.isfinite(float(word)):
                raise ExpressionError(f"{word[:20]} is too large.")
            return Node("number", "value", (float(word),), word)
        if word in self.params:
            return Node("number", "param", (word,), word)
        if self.fixed and (word in RESERVED or not self.params):
            raise ExpressionError(f'Only numbers and parameters can be used here, not "{word}".')
        if word not in RESERVED:
            known = self.params if self.fixed else (*FUNCTIONS, *PRICES, *CLOCK, *WORDS, *self.params)
            raise ExpressionError(f'I don\'t know "{word}". {suggest(word, known, {} if self.fixed else NICKNAMES)}')
        if word in CALLS:
            return Node("condition" if word in SHAPES else "number", "call", (word, *self.numbers(word)), self.since(start))
        if word in FUNCTIONS:
            if self.take("("):
                raise ExpressionError(f"{word} stands alone, without brackets.")
            return Node("condition" if word in SHAPES else "number", "call", (word,), word)
        return Node("number", "name", (word,), word)

    def numbers(self, function):
        """The brackets after a function: whole numbers of bars, or parameters that only take whole numbers."""
        names, example = list(CALLS[function]), written(function, CALLS[function].values())
        opened, given = self.take("("), [self.given()]
        while given[-1] and self.take(","):
            given.append(self.given())
        fits = opened and None not in given and len(given) == len(names) and self.take(")")
        if not fits and len(names) > 1:
            raise ExpressionError(f"{function} needs {len(names)} numbers of bars or parameters in brackets, "
                                  f"{', '.join(names[:-1])} and {names[-1]}, for example {example}.")
        if not fits and (not opened or given == [None]):
            raise ExpressionError(f"{function} needs a number of bars or a parameter in brackets, for example {example}.")
        if not fits:
            raise ExpressionError(f"Only the number of bars belongs in the brackets, for example {example}.")
        least, values = LEAST.get(function, 1), [self.params.get(one) or [float(one)] for one in given]
        for value in (value for some in values for value in some):
            if not least <= value <= MAX_BARS or value != int(value):
                raise ExpressionError(f"{function} counts bars, so it needs whole numbers from {least} to {MAX_BARS}, "
                                      f"not {value:g}.")
        # With parameters some pairs may be the wrong way round, `require` can leave those out. Here not a single one is right.
        if names[0] == "fast" and (given[0] == given[1] or min(values[0]) >= max(values[1])):
            raise ExpressionError(f"The first number of {function} is the fast one and has to be smaller than the second, "
                                  f"for example {example}.")
        return [one if one in self.params else int(some[0]) for one, some in zip(given, values)]

    def given(self):
        """A number or parameter as written, None if something else comes next."""
        if self.next.kind == "number" or self.next.text in self.params:
            self.at += 1
            return self.tokens[self.at - 1].text


# ---------- what a rule needs ----------

def walk(node):
    """The node and everything inside it."""
    yield node
    for arg in node.args:
        if isinstance(arg, Node):
            yield from walk(arg)


def asks_kronos(node):
    return any(n.op == "call" and n.args[0] in KRONOS for n in walk(node))


def drop_kronos(node):
    """The rule without its Kronos conditions, or None if nothing is left of it."""
    if not asks_kronos(node):
        return node
    left = [n for n in map(drop_kronos, node.args) if n] if node.op in ("and", "or", "not") else []
    if not left or (len(left) == 1 and node.op != "not"):
        return left[0] if left else None
    texts = [f"({n.text})" if n.op in ("and", "or") else n.text for n in left]
    return replace(node, args=tuple(left), text=f"not {texts[0]}" if node.op == "not" else f" {node.op} ".join(texts))


def first_bar(node, params, history):
    """The first bar where everything in the rule has a value, whichever values the parameters take."""
    if node.op == "call":
        function, *numbers = node.args
        return history - 1 if function in KRONOS else INDICATORS[function].first(*(max(params.get(n, [n])) for n in numbers))
    inside = max((first_bar(arg, params, history) for arg in node.args if isinstance(arg, Node)), default=0)
    return inside + (node.op in CROSS)


# ---------- working out ----------

class Listener:
    """Takes the place of Kronos to hear which bars a strategy asks about. It never answers."""

    def __init__(self):
        self.asked = {}                                 # {bars ahead: where}

    def ret(self, h, where):
        self.asked[h] = self.asked.get(h, False) | where
        return np.full(len(where), np.nan)

    prob_up = width = ret


class Evaluator:
    """Works out rules for these bars and parameter values."""

    def __init__(self, bars, params, kronos=None):
        self.bars, self.params, self.kronos = bars, params, kronos

    def number(self, node, where):
        """The value at each bar, NaN where it is unknown. Kronos is only asked about the bars `where`."""
        op, args = node.op, node.args
        if op == "value":
            return args[0]
        if op == "param":
            return self.params[args[0]]
        if op == "name":
            return CLOCK[args[0]](self.bars.time) if args[0] in CLOCK else getattr(self.bars, args[0])
        if op == "call":
            function, numbers = args[0], [self.params.get(n, n) for n in args[1:]]
            return (getattr(self.kronos, KRONOS[function])(*numbers, where) if function in KRONOS else
                    INDICATORS[function](self.bars, *numbers))
        with np.errstate(all="ignore"):
            out = ARITHMETIC[op](*(self.number(arg, where) for arg in args))
        return np.where(np.isfinite(out), out, np.nan)

    def holds(self, node, answer, where):
        """Among the bars `where`: those at which the condition is known to be `answer`, and those at which it may be.
        The two only differ while a Listener takes the place of Kronos, because its answers could still go either way."""
        op, args = node.op, node.args
        if op == "not":
            return self.holds(args[0], not answer, where)
        if op in ("and", "or"):
            every = (op == "and") == answer             # every part has to hold, otherwise one is enough
            sure = maybe = where if every else np.zeros(len(where), bool)
            for part in args:                           # those that ask Kronos come last
                yes, perhaps = self.holds(part, answer, maybe if every else where & ~sure)
                sure, maybe = (sure & yes, perhaps) if every else (sure | yes, maybe | perhaps)
            return sure, maybe
        if op in CROSS:
            both = where | np.append(where[1:], False)  # a cross needs the bar before as well
            a, b = (self.number(side, both) for side in args)
            gap = np.broadcast_to(a - b if op == "crosses_above" else b - a, len(where))
            before = np.append(np.nan, gap[:-1])
            known, true = ~np.isnan(gap + before), (gap > 0) & (before <= 0)
        elif op == "call":                              # a shape
            values = self.number(node, where)
            known, true = ~np.isnan(values), values > 0
        else:
            a, b = (self.number(side, where) for side in args)
            known, true = ~np.isnan(a + b), COMPARE[op](a, b)
        sure = where & known & (true == answer)
        return sure, where if isinstance(self.kronos, Listener) and asks_kronos(node) else sure
