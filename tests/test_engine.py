"""The engine against trades worked out by hand (oracle.md), against the same rules walked bar by bar on random markets, against a
market where nothing can be won, and against other futures."""
import re, time
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from math import inf, isnan, nan, sqrt
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import numpy as np
import pytest
import yaml

from terminal.data import WEEK, Bars
from terminal.engine import Costs, Signals, Sizing, rollovers, simulate
from terminal.manage import DISTANCES, Plan

HALF_HOUR = 1800
MONDAY = 1_767_571_200                 # 2026-01-05 00:00 UTC
FREE = Costs(pip=0.0001, spread=0, slippage=0, commission=0, lot=100_000, funding_long=0, funding_short=0)
FULL = replace(FREE, spread=0.6, slippage=0.2, commission=3.5, funding_long=3.0, funding_short=-0.5, file_spread=True)


# ---------- trades worked out by hand ----------

ORACLE = (Path(__file__).parent / "oracle.md").read_text("utf8")
CASES = {part.split(".")[0]: re.split(r"^## ", part, flags=re.M)[0] for part in re.split(r"^### ", ORACLE, flags=re.M)[1:]}
DEFAULTS = dict(pip=0.0001, spread=1, slippage=0, commission=0, lot=100_000, funding_long=0, funding_short=0,
                equity=10_000, minutes=30)
SETTINGS = {"pip": r"pip ([\d.]+)", "spread": r"spread ([\d.]+) pips", "slippage": r"slippage ([\d.]+) pip",
            "commission": r"commission ([\d.]+)", "lot": r"lot (\d+)", "funding_long": r"funding long (-?[\d.]+) % a year",
            "funding_short": r"funding short (-?[\d.]+) % a year", "equity": r"start equity (\d+)",
            "minutes": r"bars of (\d+) minutes"}


def exactly(formula):
    """The value of a sum written in the oracle, in fractions, so that nothing is rounded."""
    assert re.fullmatch(r"[\d.\s()+\-*/,min]+", formula), formula
    numbers = re.sub(r"\d+(\.\d+)?", lambda m: f'F("{m[0]}")', formula)
    return eval(numbers, {"F": Fraction, "min": min, "__builtins__": {}})


def read(name):
    """One case of the oracle: what the engine is given and what has to come out. Every sum in it must be exactly right."""
    text, settings, per_bar = CASES[name], dict(DEFAULTS), "| close | spread |" in CASES[name]
    for line in re.findall(r"^Settings: (.*)\.$", text, flags=re.M):
        for item in line.split(", "):
            (setting, value), = [(key, m[1]) for key, pattern in SETTINGS.items() if (m := re.fullmatch(pattern, item))]
            settings[setting] = float(value)
    equity, step = settings.pop("equity"), int(settings.pop("minutes") * 60)

    rows = [[cell.strip() for cell in row.split("|")[1:-1]] for row in re.findall(r"^\| \d+ \|.*$", text, flags=re.M)]
    n = len(rows)
    times = [datetime.strptime(row[1], "%a %Y-%m-%d %H:%M").replace(tzinfo=timezone.utc) for row in rows]
    assert [(int(row[0]), row[1][:3]) for row in rows] == [(i, f"{t:%a}") for i, t in enumerate(times)]
    utc = np.array([int(t.timestamp()) for t in times])
    spread = np.array([row[6] for row in rows], float) * settings["pip"] / 10 if per_bar else np.full(n, nan)
    bars = Bars(utc, utc, *np.array([row[2:6] for row in rows], float).T, np.zeros(n), spread, step)

    wishes = {wish: np.zeros(n, bool) for wish in ("enter long", "enter short", "exit long", "exit short")}
    stop = np.full(n, 0.0020)
    for i, row in enumerate(rows):
        words, _, distance = row[-2].partition(", D ")
        for wish in filter(None, words.split(" + ")):
            wishes[wish][i] = True
        if distance:
            stop[i] = nan if distance == "undefined" else float(distance)

    plan = None
    for line in re.findall(r"^Manage: (.*)\.$", text, flags=re.M):
        given = yaml.safe_load(line)
        plan = Plan(**given | {key: np.full(n, given[key]) for key in DISTANCES if key in given})

    trades = []
    for block in re.findall(r"```\n(.*?)```", text, flags=re.S):
        trades.append(dict(slippage=0, commission=0, funding=0))
        for line in block.splitlines():
            figure, formula, value = re.fullmatch(r"(\S+(?: \S+)*)\s{2,}(.+) = (-?[\d.]+)", line).groups()
            assert exactly(formula) == Fraction(value), line
            trades[-1][figure] = float(value)
    refused = re.findall(r"Skipped: (\d+) ([^.]+)\.", text)
    return SimpleNamespace(bars=bars, signals=Signals(*wishes.values(), stop, 2 * stop, plan), equity=equity,
                           costs=Costs(**settings, file_spread=per_bar), trades=trades, curve=[float(row[-1]) for row in rows],
                           skipped={reason: int(count) for count, reason in refused})


