"""The rule language: what it accepts, what it works out, what it says when something is wrong, and when Kronos is asked."""
import itertools, math, random
from contextlib import suppress
from fractions import Fraction

import numpy as np
import pytest

from terminal.data import Bars
from terminal.expression import (
    CALLS, COMPARE, CROSS, FUNCTIONS, INDICATORS, KEEP, KRONOS, MAX_BARS, RESERVED, SHAPES, WORDS, Evaluator, ExpressionError,
    Listener, Node, asks_kronos, atr, catalog, change, drop_kronos, ema, first_bar, fractal_high, fractal_low, highest, lowest,
    parse, rsi, settles, sma, stdev, walk, written)
from terminal.strategy import StrategyError, load_yaml

HALF_HOUR = 1800
MONDAY = 1_767_571_200                 # 2026-01-05 00:00


def bars_of(close, open=None, high=None, low=None, volume=None, start=MONDAY, step=HALF_HOUR):
    """Bars with these prices; what is left out equals the close."""
    close = np.array(close, float)
    column = lambda given: close if given is None else np.array(given, float)
    time = start + step * np.arange(len(close))
    return Bars(time, time - 7200, column(open), column(high), column(low), close, column(volume),
                np.full(len(close), np.nan), step, "TEST")


def walk_of(n, seed=1):
    """A random walk with believable half-hour candles."""
    rng = np.random.default_rng(seed)
    close = 1.1 * np.exp(np.cumsum(rng.normal(0, 5e-4, n)))
    start, wick = np.append(1.1, close[:-1]), rng.uniform(0, 4e-4, (2, n))
    return bars_of(close, start, np.maximum(start, close) + wick[0], np.minimum(start, close) - wick[1], rng.integers(50, 900, n))


def number(text, bars=None, **params):
    bars = bars or bars_of([1.0])
    values = Evaluator(bars, params).number(parse(text, "number", {k: [v] for k, v in params.items()}), np.ones(len(bars), bool))
    return np.broadcast_to(values, len(bars))


def known(text, answer, bars=None, kronos=None, where=None, **params):
    """The bars at which the rule is known to be `answer`."""
    bars = bars or bars_of([1.0])
    node = parse(text, "condition", {k: [v] for k, v in params.items()})
    where = np.ones(len(bars), bool) if where is None else where
    return np.flatnonzero(Evaluator(bars, params, kronos).holds(node, answer, where)[0]).tolist()


def refusal(text, kind="condition", params=None, fixed=False):
    with pytest.raises(ExpressionError) as error:
        parse(text, kind, params, fixed)
    return str(error.value)


# ---------- indicators, worked out by hand ----------

def test_ema_by_hand():
    """ema(2) moves two thirds of the way to each close: 10, then 13 gives 12, 10 gives 10 2/3, 16 gives 14 2/9."""
    values = ema(bars_of([10] * 6 + [13, 10, 16]), 2)
    assert np.isnan(values[:6]).all()
    assert values[6:] == pytest.approx([12, 32 / 3, 128 / 9])


def test_sma_and_stdev_by_hand():
    assert sma(bars_of([1, 2, 6, 10]), 3)[2:] == pytest.approx([3, 6])
    assert stdev(bars_of([2, 4, 4, 6]), 4)[3] == pytest.approx(2 ** .5)          # squares 4, 0, 0, 4 over 4 closes, not over 3


def test_rsi_by_hand():
    """Twelve steps up by 1 leave an average gain of 4095/4096. A step down by 3 halves it and brings an average loss of 1.5."""
    values = rsi(bars_of([*range(100, 113), 109, 109]), 2)
    assert np.isnan(values[:12]).all()
    assert values[12:] == pytest.approx([100, 100 * 4095 / (4095 + 3 * 4096), 100 * 4095 / (4095 + 3 * 4096)])
    assert np.isnan(rsi(bars_of([5] * 20), 2)).all()                             # no move at all: unknown, not 50 or 100


def test_atr_by_hand():
    """Candles of 2, then a gap from 10 to 14 to 16: the range counts from the last close, 6, and the average goes to 4."""
    bars = bars_of([10] * 12 + [15, 15], high=[11] * 12 + [16, 16], low=[9] * 12 + [14, 14])
    values = atr(bars, 2)
    assert np.isnan(values[:12]).all()
    assert values[12:] == pytest.approx([4, 3])


def test_highest_and_lowest_leave_out_the_current_bar():
    bars = bars_of([1, 1, 1, 1, 1], high=[1, 5, 3, 9, 2], low=[4, 2, 6, 1, 0])
    assert highest(bars, 2)[2:].tolist() == [5, 5, 9]
    assert lowest(bars, 2)[2:].tolist() == [2, 2, 1]
    breakout = bars_of([1, 2, 1, 3], high=[1, 2, 2, 3])
    assert known("close > highest(2)", True, breakout) == [3]


def test_change_is_a_share():
    assert change(bars_of([1, 2, 3, 1]), 2)[2:].tolist() == [2, -0.5]
    assert np.isnan(change(bars_of([0, 1, 1]), 1)[1])                            # division by zero is unknown, not infinite


def usual(name):
    return list(CALLS.get(name, {}).values())


def few(name):
    """Small numbers, every one different so that none can be mistaken for another."""
    return list(range(3, 3 + len(usual(name))))


@pytest.mark.parametrize("name", INDICATORS)
@pytest.mark.parametrize("numbers", [few, usual])
def test_an_indicator_is_hidden_until_it_has_settled_and_never_sees_the_future(name, numbers):
    bars, indicator, given = walk_of(400), INDICATORS[name], numbers(name)
    values, first = indicator(bars, *given), indicator.first(*given)
    unknown = np.flatnonzero(np.isnan(values)).tolist()
    if name.startswith("fractal"):                                               # there is none before the first top
        assert first <= len(unknown) < 20 and unknown == list(range(len(unknown)))
    elif name != "demarker" or numbers is usual:                                 # three inside bars in a row leave it unknown
        assert unknown == list(range(first))
    for end in (1, first, first + 1, first + 2, 200, 333, 399):
        assert np.array_equal(indicator(bars.cut(end), *given), values[:end], equal_nan=True)


@pytest.mark.parametrize("name", INDICATORS)
def test_no_indicator_depends_on_where_the_file_begins(name):
    """The same prices in a file that begins 100 bars later: from the first visible bar on the values are the same."""
    bars, indicator, given = walk_of(1000), INDICATORS[name], usual(name)
    values, late = indicator(bars, *given)[100:], indicator(bars.part(100, 1000), *given)
    shown = np.flatnonzero(~np.isnan(late))
    assert late[shown] == pytest.approx(values[shown], abs=.02 * np.nanstd(values) + 1e-12)


# ---------- indicators against slow ones, written from the definition ----------

