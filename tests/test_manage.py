"""Managed trades: an empty plan against the engine, random plans on random markets checked trade by trade against the words of
the rules in oracle.md, the traps, and what may stand below `manage` in a strategy. The trades worked out by hand are in oracle.md
as well, and test_engine.py runs them."""
import itertools, json, re, time
from dataclasses import replace
from datetime import datetime, timedelta
from math import inf, nan
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import numpy as np
import pytest
import test_validate
from test_engine import CASES, FREE, FULL, HALF_HOUR, MONDAY, as_input, joined, known, moved, nights, random_market, read, stretch
from test_paper import NEVER, NEW, Told, before, signalled
from test_paper import market as flat
from test_paper import replay as on_paper
from test_strategy import BARS, StandIn, below, idea, load, said
from test_validate import COSTS, check_contract, market

from terminal import paper, validate
from terminal.data import DAY, WEEK, Bars
from terminal.engine import Signals, Sizing, simulate
from terminal.manage import KEYS, KNOWN, Plan, multiple, ways_out
from terminal.strategy import StrategyError, check_lookahead, load_python, load_yaml

store, quick = test_validate.store, test_validate.quick                         # its fixtures
TINY = 1e-9
SIZINGS = Sizing(), Sizing("volatility", max_leverage=2), Sizing(risk=0.05, max_leverage=40)


# ---------- nothing to manage ----------

@pytest.mark.parametrize("seed", range(12))
def test_an_empty_plan_changes_nothing(seed):
    """Not even the last digit: both sides, with spread, slippage, commission and funding, as a whole and in a window."""
    bars, signals = as_input(random_market(seed))
    for sizing in SIZINGS:
        for start, end in ((0, None), (700, 1500), (700, 701), (700, 700)):
            one, other = (simulate(bars, given, FULL, sizing, start=start, end=end)
                          for given in (signals, replace(signals, plan=Plan())))
            assert repr(one.trades) == repr(other.trades) and one.skipped == other.skipped and one.start == other.start
            assert one.equity.tolist() == other.equity.tolist() and one.gross_equity.tolist() == other.gross_equity.tolist()


# ---------- random plans, checked trade by trade ----------

def random_plan(rng, n):
    """Any keys together that may stand together. Distances are whole points like the prices, or unknown, zero or negative."""
    some, plan = lambda share=0.35: rng.random() < share, {}
    points = lambda low, high: np.where(rng.random(n) < 0.1, rng.choice([nan, 0, -0.001], n), rng.integers(low, high, n) / 1e5)
    if some():
        plan["trail"] = points(30, 500)
    if some():
        plan["break_even"] = float(rng.choice([0.5, 1, 1.5]))
    if some():
        plan["max_bars"] = int(rng.integers(1, 40))
    if some():
        plan["exit_hours"] = tuple(rng.permutation(24)[:2].tolist())
    if some():
        plan["exit_friday"] = int(rng.integers(0, 24))
    if some():
        plan["max_spread"] = 1.1
    if some():
        plan["opposite"] = str(rng.choice(["ignore", "close", "reverse", "reduce"]))
    if some() and plan.get("opposite") != "reverse":
        plan["wait_after_exit"] = int(rng.integers(0, 9))
    if some():
        plan["wait_after_entry"] = int(rng.integers(0, 9))
    if some(0.15):
        plan["once_per"] = str(rng.choice(["day", "week"]))
    if some(0.6):
        plan |= {"add": str(rng.choice(["signal", "loss"])), "max_trades": int(rng.integers(2, 5))}
        if plan["add"] == "loss":
            plan["add_step"] = points(20, 150)
    if some():
        plan |= {"after_loss": float(rng.choice([1.5, 2])), "after_loss_most": float(rng.choice([1, 2.5, 4]))}
    return Plan(**plan)


@pytest.fixture(scope="module", params=range(48))
def run(request):
    """A random market with a random plan, and its prices as a long (bid) and as a short (ask) can leave at."""
    seed = request.param
    bars, signals = as_input(random_market(seed))
    signals = replace(signals, plan=random_plan(np.random.default_rng(1000 + seed), len(bars)))
    start, end = ((0, len(bars)), (300, 1400))[seed % 2]
    sizing, wide = SIZINGS[::2][seed % 4 == 3], np.maximum(bars.spread, np.r_[bars.spread[0], bars.spread[:-1]])
    quotes = {1: (bars.open, bars.low, bars.high, bars.close),
              -1: (bars.open + wide, bars.high + bars.spread, bars.low + bars.spread, bars.close + bars.spread)}
    return SimpleNamespace(bars=bars, signals=signals, plan=signals.plan, sizing=sizing, start=start, end=end, wide=wide,
                           quotes=quotes, result=simulate(bars, signals, FULL, sizing, start=start, end=end))


def told(run, t):
    """The closes at which the exit rule, the time and a signal for the other side tell this trade to leave; inf for never."""
    s, plan, clock, j = run.signals, run.plan, run.bars.time, t.entry_bar
    rule, other = (s.exit_long, s.short & ~s.long) if t.side == 1 else (s.exit_short, s.long & ~s.short)
    ends = [j + plan.max_bars] if plan.max_bars else []
    if plan.exit_hours:
        ends.append(np.searchsorted(clock, clock[j] + (plan.exit_hours[0] * 3600 - clock[j]) % DAY))
    if plan.exit_friday is not None:
        ends.append(np.searchsorted(clock, clock[j] + (DAY + plan.exit_friday * 3600 - clock[j]) % WEEK))
    first = lambda flags: next(iter(j + np.flatnonzero(flags[j:run.end])), inf)
    if plan.opposite not in ("close", "reverse"):
        turned = t.exit_bar - 1 if t.reason == "opposite" else inf              # with reduce it depends on the trades beside it
    else:
        turned = first(other)
    assert t.reason != "opposite" or other[t.exit_bar - 1]
    return first(rule), min([*ends, inf]) - 1, turned