def play(case, bars=None, signals=None, costs=None, **window):
    return simulate(bars or case.bars, signals or case.signals, costs or case.costs, Sizing(), case.equity, **window)


def in_words_of_the_oracle(t):
    """`check` is the net worked out a second way, from the two fills. The oracle calls a gap past the stop a stop."""
    reason = {"gap": "stop", "end": "end of data", "moved": "moved stop"}.get(t.reason, t.reason)
    return {f"entry bar {t.entry_bar}, {'long' if t.side == 1 else 'short'}": t.entry, "stop": t.stop, "target": t.target,
            f"exit bar {t.exit_bar}, {reason}": t.exit, "size": t.units, "1R": t.risk, "gross": t.gross, "spread": t.spread,
            "slippage": t.slippage, "commission": t.commission, "funding": t.funding, "net": t.net, "R": t.r,
            "check": t.side * t.units * (t.exit - t.entry) - t.commission - t.funding}


@pytest.mark.parametrize("name", CASES, ids=[text.splitlines()[0] for text in CASES.values()])
def test_worked_out_by_hand(name):
    case = read(name)
    result = play(case)
    for hand in case.trades:
        hand.pop("nights", None)                        # they are part of the funding
    assert [in_words_of_the_oracle(t) for t in result.trades] == [pytest.approx(hand, abs=1e-6) for hand in case.trades]
    assert result.equity.tolist() == pytest.approx(case.curve, abs=1e-6)
    refused = {}
    for reason, count in result.skipped.items():
        word = "both directions" if reason.startswith("long and") else "no valid stop" if reason.startswith("stop") else reason
        refused[word] = refused.get(word, 0) + count
    assert refused == case.skipped


def test_no_case_is_overlooked():
    assert len(CASES) == 66 and sum(len(read(name).trades) for name in CASES) == 80


@pytest.mark.parametrize("name, mae, mfe, both", [
    ("1", -0.45, 2.00, False),         # worst 1.0992 against 1.1001; best the target, although the exit bar goes higher
    ("3", -1.00, 0.55, True),          # best of the bar before, 1.1012: nobody knows whether 1.1050 came before the stop
    ("4", -2.55, 0.35, False),         # leaves at the open, 1.0950
    ("5a", -0.45, 2.00, False),        # opens at 1.1060, but the target is all that is paid
    ("5b", -0.45, 2.00, False),        # the target came first, so there is no doubt about the stop level later in the bar
    ("6a", -1.00, 0.55, False),        # short: worst ask is the stop, best ask 1.0988 + 0.0001
    ("7", -1.00, -0.05, False),        # stopped in the entry bar: only its open is sure, one spread below the fill
    ("8a", -0.45, 0.95, False),        # leaves at the open; the rest of that bar does not matter
    ("11b", -1.025, 0.525, False),     # slippage carries the fill past the stop
    ("14a", -0.475, 0.925, False),     # held to the last close, so the whole last bar counts
    ("14b", -0.475, 0.925, False),
    ("19d", -1.05, 0.15, False),       # short: the ask at the open, with the wider spread
])
def test_worst_and_best_moment_by_hand(name, mae, mfe, both):
    trade, = play(read(name)).trades
    assert (trade.mae, trade.mfe) == pytest.approx((mae, mfe), abs=1e-6) and trade.both is both


def test_account_before_each_trade_and_cut_sizes():
    assert [t.balance for t in play(read("15")).trades] == pytest.approx([10_000, 10_070])
    assert {name for name in CASES if any(t.capped for t in play(read(name)).trades)} == {"12a", "12b", "32"}


