"""Strategies from YAML and Python files: what a file may say, what is answered when something is wrong with it, when signals
come, which bars Kronos is asked about, and that no strategy can look into the future without being caught."""
import os, random, re, time
from dataclasses import replace
from fractions import Fraction
from functools import partial
from itertools import product
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml

from terminal.data import WEEK, Bars
from terminal.engine import Costs, Signals, Sizing, simulate
from terminal.signals import KronosSettings
from terminal.strategy import Strategy, StrategyError, check_lookahead, load_folder, load_instruments, load_yaml

ROOT = Path(__file__).resolve().parent.parent
HALF_HOUR = 1800
MONDAY = 1_767_571_200                 # 2026-01-05 00:00
RULES = {"entry_long": "long", "entry_short": "short", "exit_long": "exit_long", "exit_short": "exit_short"}
NAMES = [*RULES.values(), "stop", "target"]
COLUMNS = ("open", "high", "low", "close", "volume", "spread")
RISK_HINT = "It is the share of the account lost at the stop. For 1% write 0.01."


# ---------- a market, a stand-in for Kronos, and strategies to change ----------

def market(weeks=8, seed=1):
    """A random walk in half-hour bars that trade from Sunday 22:00 to Friday 22:00, on a clock two hours ahead of UTC."""
    times = np.arange(MONDAY, MONDAY + weeks * WEEK, HALF_HOUR)
    hours = (times - MONDAY) % WEEK / 3600
    times = times[(hours < 4 * 24 + 22) | (hours >= 6 * 24 + 22)]
    rng, n = np.random.default_rng(seed), len(times)
    close = 1.1 * np.exp(np.cumsum(rng.normal(0, 5e-4, n)))
    start, wick = np.append(1.1, close[:-1]), rng.uniform(0, 4e-4, (2, n))
    return Bars(times, times - 7200, start, np.maximum(start, close) + wick[0], np.minimum(start, close) - wick[1], close,
                rng.integers(50, 900, n).astype(float), rng.uniform(5e-5, 2e-4, n), HALF_HOUR, "TEST")


BARS = market()


def by_hand(close, open=None, high=None, low=None, volume=None):
    """A few bars with these prices; what is left out equals the close."""
    column = lambda given: np.array(close if given is None else given, float)
    times = MONDAY + HALF_HOUR * np.arange(len(close))
    return Bars(times, times, column(open), column(high), column(low), column(None), column(volume), np.full(len(close), np.nan),
                HALF_HOUR, "TEST")


class StandIn:
    """Takes the place of Kronos: made-up answers that depend on the last close alone, so never on the future. NaN where it was
    not asked and where the history is too short, and it remembers every question. `eager` answers everywhere."""

    def __init__(self, bars, history=100, eager=False):
        self.luck, self.ready, self.eager, self.asked = bars.close * 1e7, np.arange(len(bars)) >= history - 1, eager, {}

    def answer(self, h, where):
        assert where.dtype == bool and where.shape == self.ready.shape
        self.asked[h] = self.asked.get(h, False) | where
        return np.where(self.ready & (where | self.eager), np.modf(self.luck / h)[0], np.nan)

    ret = lambda self, h, where: self.answer(h, where) * .02 - .01                  # -1% to +1%
    prob_up = lambda self, h, where: self.answer(h, where)
    width = lambda self, h, where: self.answer(h, where) * .01


def idea(**lines):
    """A strategy that works, with other lines: entry_long is line 1, stop 2, target_r 3, new ones follow. None leaves one out."""
    given = {"entry_long": '"close > highest(20)"', "stop": '"atr(14) * 1.5"', "target_r": 2} | lines
    return "".join(f"{key}: {value}\n" for key, value in given.items() if value is not None)


def below(**lines):
    """The lines that belong to a key such as params."""
    return "".join(f"\n  {key}: {value}" for key, value in lines.items())


def load(**lines):
    return load_yaml(idea(**lines), "my.yaml")


def said(text, name="my.yaml"):
    """What is answered to a file that cannot be used, checked for form."""
    with pytest.raises(StrategyError) as caught:
        load_yaml(text, name)
    problems, message = caught.value.problems, str(caught.value)
    assert problems and all(set(p) == {"where", "line", "message"} for p in problems)
    spot = lambda p: "".join(f", {part}" for part in (p["line"] and f"line {p['line']}", p["where"]) if part)
    assert message == "\n".join(f"{name}{spot(p)}: {p['message']}" for p in problems)
    return message


def same(a, b, end=None):
    equal = lambda name: np.array_equal(getattr(a, name)[:end], getattr(b, name)[:end], equal_nan=name in ("stop", "target"))
    return all(map(equal, NAMES))


def bars_of(where):
    return np.flatnonzero(where).tolist()


# ---------- YAML: every field ----------

EVERYTHING = """\
# Lines like this one are notes.
name: My  idea no 1
entry_long: "ema(fast) crosses_above ema(slow) and kronos_return(ahead) > least"
entry_short: ema(fast) crosses_below ema(slow) and kronos_return(ahead) < -least       # quotes may be left out
exit_long: 'rsi(14) > 70'
exit_short: "RSI(14) < 30"
stop: "atr(14) * wide"
target_r: "wide * 2"
risk_per_trade: 0.005
timeframe: 240
params:
  fast: [10, 30, 10]
  slow: [20, 60, 20]
  ahead: [6, 12, 6]
  least: 1e-3
  wide: [1, 2, 0.5]
defaults:
  slow: 40
  wide: 1
require: "fast < slow"
kronos:
  history: 200
  samples: 30
  seed: 7
"""


def test_every_field():
    s = load_yaml(EVERYTHING, "other.yaml")
    assert (s.name, s.text, s.risk, s.timeframe) == ("My idea no 1", EVERYTHING, 0.005, 240 * 60)
    assert s.params == {"fast": [10, 20, 30], "slow": [20, 40, 60], "ahead": [6, 12], "least": [0.001], "wide": [1, 1.5, 2]}
    assert s.defaults == {"fast": 20, "slow": 40, "ahead": 12, "least": 0.001, "wide": 1}            # the middle one if not given
    assert s.grid() == [dict(zip(s.params, values)) for values in product(*s.params.values()) if values[0] < values[1]]
    assert len(s.grid()) == (3 + 2 + 2) * 2 * 3 and s.uses_kronos and s.horizons() == [6, 12]
    assert s.kronos == KronosSettings(history=200, samples=30, seed=7)
    assert s.warmup() == 199                                       # Kronos reads 200 bars; ema(60) needs 180 and a cross one more
    s.grid()[0]["fast"] = 99
    assert s.grid()[0]["fast"] == 10                                # nobody can change the strategy through its answer


def test_what_is_left_out():
    s = load()
    assert (s.name, s.risk, s.timeframe, s.params, s.defaults, s.grid()) == ("my", 0.01, None, {}, {}, [{}])
    assert not s.uses_kronos and s.horizons() == [] and s.kronos == KronosSettings()
    assert s.warmup() == 84 and s.wanted(BARS, {}) == {}                                                    # atr(14)
    assert load_yaml(idea(params="", defaults="", kronos=""), "x.yaml").grid() == [{}]


@pytest.mark.parametrize("written, values", [
    ("[10, 30, 5]", [10, 15, 20, 25, 30]), ("[0.1, 0.3, 0.1]", [0.1, 0.2, 0.3]), ("[1, 3, 0.5]", [1, 1.5, 2, 2.5, 3]),
    ("[10, 30, 7]", [10, 17, 24]), ("[-2, 2, 2]", [-2, 0, 2]), ("[1e1, 3E+1, .5e1]", [10, 15, 20, 25, 30]), ("[1, 2, 1]", [1, 2]),
    ('["10", "30", "10"]', [10, 20, 30]), ("7", [7]), ('"7"', [7]), ("1e-2", [0.01]), ("012", [12]), ("5.0", [5]),
    ("-.5", [-0.5]),
    ("+3", [3]), ("[1, 400, 1]", list(range(1, 401)))])
def test_the_values_of_a_parameter(written, values):
    """YAML itself would read 1e-2 as text and 012 as ten."""
    found = load(entry_long='"close > open * x"', params=below(x=written)).params["x"]
    assert found == values and [type(v) for v in found] == [int if v == int(v) else float for v in values]


def test_decimal_ranges_have_exactly_the_right_values():
    rng = random.Random(0)
    for _ in range(300):
        unit, first = Fraction(1, 10 ** rng.randint(1, 4)), rng.randint(1, 50)
        step, count = rng.randint(1, 9), rng.randint(2, 16)
        values = [float((first + i * step) * unit) for i in range(count)]
        text = f"[{values[0]!r}, {values[-1]!r}, {float(step * unit)!r}]"
        assert load(entry_long='"close > open * x"', params=below(x=text)).params["x"] == values, text


