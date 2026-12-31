"""Paper trading: what counts and what does not, worked out by hand, and that nothing recorded ever changes."""
import ast, re, threading
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
import torch

from terminal import paper, signals
from terminal.data import FIELDS, PRICES, Bars, trading_days
from terminal.engine import Costs, Signals, Sizing
from terminal.signals import Kronos, KronosSettings
from terminal.strategy import load_python

ROOT = Path(__file__).resolve().parent.parent
HOUR, DAY = 3600, 86400
MONDAY = 1_767_571_200                                  # 2026-01-05 00:00 UTC
COSTS = Costs(pip=0.0001, spread=1.0, slippage=0.0, commission=0.0, lot=100_000, funding_long=0.0, funding_short=0.0)
NEVER = {"95": 90.0, "99": 99.0}                        # limits that nothing here reaches
NEW = {"id": "run", "periods": [], "files": [], "result": None}


# Every trade below risks 20 pips for 40. A long buys at the ask, 1.1001, so its stop is at 1.0981 and its target at 1.1041; it
# loses 1 R or wins 2 R. With 1% of 10,000 at risk it holds 50,000 units, and a pip is worth 5.00.

class Told:
    """Stands in for a strategy: signals at the close of the bars it is told, and never knows how many follow."""
    uses_kronos = False

    def __init__(self, long=(), short=(), leave=()):
        self.long, self.short, self.leave = long, short, leave

    def signals(self, bars, params, kronos):
        at = lambda rows: np.isin(np.arange(len(bars)), list(rows))
        every = np.ones(len(bars))
        return Signals(at(self.long), at(self.short), at(self.leave), at(self.leave), every * 0.0020, every * 0.0040)


def market(n=160, down=(), up=(), prices=None):
    """Hourly bars that stand at 1.1000. `down` and `up` are bars that reach every stop or target of a long on their way, and
    `prices` gives single bars another open and close. The clock of the file is two hours ahead of UTC."""
    utc, flat = MONDAY + HOUR * np.arange(n), np.full(n, 1.1)
    for i, price in (prices or {}).items():
        flat[i:i + 1] = price
    high, low = flat.copy(), flat.copy()
    for i in down:
        low[i:i + 1] = 1.0970
    for i in up:
        high[i:i + 1] = 1.1050
    return Bars(utc + 2 * HOUR, utc, flat, high, low, flat, np.full(n, 100.0), np.full(n, np.nan), HOUR, "TEST")


def before(i):
    """A moment half an hour before bar `i` opens."""
    return MONDAY + HOUR * i - HOUR // 2


def replay(session, bars, strategy, limits=NEVER, costs=COSTS):
    return paper.replay(session, bars, strategy, None, costs, Sizing(), 10_000.0, {}, limits)