def test_the_curve_before_costs():
    assert play(read("11a")).gross_equity.tolist() == pytest.approx([10_000, 10_050, 10_207.5, 10_207.5])
    assert play(read("8b")).gross_equity.tolist() == pytest.approx([10_000, 10_050, 10_085, 10_075])


def test_reasons_a_beginner_understands():
    assert play(read("13a")).skipped == {"stop missing, zero or negative": 2}
    assert play(read("13b")).skipped == {"stop tighter than spread and slippage": 2, "stop wider than the price itself": 1}
    assert play(read("13c")).skipped == {"long and short at the same time": 1}
    case = read("1")
    assert play(case, signals=replace(case.signals, target=np.zeros(5))).skipped == {"target zero or negative": 1}


def test_without_a_target():
    case = read("5a")
    trade, = play(case, signals=replace(case.signals, target=np.full(4, nan))).trades
    assert isnan(trade.target) and (trade.reason, trade.exit_bar, trade.exit) == ("end", 3, 1.1055)


def test_the_edges_of_a_window_by_hand():
    """Case 1 again. Its signal at bar 0 comes before a window that starts at bar 1. A window of bars 0 to 2 sells at 1.1030."""
    case = read("1")
    late, early = play(case, start=1), play(case, end=3)
    assert late.trades == [] and late.equity.tolist() == [10_000] * 4
    assert [(t.exit_bar, t.reason, t.exit) for t in early.trades] == [(2, "end", 1.1030)]
    assert early.equity.tolist() == pytest.approx([10_000, 10_045, 10_145])
    assert [len(play(case, start=2, end=end).equity) for end in (2, 3)] == [0, 1]


# ---------- costs ----------

def test_spread_from_the_file():
    """Case 19c: the entry pays the wider of bar 0 and bar 1, 60 and 30 points. Holes are filled with the fixed spread, 1 pip."""
    case = read("19c")

    def paid(*points, costs=case.costs):
        bars = replace(case.bars, spread=np.array([*points, 10, 5]) / 1e5)
        return play(case, bars, costs=costs).trades[0].entry - 1.1000

    assert paid(60, 30) == pytest.approx(0.0006)
    assert paid(nan, 30) == pytest.approx(0.0003)
    assert paid(nan, 0) == paid(-5, 4) == pytest.approx(0.0001)
    assert paid(60, 30, costs=replace(case.costs, file_spread=False)) == pytest.approx(0.0001)
    assert paid(60, 30, costs=case.costs.times(2)) == pytest.approx(0.0012)
    assert paid(nan, nan, costs=case.costs.times(2)) == pytest.approx(0.0002)


def test_twice_the_costs():
    """What the owner earns, here the funding of a short, does not double."""
    assert FULL.times(2) == replace(FULL, slippage=0.4, commission=7, funding_long=6, spread_factor=2)
    case = read("17a")
    once, twice = (play(case, costs=costs).trades[0] for costs in (case.costs, case.costs.times(2)))
    for name in ("spread", "slippage", "commission"):
        assert getattr(twice, name) == pytest.approx(2 * getattr(once, name))


@pytest.mark.parametrize("pip, price, fits", [
    (0.0001, 1.1, True), (0.01, 150, True), (0.1, 2600, True), (0.0001, 0.2, True), (0.0001, 99, True),
    (0.0001, 150, False), (0.0001, 2600, False), (0.01, 1.1, False), (0.0001, nan, False)])
def test_costs_of_another_instrument_are_refused(pip, price, fits):
    if fits:
        return replace(FREE, pip=pip).check(price)
    with pytest.raises(ValueError, match=re.escape(f"A pip of {pip:g} does not fit a price of {price:g}. Choose the instrument")):
        replace(FREE, pip=pip).check(price)


def test_no_cost_is_left_to_a_silent_default():
    with pytest.raises(TypeError, match=r"slippage.*commission.*lot.*funding_long.*funding_short"):
        Costs(pip=0.0001, spread=1)


# ---------- size by volatility ----------