@pytest.mark.parametrize("written, message", [
    *((f"[{a}, {b}, {c}]", f"[{a}, {b}, {c}] means from {a} to {b}, step {c}: that is only one value. [10, 30, 10] would test "
                           "10, 20 and 30.") for a, b, c in ((10, 20, 30), (0.1, 0.2, 0.3), (10, 20, 50), (10, 10, 5))),
    *((bad, "A range goes up: [from, to, step], for example [10, 30, 5].")
      for bad in ("[30, 10, 5]", "[10, 30, 0]", "[10, 30, -5]")),
    *((bad, "A range has three numbers, [from, to, step], for example [10, 30, 5] or [0.5, 2, 0.5]. One value has no brackets.")
      for bad in ("[]", "[10]", "[10, 30]", "[10, 15, 20, 25]", "[0,5, 2,5, 0,5]", "10, 30, 5", "{a: 1}")),
    *((bad, "This range has more than 400 values. Use a larger step.")
      for bad in ("[0, 400, 1]", "[0, 1e9, 1]", "[0, 1, 1e-300]")),
    ("[ten, 30, 5]", '"ten" is not a number.'), ("yes", '"yes" is not a number.'), (".nan", '".nan" is not a number.'),
    ("1_000", '"1_000" is not a number.'), ("1:30", '"1:30" is not a number.'), ("٣", '"٣" is not a number.'),
    ("0,5", '"0,5" is not a number. Use a point for decimals and nothing for thousands: 0.01 or 100000.'),
    ("50%", '"50%" is not a number. Write 50% as 0.5.'), ("", "This is empty."), ('""', "This is empty."),
    ("1e999", "This must be a number from -1000000000 to 1000000000, not 1e999."),
    ("[10, 30, [5]]", 'One value belongs here, not several. Conditions are joined with "and".')])
def test_what_is_no_range(written, message):
    assert said(idea(entry_long='"close > open * x"', params=below(x=written))) == f"my.yaml, line 5, params x: {message}"


def test_defaults_must_be_among_the_values():
    params = below(fast="[10, 30, 10]", slow="[100, 200, 5]", x="[0.5, 1, 0.1]")
    text = idea(entry_long='"ema(fast) > ema(slow) * x"', params=params, defaults=below(fast=11, slow=7, x=0.75, other=1))
    assert said(text) == (
        "my.yaml, line 9, defaults fast: 11 is not among the values below params (10, 20, 30).\n"
        "my.yaml, line 10, defaults slow: 7 is not among the values below params (100, 105, 110, 115, 120, 125, 130, 135, 140, "
        "145, 150, ...).\n"
        "my.yaml, line 11, defaults x: 0.75 is not among the values below params (0.5, 0.6, 0.7, 0.8, 0.9, 1).\n"
        'my.yaml, line 12, defaults other: There is no "other" below params.')


CROSS = dict(entry_long='"ema(fast) crosses_above ema(slow)"', params=below(fast="[10, 40, 10]", slow="[20, 50, 10]"))


@pytest.mark.parametrize("require, defaults, message", [
    ("fast < slow", dict(fast=40),
     "line 9, require: The defaults do not pass this: fast 40, slow 40. Choose others below defaults."),
    ("fast > 40", dict(fast=10), "line 9, require: None of the combinations below params passes this."),
    ("fast < close", dict(fast=10), 'line 9, require: Only numbers and parameters can be used here, not "close".'),
    ("fast crosses_above slow", dict(fast=10),
     'line 9, require: Only numbers and parameters can be used here, not "crosses_above".'),
    ("fast", dict(fast=10), 'line 9, require: "fast" is a number, not a condition. Write, for example, close > fast.'),
    ("fast < slow", dict(fast="ten"), 'line 8, defaults fast: "ten" is not a number.'),
    ("fast < slow", dict(fast=11), "line 8, defaults fast: 11 is not among the values below params (10, 20, 30, 40).")])
def test_require(require, defaults, message):
    """Only the combinations that make sense are tried, and a single run must be one of them."""
    sets = load(**CROSS, defaults=below(fast=10), require='"fast * 2 <= slow"').grid()
    assert [tuple(one.values()) for one in sets] == [(10, 20), (10, 30), (10, 40), (10, 50), (20, 40), (20, 50)]
    assert said(idea(**CROSS, defaults=below(**defaults), require=f'"{require}"')) == f"my.yaml, {message}"


def test_a_grid_has_an_end():
    params = below(fast="[1, 20, 1]", slow="[1, 20, 1]")
    assert len(load(entry_long='"ema(fast) > ema(slow)"', params=params).grid()) == 400
    text = idea(entry_long='"ema(fast) > ema(slow)"', params=params.replace("20", "21"), risk_per_trade=1)
    assert said(text) == (
        "my.yaml, line 4, params: These ranges make 441 combinations; the most is 400. Use larger steps.\n"
        f"my.yaml, line 7, risk_per_trade: This must be a number from 0.0001 to 0.1, not 1. {RISK_HINT}")


@pytest.mark.parametrize("line, message", [
    (dict(risk_per_trade="1%"), '"1%" is not a number. Write 1% as 0.01.'),
    (dict(risk_per_trade="0,01"), '"0,01" is not a number. Use a point for decimals and nothing for thousands: 0.01 or 100000.'),
    *((dict(risk_per_trade=bad), f"This must be a number from 0.0001 to 0.1, not {bad}. {RISK_HINT}")
      for bad in ("0", "-0.01", "0.00001", "0.2", "20")),
    (dict(risk_per_trade=""), "This is empty."), (dict(name=""), "This is empty."),
    (dict(name="[a, b]"), 'One value belongs here, not several. Conditions are joined with "and".'),
    (dict(timeframe="M30"), '"M30" is not a number. It is the minutes per bar, for example 30 or 240.'),
    *((dict(timeframe=bad), f"This must be a whole number from 1 to 1440, not {bad}. It is the minutes per bar, for example 30 "
                            "or 240.") for bad in ("30.5", "0", "10080")),
    (dict(params="[10, 30, 5]"), "The values belong on lines of their own below this one, with two spaces in front."),
    (dict(defaults="5"), "The values belong on lines of their own below this one, with two spaces in front."),
    (dict(kronos="100"), "The values belong on lines of their own below this one, with two spaces in front."),
    (dict(require="fast < slow"), 'Only numbers and parameters can be used here, not "fast".')])
def test_a_field_with_the_wrong_kind_of_value(line, message):
    answer = said(idea(**line))
    assert answer.startswith(f"my.yaml, line 4, {next(iter(line))}: {message}") and "\n" not in answer


@pytest.mark.parametrize("line, message", [
    *((dict(entry_long=bad), 'line 1, entry_long: One value belongs here, not several. Conditions are joined with "and".')
      for bad in ("[close > open, hour > 7]", "\n  - close > open\n  - hour > 7", "{close: open}")),
    (dict(stop=""), "line 2, stop: This is empty."), (dict(entry_long="true"), 'line 1, entry_long: I don\'t know "true".'),
    (dict(entry_long="sma(200)"),
     'line 1, entry_long: "sma(200)" is a number, not a condition. Write, for example, close > sma(200).'),
    (dict(stop="close > open"),
     'line 2, stop: "close > open" is a condition, but a number is needed here, for example atr(14) * 1.5.'),
    (dict(target_r="atr(14)"), 'line 3, target_r: Only numbers and parameters can be used here, not "atr".'),
    *((dict(target_r=bad), "line 3, target_r: The target must be more than 0 times the stop, for example 2.")
      for bad in ("0", "-1")),
    (dict(target_r="two"), 'line 3, target_r: Only numbers and parameters can be used here, not "two".')])
def test_a_rule_that_is_none(line, message):
    assert said(idea(**line)).startswith(f"my.yaml, {message}")


@pytest.mark.parametrize("line, message", [
    ("take_profit: 2",
     'take_profit: I don\'t know "take_profit". Use target_r (multiple of the stop) or target (price distance).'),
    ("sl: 1", 'sl: I don\'t know "sl". Use stop (price distance).'),
    ("risk: 1", 'risk: I don\'t know "risk". Use risk_per_trade.'),
    ("Entry: close > open", 'entry: I don\'t know "entry". Use entry_long or entry_short.'),
    ("entry_lang: close > open", 'entry_lang: I don\'t know "entry_lang". Did you mean entry_long'),
    ("requires: 1 < 2", 'requires: I don\'t know "requires". Did you mean require?'),
    ("comment: hello", 'comment: I don\'t know "comment". You can use: name, entry_long, entry_short, exit_long, exit_short, '
                       "stop, target, target_r, risk_per_trade, timeframe, params, defaults, require, kronos, manage."),
    ("ema_fast: [10, 30, 5]", "ema_fast: If this is a parameter, it belongs below params, with two spaces in front."),
    ("<<: {stop: 1}", '<<: I don\'t know "<<".'), ("? [a, b]\n: 1", '?: I don\'t know "?".')])
def test_a_key_nobody_knows(line, message):
    assert said(idea() + line).startswith(f"my.yaml, line 4, {message}")


def test_the_same_key_twice():
    """YAML itself would silently take the last one."""
    text = idea(Stop=20, entry_long='"close > open * x"', params=below(x=1, X=2), defaults=below(x=1, x_="1").replace("x_", "x"))
    assert said(text) == ("my.yaml, line 4, stop: This is on line 2 already. Keep one of the two.\n"
                          "my.yaml, line 7, params x: This is on line 6 already. Keep one of the two.\n"
                          "my.yaml, line 10, defaults x: This is on line 9 already. Keep one of the two.")


@pytest.mark.parametrize("line, message", [
    (dict(stop=None), 'my.yaml: stop is missing; it sets the position size. Try stop: "atr(14) * 1.5".'),
    (dict(entry_long=None), 'my.yaml: There is no entry rule. Add, for example, entry_long: "close > highest(20)".'),
    (dict(target_r=None),
     "my.yaml, line 1, entry_long: Nothing closes a winning long trade. Add target_r: 2 or an exit_long rule."),
    (dict(target_r=None, entry_short="close < open", exit_long="close < open"),
     "my.yaml, line 3, entry_short: Nothing closes a winning short trade. Add target_r: 2 or an exit_short rule."),
    (dict(exit_short="close > open"),
     "my.yaml, line 4, exit_short: There is no entry_short, so this closes nothing. Add that rule or delete this one."),
    (dict(target="atr(14)"), "my.yaml, line 4, target: Use target or target_r, not both.")])