def test_every_trade_ends_as_the_rules_say(run):
    """The stop is worked out again at every close from the entry on, and so are the bar, the reason and the price of the exit."""
    for t in run.result.trades:
        side, plan, distance = t.side, run.plan, run.signals.stop[t.signal]
        opens, worst, best, close = (side * (prices - t.entry) for prices in run.quotes[side])         # how far ahead it would be
        rule, late, turned = told(run, t)
        highest, shift, target = -inf, -distance, run.signals.target[t.signal]
        assert t.stop == pytest.approx(t.entry - side * distance)
        for k in range(t.entry_bar, run.end):
            at_open = k > t.entry_bar
            if at_open and opens[k] <= shift + TINY:
                found = "gap", opens[k]
            elif at_open and opens[k] >= target - TINY:
                found = "target", target
            elif at_open and k - 1 >= min(rule, late, turned):
                found = "signal" if k - 1 >= rule else "time" if k - 1 >= late else "opposite", opens[k]
            elif worst[k] <= shift + TINY:
                found = "moved" if shift > -distance + TINY else "stop", shift
            elif best[k] >= target - TINY:
                found = "target", target
            elif k == run.end - 1:
                found = "end", close[k]
            else:
                highest, before = max(highest, close[k]), shift
                if plan.trail is not None and plan.trail[k] > 0:
                    shift = max(shift, highest - plan.trail[k])
                if plan.break_even and close[k] >= plan.break_even * distance - TINY:
                    shift = max(shift, 0)
                assert shift >= before
                continue
            break
        reason, result = found
        slip = 0 if reason == "target" else 0.00002
        assert (t.exit_bar, t.reason, side * (t.exit - t.entry)) == (k, reason, pytest.approx(result - slip))


def left_at_open(run, t):
    """Whether the trade was gone before its last bar began to move."""
    first = run.quotes[t.side][0][t.exit_bar]
    return t.reason in ("gap", "signal", "time", "opposite") or (
        t.reason == "target" and t.exit_bar > t.entry_bar and t.side * (first - t.target) >= -TINY)