def signalled(result):
    """The bars whose close decided the closed trades."""
    return [(t["signal"] - 2 * HOUR - MONDAY) // HOUR for t in result["trades"]]


# ---------- Start and Stop ----------

def test_only_bars_that_open_after_the_start_count():
    """Signals at bars 98, 99 and 100, and every trade would lose in its first bar. Start is pressed while bar 99 is still going
    on, so bar 100 is the first that counts, and what it decides opens with bar 101."""
    result = replay(paper.start(NEW, before(100)), market(down=(99, 100, 101)), Told(long=(98, 99, 100)))
    assert signalled(result) == [100]
    trade, net = result["trades"][0], result["figures"]["net"]
    assert trade["entry_time"] == MONDAY + 2 * HOUR + 101 * HOUR
    assert (trade["entry"], trade["stop"], trade["target"]) == pytest.approx((1.1001, 1.0981, 1.1041))
    assert (trade["r"], trade["net"], trade["reason"]) == (pytest.approx(-1), pytest.approx(-100), "stop")
    assert (net["trades"], net["total_r"], net["money"]) == (1, pytest.approx(-1), pytest.approx(-100))
    assert result["state"] == "running" and result["fall"] == pytest.approx(1)


def test_a_bar_that_opens_at_the_very_moment_of_the_start_counts():
    assert signalled(replay(paper.start(NEW, MONDAY + 100 * HOUR), market(down=(100, 101)), Told(long=(99, 100)))) == [100]


def test_before_the_first_bar_there_is_nothing_to_say():
    result = replay(paper.start(NEW, before(160)), market(), Told(long=range(160)))
    assert (result["state"], result["figures"], result["trades"], result["open"]) == ("waiting", None, [], [])
    assert result["ended"] == MONDAY + 160 * HOUR


def test_a_stop_closes_the_open_trade_at_the_next_price():
    """Bought at 1.1001 with bar 101. Stop is pressed while bar 105 is going on, and bar 106 opens at 1.1010: 9 pips, 0.45 R,
    45.00. What bar 105 decides at its close comes after the Stop and is not traded."""
    session = paper.stop(paper.start(NEW, before(100)), before(106))
    result = replay(session, market(prices={106: 1.1010}), Told(long=(100, 105, 110)))
    trade, = result["trades"]
    assert (trade["exit"], trade["net"], trade["r"], trade["reason"]) == (
        pytest.approx(1.1010), pytest.approx(45), pytest.approx(0.45), "hand")
    assert trade["exit_time"] == MONDAY + 2 * HOUR + 106 * HOUR
    assert (result["state"], result["open"], result["curve"]["net"][-1]) == ("stopped", [], pytest.approx(10_045))


def test_a_trade_that_was_open_at_the_stop_waits_for_its_price():
    session, strategy = paper.stop(paper.start(NEW, before(100)), before(106)), Told(long=(100,))
    known = market(prices={106: 1.1010})
    waiting = replay(session, known.cut(104), strategy)
    assert (waiting["state"], waiting["trades"], [t["reason"] for t in waiting["open"]]) == ("stopped", [], ["end"])
    assert replay(session, known.cut(106), strategy)["open"] and not replay(session, known.cut(107), strategy)["open"]


def test_bars_that_opened_before_the_stop_count_however_late_they_come():
    """Nobody can see a loss coming in the news and press Stop before the price file with it is loaded."""
    session = paper.stop(paper.start(NEW, before(100)), before(106))
    result = replay(session, market(down=(103,)), Told(long=(100, 104)))
    assert [(t["reason"], round(t["r"], 6)) for t in result["trades"]] == [("stop", -1), ("hand", -0.05)]


def test_the_trade_that_a_stop_closes_counts_in_the_fall():
    """Nothing moved, so closing it cost the spread of 1 pip, 0.05 R."""
    result = replay(paper.stop(paper.start(NEW, before(100)), before(106)), market(), Told(long=(100,)), {"95": 0.04, "99": 1.0})
    assert result["fall"] == pytest.approx(0.05)
    assert result["events"] == [{"at": MONDAY + 106 * HOUR, "kind": "alert", "fall": result["fall"]}]


def test_the_exit_rule_of_the_strategy_is_not_taken_for_the_person():
    session = paper.stop(paper.start(NEW, before(100)), before(106))
    assert [t["reason"] for t in replay(session, market(), Told(long=(100,), leave=(103,)))["trades"]] == ["signal"]
    assert [t["reason"] for t in replay(session, market(), Told(long=(100,), leave=(105,)))["trades"]] == ["signal"]


def test_after_a_restart_trading_goes_on_with_the_same_account():
    """Lost 1% before the Stop, wins 2 R after the restart: 9,900 and then 1% of it twice over, 198."""
    session = paper.start(paper.stop(paper.start(NEW, before(100)), before(110)), before(120))
    result = replay(session, market(down=(101,), up=(121,)), Told(long=(100, 109, 115, 119, 120)))
    assert signalled(result) == [100, 120]
    assert (result["state"], result["fall"]) == ("running", 0)
    assert result["figures"]["net"]["money"] == pytest.approx(-100 + 198)


def test_a_stop_and_a_restart_before_the_next_price_still_close_the_trade():
    session = paper.start(paper.stop(paper.start(NEW, before(100)), before(106) + 60), before(106) + 120)
    waiting, later = (replay(session, market(n, down=(107,)), Told(long=(100, 105, 106))) for n in (106, 120))
    assert waiting["state"] == "waiting" and waiting["open"]
    assert [(t["reason"], round(t["r"], 6)) for t in later["trades"]] == [("hand", -0.05), ("stop", -1)]
    assert signalled(later) == [100, 106]


def test_pressing_stop_twice_changes_nothing():
    once = paper.stop(paper.start(NEW, before(100)), before(106))
    assert paper.stop(once, before(120)) == once


# ---------- the alert and the limit ----------

LOSSES = {"long": range(100, 160, 2)}                   # buys with every second bar, and `down` decides which of them lose
LIMITS = {"95": 2.5, "99": 3.5}


def test_the_alert_and_then_the_automatic_stop():
    """Losses of 1 R each: the third makes 3 R, beyond 2.5, and the fourth 4 R, beyond 3.5. The fifth signal is not traded.
    1% of what is left is lost four times: 10,000 * 0.99^4 = 9,605.96."""
    session, all_lose = paper.start(NEW, before(100)), market(down=range(101, 160, 2))
    at = lambda n: replay(session, all_lose.cut(n), Told(**LOSSES), LIMITS)
    assert [at(n)["state"] for n in (102, 105, 106, 107, 108, 160)] == ["running"] * 2 + ["alert"] * 2 + ["limit"] * 2
    result = at(160)
    assert signalled(result) == [100, 102, 104, 106]
    assert result["events"] == [{"at": MONDAY + 105 * HOUR, "kind": "alert", "fall": pytest.approx(3)},
                                {"at": MONDAY + 107 * HOUR, "kind": "limit", "fall": pytest.approx(4)}]
    assert result["fall"] == pytest.approx(4) and result["curve"]["net"][-1] == pytest.approx(9605.9601)


def test_nothing_trades_after_the_limit_until_the_person_starts_again():
    """The fall counts from zero after the restart, so it takes four more losses to reach the limit again."""
    stopped, all_lose = paper.start(NEW, before(100)), market(down=range(101, 160, 2))
    session = paper.start(stopped, before(120))
    assert session["periods"] == [{"from": before(100), "to": before(120)}, {"from": before(120), "to": None}]
    result = replay(session, all_lose.cut(126), Told(**LOSSES), LIMITS)
    assert signalled(result) == [100, 102, 104, 106, 120, 122, 124]
    assert (result["state"], result["fall"]) == ("alert", pytest.approx(3))
    result = replay(session, all_lose, Told(**LOSSES), LIMITS)
    assert signalled(result) == [100, 102, 104, 106, 120, 122, 124, 126] and result["state"] == "limit"
    assert [event["kind"] for event in result["events"]] == ["alert", "limit"] * 2


def test_a_fall_is_measured_from_the_highest_point():
    """Two wins make 4 R, then three losses fall 3 R below that, although the session is still 1 R up."""
    result = replay(paper.start(NEW, before(100)), market(110, up=(101, 103), down=(105, 107, 109)), Told(**LOSSES), LIMITS)
    assert (result["state"], result["fall"], result["figures"]["net"]["total_r"]) == ("alert", pytest.approx(3), pytest.approx(1))


def test_an_alert_ends_when_the_strategy_recovers_and_can_come_again():
    limits = {"95": 1.5, "99": 9.0}
    session, bars = paper.start(NEW, before(100)), market(down=(101, 103, 107, 109, 111), up=(105,))
    states = [replay(session, bars.cut(n), Told(**LOSSES), limits)["state"] for n in (104, 106, 108, 110, 112)]
    assert states == ["alert", "running", "running", "alert", "alert"]
    assert [event["at"] for event in replay(session, bars.cut(112), Told(**LOSSES), limits)["events"]] == [
        MONDAY + 103 * HOUR, MONDAY + 109 * HOUR]


def test_a_fall_that_only_reaches_a_limit_is_not_beyond_it():
    session, bars = paper.start(NEW, before(100)), market(108, down=range(101, 160, 2))
    assert replay(session, bars, Told(**LOSSES), {"95": 3.0, "99": 4.0})["state"] == "alert"
    assert replay(session, bars, Told(**LOSSES), {"95": 4.0, "99": 5.0})["state"] == "running"


def test_a_trade_the_other_way_at_the_same_open_is_stopped_too():
    """The long is closed by its rule at 1.0991, 10 pips or 0.5 R below its price, and the same close asks for a short."""
    session, bars = paper.start(NEW, before(100)), market(prices={105: 1.0991})
    strategy = Told(long=(100,), short=(104,), leave=(104, 110))
    assert signalled(replay(session, bars, strategy, {"95": 0.4, "99": 0.6})) == [100, 104]
    result = replay(session, bars, strategy, {"95": 0.3, "99": 0.4})
    assert signalled(result) == [100] and [event["kind"] for event in result["events"]] == ["limit"]


def test_the_open_trade_is_shown_and_not_counted():
    """Bought at 1.10012 with 0.2 pips of slippage. At 1.1011 it is 49.00 up and has paid 1.50 to open: 10,047.50. Closing it now
    would cost 1.00 of slippage and 1.50 more, which leaves 45.00 or 0.45 R."""
    costs = replace(COSTS, slippage=0.2, commission=3.0)
    result = replay(paper.start(NEW, before(100)), market(104, prices={103: 1.1011}), Told(long=(100,)), costs=costs)
    assert (result["open"][0]["net"], result["open"][0]["r"]) == (pytest.approx(45), pytest.approx(0.45))
    assert result["curve"]["net"][-1] == pytest.approx(10_047.5) and result["curve"]["gross"][-1] == pytest.approx(10_055)
    assert (result["trades"], result["figures"]["net"]["trades"], result["fall"]) == ([], 0, 0)


# ---------- nothing recorded ever changes ----------

def walk(n=2500, seed=4):
    """Invented hourly prices from Sunday to Friday, with everything that costs money switched on."""
    utc = MONDAY + HOUR * np.arange(2 * n)
    utc, rng = utc[(trading_days(utc) + 3) % 7 < 5][:n], np.random.default_rng(seed)
    close = 1.1 * np.exp(np.cumsum(rng.normal(0, 8e-4, n)))
    first, wick = np.r_[1.1, close[:-1]], rng.exponential(3e-4, (2, n))
    return Bars(utc + 2 * HOUR, utc, first, np.maximum(first, close) + wick[0], np.minimum(first, close) - wick[1], close,
                rng.integers(50, 900, n).astype(float), rng.uniform(5e-5, 2e-4, n), HOUR, "TEST")


REAL = Costs(pip=0.0001, spread=0.6, slippage=0.2, commission=3.0, lot=100_000, funding_long=2.0, funding_short=-0.5,
             file_spread=True)


def fade(session, bars, limits={"95": 4.0, "99": 6.0}):                                                     # noqa: B006
    strategy = load_python(ROOT / "strategies" / "bollinger_fade.py")
    return paper.replay(session, bars, strategy, None, REAL, Sizing(), 10_000.0, strategy.defaults, limits)


def test_later_bars_change_nothing_that_was_recorded():
    """The same session at many moments of its life: every closed trade, every alert and every finished day stays what it was,
    whichever way the prices go on."""
    bars, other = walk(), walk(seed=5)
    moment = lambda i: int(bars.utc[i]) - 60
    session = paper.start(paper.stop(paper.start(paper.start(NEW, moment(400)), moment(1100)), moment(1500)), moment(1600))
    end, days = fade(session, bars), trading_days(bars.utc)
    assert len(end["trades"]) > 60 and {event["kind"] for event in end["events"]} == {"alert", "limit"}
    for cut in (*range(450, 2500, 97), 2499):
        then = fade(session, bars.cut(cut))
        jump = bars.close[cut - 1] / other.close[cut - 1]
        moved = {name: np.r_[getattr(bars, name)[:cut], getattr(other, name)[cut:] * jump] for name in PRICES}
        for later in (end, fade(session, replace(bars, **moved))):
            known, over = len(then["trades"]), len(then["curve"]["day"]) - bool(days[cut - 1] == days[cut])
            assert then["trades"] == later["trades"][:known] and paper.kept(then["trades"], later["trades"])
            assert all(t["exit_time"] >= bars.time[cut - 1] for t in later["trades"][known:])
            assert then["events"] == later["events"][:len(then["events"])]
            for name, values in then["curve"].items():
                assert values[:over] == pytest.approx(later["curve"][name][:over], rel=1e-12) if name != "day" else (
                    values[:over] == later["curve"][name][:over])


def test_a_changed_past_is_noticed():
    trades = fade(paper.start(NEW, before(400)), walk())["trades"]
    assert paper.kept(trades[:5], trades) and paper.kept([], trades)
    assert not paper.kept(trades, trades[:5]) and not paper.kept(trades[1:], trades)
    assert not paper.kept([trades[0] | {"r": trades[0]["r"] + 0.001}], trades)


# ---------- price files ----------

def fed(session, bars, *files):
    """The session after these files, given as (bars, moment they were loaded)."""
    for file, now in files:
        session = paper.take(session, paper.known(session, bars), file, "new.csv", now)
    return session


def same(a, b):
    return all(np.array_equal(getattr(a, name), getattr(b, name), equal_nan=name == "spread") for name in FIELDS)


def test_bars_come_in_file_by_file_or_all_at_once():
    bars, session = walk(1000), paper.start(NEW, int(walk(1000).utc[620]))
    old, late = bars.cut(600), int(bars.utc[-1]) + HOUR
    pieces = fed(session, old, *((bars.cut(n), int(bars.utc[n - 1]) + HOUR) for n in (640, 641, 800, 1000)))
    whole = fed(session, old, (bars.part(300, None), late))
    assert [len(file["bars"]["time"]) for file in pieces["files"]] == [40, 1, 159, 200]
    assert same(paper.known(pieces, old), bars) and same(paper.known(whole, old), bars)
    assert fade(pieces, paper.known(pieces, old)) == fade(whole, paper.known(whole, old))


def test_a_file_without_newer_bars_is_nothing_to_remember():
    bars = walk(600)
    assert fed(NEW, bars, (bars, before(9000)), (bars.cut(500), before(9000)), (walk(600, seed=9), before(9000))) is NEW


def test_a_bar_that_is_not_over_waits_for_the_next_file():
    bars = walk(600)
    session = fed(NEW, bars.cut(500), (bars.cut(510), int(bars.utc[509]) + HOUR - 1))
    assert len(paper.known(session, bars.cut(500))) == 509
    assert same(paper.known(fed(session, bars.cut(500), (bars, before(9000))), bars.cut(500)), bars)


def changed(bars, rows, name="close", by=1e-5):
    values = getattr(bars, name).copy()
    values[list(rows)] += by
    return replace(bars, **{name: values})


@pytest.mark.parametrize("name", PRICES)
def test_a_few_other_prices_are_reported_and_the_old_ones_stay(name):
    bars, old = walk(600), walk(600).cut(500)
    session = fed(NEW, old, (changed(bars, (100, 200, 499), name), before(9000)))
    assert session["files"][0]["differ"] == 3 and same(paper.known(session, old), bars)


def without(bars, rows):
    keep = ~np.isin(np.arange(len(bars)), list(rows))
    return replace(bars, **{field: getattr(bars, field)[keep] for field in FIELDS})


def test_missing_bars_count_as_different():
    bars, old = walk(600), walk(600).cut(500)
    assert fed(NEW, old, (without(bars, (100, 101)), before(9000)))["files"][0]["differ"] == 2


def test_a_file_that_fills_a_hole_still_fits():
    """A file with a hole gets the advice to export it again without one. That file must not be taken for another source."""
    bars, hole = walk(700), range(520, 560)
    session = fed(NEW, walk(700).cut(500), (without(bars.cut(600), hole), before(9000)), (bars, before(9000)))
    assert [file.get("differ") for file in session["files"]] == [0, 0]
    assert same(paper.known(session, walk(700).cut(500)), without(bars, hole)), "what was traded on stays as it was"


@pytest.mark.parametrize("file, why", [
    (lambda bars: changed(bars, range(100, 106)), "6 of 499 bars"),
    (lambda bars: without(bars, range(100, 106)), "6 of 499 bars"),
    (lambda bars: walk(600, seed=9), "499 of 499 bars"),
    (lambda bars: bars.part(450, None), "49 bars in common"),
    (lambda bars: bars.part(520, None), "0 bars in common"),
    (lambda bars: replace(bars, time=bars.time + HOUR), "another clock")])
def test_a_file_that_does_not_fit_is_refused(file, why):
    bars, old = walk(600), walk(600).cut(500)
    session = fed(NEW, old, (file(bars), before(9000)))
    assert why in session["files"][0]["refused"] and same(paper.known(session, old), old)
    assert same(paper.known(fed(session, old, (bars, before(9000))), old), bars), "the right file still fits afterwards"


def test_five_other_bars_or_one_in_a_hundred_are_still_a_few():
    bars, old = walk(1200), walk(1200).cut(1101)
    allowed, too_many = (fed(NEW, old, (changed(bars, range(100, 100 + n)), before(9000)))["files"][0] for n in (11, 12))
    assert allowed["differ"] == 11 and "12 of 1,100" in too_many["refused"]


def test_the_first_bar_of_a_file_is_not_trusted():
    """Joined to a longer timeframe, it can lack the hours before the file begins."""
    bars, old = walk(600), walk(600).cut(500)
    assert fed(NEW, old, (changed(bars.part(200, None), (0,)), before(9000)))["files"][0]["differ"] == 0


def test_the_log_tells_what_happened_in_order():
    bars, start = market(160, down=range(101, 160, 2)), before(100)
    session = paper.start(NEW, start)
    session = fed(session, bars.cut(90), (market(130, down=range(101, 160, 2)), before(131)), (bars.part(140, None), before(170)))
    session = paper.stop(paper.start(session, before(172)), before(174))
    session["result"] = replay(session, paper.known(session, bars.cut(90)), Told(**LOSSES), LIMITS)
    log = paper.history(session)
    assert [(entry["at"], entry["kind"]) for entry in log] == [
        (start, "start"), (MONDAY + 105 * HOUR, "alert"), (MONDAY + 107 * HOUR, "limit"), (before(131), "prices"),
        (before(170), "refused"), (before(172), "start"), (before(174), "stop")]
    assert log[3] == {"at": before(131), "kind": "prices", "name": "new.csv", "differ": 0, "bars": 40,
                      "last": MONDAY + (129 + 2) * HOUR}


# ---------- what it must never do ----------

def test_kronos_is_only_asked_about_bars_since_the_start(monkeypatch):
    """The bar before the first one is asked about too, because a cross looks one bar back."""
    class Eager(Told):
        uses_kronos = True

        def signals(self, bars, params, kronos):
            rises = kronos.ret(6, np.ones(len(bars), bool)) > 0
            return replace(super().signals(bars, params, kronos), long=rises)

        def wanted(self, bars, params):
            return {6: np.ones(len(bars), bool)}

    asked, bars = [], walk(200)

    def predict(model, tokenizer, prices, past, future, samples, **_):
        asked.append(len(bars) - int((bars.time > past.iloc[-1].timestamp()).sum()) - 1)
        return np.full((samples, len(future), 5), 2.0)

    monkeypatch.setattr(signals, "predict_paths", predict)
    settings, model = KronosSettings(history=40, samples=10), (torch.nn.Linear(2, 1), torch.nn.Linear(1, 1))
    cache = type("Memory", (dict,), {"put": dict.__setitem__})()
    kronos = Kronos(bars, settings, cache, model, threading.Lock())
    result = paper.replay(paper.start(NEW, int(bars.utc[190])), bars, Eager(), kronos, COSTS, Sizing(), 10_000.0, {}, NEVER)
    assert asked == list(range(189, 200))
    assert result["trades"][0]["signal"] == bars.time[190] and result["trades"][0]["forecast"] == kronos.key(190, 6)


HARMLESS = {"bisect", "collections", "copy", "dataclasses", "datetime", "decimal", "difflib", "fast_kronos", "functools",
            "hashlib", "io", "itertools", "json", "math", "numbers", "numpy", "pandas", "pathlib", "platform", "re", "secrets",
            "sqlite3", "statistics", "terminal", "textwrap", "threading", "time", "torch", "traceback", "types", "typing", "yaml",
            "zoneinfo"}


def test_there_is_no_way_to_a_broker():
    """Python uses these modules only, none of them made to open a connection: a new one has to be added here by hand. The page
    talks to its own server and to nobody else."""
    for file in (ROOT / "terminal").glob("*.py"):
        for node in ast.walk(ast.parse(file.read_text())):
            names = [alias.name for alias in node.names] if isinstance(node, ast.Import) else (
                [node.module] if isinstance(node, ast.ImportFrom) else [])
            assert {name.split(".")[0] for name in names} <= HARMLESS, file.name
    page = "".join(file.read_text() for file in (ROOT / "forecast.html", *(ROOT / "js").glob("*.js")))
    assert re.findall(r"fetch\([^,)]*|WebSocket|EventSource|sendBeacon|XMLHttpRequest", page) == ["fetch('api/' + path"]