def test_what_belongs_together(line, message):
    assert said(idea(**line)) == message


def test_all_problems_at_once_on_the_right_lines():
    text = """\
name: my idea

# The entry
entry_long: "ema(fast) crosses_above ema(20) and foo(12) > 0"
entry: "close > open"
stop: "atr(14) * 1.5"
stop: "atr(28)"
target_r: "close"
risk_per_trade: 1
timeframe: M30
params:

  fast: [10, 20, 30]
  close: 5
  x-y: 3
defaults:
  fast: ten
  foo: 3
kronos:
  history: 10
  samples: 20.5
  temperature: 2
"""
    lines = said(text).splitlines()
    assert [line.split(": ")[0].removeprefix("my.yaml, ") for line in lines] == [
        "line 4, entry_long", "line 5, entry", "line 7, stop", "line 8, target_r", "line 9, risk_per_trade", "line 10, timeframe",
        "line 13, params fast", "line 14, params close", "line 15, params x-y", "line 17, defaults fast", "line 18, defaults foo",
        "line 20, kronos history", "line 21, kronos samples", "line 22, kronos temperature"]
    assert lines[0].endswith("kronos_width, open, high, low, close, volume, hour, weekday, and, or, not, crosses_above, "
                             "crosses_below, fast.")                # only what can really be written there
    assert lines[7].endswith("close already has a meaning in rules. Use another name, for example my_close.")
    assert lines[8].endswith("A name has letters, digits and _ only, for example ema_fast.")
    assert lines[11].endswith("Kronos history must be a whole number from 40 to 511, not 10. 100 bars is a good start.")
    assert lines[13].endswith('I don\'t know "temperature". You can use: history, samples, seed.')
    without_stop = said(idea(stop=None, target_r="close", risk_per_trade=5)).splitlines()
    assert len(without_stop) == 3 and "stop is missing" in without_stop[-1]          # what has no line of its own comes last


def test_a_horizon_too_far_for_kronos():
    text = idea(entry_long='"kronos_return(h) > 0"', params=below(h="[12, 412, 400]"), kronos=below(history=200))
    assert said(text) == (
        "my.yaml, line 1, entry_long: Kronos reads at most 512 bars, history and forecast together. With 200 bars of history it "
        "can look 312 ahead, not 412. Look less far or use less history.")
    assert load_yaml(text.replace("history: 200", "history: 100"), "x").horizons() == [12, 412]


OWNER = """\
name: ema_cross_kronos
entry_long: "ema(20) crosses_above ema(50) and kronos_return(12) > 0.002"
stop: "atr(14) * 1.5"
target_r: 2
risk_per_trade: 0.01
params:            # ranges for sensitivity and walk-forward
  ema_fast: [10, 30, 5]
  ema_slow: [40, 80, 10]
"""


def test_the_owners_example():
    """Its rule does not use its parameters, so 25 runs would all be the same one. It says so, and the advice works."""
    assert said(OWNER) == (
        "my.yaml, line 7, params ema_fast: No rule uses this. Write ema(ema_fast) instead of ema(20), or delete it.\n"
        "my.yaml, line 8, params ema_slow: No rule uses this. Write ema(ema_slow) instead of ema(50), or delete it.")
    followed = load_yaml(OWNER.replace("ema(20)", "ema(ema_fast)").replace("ema(50)", "ema(ema_slow)"), "my.yaml")
    assert len(followed.grid()) == 25 and followed.defaults == {"ema_fast": 20, "ema_slow": 60}
    deleted, bars = load_yaml(OWNER.split("params")[0], "my.yaml"), market(30, seed=5)
    a, b = deleted.signals(bars, {}, StandIn(bars)), followed.signals(bars, {"ema_fast": 20, "ema_slow": 50}, StandIn(bars))
    assert a.long[241:].sum() > 3 and np.array_equal(a.long[241:], b.long[241:])
    assert said(idea(params=below(lookback="[10, 30, 10]"))) == (
        "my.yaml, line 5, params lookback: No rule uses this. Use it in a rule, or delete it.")
    assert said(idea(params=below(x="5"))) == "my.yaml, line 5, params x: No rule uses this. Use it in a rule, or delete it."
    assert "params fast: No rule uses this" in said(idea(params=below(fast="[5, 9, 1]"), require='"fast < 8"'))


@pytest.mark.parametrize("text, name", [
    ("name: no\n" + idea(), "no"), ("name: 2024-01-01\n" + idea(), "2024-01-01"), ("name: 😀 up\n" + idea(), "😀 up"),
    ("name: " + "x" * 200 + "\n" + idea(), "x" * 80), ("\ufeff" + idea(), "my"), (idea().replace("\n", "\r\n"), "my"),
    ("---\n" + idea(), "my"), (idea().replace(": ", ":\t"), "my"), (idea().replace(": ", ":\xa0"), "my"), (idea().upper(), "my"),
    (idea(stop="“atr(14) × 1.5”"), "my"), (idea(entry_long="|\n  close >\n  highest(20)"), "my"),
    (idea(entry_long='"close >\n\thighest(20)"'), "my"), (idea().replace(": ", " : "), "my"),
    (idea().replace("\n", "   # so\n"), "my")])
def test_other_ways_to_write_the_same(text, name):
    found = load_yaml(text, "my.yaml")
    assert found.name == name and same(found.signals(BARS, {}), load().signals(BARS, {}))


UNREADABLE = ('I can\'t read this. Write each line like  stop: "atr(14) * 1.5"  with a space after the colon and the rule in '
              "quotes. Only lines that belong to the one above start with spaces.")


@pytest.mark.parametrize("change, line, message", [
    (("target_r: 2", "target_r:2"), 4, "A space is missing after the colon."),
    (('stop: "', 'stop:"'), 3, "A space is missing after the colon."),
    (("  ema_fast: ", "  ema_fast:"), 7, "A space is missing after the colon."),
    (("  ema_slow: ", "  ema_slow:"), 8, "A space is missing after the colon."),
    (('0.002"', "0.002"), 2, 'A quote " is missing on this line.'), (('1.5"', "1.5"), 3, 'A quote " is missing on this line.'),
    (("  ema_fast", "\tema_fast"), 7, "This line starts with a tab. Use two spaces instead."),
    *(((f"{end}]", end), line, "A bracket is missing on this line.") for end, line in (("30, 5", 7), ("80, 10", 8))),
    (("[40, 80, 10]", "40, 80, 10]\n  x: ["), 9, "A bracket is missing on this line."),
    (("stop: ", "  stop: "), 3, UNREADABLE), (("\nstop: ", " and close > open\nstop: "), 2, UNREADABLE),
    (("stop: ", "stop "), 3, UNREADABLE), (("name: ", "- name: "), 2, UNREADABLE),
    (("name: ", "name: a\n---\nname: "), 2, UNREADABLE), (("name: ", "name: a: "), 1, UNREADABLE),
    (("target_r", "target\x07_r"), 4, "There is an invisible character on this line. Delete the line and type it again."),
    (('"atr(14) * 1.5"', "*1.5"), 3, "A value cannot begin with *, & or !. Write rules in quotes."),
    (('"atr(14) * 1.5"', "*wide"), 3, "A value cannot begin with *, & or !. Write rules in quotes."),
    (('"atr(14) * 1.5"', "&wide atr(14)"), 3, "A value cannot begin with *, & or !. Write rules in quotes."),
    (("[10, 30, 5]", "!(10)"), 7, "A value cannot begin with *, & or !. Write rules in quotes.")])
def test_a_file_yaml_cannot_read(change, line, message):
    text = OWNER.replace(*change)
    assert text != OWNER and said(text) == f"my.yaml, line {line}: {message}"


def test_a_file_without_strategy():
    assert said("") == said("# only a note\n") == said("---") == "my.yaml: This file is empty."
    assert said("- a") == said("close > open") == said('"a: 1"') == f"my.yaml, line 1: {UNREADABLE}"
    assert said("target_r:2") == "my.yaml, line 1: A space is missing after the colon."
    assert said(idea(params="\n  fast:[1, 2, 1]")) == "my.yaml, line 5, params: A space is missing after the colon."
    assert said("{}").splitlines() == ['my.yaml: There is no entry rule. Add, for example, entry_long: "close > highest(20)".',
                                       'my.yaml: stop is missing; it sets the position size. Try stop: "atr(14) * 1.5".']
    for no_text in (None, 5, b"a: 1", ["a"], {"a": 1}):
        assert said(no_text) == "my.yaml: This must be text with at most 20,000 characters."


# ---------- YAML: hostile files ----------

# Words of PyYAML and Python that mean nothing to a beginner.
JARGON = re.compile("traceback|unicode|mapping|scalar|token|alias|anchor|nonetype|object at|python|error|0x|<block", re.I)


def refused(text, seconds=3):
    """The answer to a hostile file: quick, short and in plain words."""
    began = time.perf_counter()
    with pytest.raises(StrategyError) as caught:
        load_yaml(text, "my.yaml")
    assert time.perf_counter() - began < seconds
    problems, last = caught.value.problems, len(re.split("\r\n|\r|\n", text))                # the lines an editor shows
    for problem in problems:
        assert problem["message"] and "\n" not in problem["message"] + problem["where"], problem
        assert not JARGON.search(re.sub('"[^"]*"', "", problem["message"])), problem             # quotes hold what the user wrote
        assert problem["line"] is None or 1 <= problem["line"] <= last, problem
    assert 0 < len(problems) <= 20 and len(str(caught.value)) < 12_000
    return problems