def test_every_entry_was_allowed(run):
    """Each one against the trades before it: one side, room, a signal or a loss, and every limit."""
    plan, bars, s = run.plan, run.bars, run.signals
    trades = sorted(run.result.trades, key=lambda t: t.signal)

    def period(bar):
        """The trading day or week of a bar, from the calendar in New York."""
        day = datetime.fromtimestamp(int(bars.utc[bar]), ZoneInfo("America/New_York")) + timedelta(hours=7)
        return day.isocalendar()[:3 if plan.once_per == "day" else 2]
    for n, t in enumerate(trades):
        i, j, wished = t.signal, t.entry_bar, s.long if t.side == 1 else s.short
        # What was open at the close of the signal and not told to leave: the others have made room.
        stay = [o for o in trades[:n] if min(o.exit_bar, *(close + (close < i) for close in told(run, o)[:2])) > i]
        if plan.opposite == "reverse" and stay and stay[0].side != t.side:
            assert all(o.reason in ("opposite", "gap", "target") and o.exit_bar == j for o in stay)
            stay = []
        assert j == i + 1 and i >= run.start and s.stop[i] > run.wide[j] + 0.00002
        assert {o.side for o in stay} <= {t.side} and len(stay) < (plan.max_trades or 1)
        if plan.add == "loss" and stay:
            assert t.side * (trades[n - 1].entry - run.quotes[t.side][3][i]) >= plan.add_step[i] - TINY > 0
        else:
            assert wished[i] and not (s.long[i] and s.short[i])
        if n:
            assert j - trades[n - 1].entry_bar >= max(1, plan.wait_after_entry or 0)
            assert not plan.once_per or period(j) != period(trades[n - 1].entry_bar)
        for o in trades[:n]:
            surprise = o.exit_bar == j and o.reason in ("gap", "target")        # nobody knew of it when the entry was decided
            assert o.exit_bar > j or surprise or j >= o.exit_bar + (not left_at_open(run, o)) + (plan.wait_after_exit or 0) or (
                o.exit_bar == j and not left_at_open(run, o))
        if plan.exit_hours:
            first, last = plan.exit_hours
            assert (bars.time[j] // 3600 - first) % 24 >= (last - first) % 24
        if plan.exit_friday is not None:
            hour = (bars.time[j] // 3600 - 24) % 168                             # since Friday began; Saturday ends with 48
            assert not plan.exit_friday <= hour < 48
        assert not plan.max_spread or run.wide[j] <= plan.max_spread * 0.0001 + TINY
        there = [o for o in trades if o.entry_bar <= j and o.exit_bar - left_at_open(run, o) >= j]
        assert len(there) <= (plan.max_trades or 1)


def test_no_signal_is_lost(run):
    """Every signal that finds no open trade is either traded or counted as refused."""
    if run.plan.add:
        return                                          # a signal beside an open trade can then be either
    trades, s, reverse = run.result.trades, run.signals, run.plan.opposite == "reverse"
    busy = np.zeros(run.end, bool)
    for t in trades:
        busy[t.entry_bar:int(min(t.exit_bar, *told(run, t)[:2 + reverse]))] = True
    free = np.flatnonzero(((s.long | s.short)[:run.end] & ~busy)[run.start:run.end - 1])
    assert len(free) == len(trades) + sum(run.result.skipped.values())


def test_size_account_and_curve_worked_out_again(run):
    """The account before each entry with the open trades in it, the risk after losses, the leverage of all trades together, the
    funding of each trade, and the account at every close."""
    bars, trades, plan, sizing = run.bars, run.result.trades, run.plan, run.sizing
    rate = {1: 0.03 / 365, -1: -0.005 / 365}
    for t in trades:
        until = bars.utc[t.exit_bar] + bars.step * (not left_at_open(run, t))
        due = nights(bars.utc[t.entry_bar], until, included=left_at_open(run, t))
        assert t.funding == pytest.approx(t.units * t.entry * rate[t.side] * due, abs=1e-9)
        assert t.net == pytest.approx(t.side * t.units * (t.exit - t.entry) - t.commission - t.funding, abs=1e-6)
    for t in trades:
        j, price = t.entry_bar, t.entry
        over = [o for o in trades if o.exit_bar < j or (o.exit_bar == j and o.signal < t.signal and left_at_open(run, o))]
        others = [o for o in trades if o.signal < t.signal and o not in over]
        first = run.quotes[t.side][0][j]
        floating = sum(o.side * o.units * (first - o.entry) - o.commission / 2 for o in others)
        floating -= sum(o.units * o.entry * rate[o.side] * nights(bars.utc[o.entry_bar], bars.utc[j], True) for o in others)
        account = 10_000 + sum(o.net for o in over) + floating
        times = 1
        for o in over:                                  # the trades are in the order in which they were closed
            times = min(times * plan.after_loss, plan.after_loss_most) if plan.after_loss and o.net < 0 else 1
        room = sizing.max_leverage * account / price - sum(o.units for o in others)
        wanted = account * sizing.risk * times / run.signals.stop[t.signal]
        assert t.balance == pytest.approx(account) and account > 0
        assert (t.units, t.capped) == (pytest.approx(min(wanted, room)), wanted > room)
        assert (t.units + sum(o.units for o in others)) * price <= sizing.max_leverage * account * (1 + 1e-9)
    curve = np.full(run.end - run.start, 10_000.0)
    for t in trades:
        curve[t.exit_bar - run.start:] += t.net
        for k in range(t.entry_bar, t.exit_bar):
            due = nights(bars.utc[t.entry_bar], bars.utc[k] + bars.step, included=False)
            curve[k - run.start] += t.side * t.units * (run.quotes[t.side][3][k] - t.entry) - t.commission / 2 - (
                t.units * t.entry * rate[t.side] * due)
    assert run.result.equity.tolist() == pytest.approx(curve.tolist())
    assert run.result.equity[-1] == pytest.approx(10_000 + sum(t.net for t in trades))
    assert run.result.gross_equity[-1] == pytest.approx(10_000 + sum(t.gross for t in trades))


def test_the_random_plans_reach_everything():
    """Otherwise the checks above would prove little."""
    reasons, refused, capped = set(), set(), set()
    for seed in range(48):
        bars, signals = as_input(random_market(seed))
        result = simulate(bars, replace(signals, plan=random_plan(np.random.default_rng(1000 + seed), len(bars))), FULL, Sizing())
        reasons |= {(t.side, t.reason) for t in result.trades}
        refused |= set(result.skipped)
        capped |= {t.capped for t in result.trades}
    assert reasons == {(side, reason) for side in (1, -1)
                       for reason in ("stop", "moved", "gap", "target", "signal", "time", "opposite", "end")}
    assert capped == {True, False} and refused >= {
        "waiting after an exit", "waiting after an entry", "already an entry this day", "already an entry this week",
        "in the hours when trades are closed", "spread wider than max_spread", "long and short at the same time",
        "open trades already use all of the leverage", "stop missing, zero or negative"}


def later(table, k, change):
    """Signals or a plan with everything after bar k changed."""
    return replace(table, **{name: np.r_[x[:k + 1], change(x[k + 1:])] for name, x in vars(table).items()
                             if isinstance(x, np.ndarray)})


def test_another_future_changes_nothing_that_is_known(run):
    """After bar k prices go up or down, signals and distances are others, or there are no more bars. All until then stays."""
    def seen(bars, signals, k):
        result = simulate(bars, signals, FULL, run.sizing)
        over, running, *curves = known(result, k)
        return over, sorted(running), curves, len(bars) > k + 1 and (result.equity[k], result.gross_equity[k])

    trades = simulate(run.bars, run.signals, FULL, run.sizing).trades
    moments = {k for t in trades[::len(trades) // 3 + 1] for k in (t.signal, t.entry_bar, t.exit_bar)} - {len(run.bars) - 1}
    for k in moments:
        past, rest = stretch(run.bars, 0, k + 1), stretch(run.bars, k + 1)
        futures = [(joined(past, moved(rest, by)), lambda x: x[::-1]) for by in (.99, 1.01)]
        for bars, change in (*futures, (past, lambda x: x[:0])):
            signals = replace(later(run.signals, k, change), plan=later(run.plan, k, change))
            assert seen(bars, signals, k)[:3] == seen(run.bars, run.signals, k)[:3]
            assert len(bars) == k + 1 or seen(bars, signals, k)[3] == seen(run.bars, run.signals, k)[3]


# ---------- traps ----------

def test_every_key_has_a_trade_worked_out_by_hand():
    given = {key for name in CASES if (plan := read(name).signals.plan) for key in KNOWN if getattr(plan, key) is not None}
    assert given == set(KNOWN)


def play(name, costs=None, sizing=SIZINGS[0], bars=None, signals=None, **plan):
    """The trades of a case of the oracle under another plan."""
    case = read(name)
    return simulate(bars or case.bars, replace(signals or case.signals, plan=Plan(**plan)), costs or case.costs, sizing)


def ends(result):
    return [(t.entry_bar, t.exit_bar, t.reason, round(t.exit, 6)) for t in result.trades]


@pytest.mark.parametrize("trail, end", [
    ([1, 15, nan, 15, 15], (4, "moved", 1.1015)),       # the best close still counts at the next bar where the distance is known
    ([1, 15, nan, nan, nan], (4, "end", 1.1022)), ([1, 15, 0, -3, 15], (4, "end", 1.1022)),
    ([1, 15, 30, 5, 5], (4, "gap", 1.1020))])           # 1.1030 - 0.0005 lies past the close of 1.1020, and past the next open
def test_a_trailing_distance_that_is_unknown_or_shrinks(trail, end):
    """Case 20a with other distances, in pips."""
    assert ends(play("20a", trail=np.array(trail) * 0.0001)) == [(1, *end)]


def test_a_stop_past_the_price_waits_for_a_better_open():
    """As above, but bar 4 opens at 1.1027, above the stop of 1.1025. It is hit later in that bar."""
    case = read("20a")
    bars = replace(case.bars, open=np.array([1.0990, 1.1000, 1.1010, 1.1030, 1.1027]), high=case.bars.high + 0.0004)
    assert ends(play("20a", bars=bars, trail=np.array([1, 15, 30, 5, 5]) * 0.0001)) == [(1, 4, "moved", 1.1025)]


@pytest.mark.parametrize("wait, entries", [(0, [1, 2]), (1, [1, 3]), (2, [1, 4]), (3, [1])])
def test_an_exit_at_an_open_leaves_that_bar_without_an_entry(wait, entries):
    """Case 27 leaves by its rule at the open of bar 2, and wants to enter in bars 2, 3 and 4."""
    assert [t.entry_bar for t in play("27", wait_after_exit=wait).trades] == entries


def test_a_day_and_a_week_begin_at_17_in_new_york_on_any_clock():
    case = read("28")
    other = replace(case.bars, time=case.bars.time + 5 * 3600)                  # midnight falls into another bar
    one, same = (ends(play("28", bars=bars, once_per="day")) for bars in (case.bars, other))
    assert one == same and len(one) == 2
    assert [t.entry_bar for t in play("28", once_per="week").trades] == [1]
    assert [t.entry_bar for t in play("24", max_bars=1, once_per="week").trades] == [1, 4]     # Friday, then Sunday 22:00 UTC


def test_a_reversal_that_a_limit_forbids_only_closes():
    result = play("29b", opposite="reverse", once_per="day")
    assert ends(result) == [(1, 2, "opposite", 1.1012)] and result.skipped == {"already an entry this day": 1}


@pytest.mark.parametrize("opposite", ["ignore", "close", "reverse", "reduce"])
def test_signals_for_both_sides_mean_nothing_while_a_trade_is_open(opposite):
    signals = read("29a").signals
    result = play("29a", signals=replace(signals, long=signals.long | signals.short), opposite=opposite)
    assert ends(result) == [(1, 3, "end", 1.0999)] and result.skipped == {}


def hourly(*rows, distance=0.0020):
    """(bars, signals) of a few hours: (open, high, low, close, long signal or not, stop distance), and a target far away."""
    opens, high, low, close, long, stop = zip(*[(*row, distance)[:6] for row in rows])
    utc, no = MONDAY + 3600 * np.arange(len(rows)), np.zeros(len(rows), bool)
    return Bars(utc, utc, *map(np.array, (opens, high, low, close)), no * 1.0, no * nan, 3600), Signals(
        np.array(long, bool), no, no, no, np.array(stop), np.full(len(rows), nan))


def test_a_loss_is_measured_from_the_last_entry_even_if_that_trade_is_gone():
    """The second trade enters at 1.0990 and is stopped at 1.0982. The close of 1.0983 is 17 pips below the first entry, but
    only 7 below the last one; that of 1.0980 is 10 below it."""
    bars, signals = hourly((1.1, 1.1, 1.1, 1.1, 1, .01), (1.1, 1.1, 1.099, 1.099, 0, .0008),
                           (1.099, 1.099, 1.0982, 1.0983, 0, .01), (1.0983, 1.0984, 1.0980, 1.0980, 0, .01),
                           (1.0980, 1.0985, 1.0980, 1.0985, 0, .01))
    result = simulate(bars, replace(signals, plan=Plan(add="loss", add_step=np.full(5, .001), max_trades=5)), FREE, SIZINGS[0])
    assert sorted(ends(result)) == [(1, 4, "end", 1.0985), (2, 2, "stop", 1.0982), (4, 4, "end", 1.0985)]


def test_an_account_below_zero_opens_nothing_but_lets_open_trades_go_on():
    """200% at risk over 5 cents are 400,000 units. 3 cents down the account is 2,000 below zero, so nothing is added. Back at the
    entry it is whole again, and the next signal counts."""
    bars, signals = hourly((1.1, 1.1, 1.1, 1.1, 1, .05), (1.1, 1.1, 1.07, 1.07, 1, .05), (1.07, 1.1, 1.07, 1.1, 1, .05),
                           (1.1, 1.1, 1.1, 1.1, 0))
    for plan in (Plan(add="signal", max_trades=3), Plan(add="loss", add_step=np.full(4, .02), max_trades=3)):
        result = simulate(bars, replace(signals, plan=plan), FREE, Sizing(risk=2.0, max_leverage=100))
        assert result.equity[1] == pytest.approx(-2000) and result.skipped == {}
        assert ends(result) == [(1, 3, "end", 1.1)] + [(3, 3, "end", 1.1)] * (plan.add == "signal")


def test_a_friday_ends_with_saturday_even_if_the_market_is_open():
    """Hourly bars from Friday 18:00 to Sunday 03:00 with a signal at every close, on a clock without weekends."""
    bars, signals = hourly(*[(1.1, 1.1, 1.1, 1.1, 1)] * 34)
    bars = replace(bars, time=bars.time + 4 * DAY + 18 * 3600)
    result = simulate(bars, replace(signals, plan=Plan(exit_friday=20)), FREE, SIZINGS[0])
    assert ends(result) == [(1, 2, "time", 1.1), (30, 33, "end", 1.1)]          # in at 19:00, out at 20:00, in on Sunday at 00:00
    assert result.skipped == {"in the hours when trades are closed": 28}


def test_the_oldest_of_those_that_stay_is_reduced():
    """Case 30c, but the first trade leaves by time at the same open. The signal then closes the second."""
    assert ends(play("30c", opposite="reduce", add="signal", max_trades=2, max_bars=2)) == [
        (1, 3, "time", 1.1026), (2, 3, "opposite", 1.1026)]


@pytest.mark.parametrize("nets, times", [([], 1), ([-1], 2), ([5, -1, -1], 3), ([-1] * 2000, 3), ([-1, 5], 1), ([-1, -1, 0], 1)])
def test_only_losses_in_a_row_raise_the_risk(nets, times):
    """A result of exactly zero is no loss and ends the row."""
    assert multiple([SimpleNamespace(net=net) for net in nets], Plan(after_loss=2, after_loss_most=3)) == times


def test_twice_the_costs_take_the_same_trades():
    case = read("25")
    once, twice = (play("25", costs=costs, max_spread=2) for costs in (case.costs, case.costs.times(2)))
    assert [t.entry_bar for t in once.trades] == [t.entry_bar for t in twice.trades] == [3] and once.skipped == twice.skipped
    assert twice.trades[0].spread == pytest.approx(2 * once.trades[0].spread)


def test_the_result_in_r_belongs_to_the_first_stop():
    trade, = play("20a", trail=np.full(5, .0015)).trades
    assert (trade.stop, trade.risk, trade.r) == pytest.approx((1.0981, 100, 0.7))
    assert (trade.mae, trade.mfe) == pytest.approx((-0.45, 1.75))               # 1.0992 and 1.1036 against 1.1001


# ---------- in a strategy ----------

ALL = dict(trail='"atr(14) * wide"', break_even=1, max_bars="bars", exit_hours="[21, end]", exit_friday=20, max_spread=1.5,
           wait_after_exit=4, wait_after_entry='"bars / 8"', once_per="Day", opposite="close", add="loss", add_step='"atr(14)"',
           max_trades=3, after_loss=2, after_loss_most=4)
PARAMS = below(wide="[2, 3, 1]", bars="[24, 48, 24]", end=23)


def test_every_line_below_manage():
    strategy = load(entry_short="close < lowest(20)", manage=below(**ALL), params=PARAMS)
    assert len(strategy.grid()) == 4 and strategy.warmup() == 84
    given = strategy.signals(BARS, {"wide": 3, "bars": 48, "end": 23})
    plan, atr = vars(given.plan), given.stop / 1.5
    assert plan.pop("trail")[84:] == pytest.approx(atr[84:] * 3) and plan.pop("add_step")[84:] == pytest.approx(atr[84:])
    assert plan == dict(break_even=1, max_bars=48, exit_hours=(21, 23), exit_friday=20, max_spread=1.5, wait_after_exit=4,
                        wait_after_entry=6, once_per="day", opposite="close", add="loss", max_trades=3, after_loss=2,
                        after_loss_most=4, enter=None)
    assert [type(plan[key]) for key in ("max_bars", "wait_after_entry", "after_loss")] == [int, int, float]
    assert strategy.signals(BARS, {"wide": 2, "bars": 24, "end": 23}).plan.max_bars == 24
    assert simulate(BARS, given, FULL, Sizing()).trades


def test_without_manage_there_is_no_plan():
    assert load().signals(BARS, {}).plan is load(manage="").signals(BARS, {}).plan is None


def test_what_the_editor_is_told():
    """Every key is described, its first value is accepted, and all of it can be sent as JSON."""
    assert {one["key"] for one in KEYS} == set(vars(Plan())) - {"enter"} and json.loads(json.dumps(KEYS)) == KEYS
    together = {"add": {"max_trades": 3}, "add_step": {"add": "loss", "max_trades": 3}, "max_trades": {"add": "signal"},
                "after_loss": {"after_loss_most": 4}, "after_loss_most": {"after_loss": 2}}
    for one in KEYS:
        assert set(one) - {"choices", "low", "high"} == {"key", "says", "kind", "default"} and one["says"].endswith(".")
        assert one["kind"] in ("distance", "number", "whole", "hours", "choice")
        assert ("choices" in one) == (one["kind"] == "choice")
        lines = together.get(one["key"], {}) | {one["key"]: one["default"]}
        assert load(entry_short="close < lowest(20)", manage=below(**lines)).signals(BARS, {}).plan


@pytest.mark.parametrize("lines, message", [
    (dict(max_bars=0), "line 5, manage max_bars: This must be a whole number from 1 to 10000, not 0."),
    (dict(max_bars=2.5), "line 5, manage max_bars: This must be a whole number from 1 to 10000, not 2.5."),
    (dict(max_bars='"x - 1"'), "line 5, manage max_bars: This must be a whole number from 1 to 10000, not 0."),
    (dict(max_bars='"1 / (x - 1)"'), "line 5, manage max_bars: This must be a whole number from 1 to 10000, not nan."),
    (dict(break_even='"atr(14)"'), 'line 5, manage break_even: Only numbers and parameters can be used here, not "atr".'),
    (dict(trail='"close > open"'),
     'line 5, manage trail: "close > open" is a condition, but a number is needed here, for example atr(14) * 1.5.'),
    (dict(trail=""), "line 5, manage trail: This is empty."), (dict(opposite=""), "line 5, manage opposite: This is empty."),
    (dict(exit_hours=21), "line 5, manage exit_hours: Two hours belong here, [from, to], for example [21, 23]."),
    (dict(exit_hours="[21, 25]"), "line 5, manage exit_hours: This must be a whole number from 0 to 24, not 25."),
    (dict(exit_hours="[0, 24]"),
     "line 5, manage exit_hours: These two hours are the same. Write from and to, for example [21, 23]."),
    (dict(exit_friday=24), "line 5, manage exit_friday: This must be a whole number from 0 to 23, not 24."),
    (dict(max_spread=0), "line 5, manage max_spread: This must be a number from 0.1 to 1000, not 0."),
    (dict(once_per="month"), 'line 5, manage once_per: This must be day or week, not "month".'),
    (dict(opposite="flip"), 'line 5, manage opposite: This must be ignore, close, reverse or reduce, not "flip".'),
    (dict(max_trades=3),
     "line 5, manage max_trades: Nothing adds a second trade. Write add: signal or add: loss, or delete this."),
    (dict(add="signal"),
     "line 5, manage add: This adds nothing as long as only one trade may be open. Write max_trades: 2 or more."),
    (dict(add="loss", max_trades=2), "line 5, manage add: add: loss needs the distance to the last entry. Write, for example, "
                                     'add_step: "atr(14)".'),
    (dict(add="signal", max_trades=2, add_step='"atr(14)"'),
     "line 7, manage add_step: Only add: loss uses this. Write that, or delete this."),
    (dict(after_loss=2), "line 5, manage after_loss: Without a limit the risk grows until the account is gone. Write, for "
                         "example, after_loss_most: 4."),
    (dict(after_loss_most=2), "line 5, manage after_loss_most: This limits after_loss, which is not there. Write, for example, "
                              "after_loss: 2, or delete this."),
    (dict(opposite="reverse", wait_after_exit=3),
     "line 6, manage wait_after_exit: opposite: reverse enters at the open where it leaves, and this forbids that. Write "
     "opposite: close, or delete this."),
    (dict(trial=2), 'line 5, manage trial: I don\'t know "trial". Did you mean trail?')])
def test_what_is_wrong_below_manage(lines, message):
    params = below(x="[1, 2, 1]") if "x" in str(lines.get("max_bars")) else None
    assert said(idea(manage=below(**lines), entry_short="close < lowest(20)", params=params)) == f"my.yaml, {message}"


def test_a_key_at_the_wrong_place():
    for line in ("trail: 0.002", "exit_hours: [21, 23]"):
        word = line.split(":")[0]
        assert said(idea() + line) == (
            f'my.yaml, line 4, {word}: I don\'t know "{word}". Use {word} below manage, with two spaces in front.')
    assert said(idea(manage="trail")) == (
        "my.yaml, line 4, manage: The values belong on lines of their own below this one, with two spaces in front.")


@pytest.mark.parametrize("lines, closes", [
    (dict(trail="0.002"), True), (dict(max_bars=9), True), (dict(exit_hours="[21, 23]"), True), (dict(exit_friday=20), True),
    (dict(opposite="close"), True), (dict(break_even=1), False), (dict(opposite="ignore"), False), (dict(max_spread=2), False)])
def test_a_strategy_may_live_without_a_target_if_something_else_closes_its_trades(lines, closes):
    text = idea(target_r=None, entry_short="close < lowest(20)", manage=below(**lines))
    if closes:
        assert load_yaml(text)
    else:
        assert said(text) == "\n".join(
            f"my.yaml, line {line}, entry_{side}: Nothing closes a winning {side} trade. Add target_r: 2 or an exit_{side} rule."
            for line, side in ((1, "long"), (3, "short")))


def test_a_signal_for_the_other_side_needs_another_side():
    assert said(idea(manage=below(opposite="close"))) == (
        "my.yaml, line 5, manage opposite: There is only one entry rule, so a signal for the other side never comes. Add the "
        "other rule or delete this.")


def test_nothing_is_added_where_the_target_is_unknown():
    """To the engine an unknown target is none. A strategy with a target would then hold that trade for ever."""
    strategy = load(target_r=None, target="0.02 / (volume - 100)", manage=below(add="loss", add_step="0.001", max_trades=2))
    volume = np.where(np.arange(len(BARS)) % 2, 100.0, 300.0)
    plan = strategy.signals(replace(BARS, volume=volume), {}).plan
    assert np.array_equal(np.isnan(plan.add_step[84:]), volume[84:] == 100)


def test_kronos_below_manage_is_asked_about_every_bar_it_is_needed_for():
    """The dry pass must find the same bars as the real one: a stop that follows, and the stop of a trade that is added without a
    signal, can be needed at any bar."""
    ready = np.arange(len(BARS)) >= 99
    follows = load(manage=below(trail='"kronos_width(12) * close"'))
    adds = load(entry_long='"close > highest(20) and kronos_return(6) > 0"', stop='"kronos_width(6) * close"',
                manage=below(add="loss", add_step="0.001", max_trades=2))
    for strategy, h in ((follows, 12), (adds, 6)):
        oracle, wanted = StandIn(BARS), strategy.wanted(BARS, {})
        assert strategy.uses_kronos and strategy.warmup() == 99 and [*wanted] == [h] and np.array_equal(wanted[h], ready)
        given = strategy.signals(BARS, {}, oracle)
        assert not (oracle.asked[h] & ~wanted[h]).any()
        assert not np.isnan((given.plan.trail if h == 12 else given.stop)[ready]).any()
    assert follows.without_kronos() is None and adds.without_kronos() is None


def test_the_plan_stays_without_the_kronos_conditions():
    strategy = load(entry_long='"close > highest(20) and kronos_return(6) > 0"', target_r=None,
                    manage=below(max_bars="n", trail="0.002"), params=below(n="[5, 10, 5]"))
    plain = strategy.without_kronos()
    assert plain.grid() == [{"n": 5}, {"n": 10}] and plain.signals(BARS, {"n": 5}).plan.max_bars == 5


def python(tmp_path, plan):
    """A Python strategy that ends with this plan."""
    file = tmp_path / "idea.py"
    file.write_text(f"""\
import numpy as np
from terminal.engine import Signals
from terminal.manage import Plan
from terminal.strategy import Strategy


class Idea(Strategy):
    def warmup(self):
        return 20

    def decide(self, bars, params, kronos):
        up, no = bars.close > bars.open, np.zeros(len(bars), bool)
        return Signals(up, no, no, no, np.full(len(bars), 0.002), np.nan, {plan})
""")
    return load_python(file)


def test_a_plan_of_a_python_strategy(tmp_path):
    fair, spans = python(tmp_path, "Plan(trail=bars.high - bars.low, max_bars=9)"), BARS.high - BARS.low
    plan = fair.signals(BARS, {}).plan
    assert np.isnan(plan.trail[:20]).all() and plan.trail[20:].tolist() == spans[20:].tolist() and plan.max_bars == 9
    check_lookahead(fair, BARS, {})


@pytest.mark.parametrize("plan, message", [
    ("{'max_bars': 9}", "This must be a Plan of terminal/manage.py"), ("Plan(max_bars=0)", "whole number from 1 to 10000, not 0"),
    ("Plan(trail=bars.close)", "manage trail: This must be a distance, not a price."),
    ("Plan(trail=bars.close[1:])", "manage trail: decide() must give one number per bar here."),
    ("Plan(trail=np.append(abs(np.diff(bars.close)), 1) + 1e-6)", "manage trail: This looks into the future"),
    ("Plan(max_bars=1 + int(bars.close[-1] * 1e5) % 50)", "manage max_bars: This looks into the future"),
    ("Plan(max_bars=9) if bars.close[-1] > bars.close[-9] else None", "manage max_bars: This looks into the future")])
def test_a_plan_that_a_python_strategy_may_not_give(tmp_path, plan, message):
    with pytest.raises(StrategyError, match=re.escape(message)):
        check_lookahead(python(tmp_path, plan), BARS, {})


# ---------- what else trades signals ----------

def test_random_entries_are_closed_like_the_others_and_never_added():
    long, short, both = (np.isin(np.arange(9), at) for at in ((1, 4), (3, 4), (4,)))
    no, step = np.zeros(9, bool), np.full(9, .001)
    signals = Signals(long, short, no, no, step, step)
    closing = dict(trail=step, break_even=1, max_bars=5, exit_hours=(21, 23), exit_friday=20)
    everything = Plan(**closing, max_spread=1, wait_after_exit=1, wait_after_entry=1, once_per="day", opposite="close",
                      add="loss", add_step=step, max_trades=3, after_loss=2, after_loss_most=3)
    leave_long, leave_short, plan = ways_out(replace(signals, plan=everything))
    assert {key: value for key, value in vars(plan).items() if value is not None} == closing
    assert np.array_equal(leave_long, short & ~both) and np.array_equal(leave_short, long & ~both)
    assert ways_out(replace(signals, plan=Plan(opposite="ignore", once_per="day")))[2] is None
    assert ways_out(signals) == (signals.exit_long, signals.exit_short, None)


def test_a_study_of_a_strategy_that_manages_its_trades(store, quick):
    """Everything a run result holds, with trades that overlap. Random entries and the possible futures work with them too."""
    bars = market(2, edge=0.6)
    strategy = load(entry_long="volume > 0.97", entry_short="volume < 0.03", params=below(m="[1, 2, 1]"), manage=below(
        trail='"atr(14) * 4"', max_bars=72, add="signal", max_trades="m * 2", opposite="reverse"))
    result = validate.study(bars, strategy, COSTS, Sizing(), None, store)
    check_contract(result)
    trades, reasons = result["trades"], {t["reason"] for t in result["trades"]}
    assert len(trades) > 100 and {"moved", "opposite"} <= reasons
    assert any(a["exit_time"] > b["entry_time"] for a, b in itertools.pairwise(sorted(trades, key=lambda t: t["entry_time"])))
    assert [t["exit_time"] for t in trades] == sorted(t["exit_time"] for t in trades)
    assert result["figures"]["net"]["money"] == pytest.approx(sum(t["net"] for t in trades))
    assert 0 < result["counts"]["in_market"] < 1
    assert result["baselines"]["random"]["runs"] == 200 and "drawn together" in result["monte_carlo"]["note"]


def test_trades_that_were_open_together_are_drawn_together():
    """Three trades at a time win or lose as one, so the falls are deeper than those of the same trades one after another."""
    def drawn(hold, per_year=100):
        results = [r for won in [1, 0] * 60 for r in [1.5 if won else -1.0] * 3]
        begins = [n // 3 * 40 + n % 3 * 10 for n in range(360)]
        return validate.futures([SimpleNamespace(r=r, net=r * 100, balance=10_000, risk=100, entry_bar=j, exit_bar=j + hold)
                                 for r, j in zip(results, begins)], per_year, 0, lambda *_: None)
    together, apart = drawn(11), drawn(10)              # a trade may begin at the open at which another one leaves
    assert together["trades"] == apart["trades"] == 360 and "drawn together" not in apart["note"]
    assert together["drawdown"]["50"] > 1.3 * apart["drawdown"]["50"]
    assert together["year_drawdown_r"]["95"] > 1.3 * apart["year_drawdown_r"]["95"]
    assert drawn(11, per_year=3)["year_drawdown_r"]["99"] == 3                  # one group a year, and it loses 3 R at most
    assert drawn(21) is None                            # never without a trade: one long group says nothing about luck


class Managed(Told):
    """The stand-in of the paper tests, with a plan."""
    def __init__(self, plan, **bars):
        super().__init__(**bars)
        self.given = plan

    def signals(self, bars, params, kronos):
        every = np.full(len(bars), 0.0010)
        return replace(super().signals(bars, params, kronos),
                       plan=Plan(**self.given | ({"add_step": every} if self.given.get("add") == "loss" else {})))


def test_the_limit_on_paper_forbids_entries_and_changes_no_trade_that_was_open():
    """Three trades, opened with bars 101, 102 and 103, are all stopped in bar 103. The second loss is beyond the limit. The
    third was open by then and stays in the record, and the signal of bar 103 is the first one that is not traded."""
    session, strategy = paper.start(NEW, before(100)), Managed({"add": "signal", "max_trades": 3}, long=(100, 101, 102, 103, 110))
    result = on_paper(session, flat(down=(103,)), strategy, {"95": 0.5, "99": 1.5})
    assert signalled(result) == [100, 101, 102] and result["state"] == "limit"
    assert [(event["kind"], round(event["fall"], 6)) for event in result["events"]] == [("alert", 1), ("limit", 2)]


def test_after_the_limit_nothing_is_added_and_signals_for_the_other_side_still_close():
    """Bought at 1.1001 and, 10 pips lower, at 1.0991. Bar 104 falls to 1.0980: the first trade is stopped, which is the limit,
    and the second goes on. No loss adds a third, although bar 106 closes 15 pips lower, but a short signal closes the second."""
    bars = flat(prices=dict.fromkeys(range(102, 110), 1.0990) | {106: 1.0976})
    bars = replace(bars, low=np.where(np.arange(len(bars)) == 104, 1.0980, bars.low))
    plan = {"add": "loss", "max_trades": 4, "opposite": "close"}
    find = lambda limits: on_paper(paper.start(NEW, before(100)), bars, Managed(plan, long=(100,), short=(108,)), limits)
    free, held = find(NEVER), find({"95": 0.4, "99": 0.6})
    assert [(t["reason"], round(t["exit"], 4)) for t in held["trades"]] == [("stop", 1.0981), ("opposite", 1.0990)]
    assert signalled(held) == [100, 102] and signalled(free)[:3] == [100, 102, 106] and held["state"] == "limit"


def test_a_stop_and_a_restart_on_paper_keep_the_limits_of_the_plan():
    """One entry a day: pressing Stop and Start again within a day does not allow a second one, in the trades and in the fall."""
    session = paper.start(paper.stop(paper.start(NEW, before(100)), before(103)), before(104))
    result = on_paper(session, flat(down=(106,)), Managed({"once_per": "day"}, long=(100, 105)), {"95": 0.5, "99": 1.5})
    assert signalled(result) == [100] and [t["reason"] for t in result["trades"]] == ["hand"]
    assert (result["fall"], result["events"]) == (0, [])


# ---------- speed ----------

def test_fast_enough_for_a_search():
    """Five years of half hours, about 550 trades that hold for 20 bars on average: 11 ms on an M5."""
    rng, n = np.random.default_rng(1), 62_000
    close = 1.1 * np.exp(np.cumsum(rng.normal(0, 5e-4, n)))
    opens, wish, no, utc = np.r_[1.1, close[:-1]], rng.random(n), np.zeros(n, bool), MONDAY + np.arange(n) * HALF_HOUR
    high, low = np.maximum(opens, close) + 2e-4, np.minimum(opens, close) - 2e-4
    bars = Bars(utc, utc, opens, high, low, close, np.zeros(n), np.full(n, 6e-5), HALF_HOUR)
    signals = Signals(wish < 0.0055, wish > 0.9945, no, no, np.full(n, 0.0020), np.full(n, 0.0040),
                      Plan(trail=np.full(n, 0.0020), break_even=1))
    spent = []
    for _ in range(5):
        began = time.perf_counter()
        trades = simulate(bars, signals, FULL, Sizing()).trades
        spent.append(time.perf_counter() - began)
    assert 500 < len(trades) < 600 and min(spent) < 0.1