class Rows:
    """The columns as lists of exact fractions, so that nothing is a rounding error away from zero."""

    def __init__(self, bars):
        self.o, self.h, self.l, self.c, self.v = ([Fraction(float(x)) for x in column] for column in (
            bars.open, bars.high, bars.low, bars.close, bars.volume))
        self.middle = [(high + low) / 2 for high, low in zip(self.h, self.l)]
        self.typical = [(high + low + close) / 3 for high, low, close in zip(self.h, self.l, self.c)]


def each(b, start, value):
    """value(i) at every bar from `start` on, None before that and where it would divide by zero."""
    out = [None] * len(b.c)
    for i in range(start, len(b.c)):
        with suppress(ZeroDivisionError):
            out[i] = value(i)
    return out


def window(values, i, n):
    """The n values up to bar i."""
    return values[i - n + 1:i + 1]


def mean(values):
    return sum(values) / len(values)


def creep(values, share):
    """An average that goes `share` of the way to every new value and starts at the first one that is known."""
    out, now = [], None
    for value in values:
        if value is not None:
            now = float(value) if now is None else now + share * (float(value) - now)
        out.append(now)
    return out


def hide(values, start):
    return [None] * start + values[start:]


def slow_ema(values, n):
    return creep(values, 2 / (n + 1))


def slow_macd(b, fast, slow):
    return hide([x - y for x, y in zip(slow_ema(b.c, fast), slow_ema(b.c, slow))], 3 * slow)


def slow_range(b):
    true = lambda i: max(b.h[i] - b.l[i], abs(b.h[i] - b.c[i - 1]), abs(b.l[i] - b.c[i - 1])) if i else b.h[0] - b.l[0]
    return [true(i) for i in range(len(b.c))]


def slow_di(b, n, up):
    moves = [0]
    for i in range(1, len(b.c)):
        rise, fall = b.h[i] - b.h[i - 1], b.l[i - 1] - b.l[i]
        moves.append(rise if up and rise > fall and rise > 0 else fall if not up and fall > rise and fall > 0 else 0)
    moved, whole = creep(moves, 1 / n), creep(slow_range(b), 1 / n)
    return hide(each(b, 0, lambda i: 100 * moved[i] / whole[i]), 6 * n)


def slow_adx(b, n):
    up, down = slow_di(b, n, True), slow_di(b, n, False)
    return creep(each(b, 6 * n, lambda i: 100 * abs(up[i] - down[i]) / (up[i] + down[i])), 1 / n)


def slow_trix(b, n):
    line = slow_ema(slow_ema(hide(slow_ema(b.c, n), 3 * n), n), n)
    return each(b, 3 * n + 1, lambda i: line[i] / line[i - 1] - 1)


def slow_rsi(b, n):
    moves = [0, *(b.c[i] - b.c[i - 1] for i in range(1, len(b.c)))]
    up, down = creep([max(m, 0) for m in moves], 1 / n), creep([max(-m, 0) for m in moves], 1 / n)
    return each(b, 0, lambda i: 100 - 100 / (1 + up[i] / down[i]) if down[i] else 100 * up[i] / up[i])


def slow_stochastic(b, n, slow):
    def k(i):
        low = min(window(b.l, i, n))
        return 100 * (b.c[i] - low) / (max(window(b.h, i, n)) - low)
    return each(b, n + slow - 2, lambda i: mean([k(j) for j in range(i - slow + 1, i + 1)]))


def slow_signal(b, n, slow, d):
    line = slow_stochastic(b, n, slow)
    return each(b, n + slow + d - 3, lambda i: None if None in window(line, i, d) else mean(window(line, i, d)))


def slow_cci(b, n):
    def value(i):
        prices = window(b.typical, i, n)
        return (b.typical[i] - mean(prices)) / (Fraction(15, 1000) * mean([abs(p - mean(prices)) for p in prices]))
    return each(b, n - 1, value)


def slow_demarker(b, n):
    def value(i):
        higher = sum(max(b.h[j] - b.h[j - 1], 0) for j in range(i - n + 1, i + 1))
        lower = sum(max(b.l[j - 1] - b.l[j], 0) for j in range(i - n + 1, i + 1))
        return higher / (higher + lower)
    return each(b, n, value)


def slow_rvi(b, n):
    blend = lambda x, i: x[i] + 2 * x[i - 1] + 2 * x[i - 2] + x[i - 3]
    body, span = [c - o for c, o in zip(b.c, b.o)], [high - low for high, low in zip(b.h, b.l)]
    return each(b, n + 2, lambda i: sum(blend(body, j) for j in range(i - n + 1, i + 1)) /
                sum(blend(span, j) for j in range(i - n + 1, i + 1)))


def slow_rvi_signal(b, n):
    r = slow_rvi(b, n)
    return each(b, n + 5, lambda i: None if None in window(r, i, 4) else (r[i] + 2 * r[i - 1] + 2 * r[i - 2] + r[i - 3]) / 6)


def slow_awesome(b):
    return each(b, 33, lambda i: mean(window(b.middle, i, 5)) - mean(window(b.middle, i, 34)))


def slow_accelerator(b):
    line = slow_awesome(b)
    return each(b, 37, lambda i: line[i] - mean(window(line, i, 5)))


def slow_stdev(b, n):
    def value(i):
        closes = window(b.c, i, n)
        return math.sqrt(mean([(close - mean(closes)) ** 2 for close in closes]))
    return each(b, n - 1, value)


def slow_mfi(b, n):
    def value(i):
        up = down = 0
        for j in range(i - n + 1, i + 1):
            if b.typical[j] > b.typical[j - 1]:
                up += b.typical[j] * b.v[j]
            elif b.typical[j] < b.typical[j - 1]:
                down += b.typical[j] * b.v[j]
        return 100 * up / (up + down)
    return each(b, n, value)


def traded(b, n, values):
    return each(b, 0, lambda i: values[i] if any(window(b.v, i, n) if i >= n - 1 else b.v[:i + 1]) else None)


def slow_obv(b, n):
    def signed(i):
        return b.v[i] if b.c[i] > b.c[i - 1] else -b.v[i] if b.c[i] < b.c[i - 1] else 0
    return traded(b, n, each(b, n, lambda i: sum(signed(j) for j in range(i - n + 1, i + 1))))


def slow_accumulation(b, n):
    def flow(i):
        return ((b.c[i] - b.l[i]) - (b.h[i] - b.c[i])) / (b.h[i] - b.l[i]) * b.v[i] if b.h[i] > b.l[i] else 0
    return traded(b, n, each(b, n - 1, lambda i: sum(flow(j) for j in range(i - n + 1, i + 1))))


def slow_fractal(values, better):
    out, found = [], None
    for i in range(len(values)):
        if i >= 4 and all(better(values[i - 2], values[j]) for j in (i - 4, i - 3, i - 1, i)):
            found = values[i - 2]
        out.append(found)
    return out


def slow_pin(b, tail):
    return each(b, 0, lambda i: b.h[i] > b.l[i] and tail(i) / (b.h[i] - b.l[i]) >= Fraction(2, 3))