@pytest.mark.parametrize("tag", [
    "!!python/object/apply:os.mkdir [{}]", "!!python/object/new:os.mkdir [{}]", "!!python/object/apply:os.mkdir {{args: [{}]}}",
    "!!python/object/apply:os.mkdir {}", "!!python/name:os.mkdir ''", "!!python/module:os ''", "!!python/object:os.mkdir {{}}",
    "!!python/tuple [1, 2, 1]", "!!binary aGk=", "!mine 2", "!!str 2", "! 2", "!<tag:yaml.org,2002:python/name:os.mkdir> 2"])
def test_tags_run_nothing(tmp_path, tag):
    tag = tag.format(tmp_path / "made")
    for text in (tag, f"{tag}: 1", idea() + f"name: {tag}", idea() + f"x: {tag}", idea(target_r=tag), idea(entry_long=tag),
                 idea(params=tag), idea(params=below(x=tag)), idea(params=below(x=f"[1, 2, {tag}]")),
                 idea(kronos=below(seed=tag))):
        refused(text)
    assert not list(tmp_path.iterdir())


NINES = "a0: &a0 [x, x, x, x, x, x, x, x, x, x]\n" + "".join(
    f"a{i}: &a{i} [{', '.join([f'*a{i - 1}'] * 10)}]\n" for i in range(1, 10))


@pytest.mark.parametrize("text", [
    NINES, idea() + "params: &p\n  x: *p\n", "&a [*a]", "&a {*a: *a}", idea(params=below(x="&x [1, 9, 1]", y="*x")),
    *(piece * (20_000 // len(piece)) for piece in (
        "[", "{", "- ", "? ", "[a, ", "{a: ", "&a ", "!", "'", '"', "a: ", "*a ", "%", "\t")),
    idea(params=below(x="[" * 400 + "]" * 400)), idea(stop="[" * 5000), "a:\n" + "".join(" " * i + "a:\n" for i in range(1, 190)),
    idea() + "".join(f"k{i}: 1\n" for i in range(1800)), idea(params="".join(f"\n  k{i}: 1" for i in range(1500))),
    idea(params="".join(f"\n  k{i}: [1, 400, 1]" for i in range(700))), idea(kronos=below(seed="9" * 19_000)),
    idea(name="x" * 20_000), "x" * 10**7, idea(target_r="9" * 19_000), idea(params=below(x="1:1" * 6000)), "\x00" * 100,
    "\ud800: 1", idea(name='"\\UFFFFFFFF"'), idea(name='"\\ud800"') + "x: 1", "%YAML 9.9\n---\na: 1",
    "%TAG ! x\n---\n!a b: 1", "a: 1\n" * 4000,
    '"a\\nb": 1', "? |\n a\n b\n: 1", idea(entry_long='"close > open\\nor \\x07"')], ids=lambda text: repr(text[:20]))
def test_a_hostile_file_gets_a_plain_answer(text):
    refused(text)


@pytest.mark.parametrize("text, kind", [
    ("a: b: c", yaml.scanner.ScannerError), ("a: [1", yaml.parser.ParserError), ("a: *b", yaml.composer.ComposerError),
    ("a: 1\n---\nb: 2", yaml.composer.ComposerError), ("a: \x07", yaml.reader.ReaderError), ('a: "\\UFFFFFFFF"', ValueError),
    ("[" * 5000, RecursionError)])
def test_everything_pyyaml_raises_is_answered(text, kind):
    with pytest.raises(kind):
        yaml.compose(text, Loader=yaml.SafeLoader)
    refused(text)


def test_damaged_files_are_read_or_answered_and_nothing_else():
    """A good file with a few pieces lost, doubled or replaced: a strategy that works or a plain answer, never another error."""
    rng, read, answered, bars = random.Random(3), 0, 0, market(3)
    junk = [*"{}[]:-?!&*#|>'\"%@`,\\\t\n x\xa0\u2028\ufeff\x00é😀=~", "\\U00110000", "\\x", "%YAML 9.9\n", "---\n", "...",
            "<<", "!!python/name:os", "&a ", "*a", "? ", "- ", "1e999", "0", "-1", "close", "kronos_return(12)", "\n  ", "\r\n",
            "fast", "[1, 2, 3]", "{a: 1}"]
    for _ in range(2500):
        text = EVERYTHING
        for _ in range(rng.choice([1, 1, 2, 4])):
            i = rng.randrange(len(text) + 1)
            j = min(len(text), i + rng.choice([0, 0, 1, 3, 20]))
            text = text[:i] + rng.choice(junk) * rng.choice([1, 1, 1, 3]) + text[j:]
        try:
            strategy = load_yaml(text, "my.yaml")
        except StrategyError:
            refused(text)
            answered += 1
            continue
        assert strategy.defaults in strategy.grid()
        read += 1
        if read % 20 == 0:
            assert len(strategy.signals(bars, strategy.defaults, StandIn(bars, strategy.kronos.history)).long) == len(bars)
    assert read > 100 and answered > 1000


# ---------- what a YAML strategy says ----------

def test_signals_by_hand():
    s = load(entry_long="close > open", entry_short="close < open and hour == 1", exit_long="close < open",
             exit_short="close > open", stop="high - low", target_r=None, target="volume / 1000")
    bars = by_hand([1, 3, 1, 1, 3], open=[2] * 5, high=[3.2, 3.1, 3, 3.3, 3.05], low=[3] * 5, volume=[1, 2, 3, 4, 5])
    signals = s.signals(bars, {})
    assert bars_of(signals.long) == bars_of(signals.exit_short) == [1, 4] and bars_of(signals.exit_long) == [0, 2, 3]
    assert bars_of(signals.short) == [2, 3]                                                    # 01:00 and 01:30
    assert signals.stop == pytest.approx([.2, .1, 0, .3, .05]) and signals.target == pytest.approx([.001, .002, .003, .004, .005])
    assert [getattr(signals, name).dtype for name in NAMES] == [bool] * 4 + [float] * 2
    assert all(getattr(signals, name).shape == (5,) for name in NAMES)


def test_rules_that_are_left_out_never_fire_and_no_target_is_none():
    s = load(entry_long="close > open", exit_long="close < open", target_r=None, stop="0.1")
    signals = s.signals(by_hand([1, 3], open=[2, 2]), {})
    assert bars_of(signals.long) == [1] and bars_of(signals.exit_long) == [0] and not (signals.short | signals.exit_short).any()
    assert signals.stop.tolist() == [.1, .1] and np.isnan(signals.target).all()


def test_target_r_is_a_multiple_of_the_stop_and_may_be_a_parameter():
    s = load(entry_long="close > open", target_r="reward * 2", stop="volume * wide",
             params=below(reward="[1, 3, 1]", wide="0.01"))
    signals = s.signals(by_hand([1, 1], volume=[1, 2]), {"reward": 3, "wide": .01})
    assert signals.stop == pytest.approx([.01, .02]) and signals.target == pytest.approx([.06, .12])


def test_an_unknown_target_is_no_signal_and_an_unknown_stop_no_trade():
    """To the engine a target of NaN means none, so a rule that wants one must stay silent. A stop of NaN means no trade."""
    s = load(entry_long="close > open", target_r=None, target="0.02 / volume", stop="0.01 / (volume - 1)")
    bars = by_hand([1] * 4, open=[.9] * 4, volume=[0, 1, 2, 4])
    signals = s.signals(bars, {})
    assert bars_of(signals.long) == [1, 2, 3] and np.isnan(signals.target).tolist() == [True, False, False, False]
    assert np.isnan(signals.stop).tolist() == [False, True, False, False]
    free = Costs(pip=.0001, spread=0, slippage=0, commission=0, lot=1, funding_long=0, funding_short=0)
    assert simulate(bars, signals, free, Sizing()).skipped == {"stop missing, zero or negative": 1}


@pytest.mark.parametrize("line, where", [
    *((dict(stop=price), "line 2, stop") for price in ("close - atr(14) * 1.5", "20", "lowest(10)")),
    (dict(target_r=None, target="highest(20)"), "line 3, target")])
def test_a_price_is_no_distance(line, where):
    with pytest.raises(StrategyError) as caught:
        load(**line).signals(BARS, {})
    assert str(caught.value) == (f"my.yaml, {where}: This must be a distance, not a price. For 1.5 ATR write atr(14) * 1.5. For "
                                 "20 pips write 0.0020 (yen pairs: 0.20).")
    load(stop="0.02", target_r="100").signals(BARS, {})                                        # a target may be far away


@pytest.mark.parametrize("lines, warmup", [
    (dict(entry_long="close > open", stop="0.01"), 0), (dict(entry_long="close crosses_above open", stop="0.01"), 1), ({}, 84),
    (dict(entry_long="ema(n) > 0", params=below(n="[5, 50, 5]")), 150), (dict(exit_long="sma(200) > close"), 199),
    (dict(target_r=None, target="atr(100)"), 600), (dict(entry_long="kronos_return(12) > -1", stop="0.01"), 99),
    (dict(entry_long="kronos_return(12) crosses_above 0", stop="0.01", kronos=below(history=300)), 300)])