def restless(move, n=1400):
    """Closes that go up and down by the same share, half hour after half hour, around the clock."""
    utc, close = MONDAY + np.arange(n) * HALF_HOUR, 1.1 * np.exp(move * (np.arange(n) % 2))
    opens = np.r_[close[0], close[:-1]]
    high, low = np.maximum(opens, close), np.minimum(opens, close)
    return Bars(utc, utc, opens, high, low, close, np.zeros(n), np.full(n, nan), HALF_HOUR)


def one_long(i, stop, n=1400):
    no = np.zeros(n, bool)
    return Signals(np.arange(n) == i, no, no, no, np.full(n, stop), np.full(n, nan))


def test_size_by_volatility_by_hand():
    """0.1% every half hour. 28 days hold 1,344 of them and a year 17,520, so a year moves by sqrt(17,520) * 0.1% = 13.24%.
    A position of 10% / 13.24% = 75.5% of the account then moves by 10%."""
    trade, = simulate(restless(0.001), one_long(1344, 0.02), FREE, Sizing("volatility", vol_target=0.10)).trades
    assert trade.units * trade.entry == pytest.approx(10_000 * 0.10 / 0.132363, rel=1e-5) and not trade.capped
    assert trade.risk == pytest.approx(trade.units * 0.02)


def test_volatility_needs_28_days_of_moving_prices():
    early = simulate(restless(0.001), one_long(1343, 0.02), FREE, Sizing("volatility"))
    frozen = simulate(restless(0), one_long(1350, 0.02), FREE, Sizing("volatility"))
    assert early.trades == frozen.trades == []
    assert early.skipped == frozen.skipped == {"less than 28 days of earlier prices to measure volatility": 1}


def test_a_quiet_market_stops_at_the_leverage_limit():
    """0.001% every half hour is 0.13% a year, which asks for 76 times the account."""
    sizing = Sizing("volatility", vol_target=0.10, max_leverage=30)
    trade, = simulate(restless(0.00001), one_long(1350, 0.02), FREE, sizing).trades
    assert trade.capped and trade.units * trade.entry == pytest.approx(300_000)


def test_volatility_may_look_back_past_the_start_of_a_window():
    whole, window = (simulate(restless(0.001), one_long(1350, 0.02), FREE, Sizing("volatility"), start=start)
                     for start in (0, 1350))
    assert len(window.trades) == 1 and repr(window.trades) == repr(whole.trades)


# ---------- random markets ----------

SEEDS = range(12)
DAYS = [datetime(2026, 1, 1, 17, tzinfo=ZoneInfo("America/New_York")) + timedelta(days=d) for d in range(400)]
ROLLOVERS = np.array([day.timestamp() for day in DAYS])
COUNTED = np.array([[1, 1, 3, 1, 1, 0, 0][day.weekday()] for day in DAYS])                  # Monday to Sunday


def nights(entry, until, included):
    """Counted in the words of the rule. `included`: does funding that falls due at the moment `until` itself have to be paid?"""
    return COUNTED[(entry < ROLLOVERS) & (until >= ROLLOVERS if included else until > ROLLOVERS)].sum()


def random_market(seed, weeks=10):
    """Bars from Sunday 22:00 to Friday 22:00 UTC, each half an hour long. For every third seed they last four hours and cover
    five times as many weeks, so funding falls due in the middle of a bar. Everything is in whole points (0.00001), so levels
    are often met exactly. Opens jump, spreads widen, and some stops are too tight, too wide or missing."""
    step, weeks = (8 * HALF_HOUR, 5 * weeks) if seed % 3 == 2 else (HALF_HOUR, weeks)
    rng, utc = np.random.default_rng(seed), np.arange(MONDAY, MONDAY + weeks * WEEK, step)
    hour = (utc - MONDAY) % WEEK / 3600
    utc = utc[(hour < 118) | (hour >= 166)]
    n = len(utc)
    jump, move = np.where(rng.random(n) < 0.1, rng.integers(-300, 301, n), 0), rng.integers(-60, 61, n)
    close = 110_000 + np.cumsum(jump + move)
    opens = close - move
    high, low = np.maximum(opens, close) + rng.integers(0, 40, n), np.minimum(opens, close) - rng.integers(0, 40, n)
    spread = rng.integers(3, 15, n) * np.where(rng.random(n) < 0.05, 8, 1)
    enter, leave = rng.choice([0.02, 0.05, 0.3]), rng.choice([0.01, 0.05, 0.2])
    long, short, exit_long, exit_short = (rng.random(n) < share for share in (enter, enter, leave, leave))
    stop = rng.choice([10, 60, 150, 300, 1500], n) + rng.integers(0, 10, n).astype(float)
    target = stop * rng.choice([0.5, 1, 2, 3, nan], n) // 1
    stop[rng.random(n) < 0.03], stop[rng.random(n) < 0.01] = nan, 2_000_000
    return SimpleNamespace(utc=utc, open=opens, high=high, low=low, close=close, spread=spread, long=long, short=short,
                           exit_long=exit_long, exit_short=exit_short, stop=stop, target=target, step=step)