def ago(b, values, bars):
    return each(b, bars, lambda i: values[i - bars])


SLOW = {
    "ema": lambda b, n: slow_ema(b.c, n),
    "sma": lambda b, n: each(b, n - 1, lambda i: mean(window(b.c, i, n))),
    "wma": lambda b, n: each(b, n - 1, lambda i: sum((n - k) * b.c[i - k] for k in range(n)) / sum(range(1, n + 1))),
    "smma": lambda b, n: creep(b.c, 1 / n),
    "adx": slow_adx, "plus_di": lambda b, n: slow_di(b, n, True), "minus_di": lambda b, n: slow_di(b, n, False),
    "macd": slow_macd, "macd_signal": lambda b, fast, slow, n: slow_ema(slow_macd(b, fast, slow), n), "trix": slow_trix,
    "alligator_jaw": lambda b: ago(b, creep(b.middle, 1 / 13), 8), "alligator_teeth": lambda b: ago(b, creep(b.middle, 1 / 8), 5),
    "alligator_lips": lambda b: ago(b, creep(b.middle, 1 / 5), 3),
    "rsi": slow_rsi, "stochastic": slow_stochastic, "stochastic_signal": slow_signal, "cci": slow_cci,
    "williams": lambda b, n: each(b, n - 1, lambda i: 100 * (b.c[i] - max(window(b.h, i, n))) /
                                  (max(window(b.h, i, n)) - min(window(b.l, i, n)))),
    "demarker": slow_demarker, "momentum": lambda b, n: each(b, n, lambda i: b.c[i] - b.c[i - n]),
    "change": lambda b, n: each(b, n, lambda i: (b.c[i] - b.c[i - n]) / b.c[i - n]),
    "rvi": slow_rvi, "rvi_signal": slow_rvi_signal, "awesome": slow_awesome, "accelerator": slow_accelerator,
    "bulls": lambda b, n: [float(h) - e for h, e in zip(b.h, slow_ema(b.c, n))],
    "bears": lambda b, n: [float(low) - e for low, e in zip(b.l, slow_ema(b.c, n))],
    "atr": lambda b, n: creep(slow_range(b), 1 / n),
    "stdev": slow_stdev, "mfi": slow_mfi, "obv": slow_obv, "accumulation": slow_accumulation,
    "force": lambda b, n: traded(b, n, slow_ema([0, *((b.c[i] - b.c[i - 1]) * b.v[i] for i in range(1, len(b.c)))], n)),
    "facilitation": lambda b: each(b, 0, lambda i: (b.h[i] - b.l[i]) / b.v[i]),
    "average_volume": lambda b, n: traded(b, n, each(b, n - 1, lambda i: mean(window(b.v, i, n)))),
    "highest": lambda b, n: each(b, n, lambda i: max(b.h[i - n:i])),
    "lowest": lambda b, n: each(b, n, lambda i: min(b.l[i - n:i])),
    "fractal_high": lambda b: slow_fractal(b.h, lambda top, other: top > other),
    "fractal_low": lambda b: slow_fractal(b.l, lambda bottom, other: bottom < other),
    "prev_open": lambda b: ago(b, b.o, 1), "prev_high": lambda b: ago(b, b.h, 1), "prev_low": lambda b: ago(b, b.l, 1),
    "prev_close": lambda b: ago(b, b.c, 1),
    "inside_bar": lambda b: each(b, 1, lambda i: b.h[i] < b.h[i - 1] and b.l[i] > b.l[i - 1]),
    "pin_bar_up": lambda b: slow_pin(b, lambda i: min(b.o[i], b.c[i]) - b.l[i]),
    "pin_bar_down": lambda b: slow_pin(b, lambda i: b.h[i] - max(b.o[i], b.c[i])),
    "narrow_range": lambda b, n: each(b, n - 1, lambda i: all(b.h[i] - b.l[i] < b.h[j] - b.l[j] for j in range(i - n + 1, i)))}


def rough(n, seed=5):
    """Whole prices from 1 to 6 with ties everywhere, long stretches without any move and others without volume."""
    rng = np.random.default_rng(seed)
    (open, close), (up, down), volume = rng.integers(3, 5, (2, n)), rng.integers(0, 3, (2, n)), rng.integers(0, 4, n)
    for start in range(100, n, 100):
        for column, value in ((open, 3), (close, 3), (up, 0), (down, 0)):
            column[start:start + 40] = value
        volume[start + 50:start + 90] = 0
    return bars_of(close, open, np.maximum(open, close) + up, np.minimum(open, close) - down, volume)


@pytest.mark.parametrize("name", INDICATORS)
@pytest.mark.parametrize("numbers", [few, usual])
@pytest.mark.parametrize("market", [walk_of, rough])
def test_every_indicator_equals_a_slow_one_written_from_its_definition(name, numbers, market):
    bars, given = market(420), numbers(name)
    first, slow = INDICATORS[name].first(*given), SLOW[name](Rows(bars), *given)
    expected = [math.nan if value is None else float(value) for value in slow[first:]]
    assert INDICATORS[name](bars, *given)[first:] == pytest.approx(expected, rel=1e-7, abs=1e-9, nan_ok=True)


def test_shapes_and_fractals_by_hand():
    bars = bars_of([5, 5, 8, 4, 4, 4], open=[5, 5, 7, 4, 4, 4], high=[9, 8, 8, 9, 5, 4], low=[1, 2, 2, 3, 1, 4])
    assert known("inside_bar", True, bars) == [1, 5] and known("not inside_bar", True, bars) == [2, 3, 4]
    assert known("pin_bar_up", True, bars) == [2, 4]                             # 5 of 6 and 3 of 4; the last bar has no range
    assert known("pin_bar_down", True, bars) == [3]                              # 5 of 6
    assert known("narrow_range(3)", True, bars) == [4, 5] and known("narrow_range(3)", False, bars) == [2, 3]
    assert known("inside_bar and close > open", True, bars) == [] and known("inside_bar or close > open", True, bars) == [1, 2, 5]
    top = bars_of([1] * 8, high=[1, 2, 5, 2, 1, 7, 7, 1], low=[5, 4, 1, 3, 2, 0, 0, 6])   # two equal highs are no top
    assert np.isnan(fractal_high(top)[:4]).all() and fractal_high(top)[4:].tolist() == [5, 5, 5, 5]
    assert fractal_low(top)[4:].tolist() == [1, 1, 1, 1]


def test_without_volume_nothing_is_known():
    bars = walk_of(200)
    empty = bars_of(bars.close, bars.open, bars.high, bars.low, np.zeros(200))
    for name in ("mfi", "force", "obv", "accumulation", "facilitation", "average_volume"):
        assert np.isnan(INDICATORS[name](empty, *usual(name))).all()