def test_one_warmup_for_the_whole_grid(lines, warmup):
    """Every parameter set is silent until the slowest indicator of all of them has settled, also about exits and distances."""
    s = load(**lines)
    assert s.warmup() == warmup
    for params in s.grid():
        signals = s.signals(BARS, params, StandIn(BARS, s.kronos.history))
        assert not any(getattr(signals, name)[:warmup].any() for name in RULES.values())
        assert np.isnan(signals.stop[:warmup]).all() and not np.isnan(signals.stop[warmup:]).any()
        assert signals.long[warmup:warmup + 200].any()
        if "> 0" in str(lines) or "> -1" in str(lines):                 # a rule that is always true begins at that very bar
            assert signals.long[warmup:].all()


@pytest.fixture(scope="module")
def examples():
    """The files of the strategies folder, by name."""
    return {entry["file"]: entry["strategy"] for entry in load_folder(ROOT / "strategies")}


VARIED = dict(
    entry_long="(rsi(14) crosses_above 50 or close > highest(10) or change(3) > 0.001) and not (weekday == 5 and hour >= 20)",
    entry_short="sma(10) < sma(30) - stdev(30) / 10 and kronos_prob_up(6) < 0.5", exit_long="kronos_return(12) crosses_below 0",
    exit_short="close > lowest(5) + kronos_width(6)", stop="atr(14) * 2 + kronos_width(12) / 10", target_r=None,
    target="stdev(20) * 3")


def other_futures(bars, end):
    """Bars that are the same for the first `end` and different from then on."""
    n, other = len(bars), market(9, seed=99)
    yield bars.cut(end)
    for factor in (np.linspace(1.0005, 2, n - end), np.linspace(.9995, .5, n - end)):
        ramp = np.append(np.ones(end), factor)
        yield replace(bars, **{name: getattr(bars, name) * ramp for name in COLUMNS})
    later = bars.time[end - 1] + HALF_HOUR * np.arange(1, len(other) + 1)           # another walk, round the clock
    tail = {name: getattr(other, name) for name in COLUMNS} | {"time": later, "utc": later}
    yield replace(bars, **{name: np.append(getattr(bars, name)[:end], values) for name, values in tail.items()})


