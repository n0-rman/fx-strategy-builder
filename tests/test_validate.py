"""The verdict: what a study may look at, that luck rarely passes and a real edge does, and every number of the run result."""
import json, secrets, threading
from dataclasses import replace
from functools import partial
from itertools import product
from types import SimpleNamespace

import numpy as np
import pytest
import torch

from terminal import data, signals, validate
from terminal.data import Bars
from terminal.engine import Costs, Signals, Sizing, simulate
from terminal.signals import Kronos, KronosSettings
from terminal.store import Store
from terminal.validate import choose, futures, judge_peak, open_holdout, study, verdict, warnings

HOUR, DAY = 3600, 86400
START = 1_640_995_200                                   # 1 January 2022 UTC
COSTS = Costs(pip=0.0001, spread=0.6, slippage=0.2, commission=3.0, lot=100_000, funding_long=2.0, funding_short=-0.5)
FAKE = torch.nn.Linear(2, 1), torch.nn.Linear(1, 1)     # stands in for the model; predict_paths is replaced
FIGURES = ("trades wins losses win_rate avg_win_r avg_loss_r expectancy_r expectancy_low expectancy_high profit_factor total_r "
           "money growth max_drawdown drawdown_days recovered losing_streak streak_low streak_high sharpe sharpe_margin sortino "
           "calmar years per_year")
LEVELS = "50 75 90 95 99"
EXTRA = "daily", "until"                                # for the store, not for the page
CONTRACT = {                                            # the run result of docs/architecture.md, without what the API adds
    "": "strategy basis windows funnel figures why costs counts curve trades heatmap monte_carlo baselines stress deflated "
        "holdout breakdowns features more verdict warnings",
    "strategy": "name text uses_kronos defaults params used",
    "windows": "first_unseen months note list", "windows.list": "train test params note trades total_r expectancy_r",
    "funnel": "rule fired parts", "funnel.parts": "text true", "figures": "net gross", "figures.net": FIGURES,
    "figures.gross": FIGURES, "costs": "spread slippage commission funding total in_r", "counts": "skipped capped both in_market",
    "curve": "day net gross drawdown",
    "trades": "n side signal entry_time exit_time entry exit stop target units risk gross spread slippage commission funding net "
              "r mae mfe reason capped both bars session weekday volatility trend forecast horizon",
    "heatmap": "x y others first last cells best state note", "heatmap.x": "name values", "heatmap.y": "name values",
    "heatmap.cells": "trades score expectancy_r",
    "monte_carlo": "trades runs seed drawdown reshuffled ruin year_drawdown_r note", "monte_carlo.drawdown": LEVELS,
    "monte_carlo.reshuffled": LEVELS, "monte_carlo.ruin": "loss trades measured no_edge", "monte_carlo.year_drawdown_r": "95 99",
    "baselines": "random without_kronos buy_hold", "baselines.random": "runs better_than expectancy_r low high",
    "baselines.without_kronos": "trades expectancy_r total_r_year kept better_than",
    "baselines.buy_hold": "growth sharpe max_drawdown",
    "stress": "factor expectancy_r total_r growth trades edge_over_costs",
    "deflated": "value attempts effective luck_sharpe note", "holdout": "state first last note run",
    "breakdowns": "name chance note rows", "breakdowns.rows": "label trades win_rate expectancy_r total_r",
    "features": "name low middle high correlation chance", "verdict": "word text reasons", "verdict.reasons": "ok text"}


class Rule:
    """The strategy contract without a file: buys when the volume is very high and sells when it is very low. With `forecast`
    it also needs Kronos to agree."""
    name, text, path, risk, timeframe = "volume", 'entry_long: "volume > 1 - q"', None, 0.01, None

    def __init__(self, params=None, defaults=None, forecast=False):
        self.params = {"q": [0.01, 0.02, 0.03], "k": [1.0, 1.5, 2.0]} if params is None else params
        self.defaults = {"q": 0.02, "k": 1.5} if defaults is None else defaults
        self.uses_kronos = forecast
        self.kronos = KronosSettings(history=40, samples=10) if forecast else None

    def grid(self):
        return [dict(zip(self.params, values)) for values in product(*self.params.values())]

    def warmup(self):
        return 100

    def base(self, bars, params):
        q, ready = params.get("q", 0.02), np.arange(len(bars)) >= self.warmup()
        return ready & (bars.volume > 1 - q), ready & (bars.volume < q)

    def wanted(self, bars, params):
        long, short = self.base(bars, params)
        return {12: long | short} if self.uses_kronos else {}

    def signals(self, bars, params, kronos):
        long, short = self.base(bars, params)
        if self.uses_kronos:
            move = kronos.ret(12, long | short)
            long, short = long & (move > 0), short & (move < 0)
        average = np.convolve(bars.high - bars.low, np.ones(14) / 14, "valid")
        stop = params.get("k", 1.5) * np.r_[np.full(13, np.nan), average]
        nothing = np.zeros(len(bars), bool)
        return Signals(long, short, nothing, nothing, stop, 2 * stop)

    def parts(self, bars, params, kronos):
        rules = []
        for name, where, way in zip(("entry_long", "entry_short"), self.base(bars, params), (1, -1)):
            parts = [{"text": "volume > 1 - q" if way == 1 else "volume < q", "true": int(where.sum())}]
            if self.uses_kronos:
                agrees = where & (way * kronos.ret(12, where) > 0)
                parts.append({"text": f"kronos_return(12) {'>' if way == 1 else '<'} 0", "true": int(agrees.sum())})
            rules.append({"rule": name, "fired": min(part["true"] for part in parts), "parts": parts})
        return rules

    def without_kronos(self):
        return Rule(self.params, self.defaults) if self.uses_kronos else None