def as_input(market):
    """The same market in prices, as the engine wants it."""
    price = lambda *names: (getattr(market, name) / 100_000 for name in names)
    bars = Bars(market.utc + 7200, market.utc, *price("open", "high", "low", "close"), np.zeros(len(market.utc)),
                *price("spread"), market.step)
    return bars, Signals(market.long, market.short, market.exit_long, market.exit_short, *price("stop", "target"))


@pytest.fixture(scope="module", params=SEEDS)
def runs(request):
    """One random market, simulated as a whole and in three parts."""
    market = random_market(request.param)
    bars, signals = as_input(market)
    third = len(bars) // 3
    return [SimpleNamespace(market=market, bars=bars, signals=signals, start=start, end=end,
                            wide=np.maximum(bars.spread, np.r_[bars.spread[0], bars.spread[:-1]]),
                            result=simulate(bars, signals, FULL, Sizing(), start=start, end=end))
            for start, end in ((0, len(bars)), (0, third), (third, 2 * third), (2 * third, len(bars)))]


def walk(m, start, end, slip):
    """The rules once more, one bar at a time and in whole points, where a touch needs no tolerance. Returns the trades as
    (side, signal, entry bar, exit bar, reason, both touched, entry, exit) and the number of refused signals."""
    trades, refused, position = [], 0, None

    def leave(reason, price, both=False):
        nonlocal position
        trades.append((*position[:3], i, reason, both, position[3], price))
        position = None

    for i in range(start + 1, end):
        before, opens, spread, wide = i - 1, m.open[i], m.spread[i], max(m.spread[i - 1], m.spread[i])
        room = position is None or (m.exit_long if position[0] == 1 else m.exit_short)[before]
        if position:
            side, *_, stop, target = position
            if side == 1:
                if opens <= stop:
                    leave("gap", opens - slip)
                elif opens >= target:
                    leave("target", target)
                elif m.exit_long[before]:
                    leave("signal", opens - slip)
            elif opens + wide >= stop:
                leave("gap", opens + wide + slip)
            elif opens + wide <= target:
                leave("target", target)
            elif m.exit_short[before]:
                leave("signal", opens + wide + slip)
        if room and (m.long[before] or m.short[before]):
            distance, reach = m.stop[before], inf if isnan(m.target[before]) else m.target[before]
            entry = opens + wide + slip if m.long[before] else opens - slip
            if (m.long[before] and m.short[before]) or not wide + slip < distance < entry:
                refused += 1
            elif m.long[before]:
                position = 1, before, i, entry, entry - distance, entry + reach
            else:
                position = -1, before, i, entry, entry + distance, entry - reach
        if position:
            side, *_, stop, target = position
            if side == 1:
                if m.low[i] <= stop:
                    leave("stop", stop - slip, m.high[i] >= target)
                elif m.high[i] >= target:
                    leave("target", target)
                elif i == end - 1:
                    leave("end", m.close[i] - slip)
            elif m.high[i] + spread >= stop:
                leave("stop", stop + slip, m.low[i] + spread <= target)
            elif m.low[i] + spread <= target:
                leave("target", target)
            elif i == end - 1:
                leave("end", m.close[i] + spread + slip)
    return trades, refused


def test_the_rules_walked_bar_by_bar(runs):
    for run in runs:
        trades, refused = walk(run.market, run.start, run.end, slip=2)
        assert [(t.side, t.signal, t.entry_bar, t.exit_bar, t.reason, t.both, t.entry * 1e5, t.exit * 1e5)
                for t in run.result.trades] == [pytest.approx(trade, abs=1e-5) for trade in trades]
        assert sum(run.result.skipped.values()) == refused