def test_another_future_changes_nothing(examples):
    weekends = np.flatnonzero(np.diff(BARS.time) > 86400) + 1
    for s in (*examples.values(), load(**VARIED)):
        said_then = s.signals(BARS, s.defaults, StandIn(BARS))
        fired = np.flatnonzero((said_then.long | said_then.short)[:1800]) + 1
        assert len(fired) > 3
        for end in {s.warmup() + 1, *fired[::max(1, len(fired) // 6)], *weekends[weekends > s.warmup()]}:
            for bars in other_futures(BARS, end):
                assert same(said_then, s.signals(bars, s.defaults, StandIn(bars)), end)


# ---------- Kronos is asked last, and only where it matters ----------

def crossings(bars, fast, slow):
    """Bars where one average crosses above the other, worked out the plain way."""
    line = lambda n: pd.Series(bars.close).ewm(span=n, adjust=False).mean()
    above = line(fast) > line(slow)
    return (above & ~above.shift(fill_value=True)).to_numpy()


def test_kronos_is_asked_only_where_the_rest_leaves_it_open():
    entry = "ema(10) crosses_above ema(20) and "
    s, crossed = load(entry_long=entry + "kronos_return(12) > 0.002"), crossings(BARS, 10, 20) & (np.arange(len(BARS)) >= 99)
    kronos = StandIn(BARS)
    signals, wanted = s.signals(BARS, {}, kronos), s.wanted(BARS, {})
    assert s.warmup() == 99 and bars_of(wanted[12]) == bars_of(kronos.asked[12]) == bars_of(crossed) and crossed.sum() > 20
    assert bars_of(signals.long) == bars_of(crossed & (StandIn(BARS).ret(12, crossed) > 0.002)) and signals.long.any()

    s = load(entry_long=entry + "kronos_return(12) crosses_above 0")                        # a cross needs the bar before as well
    crossed[99] = False                                                                       # one bar later for everything
    assert s.warmup() == 100 and bars_of(s.wanted(BARS, {})[12]) == bars_of(crossed | np.append(crossed[1:], False))
    move = StandIn(BARS, eager=True).ret(12, crossed)
    assert bars_of(s.signals(BARS, {}, StandIn(BARS)).long) == bars_of(crossed & (move > 0) & (np.append(np.nan, move[:-1]) <= 0))

    s, ready = load(entry_long="close > open or kronos_prob_up(6) > 0.5"), np.arange(len(BARS)) >= 99
    assert bars_of(s.wanted(BARS, {})[6]) == bars_of(ready & (BARS.close <= BARS.open))


def test_a_stop_from_kronos_is_only_asked_for_at_entries():
    s = load(entry_long="hour == 9", entry_short="hour == 15", stop="kronos_width(12) * close + 0.001")
    entries = (np.arange(len(BARS)) >= 99) & np.isin(BARS.time // 3600 % 24, (9, 15))
    signals = s.signals(BARS, {}, kronos := StandIn(BARS))
    assert bars_of(s.wanted(BARS, {})[12]) == bars_of(kronos.asked[12]) == bars_of(entries) == bars_of(~np.isnan(signals.stop))
    assert np.array_equal(signals.target, 2 * signals.stop, equal_nan=True)


@pytest.mark.parametrize("lines", [
    VARIED, dict(entry_long="close > open and kronos_return(12) > 0 and kronos_return(6) crosses_above 0.001",
                 stop="kronos_width(3) + 0.001"),
    dict(entry_long="not (kronos_return(12) > 0 and close > open) and hour == 8",
         exit_long="kronos_width(3) > 0.005 or hour == 9"),
    dict(entry_long="kronos_return(h) > x", params=below(h="[3, 12, 3]", x="[-0.001, 0.001, 0.001]"))])
def test_asking_less_changes_no_signal(lines):
    s = load(**lines)
    for params in s.grid():
        lazy = StandIn(BARS)
        a, b = s.signals(BARS, params, StandIn(BARS, eager=True)), s.signals(BARS, params, lazy)
        assert all(np.array_equal(getattr(a, name), getattr(b, name)) for name in RULES.values())
        entries = a.long | a.short                                                            # elsewhere a stop does not matter
        assert np.array_equal(a.stop[entries], b.stop[entries]) and np.array_equal(a.target[entries], b.target[entries])
        wanted = s.wanted(BARS, params)
        assert set(lazy.asked) <= set(wanted) <= set(s.horizons())
        assert all(not (asked & ~wanted[h]).any() for h, asked in lazy.asked.items())         # everything asked was announced
        assert min(np.flatnonzero(where)[0] for where in wanted.values()) >= s.warmup() - 1


def test_a_strategy_that_needs_kronos_says_so():
    with pytest.raises(ValueError, match="my needs Kronos"):
        load(entry_long="kronos_return(12) > 0").signals(BARS, {}, None)


# ---------- how often each part was true ----------

def test_parts_by_hand():
    """Behind "and" a part is counted where the parts before it held, behind "or" where they did not."""
    s = load(entry_long="close > level and volume > 1 and hour < 2", entry_short="close < level or volume > 2", stop="0.01",
             exit_long="close < level", params=below(level="[2, 3, 1]"))
    bars = by_hand([1, 3, 3, 3, 3, 1], volume=[2, 2, 1, 3, 2, 3])
    found = s.parts(bars, {"level": 2})
    assert found == [
        {"rule": "entry_long", "fired": 2, "parts": [{"text": "close > 2", "true": 4}, {"text": "volume > 1", "true": 3},
                                                     {"text": "hour < 2", "true": 2}]},
        {"rule": "entry_short", "fired": 3, "parts": [{"text": "close < 2", "true": 2}, {"text": "volume > 2", "true": 1}]},
        {"rule": "exit_long", "fired": 2, "parts": [{"text": "close < 2", "true": 2}]}]
    assert s.parts(bars, {"level": 3})[0]["parts"][0] == {"text": "close > 3", "true": 0}  # and everything behind it is 0 as well
    named = load(entry_long="close * 1e-2 > e", params=below(e="1"))
    assert named.parts(bars, {"e": 1})[0]["parts"][0]["text"] == "close * 1e-2 > 1"


def test_parts_fit_the_signals_and_ask_kronos_nothing_new(examples):
    for s in (*examples.values(), load(**VARIED)):
        kronos = StandIn(BARS)
        signals, found = s.signals(BARS, s.defaults, StandIn(BARS)), s.parts(BARS, s.defaults, kronos)
        assert all(set(rule) == {"rule", "fired", "parts"} for rule in found)                  # what the run result promises
        assert {rule["rule"]: rule["fired"] for rule in found} == {
            rule["rule"]: getattr(signals, RULES[rule["rule"]]).sum() for rule in found}
        wanted = s.wanted(BARS, s.defaults)
        assert all(not (asked & ~wanted[h]).any() for h, asked in kronos.asked.items())


# ---------- the same strategy without Kronos ----------

def test_without_kronos():
    text = """\
entry_long: "ema(fast) crosses_above ema(20) and kronos_return(ahead) > least"
entry_short: "ema(fast) crosses_below ema(20) and (close < open or kronos_return(ahead) < 0)"
exit_long: "kronos_return(ahead) < 0"
stop: "atr(14) * 1.5"
target_r: 2
params:
  fast: [5, 10, 5]
  ahead: [6, 12, 6]
  least: [0, 0.002, 0.001]
"""
    s = load_yaml(text, "my.yaml")
    plain = s.without_kronos()
    assert not plain.uses_kronos and plain.params == {"fast": [5, 10]} and plain.grid() == [{"fast": 5}, {"fast": 10}]
    assert plain.defaults == {"fast": 10} and plain.name == "my without Kronos" and plain.risk == s.risk
    same_rule = load(entry_long="ema(fast) crosses_above ema(20)", entry_short="ema(fast) crosses_below ema(20) and close < open",
                     params=below(fast="[5, 10, 5]"))
    for params in s.grid():                                             # it is given the full parameter sets of the strategy
        assert same(plain.signals(BARS, params, None), same_rule.signals(BARS, {"fast": params["fast"]}))
    assert s.uses_kronos and s.horizons() == [6, 12] and len(s.grid()) == 12                 # the strategy itself stays as it was


@pytest.mark.parametrize("lines", [
    dict(), dict(entry_long="kronos_return(12) > 0"), dict(stop="kronos_width(12) * close"),
    dict(target_r=None, target="kronos_width(12)", exit_long="close < open"),
    dict(entry_long="kronos_return(12) > change(12) or kronos_prob_up(3) > 0.6"),
    dict(entry_short="kronos_return(12) < 0", entry_long="close > open and kronos_return(12) > 0"),
    dict(entry_long="close > open and kronos_return(12) > 0", exit_long="kronos_return(12) < 0", target_r=None)])
def test_when_kronos_cannot_be_taken_out(lines):
    """Nothing to take out, an entry, stop or target made of Kronos alone, or nothing left that closes a winning trade."""
    assert load(**lines).without_kronos() is None


# ---------- strategies in Python ----------

PLUGIN = """\
import numpy as np
import pandas as pd

from terminal.engine import Signals
from terminal.expression import atr, ema
from terminal.strategy import Strategy


class Idea(Strategy):
    params = {"n": [30, 10, 20, 10]}

    def warmup(self):
        return 100

    def decide(self, bars, params, kronos):
        close, no = bars.close, np.zeros(len(bars), bool)
        after = np.append(close[1:], close[-1:])
        line = ema(bars, params["n"])
        up = (close > line) & (np.append(np.nan, close[:-1]) <= np.append(np.nan, line[:-1]))
        long, short, exit_long, exit_short, stop, target = up, no, close < line, no, 2 * atr(bars, 14), np.nan
        pass
        return Signals(long, short, exit_long, exit_short, stop, target)
"""
LINE = 1 + PLUGIN[:PLUGIN.index("        pass")].count("\n")


def written(folder, text, name="idea.py"):
    (folder / name).write_text(text, "utf8")
    entry, = (entry for entry in load_folder(folder) if entry["file"] == name)
    return entry


def plugin(folder, instead_of_pass="pass"):
    lines = "\n        ".join(instead_of_pass.split("\n"))
    return written(folder, PLUGIN.replace("pass\n", lines + "\n"))["strategy"]


def test_a_python_strategy(tmp_path):
    s = plugin(tmp_path)
    assert (s.name, s.text, s.risk, s.timeframe) == ("idea", PLUGIN, 0.01, None) and s.kronos == KronosSettings()
    assert s.params == {"n": [10, 20, 30]} and s.defaults == {"n": 20} and s.grid() == [{"n": 10}, {"n": 20}, {"n": 30}]
    assert s.warmup() == 100 and not s.uses_kronos and s.horizons() == [] and s.wanted(BARS, {"n": 10}) == {}
    assert s.without_kronos() is None
    signals = s.signals(BARS, {"n": 10}, None)
    line = pd.Series(BARS.close).ewm(span=10, adjust=False).mean().to_numpy()
    above, late = BARS.close > line, np.arange(len(BARS)) >= 100
    assert bars_of(signals.long) == bars_of(late & above & ~np.append(True, above[:-1])) and signals.long.sum() > 50
    assert bars_of(signals.exit_long) == bars_of(late & ~above) and not signals.short.any() and np.isnan(signals.target).all()
    assert np.isnan(signals.stop[:100]).all() and (signals.stop[100:] > 0).all()
    assert s.parts(BARS, {"n": 10}) == [
        {"rule": key, "fired": getattr(signals, name).sum(), "parts": []} for key, name in RULES.items()]


def test_what_a_python_strategy_may_give(tmp_path):
    """Lists, pandas columns, single values, whole numbers and half precision all become the arrays of the contract."""
    s = plugin(tmp_path, "long, short, exit_short = long.tolist(), pd.Series(no), False\n"
                         "stop, target = np.full(len(bars), .01, 'float32'), np.arange(len(bars)) / 1e5\nstop[200] = np.inf\n"
                         "exit_long = np.True_\ntarget = target.tolist()")
    signals = s.signals(BARS, s.defaults)
    assert [getattr(signals, name).dtype for name in NAMES] == [bool] * 4 + [float] * 2
    assert all(getattr(signals, name).shape == (len(BARS),) for name in NAMES)
    assert signals.long.any() and signals.exit_long[100:].all() and not signals.exit_long[:100].any()
    assert not (signals.short | signals.exit_short).any()
    assert np.isnan(signals.stop[200]) and signals.stop[201] == pytest.approx(.01) and signals.target[300] == .003
    dear = replace(BARS, close=BARS.close * 100)
    assert plugin(tmp_path, "stop = 1").signals(dear, {"n": 10}).stop[100] == 1


@pytest.mark.parametrize("instead, message", [
    ("raise RuntimeError('boom')", f"idea.py, line {LINE}: RuntimeError: boom"),
    ("assert len(close) < 5, 'too long'", f"idea.py, line {LINE}: AssertionError: too long"),
    ("close[10**9]", f"idea.py, line {LINE}: IndexError: index 1000000000 is out of bounds"),
    ("params['m']", f"idea.py, line {LINE}: KeyError: 'm'"),
    ("import nothing_like_this", f"idea.py, line {LINE}: ModuleNotFoundError: No"),
    ("open('nothing_like_this')", f"idea.py, line {LINE}: FileNotFoundError: "), ("exit()", f"idea.py, line {LINE}: SystemExit"),
    ("ema(bars, -3)", f"idea.py, line {LINE}: ValueError: "), ("kronos.ret(12, up)", f"idea.py, line {LINE}: AttributeError: "),
    *((bad, "idea.py: decide() must end with: return Signals(long=..., short=..., exit_long=..., exit_short=..., stop=..., "
            "target=...).") for bad in ("return", "return long, short", "return {'long': long}")),
    *((bad, "idea.py, long: decide() must give one True or False per bar here.")
      for bad in ("long = close", "long = long[1:]", "long = long[:, None]", "long = None", "long = up.astype(int)", "long = 1")),
    ("exit_short = 'no'", "idea.py, exit_short: decide() must give one True or False per bar here."),
    *((bad, "idea.py, stop: decide() must give one number per bar here.")
      for bad in ("stop = None", "stop = stop[:-1]", "stop = up", "stop = close.astype(str)", "stop = close.astype(object)")),
    ("target = [1, 2]", "idea.py, target: decide() must give one number per bar here."),
    ("stop = close - .002", "idea.py, stop: This must be a distance, not a price."),
    ("target = close", "idea.py, target: This must be a distance, not a price.")])
def test_a_python_strategy_that_fails(tmp_path, instead, message):
    with pytest.raises(StrategyError) as caught:
        plugin(tmp_path, instead).signals(BARS, {"n": 10}, None)
    assert str(caught.value).startswith(message) and set(caught.value.problems[0]) == {"where", "line", "message"}


def test_a_python_strategy_without_a_stop_never_trades(tmp_path):
    signals = plugin(tmp_path, "stop = np.nan").signals(BARS, {"n": 10})
    free = Costs(pip=.0001, spread=0, slippage=0, commission=0, lot=1, funding_long=0, funding_short=0)
    result = simulate(BARS, signals, free, Sizing())
    assert result.trades == [] and list(result.skipped) == ["stop missing, zero or negative"] and signals.long.sum() > 50


class Cancelled(Exception):
    """What the API raises inside Kronos when a run is cancelled."""


def test_cancelling_a_run_is_no_fault_of_the_strategy(tmp_path):
    def stop(h, where):
        raise Cancelled

    kronos = StandIn(BARS)
    kronos.ret = stop
    for s in (plugin(tmp_path, "long = kronos.ret(12, up) > 0"), load(entry_long="kronos_return(12) > 0")):
        for call in (s.signals, s.parts, partial(check_lookahead, s)):
            with pytest.raises(Cancelled):
                call(BARS, s.defaults, kronos)


def test_a_python_strategy_with_kronos(tmp_path):
    text = PLUGIN.replace("pass\n", "long = up & (kronos.ret(12, up) > 0.002)\n").replace(
        "    def warmup", "    kronos = KronosSettings(history=60)\n    horizons = lambda self: [12]\n\n    def warmup").replace(
        "import pandas as pd\n", "import pandas as pd\nfrom terminal.signals import KronosSettings\n")
    s, up = written(tmp_path, text)["strategy"], plugin(tmp_path).signals(BARS, {"n": 10}).long
    assert s.uses_kronos and s.horizons() == [12] and s.kronos == KronosSettings(history=60)
    kronos = StandIn(BARS, 60)
    signals, asked = s.signals(BARS, {"n": 10}, kronos), kronos.asked[12]
    assert bars_of(signals.long) == bars_of(up & (StandIn(BARS).ret(12, up) > .002)) and 0 < signals.long.sum() < up.sum()
    assert np.array_equal(s.wanted(BARS, {"n": 10})[12], asked)
    with pytest.raises(ValueError, match="idea needs Kronos"):
        s.signals(BARS, {"n": 10}, None)


HORIZON = "return {}\n\n    def horizons(self):\n        return [{}]"


@pytest.mark.parametrize("old, new, message", [
    ("class Idea(Strategy):", "class Idea(Strategy)", "idea.py, line 9: SyntaxError: expected ':'"),
    ("return 100", "return 100\n      n = 1", "idea.py, line 14: IndentationError: unindent does not match"),
    ("import pandas as pd", "import pandaz as pd", "idea.py, line 2: ModuleNotFoundError: No module named 'pandaz'"),
    ("class Idea", "exit()\nclass Idea", "idea.py, line 9: SystemExit"),
    ("class Idea", "raise Exception('no')\nclass Idea", "idea.py, line 9: Exception: no"),
    ("Idea(Strategy)", "Idea",
     "idea.py: A strategy file has one class that begins with  class MyIdea(Strategy):  and this one has 0."),
    ("class Idea", "class Other(Strategy):\n    pass\n\n\nclass Idea",
     "idea.py: A strategy file has one class that begins with  class MyIdea(Strategy):  and this one has 2."),
    *(("def decide", new, "idea.py: Write decide(self, bars, params, kronos). It returns the Signals.")
      for new in ("def signals", "def signals(self, *given): pass\n\n    def decide")),
    ("def warmup", "def warm",
     "idea.py: NotImplementedError: Write warmup(self). It returns how many bars pass before the first signal."),
    *(("return 100", f"return {bad}", f"idea.py, warmup: This must be a whole number from 0 to 1000000, not {bad}. It is the "
                                      "number of bars before the first signal.") for bad in ("None", "99.5", "-1", "'100'")),
    ("return 100", HORIZON.format(98, 12), "idea.py, warmup: This must be a whole number from 99 to 1000000, not 98."),
    ("return 100", "return 1 / 0", "idea.py, line 13: ZeroDivisionError: "),
    ("return 100", HORIZON.format(100, 500), "idea.py: ValueError: Kronos reads at most 512 bars"),
    ("return 100", HORIZON.format(100, 1.5), "idea.py: ValueError: Kronos looks a whole number of"),
    *(("[30, 10, 20, 10]", bad, "idea.py, params n: This must be a list of values, for example [10, 20, 30].")
      for bad in ("[]", "20", "'20'")),
    ("    params", "    timeframe = 30.5\n    params", "idea.py, timeframe: This must be a whole number from 60 to 86400, not"),
    ("[30, 10, 20, 10]", "range(401)", "idea.py, params: These ranges make 401 combinations; the most is 400. Use larger steps."),
    ('    params = {"n"', '    defaults = {"n": 5, "m": 1}\n    params = {"n"',
     'idea.py, defaults n: 5 is not among the values below params (10, 20, 30).\nidea.py, defaults m: There is no "m" below '
     "params."),
    ("    params", "    risk = 1\n    params",
     f"idea.py, risk: This must be a number from 0.0001 to 0.1, not 1. {RISK_HINT}")])
def test_a_python_file_that_cannot_be_used(tmp_path, old, new, message):
    (tmp_path / "good.yaml").write_text(idea())
    text = PLUGIN.replace(old, new, 1)
    assert text != PLUGIN and written(tmp_path, text)["error"].startswith(message)
    assert load_folder(tmp_path)[0]["strategy"].name == "good"                                 # and the others are still there


def test_parameters_of_a_python_file_may_be_words_or_come_from_numpy(tmp_path):
    text = PLUGIN.replace("[30, 10, 20, 10]}", 'np.arange(10, 31, 10), "mode": ["b", "a"]}\n    defaults = {"mode": "a"}')
    s = written(tmp_path, text)["strategy"]
    assert s.params == {"n": [10, 20, 30], "mode": ["a", "b"]} and s.defaults == {"n": 20, "mode": "a"} and len(s.grid()) == 6
    assert s.signals(BARS, s.defaults).long.sum() > 50
    wrong = written(tmp_path, text.replace('"a"}', '"c"}'))["error"]
    assert wrong == "idea.py, defaults mode: c is not among the values below params (a, b)."


def test_a_python_file_is_run_as_it_is_now(tmp_path):
    """Python itself may take an older compiled copy when the size and the second of the change are the same."""
    assert plugin(tmp_path).warmup() == 100
    before = (tmp_path / "idea.py").stat()
    (tmp_path / "idea.py").write_text(PLUGIN.replace("return 100", "return 200"))
    os.utime(tmp_path / "idea.py", ns=(before.st_atime_ns, before.st_mtime_ns))
    assert load_folder(tmp_path)[0]["strategy"].warmup() == 200
    assert [file.name for file in tmp_path.iterdir()] == ["idea.py"]                           # and nothing is left behind


# ---------- files ----------

def test_a_broken_file_does_not_hide_the_good_ones(tmp_path):
    good = {"b_good.yaml": idea(), "a_good.yml": idea(), "C_GOOD.YAML": idea(), "d_good.py": PLUGIN,
            "from_windows.yaml": "\ufeff" + idea(), "from_windows.py": "\ufeff" + PLUGIN}
    others = {"bad.yaml": idea(stop=None), "bad.py": "1 /", "zero.py": "x = 1\x00", "empty.yaml": "",
              "long.yaml": "# " + "x" * 30_000, "_helper.py": "1 /", ".hidden.yaml": "", "README.md": "Hello", "notes.txt": ""}
    for name, content in (good | others).items():
        (tmp_path / name).write_text(content, "utf8")
    for name in ("latin.yaml", "latin.py"):
        (tmp_path / name).write_bytes("# Zürich".encode("latin-1"))
    (tmp_path / "folder.yaml").mkdir()
    (tmp_path / "gone.yaml").symlink_to(tmp_path / "nothing")
    found = {entry["file"]: entry for entry in load_folder(tmp_path)}
    assert all(set(entry) in ({"file", "strategy"}, {"file", "error"}) for entry in found.values())
    assert {name for name, entry in found.items() if "strategy" in entry} == set(good)
    no_text = "This cannot be read. It must be a text file, saved as UTF-8."
    errors = {name: entry["error"] for name, entry in found.items() if "error" in entry}
    assert errors.pop("zero.py").startswith("zero.py")
    assert errors == {
        "bad.yaml": 'bad.yaml: stop is missing; it sets the position size. Try stop: "atr(14) * 1.5".',
        "bad.py": "bad.py, line 1: SyntaxError: invalid syntax", "empty.yaml": "empty.yaml: This file is empty.",
        "long.yaml": "long.yaml: This must be text with at most 20,000 characters.",
        **{name: f"{name}: {no_text}" for name in ("latin.yaml", "latin.py", "folder.yaml", "gone.yaml")}}
    assert list(found) == sorted(found) and load_folder(tmp_path / "nothing") == []


COSTS = """\
eurusd:
  pip: 0.0001
  spread_pips: 0.6
  slippage_pips: 0.2
  commission_per_lot: 3
  lot: 100000
  funding_long_percent: 3
  funding_short_percent: -0.5
"""


def test_instruments(tmp_path):
    file = tmp_path / "instruments.yaml"
    file.write_text(COSTS + COSTS.replace("eurusd", "USDJPY").replace("0.0001", "0.01"))
    euro = Costs(pip=0.0001, spread=0.6, slippage=0.2, commission=3, lot=100_000, funding_long=3, funding_short=-0.5)
    assert load_instruments(file) == {"EURUSD": euro, "USDJPY": replace(euro, pip=0.01)}

    def answer(text):
        file.write_text(text)
        with pytest.raises(StrategyError) as caught:
            load_instruments(file)
        return str(caught.value)

    assert answer(COSTS.replace("  lot: 100000\n", "").replace("0.2", "low").replace("-0.5", "-99")) == (
        "instruments.yaml, line 1, eurusd: Missing here: lot.\n"                              # it would silently be zero
        'instruments.yaml, line 4, eurusd slippage_pips: "low" is not a number.\n'
        "instruments.yaml, line 7, eurusd funding_short_percent: This must be a number from -50 to 50, not -99.")
    assert answer(COSTS + "  spread: 1\n") == (
        'instruments.yaml, line 9, eurusd spread: I don\'t know "spread". Did you mean spread_pips?')
    assert answer(COSTS + COSTS) == "instruments.yaml, line 9, eurusd: This is on line 1 already. Keep one of the two."
    assert answer("eurusd: 5") == ("instruments.yaml, line 1, eurusd: The values belong on lines of their own below this one, "
                                   "with two spaces in front.")
    assert answer("eurusd:\n" + COSTS.replace("eurusd", "usdjpy")) == (
        "instruments.yaml, line 1, eurusd: Missing here: pip, spread_pips, slippage_pips, commission_per_lot, lot, "
        "funding_long_percent, funding_short_percent.")
    assert answer("") == "instruments.yaml: This file is empty."
    file.unlink()
    with pytest.raises(StrategyError, match=r"instruments\.yaml: This cannot be read"):
        load_instruments(file)


# ---------- can it see the future? ----------

later = lambda column: f"np.append({column}[1:], np.nan)"
LEAKS = {
    "enters when the next close is higher": "long = up & (after > close)",
    "stays out when the next close is lower": "long = up & ~(after < close)",
    "the same, but only for moves of a usual size": "long = up & ~((after < close) & (after > close * .99))",
    "the same, but a day ahead": "long = up & ~(np.append(close[48:], close[-48:]) < close)",
    "the same, but not across a weekend":
        f"near = {later('bars.time')} - bars.time == 1800\nlong = up & ~(near & (after < close))",
    "remembers the first answer in self":
        "if not hasattr(self, 'seen'):\n    self.seen = after\nlong = up & ~(self.seen[:len(up)] < close)",
    "remembers it for the whole file":
        "if 'SEEN' not in globals():\n    globals()['SEEN'] = after\nlong = up & ~(SEEN[:len(up)] < close)",
    "enters before large moves only": "long = up & (after > close * 1.001)",
    "calls off its only trade before a fall": "long = up & (np.cumsum(up) == 5) & ~(after < close * .995)",
    "calls off its only exit before a fall":
        "low = close < line\nexit_long = low & (np.cumsum(low) == 300) & ~(after < close * .995)",
    "leaves before the next close is lower": "exit_long = after < close * .9995",
    "takes the stop from the next bar": f"stop = {later('stop')}",
    "takes the target from the next bar": f"target = {later('stop')}",
    "compares with the average of the whole file": "long = up & (close > close.mean())",
    "ranks against the whole file": "long = up & (pd.Series(close).rank(pct=True) > .3)",
    "knows the high of the day":
        "day = pd.Series(bars.high).groupby(bars.time // 86400).transform('max')\nlong = up & (close < day - .002)",
    "uses a longer bar before it has ended":
        "long = up & (pd.Series(close).groupby(bars.time // 14400).transform('last') > close)",
    "knows that the weekend begins": f"long = up & ~({later('bars.time')} - bars.time > 7200)",
    "stays out on Friday if Monday opens lower":
        f"weekend = {later('bars.time')} - bars.time > 7200\nlong = up & ~(weekend & ({later('bars.open')} < close))",
    "knows the next volume": f"long = up & ~({later('bars.volume')} > 1.5 * bars.volume)",
    "knows the next spread": f"long = up & ~({later('bars.spread')} > 1.5 * bars.spread)",
    "stops trading before the file ends": "long = up.copy()\nlong[-50:] = False",
    "closes everything on the last bar": "exit_long = close < line\nexit_long[-1] = True",
    "an average with its middle at the bar": "long = close > pd.Series(close).rolling(5, center=True).mean().bfill().ffill()",
    "fills holes from behind":
        "spot = pd.Series(np.where(bars.time % 14400 == 12600, close, np.nan)).bfill()\nlong = up & (spot > close)",
    "smooths forwards and backwards":
        "there = pd.Series(close).ewm(span=5).mean()\nlong = close > there[::-1].ewm(span=5).mean()[::-1]",
    "knows the slope at the bar": "long = up & (np.gradient(close) > 0)"}


@pytest.mark.parametrize("leak", LEAKS)
def test_a_planted_leak_is_caught(tmp_path, leak):
    s = plugin(tmp_path, LEAKS[leak])
    with pytest.raises(StrategyError, match="This looks into the future") as caught:
        check_lookahead(s, BARS, s.defaults)
    problem, = caught.value.problems
    assert problem["where"] in NAMES and re.search(r"bar [\d,]+ \(2026-\d\d-\d\d \d\d:\d\d\) changes when ", problem["message"])


KRONOS_PLUGIN = PLUGIN.replace("    def warmup", "    horizons = lambda self: [12]\n\n    def warmup")


@pytest.mark.parametrize("line, honest", [
    ("long = up & (kronos.ret(12, up) > 0)", True),
    ("move = kronos.ret(12, ~no)\nlong = up & (move > np.append(np.nan, move[:-1]))", True),
    ("stop = 2 * atr(bars, 14) + kronos.width(12, up) / 10", True),
    ("long = up & (np.append(kronos.ret(12, ~no)[1:], np.nan) > 0)", False),
    ("long = up & ~(np.append(kronos.prob_up(12, ~no)[1:], np.nan) < .5)", False),
    ("long = kronos.ret(12, up & (after > close)) > 0", False)])
def test_the_check_with_kronos(tmp_path, line, honest):
    s = written(tmp_path, KRONOS_PLUGIN.replace("pass\n", line.replace("\n", "\n        ") + "\n"))["strategy"]
    once, checked = StandIn(BARS), StandIn(BARS)
    s.signals(BARS, s.defaults, once)
    if honest:
        check_lookahead(s, BARS, s.defaults, checked)
        assert np.array_equal(checked.asked[12], once.asked[12])                               # and Kronos has no extra work
    else:
        with pytest.raises(StrategyError, match="This looks into the future"):
            check_lookahead(s, BARS, s.defaults, checked)


def test_honest_strategies_pass(tmp_path, examples):
    for s in (*examples.values(), load(**VARIED)):
        check_lookahead(s, BARS, s.defaults, StandIn(BARS))
    for honest in ("pass", "long = no", "long = up & (np.random.default_rng(1).random(len(up)) < .5)",
                   "long = up & (np.convolve(close, np.ones(20) / 20)[:len(up)] < close)", "long = ~no",
                   "n = 2 * len(close)\nsums = np.fft.irfft(np.fft.rfft(close, n) * np.fft.rfft(np.ones(9), n), n)\n"
                   "stop = sums[:len(close)] / 5000",                                         # leaves rounding noise
                   "view = np.lib.stride_tricks.sliding_window_view(close, 20) @ np.arange(20.)\n"
                   "long[19:] &= close[19:] > view / 190",
                   "long = up & (close > np.maximum.accumulate(close) * .99)", "stop = .002"):
        s = plugin(tmp_path, honest)
        check_lookahead(s, BARS, s.defaults)


@pytest.mark.parametrize("line", ["bars.high[50:] *= 2", "bars.close.sort()", "bars.part(5, None).low[:] = 1"])
def test_a_strategy_cannot_change_the_prices_it_is_traded_on(tmp_path, line):
    s, before = plugin(tmp_path, line), BARS.high.copy()
    with pytest.raises(StrategyError, match="read-only"):
        s.signals(BARS, s.defaults)
    assert np.array_equal(BARS.high, before)


def test_a_strategy_that_changes_its_mind_is_caught(tmp_path):
    s = plugin(tmp_path, "long = up & (np.random.default_rng().random(len(up)) < .5)")
    with pytest.raises(StrategyError, match=r"idea\.py, long: This is different each time although the prices are the same"):
        check_lookahead(s, BARS, s.defaults)


# ---------- the files of the project ----------

def test_the_examples_keep_the_owners_rule(examples):
    assert set(examples) >= {"bollinger_fade.py", "ema_cross_kronos.yaml", "ema_cross_kronos_both.yaml"}
    one, both, bars = examples["ema_cross_kronos.yaml"], examples["ema_cross_kronos_both.yaml"], market(40, seed=5)
    owner = load_yaml(OWNER.split("params")[0], "owner.yaml")
    zero = load_yaml(owner.text.replace("0.002", "0"), "zero.yaml")
    down = load_yaml(zero.text.replace("above", "below").replace("entry_long", "entry_short").replace("> 0", "< 0"), "down.yaml")
    late = np.arange(len(bars)) >= one.warmup()
    said_by = lambda s: s.signals(bars, s.defaults, StandIn(bars))
    a, b, rule, rule0, short0 = (said_by(s) for s in (one, both, owner, zero, down))
    assert bars_of(a.long) == bars_of(rule.long & late) and a.long.any() and not a.short.any()
    assert bars_of(b.long) == bars_of(rule0.long & late) and bars_of(b.short) == bars_of(short0.short & late) and b.short.any()
    for s, signals in ((one, a), (both, b)):
        assert s.params["ema_fast"] == [10, 15, 20, 25, 30] and s.params["ema_slow"] == [40, 50, 60, 70, 80]
        assert (len(s.grid()), s.defaults["ema_fast"], s.defaults["ema_slow"], s.risk, s.timeframe) == (25, 20, 50, 0.01, None)
        assert s.horizons() == [12] and s.kronos == KronosSettings() and s.warmup() == 241 and s.without_kronos()
        assert np.array_equal(signals.stop[late], rule.stop[late]) and np.array_equal(signals.target[late], 2 * rule.stop[late])
    assert one.params["min_return"] == [0.002]


def test_bollinger_fade_by_the_book(examples):
    s = examples["bollinger_fade.py"]
    signals = s.signals(BARS, {"length": 20, "width": 2.0})
    close, below_band, above_band, middle = BARS.close, [], [], []
    for i in range(len(BARS)):
        window = close[max(0, i - 19):i + 1]
        mean, spread = window.mean(), 2 * window.std()
        below_band.append(close[i] < mean - spread)
        above_band.append(close[i] > mean + spread)
        middle.append(mean)
    late, first = np.arange(len(BARS)) >= s.warmup(), lambda x: np.array(x) & ~np.append(False, x[:-1])
    assert bars_of(signals.long) == bars_of(late & first(below_band))
    assert bars_of(signals.short) == bars_of(late & first(above_band))
    assert bars_of(signals.exit_long) == bars_of(late & (close >= middle)) and signals.long.sum() > 20 < signals.short.sum()
    assert np.isnan(signals.target).all() and len(s.grid()) == 20 and s.warmup() == 84


def test_the_costs_of_the_project():
    found = load_instruments(ROOT / "instruments.yaml")
    assert found["EURUSD"].pip == 0.0001 and 0 < found["EURUSD"].spread < 5
    found["EURUSD"].check(1.1)
    assert all(costs.commission == 0 and costs.spread > 0 for costs in found.values())
    assert "at Capital.com" in (ROOT / "instruments.yaml").read_text()


def test_strategy_is_a_class_to_inherit_from():
    class Plain(Strategy):
        name = "plain"
        warmup = lambda self: 1
        decide = lambda self, bars, params, kronos: Signals(bars.close > 0, False, False, False, .01, np.nan)

    assert Plain().grid() == [{}] and bars_of(Plain().signals(by_hand([1, 1, 1]), {}).long) == [1, 2]
    check_lookahead(Plain(), BARS, {})