def calendar(start, years, step=HOUR):
    """Bars from Sunday to Friday 17:00 New York, as the market trades."""
    utc = np.arange(start, start + int(years * 365.25 * DAY), step)
    return utc[(data.trading_days(utc) + 3) % 7 < 5]


def market(seed, years=3.0, edge=0.0, start=START):
    """Prices that go up or down a whole pip by a fair coin, 16 times a bar. The volume is noise from 0 to 1, but where it is
    extreme, a share `edge` of the bars knows the direction of the next day. After costs, no edge is worth about -0.17 R a trade,
    0.24 breaks even and 0.6 makes about +0.3 R."""
    rng, utc = np.random.default_rng(seed), calendar(start, years)
    n = len(utc)
    path = 1.1 + 0.0001 * np.cumsum(rng.integers(0, 2, n * 16) * 2 - 1).reshape(n, 16)
    close, volume = path[:, -1], rng.random(n)
    first = np.r_[1.1, close[:-1]]
    later = np.r_[close[24:], np.full(24, close[-1])] - close
    knows = (abs(volume - 0.5) > 0.47) & (rng.random(n) < edge) & (later != 0)
    volume[knows] = np.where((volume[knows] > 0.5) == (later[knows] > 0), volume[knows], 1 - volume[knows])
    return Bars(utc + HOUR, utc, first, np.maximum(first, path.max(axis=1)), np.minimum(first, path.min(axis=1)), close, volume,
                np.full(n, np.nan), HOUR, "TEST")


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "terminal.db")


@pytest.fixture
def quick(monkeypatch):
    for name, value in (("RANDOM_RUNS", 200), ("RANDOM_DAYS", 40), ("FUTURES", 500), ("PICKS", 500)):
        monkeypatch.setattr(validate, name, value)


def another(store):
    """An empty log, for a study that must not know of the ones before it."""
    return Store(store.path.with_name(f"{secrets.token_hex(4)}.db"))


def keep(store, result):
    """What the API does with a finished study."""
    result = dict(result)
    daily, until = result.pop("daily"), result.pop("until")
    return {**result, "id": store.save_run("study", {}, {"symbol": "TEST", "until": until}, result, daily)}


def plain(result):
    """The result as JSON text; fails on NaN, infinity and numpy's own types."""
    return json.dumps({name: value for name, value in result.items() if name not in EXTRA}, allow_nan=False, sort_keys=True)


def check_contract(result):
    """Every part has exactly the keys of the contract; parts that may be null are skipped when they are."""
    def look(value, path):
        if isinstance(value, list):
            for item in value:
                look(item, path)
        elif isinstance(value, dict) and path in CONTRACT:
            assert set(value) == set(CONTRACT[path].split()), path
            for name, item in value.items():
                look(item, f"{path}.{name}".lstrip("."))
    look({name: value for name, value in result.items() if name not in EXTRA}, "")
    plain(result)


# ---------- a market made by hand ----------

def planned(events, years=3.0):
    """A market that stands at 100. `events` = {bar: (side, won)}: the rule signals at the close of that bar, the trade opens at
    the next one, and two bars later the price jumps by 3 and back: past a target 2 away or a stop 1 away."""
    utc = calendar(START, years)
    n = len(utc)
    opens, volume = np.full(n, 100.0), np.full(n, 0.5)
    high, low = opens.copy(), opens.copy()
    for bar, (side, won) in events.items():
        volume[bar] = 1.0 if side == 1 else 0.0
        if (side == 1) == won:
            high[bar + 3] = 103.0
        else:
            low[bar + 3] = 97.0
    return Bars(utc + HOUR, utc, opens, high, low, opens.copy(), volume, np.full(n, np.nan), HOUR, "TEST")


class Fixed(Rule):
    """Stop 1 and target 2 in price, no settings to tune."""
    text = 'entry_long: "volume > 0.99"'

    def __init__(self):
        super().__init__({}, {})

    def signals(self, bars, params, kronos):
        long, short = self.base(bars, {"q": 0.01})
        nothing, one = np.zeros(len(bars), bool), np.ones(len(bars))
        return Signals(long, short, nothing, nothing, one, 2 * one)


SPREAD = Costs(pip=0.01, spread=1.0, slippage=0, commission=0, lot=100_000, funding_long=0, funding_short=0)


def plan_of(years=3.0):
    """40 trades to learn from in the first ten months, then 5 unseen ones in the first two test windows, then 2 locked ones."""
    utc = calendar(START, years)
    at = lambda moment: int(np.searchsorted(utc, moment)) + 5       # well inside a trading day
    days = lambda moment: moment * DAY
    learn = {at(START + days(20 + 6 * i)): (1 if i % 2 else -1, i % 4 != 0) for i in range(40)}
    unseen = {at(START + days(days_in)): trade for days_in, trade in
              ((320, (1, True)), (340, (-1, True)), (360, (1, False)), (520, (-1, False)), (540, (1, True)))}
    locked = {at(START + days(950)): (1, True), at(START + days(960)): (-1, False)}
    return learn, unseen, locked