def test_random_markets_have_every_kind_of_trade():
    trades = [t for seed in SEEDS for t in simulate(*as_input(random_market(seed)), FULL, Sizing()).trades]
    assert {(t.side, t.reason) for t in trades} == {(side, reason) for side in (1, -1)
                                                    for reason in ("stop", "gap", "target", "signal", "end")}
    assert {t.capped for t in trades} == {t.both for t in trades} == {True, False}
    assert {type(value) for t in trades for value in asdict(t).values()} == {int, float, str, bool}      # JSON knows no numpy
    assert "-0.0" not in {str(value) for t in trades for value in asdict(t).values()}                    # a page would show "-0"


def test_the_costs_add_up(runs):
    for run in runs:
        for t in run.result.trades:
            assert t.gross - t.spread - t.slippage - t.commission - t.funding == t.net
            assert t.net == pytest.approx(t.side * t.units * (t.exit - t.entry) - t.commission - t.funding, abs=1e-6)
            assert t.r == t.net / t.risk
        assert run.result.equity[-1] == pytest.approx(10_000 + sum(t.net for t in run.result.trades), abs=1e-6)
        assert run.result.gross_equity[-1] == pytest.approx(10_000 + sum(t.gross for t in run.result.trades), abs=1e-6)


def test_every_figure_and_both_curves_worked_out_again(runs):
    for run in runs:
        bars, wide, balance, gross_balance = run.bars, run.wide, 10_000.0, 10_000.0
        curve, gross_curve = np.full(run.end - run.start, balance), np.full(run.end - run.start, balance)
        for t in run.result.trades:
            distance, j, k = run.signals.stop[t.signal], t.entry_bar, t.exit_bar
            first = bars.open[k] + (0 if t.side == 1 else wide[k])
            at_open = t.reason in ("gap", "signal") or (t.reason == "target" and k > j and t.side * (first - t.target) > -1e-9)
            wanted, limit = balance * 0.01 / distance, balance * 30 / t.entry
            assert (t.balance, t.units, t.risk) == pytest.approx((balance, min(wanted, limit), min(wanted, limit) * distance))
            assert t.capped == (wanted > limit)
            assert t.spread == pytest.approx(t.units * (wide[j] if t.side == 1 else wide[k] if at_open else bars.spread[k]))
            assert t.slippage == pytest.approx(t.units * 0.00002 * (1 if t.reason == "target" else 2))
            assert t.commission == pytest.approx(t.units / 100_000 * 3.5 * 2)
            nightly = t.units * t.entry * (0.03 if t.side == 1 else -0.005) / 365
            until = bars.utc[k] if at_open else bars.utc[k] + bars.step
            assert t.funding == pytest.approx(nightly * nights(bars.utc[j], until, included=at_open))
            for i in range(j, k):
                mark = bars.close[i] + (0 if t.side == 1 else bars.spread[i])
                so_far = nightly * nights(bars.utc[j], bars.utc[i] + bars.step, included=False)
                curve[i - run.start] = balance + t.side * t.units * (mark - t.entry) - t.commission / 2 - so_far
                gross_curve[i - run.start] = gross_balance + t.side * t.units * (bars.close[i] - bars.open[j])
            balance, gross_balance = balance + t.net, gross_balance + t.gross
            curve[k - run.start:], gross_curve[k - run.start:] = balance, gross_balance
        assert run.result.equity.tolist() == pytest.approx(curve.tolist())
        assert run.result.gross_equity.tolist() == pytest.approx(gross_curve.tolist())


def test_worst_and_best_are_prices_that_surely_came_before_the_exit(runs):
    """All of every bar before the exit bar, the open of the exit bar if the trade outlived it, and the exit. A trade that is
    closed at the end has seen all of the last bar."""
    for run in runs:
        bars = run.bars
        for t in run.result.trades:
            ask = t.side == -1
            opens, low, high = bars.open + ask * run.wide, bars.low + ask * bars.spread, bars.high + ask * bars.spread
            whole, first = slice(t.entry_bar, t.exit_bar + (t.reason == "end")), opens[t.exit_bar]
            seen = [*opens[whole], *low[whole], *high[whole], t.exit]
            if t.reason == "stop" or (t.reason == "target" and t.side * (first - t.target) < -1e-9):
                seen.append(first)
            results = [t.side * (price - t.entry) / run.signals.stop[t.signal] for price in seen]
            assert (t.mae, t.mfe) == pytest.approx((min(results), max(results)), abs=1e-6)