@pytest.mark.parametrize("n", [2, 14, 200])
def test_settled_means_that_the_first_price_weighs_less_than_a_third_of_a_percent(n):
    """Prices go up and down by 1. In the second file the first close is off by 1; at the first visible bar that is forgotten."""
    zigzag = [bar % 2 for bar in range(6 * n + 1)]
    file, other = bars_of(zigzag), bars_of([1, *zigzag[1:]])
    for indicator, most in ((ema, .003), (atr, .003), (rsi, .3)):
        first = indicator.first(n)
        assert 0 < abs(indicator(file, n)[first] - indicator(other, n)[first]) < most


def test_parameter_sets_share_indicators():
    bars, worked_out = walk_of(100), []

    @settles(lambda n: 0)
    def counted(bars, n):
        worked_out.append(n)
        return bars.close + n

    assert counted(bars, 1) is counted(bars, 1) and counted(bars, 2) is not counted(bars, 1)
    assert worked_out == [1, 2]
    assert counted(bars.cut(50), 1).shape == (50,) and worked_out == [1, 2, 1]   # another file, another answer
    with pytest.raises(ValueError, match="read-only"):
        ema(bars, 5)[0] = 1
    for n in range(3 * KEEP):
        counted(bars, n)
    assert len(vars(bars)["indicators"]) <= KEEP


# ---------- names and arithmetic ----------

def test_hour_and_weekday_are_read_from_the_chart_clock():
    """Friday 23:30 on the chart, two hours less in UTC, then Saturday 00:00. Monday is 1."""
    bars = bars_of([1, 1], start=MONDAY + 4 * 86400 + 47 * HALF_HOUR)
    assert number("hour", bars).tolist() == [23, 0] and number("weekday", bars).tolist() == [5, 6]
    week = bars_of([1] * 7, step=86400)
    assert number("weekday", week).tolist() == [1, 2, 3, 4, 5, 6, 7]


def test_prices_have_their_own_names():
    bars = bars_of([4], open=[1], high=[2], low=[3], volume=[5])
    assert [number(name, bars)[0] for name in ("open", "high", "low", "close", "volume")] == [1, 2, 3, 4, 5]


@pytest.mark.parametrize("text, value", [
    ("10 - 3 - 2", 5), ("8 / 4 / 2", 1), ("2 + 3 * 4", 14), ("(2 + 3) * 4", 20), ("2 * 3 + 4", 10), ("-2 * 3", -6),
    ("2 * -3", -6), ("1 - -2", 3), ("--2", 2), ("-(1 + 2)", -3), ("10 - 2 * 3 / 6", 9), ("1e-2", .01), ("1.5E+1", 15),
    (".5 + 5.", 5.5), ("012", 12), ("n * 2 - n", 7), ("close * n", 7), ("  2\n +\t2 ", 4), ("5 − 2 × 2", 1), ("“2”", 2)])
def test_arithmetic(text, value):
    assert number(text, n=7)[0] == pytest.approx(value)


@pytest.mark.parametrize("text, answer", [
    ("2 > 1", True), ("1 > 1", False), ("1 >= 1", True), ("1 < 1", False), ("1 <= 1", True), ("hour == 0", True),
    ("hour != 0", False), ("not 1 > 2", True), ("not 1 > 2 and 1 > 2", False), ("not (1 > 2 and 1 > 2)", True),
    ("not not 2 > 1", True), ("1 > 2 or 2 > 1", True), ("1 > 2 or 1 > 3", False), ("(1 > 2 or 2 > 1) and 3 > 2", True),
    ("1 > 2 or (2 > 1 and 3 > 2)", True), ("2 > 1 and 3 > 2 and 1 > 4", False), ("1 + 1 > 1 * 1", True),
    ("CLOSE >= Open AND Weekday == 1", True), ("2 ≥ 2 and 1 ≤ 1", True), ("(((2))) > (1)", True), ("hour ≠ 0", False)])
def test_conditions(text, answer):
    assert (known(text, True), known(text, False)) == (([0], []) if answer else ([], [0]))


# ---------- unknown is never true ----------

UNKNOWN = "close / 0 > 1"


@pytest.mark.parametrize("text, answer", [
    (UNKNOWN, None), (f"not {UNKNOWN}", None), ("close / 0 < 1", None), ("-1 / 0 < 5", None), ("0 / 0 >= 0", None),
    ("1e300 * 1e300 > 1", None), ("rsi(1) > 0 or rsi(1) <= 0", None),
    (f"{UNKNOWN} and 2 > 1", None), (f"{UNKNOWN} or 1 > 2", None), (f"{UNKNOWN} and 1 > 2", False), (f"{UNKNOWN} or 2 > 1", True),
    (f"not ({UNKNOWN} and 1 > 2)", True), (f"not ({UNKNOWN} and 2 > 1)", None), (f"not ({UNKNOWN} or 2 > 1)", False)])
def test_a_value_that_does_not_exist_is_neither_true_nor_false(text, answer):
    assert (known(text, True), known(text, False)) == ([0] if answer is True else [], [0] if answer is False else [])


def test_crossing_by_hand():
    """Touching first counts as having been on the other side. The first bar has nothing before it, so it is unknown."""
    bars = bars_of([1, 3, 3, 2, 1, 2, 3], open=[2] * 7)
    assert known("close crosses_above open", True, bars) == [1, 6]
    assert known("close crosses_below open", True, bars) == [4]
    assert known("open crosses_below close", True, bars) == [1, 6]
    assert known("not close crosses_above open", True, bars) == known("close crosses_above open", False, bars) == [2, 3, 4, 5]
    assert known("close crosses_above 2", True, bars) == [1, 6]


def test_a_cross_needs_a_known_bar_before():
    """The line jumps from unknown to above: nobody knows whether it crossed."""
    bars = bars_of([1, 3, 1, 3], open=[2] * 4, volume=[1, 0, 1, 1])
    assert known("close / volume crosses_above open", True, bars) == [3]
    assert known("close / volume crosses_above open", False, bars) == []


# ---------- what a rule needs before it can speak ----------

@pytest.mark.parametrize("text, first", [
    ("close > open", 0), ("close crosses_above open", 1), ("ema(10) > sma(100)", 99), ("ema(20) crosses_above ema(50)", 151),
    ("atr(14) > 0.001 or rsi(2) < 30", 84), ("close > highest(20)", 20), ("change(3) > 0", 3), ("ema(n) > close", 90),
    ("macd(12, n) > 0", 90), ("macd(n, 12) > 0", 90), ("macd_signal(12, 26, n) > 0", 168), ("stochastic(14, n) < 20", 42),
    ("stochastic_signal(n, 3, 5) < 20", 35), ("awesome crosses_above 0", 34), ("inside_bar", 1), ("narrow_range(n)", 29),
    ("inside_bar and adx(14) > 25", 168), ("kronos_return(n) > 0", 199),
    ("kronos_return(12) crosses_above 0", 200), ("stdev(300) > 1 and kronos_return(1) > 0", 299)])
def test_first_bar_covers_every_value_a_parameter_can_take(text, first):
    params = {"n": [10, 20, 30]}
    assert first_bar(parse(text, "condition", params), params, history=200) == first