def test_every_number_of_a_study_by_hand(store):
    learn, unseen, locked = plan_of()
    bars = planned(learn | unseen | locked)
    result = study(bars, Fixed(), SPREAD, Sizing(), None, store)
    check_contract(result)

    # Risk 1% of the account over a stop of 1: units are 1% of the account. A win makes 2 R, a loss costs 1 R, both after the
    # spread of 0.01, which is 0.01 R a trade.
    balances = [10_000.0]
    for won in (True, True, False, False, True):
        balances.append(balances[-1] * (1.02 if won else 0.99))
    net, gross = result["figures"]["net"], result["figures"]["gross"]
    assert (net["trades"], net["wins"], net["losses"]) == (5, 3, 2)
    assert net["total_r"] == pytest.approx(4) and gross["total_r"] == pytest.approx(4.05)
    assert net["money"] == pytest.approx(balances[-1] - 10_000) and net["growth"] == pytest.approx(balances[-1] / 10_000 - 1)
    # The deepest point: after two losses in a row the last trade is open, and closing it at once would cost the spread, 0.01 R.
    assert net["max_drawdown"] == pytest.approx(1 - 0.99 ** 2 * 0.9999)
    assert net["expectancy_r"] is None and result["why"]["expectancy_r"] == "Needs 30 trades, so far 5."
    assert result["why"]["monte_carlo"] == result["why"]["random"] == result["why"]["deflated"] == "Needs 30 trades, so far 5."
    assert result["monte_carlo"] is result["baselines"]["random"] is result["deflated"] is result["heatmap"] is None
    assert result["why"]["heatmap"] == "This strategy has no settings to vary."

    spread = sum(balances[:5]) * 0.01 * 0.01
    assert result["costs"] == pytest.approx({"spread": spread, "slippage": 0, "commission": 0, "funding": 0, "total": spread,
                                             "in_r": 0.01})
    assert result["stress"] == pytest.approx({"factor": 2, "expectancy_r": None, "total_r": 4, "growth": balances[-1] / 1e4 - 1,
                                              "trades": 5, "edge_over_costs": 4.05 / 0.05})
    first, second, third = result["windows"]["list"]
    assert result["windows"]["months"] == 6
    assert [(w["trades"], w["total_r"], w["expectancy_r"]) for w in (first, second, third)] == [
        (3, pytest.approx(3), None), (2, pytest.approx(1), None), (0, 0, None)]
    assert first["params"] == second["params"] == {} and first["note"] == ""
    begin = np.searchsorted(bars.time, first["test"][0])
    assert first["train"] == [bars.time[0], bars.time[begin - 1]] and result["windows"]["first_unseen"] == first["test"][0]
    # The first unseen bar lies a third of the way to the locked prices, which are the last six months.
    lock = store.holdout("TEST")
    end = int(bars.utc[-1]) + HOUR
    assert lock["first"] == bars.utc[np.searchsorted(bars.utc, validate.later(end, -6))] and lock["last"] == bars.utc[-1]
    assert abs(bars.utc[begin] - (START + (lock["first"] - START) / 3)) < 3 * DAY

    bars_in = 5 * 3
    stretch = np.searchsorted(bars.time, third["test"][1]) + 1 - begin
    assert result["counts"] == {"skipped": {}, "capped": 0, "both": 0, "in_market": pytest.approx(bars_in / stretch)}
    curve = result["curve"]
    assert len(curve["day"]) == len(curve["net"]) == len(curve["gross"]) == len(curve["drawdown"])
    assert curve["net"][-1] == pytest.approx(balances[-1]) and max(curve["drawdown"]) == pytest.approx(net["max_drawdown"])
    assert curve["gross"][-1] == pytest.approx(10_000 + net["money"] + spread)
    assert curve["day"][0] == str(np.datetime64(int(data.trading_days(bars.utc[[begin]])[0]), "D"))

    trades = result["trades"]
    signal = sorted(unseen)
    assert [t["n"] for t in trades] == [1, 2, 3, 4, 5] and [t["side"] for t in trades] == [1, -1, 1, -1, 1]
    assert [t["r"] for t in trades] == pytest.approx([2, 2, -1, -1, 2]) and [t["bars"] for t in trades] == [2] * 5
    assert [t["reason"] for t in trades] == ["target", "target", "stop", "stop", "target"]
    assert [t["signal"] for t in trades] == bars.time[signal].tolist()
    assert [t["entry_time"] for t in trades] == bars.time[np.add(signal, 1)].tolist()
    assert [t["exit_time"] for t in trades] == bars.time[np.add(signal, 3)].tolist()
    prices = [[t[name] for name in ("entry", "exit", "stop", "target")] for t in trades[:2]]
    assert prices == [pytest.approx([100.01, 102.01, 99.01, 102.01]), pytest.approx([100, 98, 101, 98])]
    assert trades[0]["risk"] == pytest.approx(100) and trades[4]["risk"] == pytest.approx(balances[4] / 100)
    assert trades[0]["horizon"] is trades[0]["forecast"] is None
    weekday = data.WEEKDAYS[int((data.trading_days(bars.utc[[signal[0] + 1]])[0] + 3) % 7)]
    assert trades[0]["weekday"] == weekday and trades[0]["session"] in data.SESSIONS

    # Buying with the whole account at 100.01 and selling at 100: the spread is all that is lost.
    assert result["baselines"]["buy_hold"]["growth"] == pytest.approx(-0.01 / 100.01, rel=1e-6)
    assert result["baselines"]["without_kronos"] is None
    assert result["strategy"] == {"name": "volume", "text": Fixed.text, "uses_kronos": False, "defaults": {}, "params": {},
                                  "used": {}}
    assert [part["true"] for rule in result["funnel"] for part in rule["parts"]] == [23, 22]   # 40 to learn from, 5 unseen
    assert result["holdout"]["state"] == "locked" and result["basis"] == "unseen"
    assert result["verdict"]["word"] == "Not proven"
    assert result["verdict"]["text"] == "5 trades are too few to tell skill from luck."
    assert result["warnings"] == ["With 5 trades the result is mostly luck. 100 are needed."]

    opened = open_holdout(bars, Fixed(), SPREAD, Sizing(), None, store, 10_000.0, keep(store, result))
    check_contract(opened)
    assert [t["r"] for t in opened["trades"]] == pytest.approx([2, -1])
    assert opened["figures"]["net"]["growth"] == pytest.approx(0.0098)
    assert opened["holdout"]["state"] == "opened" and store.holdout("TEST")["run"]
    assert opened["deflated"] is None and opened["why"]["deflated"] == "Needs 30 trades, so far 5."     # as in the study
    assert opened["verdict"]["reasons"][-1] == {
        "ok": False, "text": "Only 2 trades on the locked prices; 30 are needed to judge them."}