@pytest.mark.parametrize("wait", [0, 1, 63, 64, 65, 319, 320, 321, 1343, 1344, 1345])
def test_a_level_is_found_however_long_it_takes(wait):
    """The engine looks at 64 bars, then at 256, then at 1,024."""
    bars = restless(0)
    low = bars.low.copy()
    low[1 + wait] -= 0.0020
    trade, = simulate(replace(bars, low=low), one_long(0, 0.0020), FREE, Sizing()).trades
    assert (trade.exit_bar, trade.reason) == (1 + wait, "stop")


# ---------- a market where nothing can be won ----------

def coin_market(n=200_000, moves=16):
    """Every move is one whole tick up or down by the toss of a coin, so no rule can win and no level is ever jumped."""
    steps = np.random.default_rng(1).integers(0, 2, (n, moves), np.int8) * 2 - 1
    path = 100_000.0 + np.cumsum(steps, dtype=np.int64).reshape(n, moves)
    opens, utc = np.r_[100_000.0, path[:-1, -1]], MONDAY + np.arange(n) * HALF_HOUR
    return Bars(utc, utc, opens, np.maximum(opens, path.max(1)), np.minimum(opens, path.min(1)), path[:, -1], np.zeros(n),
                np.full(n, nan), HALF_HOUR)


@pytest.mark.parametrize("spread, slippage, commission", [(0, 0, 0), (1, 0, 0), (1, 1, 0), (1, 0, 0.25)])
def test_random_entries_lose_exactly_the_costs(spread, slippage, commission):
    """Stop 8 ticks, target 16. A fair coin reaches the stop first in (2 * stop + spread + slippage) / (3 * stop) of all trades,
    and only then the way out costs slippage as well."""
    bars, rng, stop = coin_market(), np.random.default_rng(2), 8
    n, no = len(bars), np.zeros(len(bars), bool)
    enter, up = rng.random(n) < 0.5, rng.random(n) < 0.5
    signals = Signals(enter & up, enter & ~up, no, no, np.full(n, 1.0 * stop), np.full(n, 2.0 * stop))
    costs = Costs(pip=1, spread=spread, slippage=slippage, commission=commission, lot=1, funding_long=0, funding_short=0)
    trades = simulate(bars, signals, costs, Sizing(risk=1e-4, max_leverage=1e9)).trades
    stopped = (2 * stop + spread + slippage) / (3 * stop)
    bill = (spread + slippage + stopped * slippage + 2 * commission) / stop
    tolerance = 4 * 1.364 / sqrt(len(trades))           # four standard errors, about 0.036 R
    assert len(trades) > 20_000
    assert np.mean([t.r for t in trades]) == pytest.approx(-bill, abs=tolerance)
    assert np.mean([t.gross / t.risk for t in trades]) == pytest.approx(0, abs=tolerance)


# ---------- other futures, windows, speed ----------

SIZINGS = pytest.mark.parametrize("sizing", [Sizing(), Sizing("volatility", max_leverage=2)], ids=lambda sizing: sizing.kind)
FUTURES = pytest.mark.parametrize("seed", [0, 4, 6])


def stretch(table, start, end=None):
    """Bars or Signals from `start` to `end`."""
    return replace(table, **{name: value[start:end] for name, value in vars(table).items() if isinstance(value, np.ndarray)})


def joined(first, second):
    """Bars or Signals, one after the other."""
    return replace(first, **{name: np.r_[value, getattr(second, name)] for name, value in vars(first).items()
                             if isinstance(value, np.ndarray)})


def moved(bars, by, names=("open", "high", "low", "close")):
    return replace(bars, **{name: getattr(bars, name) * by for name in names})


def beginning(t):
    return repr((t.side, t.signal, t.entry_bar, t.entry, t.stop, t.target, t.units, t.risk, t.balance, t.capped))


def known(result, k):
    """All that could be written down when bar k had closed: finished trades, how the open one began, the account until then.
    A run that ends with bar k closes the open trade there, which is not knowledge but an end."""
    over = [repr(t) for t in result.trades if t.exit_bar <= k and t.reason != "end"]
    running = [beginning(t) for t in result.trades if t.entry_bar <= k and (t.exit_bar > k or t.reason == "end")]
    return over, running, result.equity[:k].tolist(), result.gross_equity[:k].tolist()