@pytest.mark.parametrize("text, left", [
    ("close > open and kronos_return(12) > 0", "close > open"), ("kronos_return(12) > 0 and close > open", "close > open"),
    ("close > open or kronos_return(12) > 0", "close > open"), ("kronos_return(12) > change(12)", None),
    ("kronos_return(1) > 0 and kronos_return(2) > 0", None), ("not kronos_return(1) > 0", None),
    ("not (close > open and kronos_return(1) > 0)", "not close > open"),
    ("(close > open or kronos_prob_up(3) > .6) and hour > 7", "hour > 7 and close > open"),
    ("(close > open or high > low or kronos_width(3) > 1) and hour > 7", "hour > 7 and (close > open or high > low)"),
    ("not (hour > 7 and close > open and kronos_width(3) > 1)", "not (hour > 7 and close > open)"),
    ("close > open and hour > 7", "close > open and hour > 7")])
def test_a_rule_without_its_kronos_conditions(text, left):
    node = drop_kronos(parse(text, "condition"))
    assert (node and node.text) == left
    if node:
        bars = walk_of(200)
        assert not asks_kronos(node) and known(left, True, bars) == np.flatnonzero(
            Evaluator(bars, {}).holds(node, True, np.ones(200, bool))[0]).tolist()


# ---------- Kronos is asked last, and only where it matters ----------

class Fake:
    """Answers from tables, {(name, h): values}, and remembers what it was asked."""

    def __init__(self, tables):
        self.tables, self.asked = tables, {}

    def answer(self, name, h, where):
        self.asked[h] = self.asked.get(h, False) | where
        return np.where(where, self.tables[name, h], np.nan)

    ret = lambda self, h, where: self.answer("ret", h, where)
    prob_up = lambda self, h, where: self.answer("prob_up", h, where)
    width = lambda self, h, where: self.answer("width", h, where)


def always(n, value=1.0):
    return Fake({(name, h): np.full(n, value) for name in KRONOS.values() for h in (3, 7, 12)})


def asked(text, bars, kronos=None):
    kronos = kronos or always(len(bars))
    known(text, True, bars, kronos)
    return {h: np.flatnonzero(where).tolist() for h, where in kronos.asked.items()}


def test_kronos_is_only_asked_where_the_answer_is_open():
    up_at_2_and_5 = bars_of([1, 1, 3, 1, 1, 3, 1], open=[2] * 7)
    for text in ("close > open and kronos_return(12) > 0", "kronos_return(12) > 0 and close > open",
                 "not (kronos_return(12) > 0 or close <= open)", "not (not kronos_return(12) > 0) and close > open"):
        assert asked(text, up_at_2_and_5) == {12: [2, 5]}
    assert asked("kronos_return(12) > 0 or close > open", up_at_2_and_5) == {12: [0, 1, 3, 4, 6]}
    assert asked("close > open and kronos_return(12) crosses_above 0", up_at_2_and_5) == {12: [1, 2, 4, 5]}
    assert asked("close / 0 > 1 and kronos_return(12) > 0", up_at_2_and_5) == {12: []}
    assert asked("close > open and kronos_return(12) > 5 and kronos_return(3) > 0", up_at_2_and_5) == {12: [2, 5], 3: []}


def test_each_function_reads_its_own_forecast():
    bars = bars_of([1.0])
    kronos = Fake({("ret", 12): np.array([1.0]), ("prob_up", 12): np.array([2.0]), ("width", 7): np.array([3.0])})
    text = "kronos_return(12) == 1"
    assert "only works with hour and weekday" in refusal(text)
    assert known("kronos_return(n) > .9 and kronos_return(n) < 1.1", True, bars, kronos, n=12) == [0]
    assert known("kronos_prob_up(12) > 1.9 and kronos_prob_up(12) < 2.1", True, bars, kronos) == [0]
    assert known("kronos_width(7) > 2.9 and kronos_width(7) < 3.1", True, bars, kronos) == [0]


def test_a_listener_hears_every_bar_that_may_be_asked():
    bars, listener = bars_of([1, 1, 3, 1, 1, 3, 1], open=[2] * 7), Listener()
    node = parse("close > open and kronos_return(12) > 0 and kronos_return(3) > 0", "condition")
    sure, maybe = Evaluator(bars, {}, listener).holds(node, True, np.ones(7, bool))
    assert not sure.any() and np.flatnonzero(maybe).tolist() == [2, 5]
    assert {h: np.flatnonzero(where).tolist() for h, where in listener.asked.items()} == {12: [2, 5], 3: [2, 5]}


# ---------- lazy equals eager: random rules ----------