def test_each_window_starts_flat_with_the_account_of_the_one_before(store, quick):
    result = study(market(2, edge=0.6), Rule(), COSTS, Sizing(), None, store)
    trades, windows = result["trades"], result["windows"]["list"]
    balance = [t["risk"] / 0.01 for t in trades]                           # nothing is capped here, so risk is 1% of the account
    assert result["counts"]["capped"] == 0
    for trade, start, after in zip(trades, balance, balance[1:]):
        assert after == pytest.approx(start + trade["net"])
    assert balance[0] == 10_000
    for window in windows:
        inside = [t for t in trades if window["test"][0] <= t["signal"] <= window["test"][1]]
        assert len(inside) == window["trades"] and all(t["exit_time"] <= window["test"][1] for t in inside)


# ---------- what a study may look at ----------

def changed(bars, from_utc, seed=99):
    """The same bars until a moment, and completely different prices from then on."""
    other, after = market(seed), bars.utc >= from_utc
    swap = lambda name, scale: np.where(after, getattr(other, name)[:len(bars)] * scale, getattr(bars, name))
    return replace(bars, **{name: swap(name, 1.3) for name in ("open", "high", "low", "close")}, volume=swap("volume", 1))


def test_the_locked_prices_are_in_no_figure(tmp_path, quick):
    bars, before, after = market(3, edge=0.6), Store(tmp_path / "a.db"), Store(tmp_path / "b.db")
    first = study(bars, Rule(), COSTS, Sizing(), None, before)
    lock = before.holdout("TEST")
    after.lock_holdout("TEST", lock["first"], lock["last"])
    second = study(changed(bars, lock["first"]), Rule(), COSTS, Sizing(), None, after)
    assert first["figures"]["net"]["trades"] > 100
    assert plain(first) == plain(second)
    assert all(np.array_equal(a, b) for a, b in zip(first["daily"], second["daily"]))


def test_a_longer_bar_with_locked_minutes_in_it_is_locked_too(tmp_path, quick):
    """The prices were locked by a strategy on bars of 15 minutes, at a quarter past an hour. How that hour ended is locked."""
    bars, results = market(3, edge=0.6), []
    hour = int(bars.utc[-3000])
    for name, file in (("a.db", bars), ("b.db", changed(bars, hour))):
        kept_back = Store(tmp_path / name)
        kept_back.lock_holdout("TEST", hour + 900, int(bars.utc[-1]))
        results.append(study(file, Rule(), COSTS, Sizing(), None, kept_back))
    assert results[0]["figures"]["net"]["trades"] > 100 and plain(results[0]) == plain(results[1])


def test_later_prices_change_no_earlier_choice(store, quick, monkeypatch):
    bars, tables, train, rule = market(17, edge=0.4), [], validate.train, Rule()
    monkeypatch.setattr(validate, "train", lambda *given: tables.append(train(*given)) or tables[-1])
    first = study(bars, rule, COSTS, Sizing(), None, store)
    windows = first["windows"]["list"]
    cut = int(np.searchsorted(bars.time, windows[1]["test"][0]))                          # from the second window on
    before = [simulate(bars, rule.signals(bars, params, None), COSTS, Sizing(), start=100, end=cut) for params in rule.grid()]
    assert "end" in [run.trades[-1].reason for run in before]        # a trade is open at the cut, how it ends must not be seen
    second = study(changed(bars, int(bars.utc[cut])), rule, COSTS, Sizing(), None, store)
    assert windows[0] == second["windows"]["list"][0] and first["heatmap"] == second["heatmap"]
    assert windows[1]["params"] == second["windows"]["list"][1]["params"]                 # chosen on what came before the change
    assert windows[1]["total_r"] != second["windows"]["list"][1]["total_r"]
    for name in ("trades", "average", "score"):
        one, two = tables[0][name][:, :2], tables[1][name][:, :2]
        assert np.array_equal(one, two, equal_nan=True)
    assert not np.array_equal(tables[0]["score"][:, -1], tables[1]["score"][:, -1], equal_nan=True)


def test_same_seed_same_result(tmp_path, quick):
    bars = market(6, edge=0.5)
    runs = [study(bars, Rule(), COSTS, Sizing(), None, Store(tmp_path / f"{i}.db"), seed=s) for i, s in enumerate((0, 0, 1))]
    assert plain(runs[0]) == plain(runs[1])
    assert runs[0]["figures"] == runs[2]["figures"] and runs[0]["windows"] == runs[2]["windows"]
    assert runs[0]["monte_carlo"]["drawdown"] != runs[2]["monte_carlo"]["drawdown"]