@SIZINGS
@FUTURES
def test_another_future_changes_nothing_that_is_known(seed, sizing):
    """After bar k prices go up, go down, go on for longer with a stranger's prices, spreads and signals, or stop."""
    bars, signals = as_input(random_market(seed))
    stranger, wishes = as_input(random_market(seed + 51, weeks=15))
    stranger = replace(stranger, utc=stranger.utc + 10 * WEEK)
    real = simulate(bars, signals, FULL, sizing)
    moments = {k for t in real.trades[::10] for k in (t.signal, t.entry_bar, (t.entry_bar + t.exit_bar) // 2, t.exit_bar)}
    for k in sorted(moments - {len(bars) - 1}):
        past, rest, wanted = [stretch(bars, 0, k + 1), stretch(signals, 0, k + 1)], stretch(bars, k + 1), stretch(signals, k + 1)
        turned = replace(wanted, long=wanted.short, short=wanted.long, stop=wanted.stop * 2)
        for future in ((moved(rest, 1.01), wanted), (moved(rest, 0.99), turned), (stranger, wishes)):
            other = simulate(*map(joined, past, future), FULL, sizing)
            assert known(other, k) == known(real, k)
            assert (other.equity[k], other.gross_equity[k]) == (real.equity[k], real.gross_equity[k])
            assert k > len(bars) * 0.9 or repr(other.trades) != repr(real.trades)               # later it did make a difference
        assert known(simulate(*past, FULL, sizing), k) == known(real, k)


@SIZINGS
@FUTURES
def test_an_entry_knows_only_the_open_of_its_bar(seed, sizing):
    """The size is decided at the signal's close. What the entry bar does after its open must not change how a trade begins."""
    bars, signals = as_input(random_market(seed))
    for t in simulate(bars, signals, FULL, sizing).trades[::4]:
        j = t.entry_bar
        entry_bar = moved(stretch(bars, j, j + 1), 1.01, names=("high", "low", "close"))
        other = joined(joined(stretch(bars, 0, j), entry_bar), moved(stretch(bars, j + 1), 1.01))
        assert beginning(t) in [beginning(trade) for trade in simulate(other, signals, FULL, sizing).trades]


def test_a_window_is_a_world_of_its_own():
    bars, signals = as_input(random_market(6))
    inside = simulate(bars, signals, FULL, Sizing(), start=700, end=1500)
    alone = simulate(stretch(bars, 700, 1500), stretch(signals, 700, 1500), FULL, Sizing())
    shifted = [replace(t, signal=t.signal + 700, entry_bar=t.entry_bar + 700, exit_bar=t.exit_bar + 700) for t in alone.trades]
    assert len(inside.trades) > 10 and repr(inside.trades) == repr(shifted)
    assert inside.start == 700 and inside.equity.tolist() == alone.equity.tolist() and inside.skipped == alone.skipped


def test_fast_enough_to_be_called_ten_thousand_times():
    """Five years of half hours and about 600 trades: 5 ms on an M5. The calendar is worked out once per set of bars."""
    rng, n = np.random.default_rng(1), 62_000
    close = 1.1 * np.exp(np.cumsum(rng.normal(0, 5e-4, n)))
    opens, wish, no, utc = np.r_[1.1, close[:-1]], rng.random(n), np.zeros(n, bool), MONDAY + np.arange(n) * HALF_HOUR
    high, low = np.maximum(opens, close) + 2e-4, np.minimum(opens, close) - 2e-4
    bars = Bars(utc, utc, opens, high, low, close, np.zeros(n), np.full(n, 6e-5), HALF_HOUR)
    signals = Signals(wish < 0.006, wish > 0.994, no, no, np.full(n, 0.0020), np.full(n, 0.0040))
    rollovers.cache_clear()
    spent = []
    for start in range(5):
        began = time.perf_counter()
        trades = simulate(bars, signals, FULL, Sizing(), start=start).trades
        spent.append(time.perf_counter() - began)
    assert 500 < len(trades) < 700 and min(spent) < 0.05
    assert rollovers.cache_info().misses == 1