def at(node, i, table):
    """The answer at one bar, the slow and obvious way with Kronos known everywhere: True, False or a number, None for unknown."""
    if node.op == "value":
        return node.args[0]
    if node.op in ("param", "name", "call"):
        value = float(table[node.args][i])
        return None if np.isnan(value) else value
    if node.op == "not":
        inner = at(node.args[0], i, table)
        return None if inner is None else not inner
    if node.op in ("and", "or"):
        answers = [at(part, i, table) for part in node.args]
        decides = node.op == "or"                                       # one yes settles an "or", one no settles an "and"
        return decides if decides in answers else None if None in answers else not decides
    if node.op in CROSS:
        sides = [at(side, bar, table) if bar >= 0 else None for bar in (i - 1, i) for side in node.args]
        if None in sides:
            return None
        a0, b0, a, b = sides
        return a > b and a0 <= b0 if node.op == "crosses_above" else a < b and a0 >= b0
    numbers = [at(side, i, table) for side in node.args]
    if None in numbers:
        return None
    if node.op in COMPARE:
        a, b = numbers
        return {"<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b, "==": a == b, "!=": a != b}[node.op]
    if node.op == "minus":
        return -numbers[0]
    a, b = numbers
    if node.op == "/":
        return a / b if b else None
    return {"+": a + b, "-": a - b, "*": a * b}[node.op]


KRONOS_CALLS = [f"{name}({h})" for name in ("kronos_return", "kronos_prob_up") for h in (3, 7)]


def random_number(rng, depth, kronos=True):
    pick = rng.random()
    if depth <= 0 or pick < .5:
        return rng.choice(["open", "close", "high", "low", "sma(2)", "highest(1)", *"012p", *kronos * 2 * KRONOS_CALLS])
    if pick < .6:
        return f"-({random_number(rng, depth - 1, kronos)})"
    return f"({random_number(rng, depth - 1, kronos)} {rng.choice('+-*/')} {random_number(rng, depth - 1, kronos)})"


def random_condition(rng, depth, leaf):
    pick = rng.random()
    if depth <= 0 or pick < .3:
        return leaf()
    if pick < .5:
        return f"(not {random_condition(rng, depth - 1, leaf)})"
    join = rng.choice([" and ", " or "])
    return f"({join.join(random_condition(rng, depth - 1, leaf) for _ in range(rng.choice([2, 2, 3])))})"


def comparison(rng, kronos=True):
    sign = rng.choice([sign for sign in COMPARE if sign not in ("==", "!=")] + list(CROSS))
    return f"{random_number(rng, 1, kronos)} {sign} {random_number(rng, 1, kronos)}"


N = 30
ANYWHERE = np.ones(N, bool)


def small_market(seed):
    """Whole numbers from -2 to 2, so that ties, crossings and divisions by zero happen all the time."""
    draw = np.random.default_rng(seed).integers(-2, 3, (5, N))
    return bars_of(*draw), {(name, h): row.astype(float) for (name, h), row in zip(
        itertools.product(KRONOS.values(), (3, 7)), np.random.default_rng(seed + 10**6).integers(-2, 3, (6, N)))}


def reference(node, bars, tables, p=1):
    """`at` for every bar, with the indicators and forecasts looked up beforehand."""
    table = {("p",): np.full(N, p)}
    for n in walk(node):
        if n.op == "name":
            table[n.args] = getattr(bars, *n.args)
        elif n.op == "call":
            function, h = n.args
            table[n.args] = tables[KRONOS[function], h] if function in KRONOS else INDICATORS[function](bars, h)
    return [at(node, i, table) for i in range(N)]


def test_lazy_equals_eager_on_random_rules():
    """The same signals as if Kronos had been asked about every bar, for both answers and for any part of the file."""
    rng, checked, saved = random.Random(1), 0, []
    for trial in range(1200):
        text = random_condition(rng, 3, lambda: comparison(rng))
        if "kronos" not in text or len(text) > 500:
            continue
        node, (bars, tables) = parse(text, "condition", {"p": [1]}), small_market(trial)
        truth, where = reference(node, bars, tables), np.random.default_rng(trial).random(N) < .8
        for answer in (True, False):
            kronos, listener = Fake(tables), Listener()
            sure, maybe = Evaluator(bars, {"p": 1}, kronos).holds(node, answer, where)
            assert sure.tolist() == [bool(w) and t is answer for w, t in zip(where, truth)], text
            assert maybe is sure or np.array_equal(maybe, sure)
            Evaluator(bars, {"p": 1}, listener).holds(node, answer, where)
            for h, bars_asked in kronos.asked.items():
                assert not (bars_asked & ~listener.asked[h]).any(), text             # nothing is asked that was not announced
            saved.append(1 - sum(map(np.sum, kronos.asked.values())) / (N * len(kronos.asked)))
        checked += 1
    assert checked > 800 and np.mean(saved) > .3


def one_kronos_condition(rng, condition):
    """A random rule in which exactly one condition, `condition`, asks Kronos."""
    leaves = []

    def leaf():
        leaves.append(comparison(rng, kronos=False))
        return f"@{len(leaves) - 1}@"

    text, asks = random_condition(rng, 3, leaf), rng.randrange(len(leaves))
    for i, plain in enumerate(leaves):
        text = text.replace(f"@{i}@", condition if i == asks else plain)
    return text


def test_no_question_is_wasted_on_random_rules():
    """Kronos is asked about a bar exactly if the signal would differ between a yes and a no from Kronos."""
    rng, checked = random.Random(2), 0
    for trial in range(800):
        text = one_kronos_condition(rng, "kronos_return(3) > 0")
        if len(text) > 500:
            continue
        node, (bars, _) = parse(text, "condition", {"p": [1]}), small_market(trial)
        yes, no = (reference(node, bars, {("ret", 3): np.full(N, answer)}) for answer in (1.0, -1.0))
        matters = [(a is True) != (b is True) for a, b in zip(yes, no)]
        for kronos in (always(N), always(N, -1.0), Listener()):
            Evaluator(bars, {"p": 1}, kronos).holds(node, True, ANYWHERE)
            assert kronos.asked.get(3, np.zeros(N, bool)).tolist() == matters, text
        checked += 1
    assert checked > 600


def test_the_announced_bars_are_exactly_those_some_answer_leads_to():
    """With several Kronos conditions nobody can know beforehand which ones will be reached, but no bar is announced in vain."""
    rng, checked, horizons = random.Random(3), 0, itertools.count(1)                      # every condition has its own horizon
    leaf = lambda: f"kronos_return({next(horizons)}) > 0" if rng.random() < .4 else comparison(rng, kronos=False)
    for trial in range(300):
        text = random_condition(rng, 3, leaf)
        if len(text) > 500 or not 2 <= text.count("kronos") <= 5:
            continue
        node, (bars, _), listener = parse(text, "condition", {"p": [1]}), small_market(trial), Listener()
        used = [n.args[1] for n in walk(node) if n.op == "call" and n.args[0] in KRONOS]
        Evaluator(bars, {"p": 1}, listener).holds(node, True, ANYWHERE)
        reached = {h: np.zeros(N, bool) for h in used}
        for answers in itertools.product((1.0, -1.0), repeat=len(used)):
            kronos = Fake({("ret", h): np.full(N, answer) for h, answer in zip(used, answers)})
            Evaluator(bars, {"p": 1}, kronos).holds(node, True, ANYWHERE)
            for h, where in kronos.asked.items():
                reached[h] |= where
        for h in used:
            assert listener.asked.get(h, np.zeros(N, bool)).tolist() == reached[h].tolist(), text
        checked += 1
    assert checked > 60


# ---------- messages ----------

LIST = ("ema, sma, wma, smma, adx, plus_di, minus_di, macd, macd_signal, trix, alligator_jaw, alligator_teeth, "
        "alligator_lips, rsi, stochastic, stochastic_signal, cci, williams, demarker, momentum, change, rvi, rvi_signal, "
        "awesome, accelerator, bulls, bears, atr, stdev, mfi, force, obv, accumulation, facilitation, average_volume, "
        "highest, lowest, fractal_high, fractal_low, prev_open, prev_high, prev_low, prev_close, inside_bar, pin_bar_up, "
        "pin_bar_down, narrow_range, kronos_return, kronos_prob_up, kronos_width, open, high, low, close, volume, hour, "
        "weekday, and, or, not, crosses_above, crosses_below, share")


@pytest.mark.parametrize("text, message", [
    ("sma(200)", '"sma(200)" is a number, not a condition. Write, for example, close > sma(200).'),
    ("close > open and sma(200)", '"sma(200)" is a number, not a condition. Write, for example, close > sma(200).'),
    ("rsi(14) or close > open", '"rsi(14)" is a number, not a condition. Write, for example, rsi(14) < 30.'),
    ("not close", '"close" is a number, not a condition. Write, for example, close > open.'),
    ("kronos_return(12)", '"kronos_return(12)" is a number, not a condition. Write, for example, kronos_return(12) > 0.'),
    ("ichimoku(12) > 0", f'I don\'t know "ichimoku". You can use: {LIST}.'),
    ("emma(20) > 0", 'I don\'t know "emma". Did you mean ema or smma?'),
    ("macd_sig(12, 26, 9) > 0", 'I don\'t know "macd_sig". Did you mean macd_signal?'),
    ("stoch(14) < 20", 'I don\'t know "stoch". Use stochastic.'),
    ("close > bb(20, 2)", 'I don\'t know "bb". Use sma(20) + 2 * stdev(20) for the upper band and sma(20) - 2 * stdev(20) '
                          "for the lower one."),
    ("close > sar", 'I don\'t know "sar". Use ema or adx for the trend and trail, below manage, for the stop.'),
    ("macd(12, 26)", '"macd(12, 26)" is a number, not a condition. Write, for example, macd(12, 26) > 0.'),
    ("awesome", '"awesome" is a number, not a condition. Write, for example, awesome > 0.'),
    ("inside_bar > 0", '"inside_bar" is a condition, but > works on numbers. Join conditions with and, or, not.'),
    *((f"close > {text}", "macd needs 2 numbers of bars or parameters in brackets, fast and slow, for example macd(12, 26).")
      for text in ("macd", "macd()", "macd(12)", "macd(12, 26, 9)", "macd(12 26)", "macd(12, 26", "macd(12,)", "macd(low, 26)")),
    ("macd_signal(12, 26) > 0", "macd_signal needs 3 numbers of bars or parameters in brackets, fast, slow and n, for example "
                                "macd_signal(12, 26, 9)."),
    *((f"{text} > 0", "The first number of macd is the fast one and has to be smaller than the second, for example macd(12, 26).")
      for text in ("macd(26, 12)", "macd(12, 12)")),
    ("macd(12, 0) > 0", f"macd counts bars, so it needs whole numbers from 1 to {MAX_BARS}, not 0."),
    ("macd(share, 26) > 0", f"macd counts bars, so it needs whole numbers from 1 to {MAX_BARS}, not 0.5."),
    ("awesome(5) > 0", "awesome stands alone, without brackets."), ("inside_bar()", "inside_bar stands alone, without brackets."),
    ("narrow_range(1)", f"narrow_range counts bars, so it needs whole numbers from 2 to {MAX_BARS}, not 1."),
    ("narrow_range", "narrow_range needs a number of bars or a parameter in brackets, for example narrow_range(7)."),
    ("ema(20,) > 1", "Only the number of bars belongs in the brackets, for example ema(20)."),
    ("crossover(ema(20), ema(50))", 'I don\'t know "crossover". Use crosses_above.'),
    ("close crosses above sma(20)", 'I don\'t know "crosses". Use crosses_above or crosses_below.'),
    ("close > open then hour > 7", 'I don\'t know "then". You can use: and, or, not, crosses_above, crosses_below.'),
    ("30 < rsi(14) < 70", "Compare two things at a time: 30 < rsi(14) and rsi(14) < 70."),
    ("close > open and hour > 7 or hour < 3", 'This mixes "and" with "or". Add brackets: (A or B) and C.'),
    ("(close > open) > 0", '"close > open" is a condition, but > works on numbers. Join conditions with and, or, not.'),
    ("-(close > open) > 0", '"close > open" is a condition, but - works on numbers. Join conditions with and, or, not.'),
    ("close == open", "Prices and averages are almost never exactly equal, so == only works with hour and weekday. "
                      "Use >=, <= or crosses_above."),
    ("hour / 2 != 1", "Prices and averages are almost never exactly equal, so != only works with hour and weekday. "
                      "Use >=, <= or crosses_above."),
    ("", "This is empty."), (" \n ", "This is empty."), ("“”", "This is empty."),
    ("close >", 'Something is missing after ">".'), ("close > open and", 'Something is missing after "and".'),
    ("> open", 'A number, price or indicator is missing before ">".'),
    ("close > and open", 'A number, price or indicator is missing before "and".'),
    ("(close > open", 'A bracket "(" is never closed.'),
    ("close > open)", 'I did not expect ")" after "close > open". It has no opening "(".'),
    ("close > 1,5", 'I did not expect "," after "close > 1". Decimals need a point: 1.5, not 1,5.'),
    ("close > 1.5 atr(14)", 'I did not expect "atr" after "close > 1.5". Something is missing between them, such as * or >.'),
    ("ema 20 > 1", "ema needs a number of bars or a parameter in brackets, for example ema(20)."),
    ("ema() > 1", "ema needs a number of bars or a parameter in brackets, for example ema(20)."),
    ("ema(close) > 1", "ema needs a number of bars or a parameter in brackets, for example ema(20)."),
    ("ema(-5) > 1", "ema needs a number of bars or a parameter in brackets, for example ema(20)."),
    ("rsi(14, 2) > 1", "Only the number of bars belongs in the brackets, for example rsi(14)."),
    ("ema(20.5) > 1", f"ema counts bars, so it needs whole numbers from 1 to {MAX_BARS}, not 20.5."),
    ("ema(0) > 1", f"ema counts bars, so it needs whole numbers from 1 to {MAX_BARS}, not 0."),
    ("ema(1e999) > 1", f"ema counts bars, so it needs whole numbers from 1 to {MAX_BARS}, not inf."),
    ("stdev(1) > 1", f"stdev counts bars, so it needs whole numbers from 2 to {MAX_BARS}, not 1."),
    ("ema(share) > 1", f"ema counts bars, so it needs whole numbers from 1 to {MAX_BARS}, not 0.5."),
    ("close = open", 'I can\'t read "=". To compare, write == or >=.'),
    ("close > open & hour > 7", 'I can\'t read "&". Write "and".'),
    ("change(1) > 0.2%", 'I can\'t read "%". Write 0.2% as 0.002.'),
    ("close > open # up", 'I can\'t read "#". A note after # belongs behind the closing quote.'),
    ("hour >= 8:30", 'I can\'t read ":30". hour is a whole number: hour >= 8.'), ("close.real > 1", 'I can\'t read ".real".'),
    ("20ema > 1", 'I can\'t read "20ema".'),
    ("close[1] > open", 'I can\'t read "[1]". Looking back with [ ] does not exist here. prev_open, prev_high, prev_low and '
                        "prev_close are the bar before, change(1) is the move since the last close."),
    ("close > 1e999", "1e999 is too large."),
    ("close > 20 pips", 'I don\'t know "pips". Use a price distance: 0.0020 is 20 pips (yen pairs: 0.20).'),
    ("x " * 300, "This rule has 599 characters; the most is 500."),
    ("(" * 21 + "close > open" + ")" * 21, "More than 20 brackets, minus signs or nots inside each other.")])
def test_messages(text, message):
    assert refusal(text, params={"share": [0.5]}) == message


def test_messages_for_numbers():
    needed = "is a condition, but a number is needed here, for example"
    assert refusal("close > open", "number") == f'"close > open" {needed} atr(14) * 1.5.'
    assert refusal("2 > 1", "number", fixed=True) == f'"2 > 1" {needed} 2.'
    for word in ("close * 2", "reward * 2", "bollinger"):                 # with no parameters there is nothing to suggest
        assert refusal(word, "number", fixed=True) == f'Only numbers and parameters can be used here, not "{word.split()[0]}".'
    assert refusal("a crosses_above 2", params={"a": [1]}, fixed=True) == (
        'Only numbers and parameters can be used here, not "crosses_above".')          # parameter sets have no order in time
    for word, advice in {"rewrad": "Did you mean reward?", "bollinger": "You can use: reward."}.items():
        assert refusal(word, "number", {"reward": [1, 2]}, fixed=True) == f'I don\'t know "{word}". {advice}'
    assert parse("reward * 2", "number", {"reward": [1, 2]}, fixed=True).op == "*"


def test_fast_below_slow_with_parameters():
    """Some pairs may be the wrong way round, because `require` can leave them out. Not one right is an error."""
    assert parse("macd(a, b)", "number", {"a": [10, 30], "b": [20, 40]}).args == ("macd", "a", "b")
    for text in ("macd(b, a)", "macd(a, a)", "macd_signal(30, a, 9)"):
        assert "the fast one and has to be smaller" in refusal(text, "number", {"a": [10, 20], "b": [20, 40]})


def test_every_word_can_be_used():
    for name in FUNCTIONS:
        node = parse(written(name, few(name)) + ("" if name in SHAPES else " > 1"), "condition")
        assert (node if name in SHAPES else node.args[0]).args == (name, *few(name))


def test_old_rules_are_read_as_before():
    node = parse("ema(fast) crosses_above ema(50) and not rsi(14) > 70", "condition", {"fast": [10, 20]})
    call = lambda text, *args: Node("number", "call", args, text)
    cross = Node("condition", "crosses_above", (call("ema(fast)", "ema", "fast"), call("ema(50)", "ema", 50)),
                 "ema(fast) crosses_above ema(50)")
    high = Node("condition", ">", (call("rsi(14)", "rsi", 14), Node("number", "value", (70.0,), "70")), "rsi(14) > 70")
    assert node == Node("condition", "and", (cross, Node("condition", "not", (high,), "not rsi(14) > 70")),
                        "ema(fast) crosses_above ema(50) and not rsi(14) > 70")


def test_the_catalog_has_every_word_and_an_example_that_works():
    words, bars = {one["word"]: one for one in catalog()}, walk_of(400)
    assert len(words) == len(catalog()) and set(words) == RESERVED - set(WORDS)
    for word, one in words.items():
        assert set(one) == {"word", "group", "says", "args", "kind", "scale", "typical"}
        assert one["says"].endswith(".") and one["scale"] in ("price", "distance", "percent", "other")
        assert one["kind"] == ("condition" if word in SHAPES else "number")
        assert all(1 <= arg["low"] <= arg["default"] <= arg["high"] <= MAX_BARS for arg in one["args"])
        node = parse(one["typical"], "condition")
        assert any(n.args[0] == word for n in walk(node) if n.op in ("call", "name"))
        if not asks_kronos(node):
            assert known(one["typical"], True, bars) or known(one["typical"], False, bars)
        if one["scale"] == "percent":
            values = INDICATORS[word](bars, *usual(word))
            assert np.nanmin(values) >= -1e-9 and np.nanmax(values) <= 100 + 1e-9
    assert [arg["name"] for arg in words["macd_signal"]["args"]] == ["fast", "slow", "n"]


# ---------- calls with several numbers in a strategy ----------

SEVERAL = """entry_long: "macd(fast, slow) crosses_above macd_signal(fast, slow, 9) and inside_bar and kronos_return(12) > 0"
stop: "atr(14) * 2"
target_r: 2
params:
  fast: [8, 12, 4]
  slow: [20, 26, 6]
"""


def test_a_strategy_finds_every_parameter_of_a_call():
    strategy = load_yaml(SEVERAL)
    assert strategy.warmup() == 106 and strategy.horizons() == [12]              # 3 * 26 + 3 * 9 and the bar before the cross
    plain = strategy.without_kronos()
    assert plain.params == {"fast": [8, 12], "slow": [20, 26]}
    bars, one = walk_of(400), {"fast": 12, "slow": 26}
    rule = "macd(12, 26) crosses_above macd_signal(12, 26, 9) and inside_bar"
    assert np.flatnonzero(plain.signals(bars, one).long).tolist() == known(rule, True, bars) != []
    assert [part["text"] for part in plain.parts(bars, one)[0]["parts"]] == rule.split(" and ")


def test_an_unused_parameter_is_shown_its_place_in_a_call():
    with pytest.raises(StrategyError, match=r"Write macd\(12, macd_slow\) instead of macd\(12, 26\), or delete it\."):
        load_yaml(SEVERAL.replace("(fast, slow)", "(12, 26)").replace("macd_signal(fast, slow, 9)", "0")
                  .replace("  fast: [8, 12, 4]\n", "").replace("  slow:", "  macd_slow:"))


# ---------- hostile and broken input ----------

@pytest.mark.parametrize("text", [
    "__import__('os').system('echo hi') > 1", "eval(1) > 1", "exec > 1", "close.__class__ > 1", "().__class__.__bases__[0] > 1",
    "lambda: 1", "open('/etc/passwd') > 1", "open(20) > 1", "[x for x in close] > 1", "f'{close}' > 1", "close if 1 else open",
    "close; open", "٣ > 1", "² > 1", "сlose > 1", "close\0 > 1", "1_000 > 1", "0x10 > 1", "1j > 1", "nan > 1", "inf > 1",
    "infinity > 1", "true", "None > 1", "\ud800 > 1", "𝐜𝐥𝐨𝐬𝐞 > 1", "close > 1 > ", "*" * 400, "(" * 400, "not " * 100, "-" * 400,
    "9" * 400 + " > 1", "ema(" * 90])
def test_nothing_but_the_language_gets_in(text):
    assert len(refusal(text)) < 900


def test_random_text_is_read_or_refused_and_nothing_else():
    rng, read, refused = random.Random(4), 0, 0
    pieces = [*FUNCTIONS, *COMPARE, *CROSS, *"+-*/(),.%#é\np", "close", "hour", "and", "or", "not", "20", "(14)", "1.5", "1e5"]
    for _ in range(4000):
        words = random_condition(rng, 2, lambda: comparison(rng)).replace("(", " ( ").replace(")", " ) ").split()
        for _ in range(rng.randint(0, 3)):                                               # a few words are lost, added or doubled
            i = rng.randrange(len(words))
            words[i:i + 1] = rng.choice([[], [words[i], rng.choice(pieces)], [words[i], words[i]], [rng.choice(pieces)]]) or ["("]
        try:
            assert isinstance(parse(rng.choice(["", " "]).join(words), "condition", {"p": [1, 2]}), Node)
            read += 1
        except ExpressionError as error:
            assert str(error)
            refused += 1
    assert read > 500 and refused > 500