def test_cancelling_leaves_nothing_behind(store, quick):
    class Stop(Exception):
        pass

    bars, seen = market(7, edge=0.6), []

    def watch(stop_at, stage, done, total):
        seen.append((stage, done, total))
        if len(seen) == stop_at:
            raise Stop

    study(bars, Rule(), COSTS, Sizing(), None, another(store), progress=partial(watch, 0))
    calls = len(seen)
    for stage in dict.fromkeys(stage for stage, _, _ in seen):          # each stage counts up once towards one total
        steps = [(done, total) for s, done, total in seen if s == stage]
        assert steps == sorted(steps) and len({total for _, total in steps}) == 1 and steps[-1][0] < steps[-1][1] + 1
    for stop_at in (1, calls // 3, calls // 2, calls):
        seen.clear()
        with pytest.raises(Stop):
            study(bars, Rule(), COSTS, Sizing(), None, store, progress=partial(watch, stop_at))
        assert store.holdout("TEST") is None


# ---------- the holdout ----------

def test_a_real_edge_passes_and_the_holdout_opens_once(store, quick):
    bars = market(0, edge=0.8)
    first = keep(store, study(bars, Rule(), COSTS, Sizing(), None, store))
    assert [reason["ok"] for reason in first["verdict"]["reasons"]] == [True] * 5 + [None]
    assert first["verdict"]["word"] == "Not proven" and first["verdict"]["text"].startswith("It holds up so far.")
    second = keep(store, study(bars, Rule({"q": [0.02]}, {"q": 0.02}), COSTS, Sizing(), None, store))
    opened = open_holdout(bars, Rule(), COSTS, Sizing(), None, store, 10_000.0, first)
    check_contract(opened)
    assert opened["verdict"]["word"] == "Passes these tests" and all(r["ok"] for r in opened["verdict"]["reasons"])
    assert opened["figures"]["net"]["trades"] >= 30 and opened["trades"][0]["signal"] >= first["holdout"]["first"]
    assert opened["holdout"] == {**first["holdout"], "state": "opened", "run": first["id"], "note": validate.OPENED}
    assert opened["deflated"]["attempts"] == 2                          # the second study was tried on the same dates by now
    missing = [name for name, found in (*opened.items(), *opened["baselines"].items()) if found is None]
    assert missing == ["heatmap", "monte_carlo", "random", "without_kronos"]
    assert {opened["why"][name] for name in missing} == {validate.ELSEWHERE}

    with pytest.raises(ValueError, match="already been tried"):
        open_holdout(bars, Rule(), COSTS, Sizing(), None, store, 10_000.0, first)
    again = open_holdout(bars, Rule({"q": [0.02]}, {"q": 0.02}), COSTS, Sizing(), None, store, 10_000.0, second)
    for done in (first, second):
        with pytest.raises(ValueError, match="already been tried"):
            open_holdout(bars, Rule(), COSTS, Sizing(), None, store, 10_000.0, done)
    assert again["holdout"]["state"] == "seen" and again["holdout"]["run"] == first["id"]
    assert again["verdict"]["word"] == "Not proven" and "already looked" in again["verdict"]["reasons"][-1]["text"]
    third = study(bars, Rule(), COSTS, Sizing(), None, store)
    assert third["holdout"]["state"] == "seen" and third["holdout"]["run"] == first["id"]
    assert third["deflated"]["attempts"] == 2                           # a repeat of the first study is not another try


def test_an_existing_lock_is_kept_and_other_files_do_not_move_it(store, quick):
    bars = market(8)
    end = int(bars.utc[-1])
    store.lock_holdout("TEST", int(bars.utc[-2000]), end)
    result = study(bars, Rule(), COSTS, Sizing(), None, store)
    assert result["holdout"]["first"] == bars.time[-2000] and store.holdout("TEST")["first"] == bars.utc[-2000]
    assert result["windows"]["list"][-1]["test"][1] == bars.time[-2001]
    older = bars.cut(len(bars) - 2500)
    result = study(older, Rule(), COSTS, Sizing(), None, store)
    assert result["holdout"]["state"] == "none" and "are not in this file" in result["holdout"]["note"]
    assert result["basis"] == "unseen" and store.holdout("TEST")["last"] == end


@pytest.mark.parametrize("change, message", [
    (lambda s: s["strategy"].update(used=None), "stay out"),
    (lambda s: s.update(basis="all"), "nothing to open")])
def test_when_the_holdout_cannot_be_opened(store, quick, change, message):
    result = keep(store, study(market(9), Rule(), COSTS, Sizing(), None, store))
    change(result)
    with pytest.raises(ValueError, match=message):
        open_holdout(market(9), Rule(), COSTS, Sizing(), None, store, 10_000.0, result)
    assert not store.holdout("TEST")["run"]


def test_a_short_file_shows_all_of_it_and_proves_nothing(store, quick):
    result = study(market(1, years=0.6, edge=0.8), Rule(), COSTS, Sizing(), None, store)
    check_contract(result)
    assert result["basis"] == "all" and result["windows"]["list"] == [] and result["windows"]["first_unseen"] is None
    assert result["strategy"]["used"] == Rule().defaults and result["figures"]["net"]["trades"] > 30
    assert result["deflated"] is None and result["holdout"]["state"] == "none" and store.holdout("TEST") is None
    assert result["verdict"]["word"] == "Not proven"
    assert "too short" in result["verdict"]["text"]


def test_a_file_shorter_than_the_warmup_is_refused(store):
    with pytest.raises(ValueError, match="needs 100 bars to settle"):
        study(market(1).cut(90), Rule(), COSTS, Sizing(), None, store)


# ---------- Kronos ----------

@pytest.fixture
def forecasts(monkeypatch):
    """Stands in for the model. `forecasts.view` maps a volume to the simulated move; every question is remembered by its bar."""
    asked = SimpleNamespace(times=[], view=lambda volume: 0.0)

    def predict(model, tokenizer, df, x_timestamp, y_timestamp, samples, **settings):
        asked.times.append(int(x_timestamp.iloc[-1].timestamp()))
        close, move = df["close"].iloc[-1], asked.view(df["volume"].iloc[-1])
        return np.full((samples, len(y_timestamp), 6), close * (1 + move)) + np.linspace(-1e-6, 1e-6, samples)[:, None, None]

    monkeypatch.setattr(signals, "predict_paths", predict)
    return asked


KRONOS_START = 1_672_531_200                            # 1 January 2023: three years from then on hold 18 clean months


class Memory(dict):
    put = dict.__setitem__


def kronos_for(bars, cache=None, on_progress=None):
    return Kronos(bars, Rule(forecast=True).kronos, Memory() if cache is None else cache, FAKE, threading.Lock(), on_progress)


def test_kronos_is_asked_once_and_never_about_the_locked_prices(store, quick, forecasts):
    bars = market(11, years=3.0, edge=0.5, start=KRONOS_START)
    forecasts.view = lambda volume: 0.001 if volume > 0.5 else -0.001       # always agrees
    rule = Rule({"q": [0.01, 0.02], "k": [1.0, 1.5]}, {"q": 0.02, "k": 1.5}, forecast=True)
    cache, totals = Memory(), []
    result = study(bars, rule, COSTS, Sizing(), kronos_for(bars, cache, lambda done, total: totals.append((done, total))), store)
    check_contract(result)
    lock, asked = store.holdout("TEST"), len(forecasts.times)
    wanted = rule.wanted(bars.cut(np.searchsorted(bars.utc, lock["first"])), {"q": 0.02})[12]
    assert asked == wanted.sum() == totals[-1][1] and len(set(forecasts.times)) == asked     # each bar once, with one true total
    assert max(forecasts.times) < bars.time[np.searchsorted(bars.utc, lock["first"])]
    assert result["windows"]["first_unseen"] - HOUR >= validate.CLEAN                         # chart time is UTC+1
    early = int((np.array([t["signal"] for t in result["trades"]]) - HOUR < validate.CLEAN).sum())
    assert early == 0 and any("before July 2024" in text for text in result["warnings"])
    assert result["trades"][0]["horizon"] == 12 and cache[result["trades"][0]["forecast"]] is not None
    study(bars, rule, COSTS, Sizing(), kronos_for(bars, cache), store)
    assert len(forecasts.times) == asked                                                   # everything came from the cache

    opened = open_holdout(bars, rule, COSTS, Sizing(), kronos_for(bars, cache), store, 10_000.0, keep(store, result))
    held = bars.utc >= lock["first"]
    assert min(forecasts.times[asked:]) >= bars.time[held][0] and len(forecasts.times) - asked <= wanted.sum() + held.sum()
    assert opened["trades"][0]["horizon"] == 12


def test_kronos_filter_worth_something_is_found(store, quick, forecasts):
    """Kronos agrees with every signal that knows the direction, and with half of the others at random."""
    bars = market(12, years=3.0, edge=0.5, start=KRONOS_START)
    close, volume = bars.close, bars.volume
    later = np.r_[close[24:], np.full(24, close[-1])] - close
    knows = {v: 1 if up else -1 for v, up, sure in zip(volume, later > 0, (abs(volume - 0.5) > 0.47) & (later != 0)) if sure
             and ((v > 0.5) == up)}
    coin = np.random.default_rng(5).random(len(bars)) < 0.5
    lucky = dict(zip(volume, coin))
    rule = Rule({"q": [0.02]}, {"q": 0.02}, forecast=True)

    def useful(v):
        side = 1 if v > 0.5 else -1
        return 0.001 * side if v in knows or lucky[v] else -0.001 * side

    for view, low, high in ((useful, 0.95, 1.0), (lambda v: 0.001 * (1 if v > 0.5 else -1) * (1 if lucky[v] else -1), 0.0, 0.95)):
        forecasts.view = view
        result = study(bars, rule, COSTS, Sizing(), kronos_for(bars), another(store))
        found = result["baselines"]["without_kronos"]
        assert found["trades"] > found["kept"] > 30 and low <= found["better_than"] <= high
        assert found["total_r_year"] == pytest.approx(found["expectancy_r"] * found["trades"] / result["figures"]["net"]["years"])


def test_a_rule_that_kronos_never_confirms_says_so(store, quick, forecasts):
    bars = market(13, years=3.0, start=KRONOS_START)
    forecasts.view = lambda volume: -0.001 if volume > 0.5 else 0.001       # the opposite of what the rule wants to do
    result = study(bars, Rule(forecast=True), COSTS, Sizing(), kronos_for(bars), store)
    check_contract(result)
    assert result["trades"] == [] and result["curve"] == {"day": [], "net": [], "gross": [], "drawdown": []}
    assert result["verdict"]["word"] == "Not proven"
    assert "entry_long never fired, because kronos_return(12) > 0 was never true." in result["verdict"]["text"]
    assert result["figures"]["net"]["growth"] == 0 and result["baselines"]["buy_hold"]["growth"] != 0


def test_kronos_is_not_judged_on_prices_it_may_know(store, forecasts):
    bars = market(14, years=2.0)                                       # ends in December 2023
    with pytest.raises(ValueError, match="up to June 2024"):
        study(bars, Rule(forecast=True), COSTS, Sizing(), kronos_for(bars), store)


# ---------- luck ----------

def test_luck_rarely_passes_and_a_real_edge_mostly_does(store, quick):
    """Short version of the reviewer's long run: 12 markets where a trade is worth nothing after costs, 6 where it is worth
    about +0.35 R. Before the locked prices are opened, 2-3% of the first kind and nearly all of the second should hold."""
    def holds(edge, seeds):
        for seed in seeds:
            result = study(market(seed, edge=edge), Rule(), COSTS, Sizing(), None, another(store))
            yield all(reason["ok"] for reason in result["verdict"]["reasons"][:-1])

    assert sum(holds(0.24, range(100, 112))) <= 1
    assert sum(holds(0.7, range(200, 206))) >= 5


@pytest.mark.parametrize("edge, low, high", [(0.0, 0.0, 0.95), (0.8, 1.0, 1.0)])
def test_random_entries_lose_their_costs_and_only_an_informed_rule_beats_them(edge, low, high):
    """On a fair market nobody earns anything before costs, so random entries lose what a trade costs. Here that is about 0.20 R:
    1.6 pips for spread, slippage and commission, over a stop of about 8 pips."""
    bars, params = market(20, edge=edge), {"q": 0.03, "k": 1.5}
    stretch = validate.Stretch(100, len(bars), params, Rule().signals(bars, params, None))
    trades = validate.trade_through(bars, [stretch], COSTS, Sizing(), 10_000.0).trades
    random = validate.random_entries(bars, [stretch], trades, COSTS, 0, lambda *_: None)
    cost = np.mean([(t.gross - t.net) / t.risk for t in trades])
    assert len(trades) > 500 and cost == pytest.approx(0.20, abs=0.02)
    assert random["expectancy_r"] == pytest.approx(-cost, abs=0.02)
    assert random["low"] < random["expectancy_r"] < random["high"] and low <= random["better_than"] <= high


def test_monte_carlo_matches_the_review():
    """The review's table: at 1% risk and 0.10 R costs, 2 R targets fall 30% below the start within 500 trades in 31% of runs
    without an edge and in 3.5% with +0.10 R."""
    def trades(wins, n=300):
        return [SimpleNamespace(r=r, net=r * 100, balance=10_000, risk=100, entry_bar=i, exit_bar=i)
                for i, r in enumerate([1.9] * wins + [-1.1] * (n - wins))]

    none = futures(trades(110), 100, 0, lambda *_: None)                  # 110 x 1.9 = 190 x 1.1
    assert none["ruin"] == {"loss": 0.3, "trades": 500, "measured": pytest.approx(0.31, abs=0.03),
                            "no_edge": none["ruin"]["measured"]}
    some = futures(trades(120), 100, 0, lambda *_: None)
    assert some["ruin"]["measured"] == pytest.approx(0.035, abs=0.015)
    assert some["ruin"]["no_edge"] == pytest.approx(0.31, abs=0.03)
    levels = [none["drawdown"][str(level)] for level in (50, 75, 90, 95, 99)]
    assert levels == sorted(levels) and none["reshuffled"]["95"] < none["drawdown"]["95"]
    assert 0 < none["year_drawdown_r"]["95"] < none["year_drawdown_r"]["99"]
    assert (none["trades"], none["runs"], none["seed"]) == (300, 5000, 0)


# ---------- choosing and judging settings ----------

GRID = [{"a": 1}, {"a": 2}, {"a": 3}]


@pytest.mark.parametrize("scores, expected, note", [
    ([0.5, 2.0, np.nan], {"a": 2}, ""),
    ([np.nan, np.nan, 3.0], {"a": 9}, "Not tuned"),                    # fewer than half could be scored
    ([-1.0, 0.0, -2.0], None, "Stayed out"),
    ([-1.0, np.nan, 0.1], {"a": 3}, "")])
def test_choosing_settings(scores, expected, note):
    chosen, said = choose(GRID, {"a": 9}, np.array(scores))
    assert chosen == expected and said.startswith(note) and bool(said) == bool(note)


def table(average, trades=100, sd=1.4):
    average = np.array(average, float)
    return average, average / sd * np.sqrt(trades)


def test_a_lonely_peak_is_called_luck():
    spike = np.full((5, 5), -0.05)
    spike[2, 2] = 0.5
    assert judge_peak(*table(spike))[1:] == (
        "isolated", "The settings next to the best one did much worse. It was probably luck.")
    plateau = np.full((5, 5), 0.02)
    plateau[1:4, 1:4] = [[0.35, 0.4, 0.35], [0.4, 0.45, 0.4], [0.35, 0.4, 0.35]]
    assert judge_peak(*table(plateau))[:2] == ([2, 2], "supported")
    edge = plateau[:, ::-1].copy()
    edge[:, 0] = 0.5
    best, state, note = judge_peak(*table(edge))
    assert best[1] == 0 and state == "unclear" and "at the edge" in note
    noise = judge_peak(*table(np.random.default_rng(1).normal(0, 0.1, (5, 5))))
    assert noise[1] != "supported"
    assert judge_peak(*table(np.full((3, 3), -0.1)))[2] == "No setting made money on these prices."
    unknown = np.full((2, 2), np.nan)
    assert judge_peak(unknown, unknown) == (None, "unclear", "No setting had 30 trades, so none can be compared.")


def test_heatmap_uses_the_first_two_settings_and_the_defaults_of_the_rest(store, quick):
    rule = Rule({"q": [0.01, 0.02], "k": [1.0, 1.5, 2.0], "x": [1, 2]}, {"q": 0.02, "k": 1.5, "x": 2})
    rule.grid = lambda: [p for p in Rule.grid(rule) if not (p["q"] == 0.01 and p["k"] == 2.0)]       # a combination not allowed
    result = study(market(15, edge=0.6), rule, COSTS, Sizing(), None, store)
    found = result["heatmap"]
    assert (found["y"], found["x"]) == ({"name": "q", "values": [0.01, 0.02]}, {"name": "k", "values": [1.0, 1.5, 2.0]})
    assert found["others"] == {"x": 2} and found["cells"][0][2] == {"trades": None, "score": None, "expectancy_r": None}
    assert found["cells"][1][1]["trades"] > 30 and found["last"] < result["windows"]["first_unseen"]
    single = study(market(15, edge=0.6), Rule({"k": [1.0, 1.5]}, {"k": 1.0}), COSTS, Sizing(), None, Store(
        None if not hasattr(store, "path") else store.path.with_name("single.db")))["heatmap"]
    assert (single["y"], single["x"]["name"], len(single["cells"])) == ({"name": "", "values": [""]}, "k", 1)


# ---------- the verdict, one rule at a time ----------

def passing(**change):
    """A study in which every rule holds, and `change` on top."""
    figures = {"trades": 300, "wins": 120, "losses": 180, "total_r": 30.0, "expectancy_r": 0.10, "expectancy_low": 0.02,
               "expectancy_high": 0.18}
    result = {"basis": "unseen", "figures": {"net": figures, "gross": {**figures, "total_r": 60.0}},
              "deflated": {"value": 0.97, "attempts": 3}, "baselines": {"random": {"runs": 1000, "better_than": 0.96}},
              "stress": {"expectancy_r": 0.05, "edge_over_costs": 2.0}, "holdout": {"state": "locked", "note": "Locked."},
              "counts": {"skipped": {}}, "windows": {"list": [{"params": {}}]}, "funnel": []}
    held = {"figures": {"net": {"trades": 40, "total_r": 4.0}}, "holdout": {"state": "opened"}}
    for path, value in change.items():
        *way, last = path.split(".")
        target = held if way and way[0] == "held" else result
        for name in way[1:] if way and way[0] == "held" else way:
            target = target[name]
        target[last] = value
    return result, held


def test_the_verdict_names_every_rule_that_fails():
    result, held = passing()
    assert verdict(result, False, held)["word"] == "Passes these tests"
    assert verdict(result, False)["word"] == "Not proven"                       # the locked prices are still locked
    cases = [({"figures.net.trades": 99}, "99 trades on unseen prices; 100 are needed."),
             ({"figures.net.losses": 9}, "120 winning and 9 losing trades; 10 of each are needed."),
             ({"figures.net.expectancy_low": -0.01}, "Its 95% range, -0.01 to +0.18, includes zero."),
             ({"deflated.value": 0.94}, "Corrected for 3 versions tried on these dates: the chance that it beats luck is 94%."),
             ({"baselines.random.better_than": 0.95}, "Better than 950 of 1,000 runs with random entries. 951 are needed."),
             ({"stress.expectancy_r": -0.01}, "Loses money at twice the costs."),
             ({"held.figures.net.trades": 29}, "Only 29 trades on the locked prices; 30 are needed to judge them."),
             ({"held.figures.net.total_r": -1.0}, "Lost 0.03 R per trade on the locked prices, over 40 trades."),
             ({"held.holdout.state": "seen"}, "An earlier run had already looked at them")]
    for change, text in cases:
        result, held = passing(**change)
        found = verdict(result, False, held)
        failed = [reason["text"] for reason in found["reasons"] if not reason["ok"]]
        assert found["word"] == "Not proven" and len(failed) == 1 and text in failed[0], change


def test_the_words_of_the_verdict():
    result, _ = passing(**{"figures.net.total_r": -9.0, "figures.net.expectancy_r": -0.03})
    found = verdict(result, True)
    assert found["word"] == "Lost money"
    assert found["text"] == "It lost money on prices it had not seen. It made money before costs; costs took it all."
    result, _ = passing(**{"figures.net.trades": 60, "figures.net.expectancy_low": -0.25, "figures.net.expectancy_high": 0.45})
    text = verdict(result, False)["text"]                                 # se 0.1786: 60 x (2.8 x 0.1786 / 0.1)^2 = 1,500
    assert text == "60 trades are too few to tell skill from luck. At this pace it takes about 1,500 trades to be sure."
    assert validate.times_in_100(0.1357) == "14 times in 100" and validate.two_digits(537.2) == 540


def test_warnings():
    result = {"figures": {"net": {"trades": 200}}, "counts": {"both": 5, "capped": 3},
              "monte_carlo": {"ruin": {"measured": 0.12}}}
    said = warnings(result, Sizing(max_leverage=20), 7)
    parts = ("7 trades fall before July 2024", "5 trades reached stop and target",
             "3 trades were smaller than planned, because a position may be at most 20", "is 12%")
    assert all(part in line for part, line in zip(parts, said, strict=True))
    calm = {"figures": {"net": {"trades": 200}}, "counts": {"both": 4, "capped": 0}, "monte_carlo": {"ruin": {"measured": 0.05}}}
    assert warnings(calm, Sizing(), 0) == []
