"""What went with good trades, how good Kronos was and which runs move together: known answers come out, and luck stays luck."""
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest

from terminal import data, research, validate
from terminal.data import Bars
from terminal.expression import atr, rsi
from terminal.research import accuracy, breakdowns, compare, features
from terminal.signals import WIDER, KronosSettings

HALF, DAY = 1800, 86400
CLEAN = 1_719_792_000                                   # 1 July 2024 UTC
HORIZONS = 1, 6, 48


def walk(n, seed=0, start=CLEAN, size=4e-4):
    rng = np.random.default_rng(seed)
    time = start + HALF * np.arange(n)
    close = 1.1 * np.exp(np.cumsum(rng.normal(0, size, n)))
    first, reach = np.r_[1.1, close[:-1]], rng.exponential(size, (2, n))
    return Bars(time, time, first, np.maximum(first, close) * (1 + reach[0]), np.minimum(first, close) * (1 - reach[1]), close,
                rng.integers(100, 900, n).astype(float), rng.uniform(2e-5, 9e-5, n), HALF, "EURUSD")


def traded(r, signal=0, side=1, forecast=None, **labels):
    known = {"volatility": "Low", "trend": "Range", "session": "Asia", "weekday": "Monday"}
    return {"r": float(r), "signal": int(signal), "side": int(side), "forecast": forecast, **known, **labels}


# ---------- breakdowns ----------

def test_a_breakdown_by_hand():
    trades = [traded(2, session="London"), traded(-1, session="London"), traded(-1, session="Asia"), traded(0.5, volatility=None)]
    found = {b["name"]: b for b in breakdowns(trades)}
    assert list(found) == ["Volatility", "Trend", "Session", "Weekday"]
    assert found["Session"]["rows"] == [                                                     # in the order of the day
        {"label": "Asia", "trades": 2, "win_rate": 0.5, "expectancy_r": -0.25, "total_r": -0.5},
        {"label": "London", "trades": 2, "win_rate": 0.5, "expectancy_r": 0.5, "total_r": 1.0}]
    assert [(row["label"], row["trades"]) for row in found["Volatility"]["rows"]] == [("Low", 3), ("Not known yet", 1)]
    assert all(b["chance"] is None and b["note"] == "Too few trades to compare." for b in found.values())
    assert breakdowns([]) == []


def test_every_label_has_a_place():
    for name, order in research.SLICES.items():
        rows = breakdowns([traded(1, **{name.lower(): label}) for label in reversed(order)])
        assert next(b for b in rows if b["name"] == name)["rows"][0]["label"] == order[0]
        assert [row["label"] for b in rows if b["name"] == name for row in b["rows"]] == list(order)


def test_a_difference_that_is_there_is_found_and_the_same_again_with_the_same_seed():
    rng = np.random.default_rng(1)
    trades = [traded(rng.normal(1.0 if i % 4 == 0 else 0, 1.2), session="London" if i % 4 == 0 else "Asia") for i in range(200)]
    session = breakdowns(trades)[2]
    assert session["chance"] < 0.01 and "new idea" in session["note"]
    assert breakdowns(trades) == breakdowns(trades) and breakdowns(trades, 1)[1]["chance"] is None


def test_what_is_not_known_yet_is_shown_but_not_compared():
    rng = np.random.default_rng(3)
    trades = [traded(5, volatility=None)] * 40 + [traded(rng.normal(), volatility=data.VOLATILITY[i % 3]) for i in range(60)]
    found = breakdowns(trades)[0]
    assert found["rows"][-1] == {"label": "Not known yet", "trades": 40, "win_rate": 1, "expectancy_r": 5, "total_r": 200}
    assert found["chance"] > 0.05


def test_the_chance_by_its_definition():
    """The same question asked slowly: how often do shuffled labels lie as far apart, each group counted by its size?"""
    rng = np.random.default_rng(4)
    labels = np.array(["Asia"] * 6 + ["London"] * 54 + ["Overlap"] * 20)
    r = rng.normal(0, 1, 80) + np.where(labels == "Asia", 0.9, 0) + np.where(labels == "London", 0.1, 0)
    apart = lambda labels: sum(len(x := r[labels == name]) * (x.mean() - r.mean()) ** 2 for name in np.unique(labels))
    slowly = np.mean([apart(rng.permutation(labels)) >= apart(labels) for _ in range(4000)])
    found = breakdowns([traded(x, session=label) for x, label in zip(r, labels)])[2]["chance"]
    assert 0.02 < slowly < 0.5 and found == pytest.approx(slowly, abs=0.03)


def test_luck_is_not_taken_for_a_difference(monkeypatch):
    """Below 5% in about 5 of 100 cases, also when one group is small and the results are far from a bell curve."""
    monkeypatch.setattr(research, "SHUFFLES", 200)
    rng, found = np.random.default_rng(2), 0
    for _ in range(400):
        days, r = rng.choice(data.WEEKDAYS[:5], 60, p=[0.05, 0.15, 0.2, 0.3, 0.3]), np.where(rng.random(60) < 0.35, 1.9, -1.1)
        found += breakdowns([traded(x, weekday=day) for x, day in zip(r, days)])[3]["chance"] < 0.05
    assert 8 <= found <= 34                                                                  # 20, give or take three errors


# ---------- features ----------

BARS = walk(3000)
SIGNALS = np.arange(300, 2900, 13)
SIDES = np.where(np.arange(len(SIGNALS)) % 3 == 0, -1, 1)


def told(r, bars=BARS, kronos=None, **more):
    trades = [traded(x, bars.time[i], side, **{k: v[n] for k, v in more.items()})
              for n, (x, i, side) in enumerate(zip(r, SIGNALS, SIDES))]
    return {f["name"]: f for f in features(bars, trades, kronos)}


def rank(x):
    return np.argsort(np.argsort(x)).astype(float)


def test_what_decided_the_trades_is_found():
    found = told(rank((atr(BARS, 14) / BARS.close)[SIGNALS]))["Volatility"]
    assert found["correlation"] == pytest.approx(1) and found["chance"] == 0 and found["low"] < found["middle"] < found["high"]


def test_moves_count_in_the_direction_of_the_trade():
    found = told(rank(SIDES * (rsi(BARS, 14)[SIGNALS] - 50)))
    assert found["RSI(14)"]["correlation"] == pytest.approx(1)
    assert found["Move of the last 24 bars"]["correlation"] > 0.4                            # a rise lifts both


def test_features_know_nothing_that_came_after_the_signal():
    r = np.random.default_rng(3).normal(0, 1, len(SIGNALS))
    trades = [traded(x, BARS.time[i], side) for x, i, side in zip(r, SIGNALS, SIDES)]
    for end in (900, 1700, 2888):
        early = [t for t in trades if t["signal"] < BARS.time[end]]
        known = BARS.cut(int(np.searchsorted(BARS.time, early[-1]["signal"])) + 1)
        assert features(known, early, None) == features(BARS, early, None)


def test_what_kronos_said_is_a_feature_too():
    rng = np.random.default_rng(4)
    keys, last = [f"k{i}" for i in range(len(SIGNALS))], BARS.close[SIGNALS]
    said = [close * (1 + rng.normal(rng.normal(0, 1e-3), 1e-3, (20, 12))) for close in last]
    kronos = SimpleNamespace(cache={key: closes.astype(np.float32) for key, closes in zip(keys, said)})
    moves = np.array([np.median(closes[:, -1]) for closes in said]) / last - 1
    found = told(rank(SIDES * moves), kronos=kronos, forecast=keys)
    assert found["Kronos: expected move"]["correlation"] == pytest.approx(1)
    assert found["Kronos: paths that agree"]["correlation"] > 0.8
    assert abs(found["Kronos: width of the range"]["correlation"]) < 0.3
    keys[:20] = [None] * 20                                                                  # not every rule asked Kronos
    assert "Kronos: expected move" in told(SIDES * moves, kronos=kronos, forecast=keys)
    assert not [name for name in told(moves, kronos=kronos, forecast=[None] * len(keys)) if "Kronos" in name]


def test_what_a_file_does_not_have_is_left_out():
    names = list(told(np.arange(len(SIGNALS)), replace(BARS, volume=np.zeros(len(BARS)), spread=np.full(len(BARS), np.nan))))
    assert "Volatility" in names and not [name for name in names if "Volume" in name or "Spread" in name]
    assert told(np.ones(len(SIGNALS))) == {}                                                 # every trade ended the same
    assert features(BARS, [traded(i % 3, BARS.time[i + 300]) for i in range(29)], None) == features(BARS, [], None) == []


def test_the_costs_of_the_losers_are_not_a_finding():
    """A loss costs up to 0.1 R more when the market is quiet and the stop is close. Who wins is luck, 3 in 10 do."""
    rng, lively, found = np.random.default_rng(6), rank((atr(BARS, 14) / BARS.close)[SIGNALS]) / len(SIGNALS), 0
    for _ in range(100):
        r = np.where(rng.random(len(SIGNALS)) < 0.3, 1.95, -1.12 + 0.1 * lively)
        found += told(r)["Volatility"]["chance"] < 0.05
    assert found <= 12                                                                       # 5, give or take three errors


def test_luck_rarely_makes_a_feature():
    """Nine questions at a time, each with a 5% chance of a false find."""
    rng, asked, found = np.random.default_rng(5), 0, 0
    for _ in range(150):
        chances = [f["chance"] for f in told(rng.standard_t(4, len(SIGNALS))).values()]
        asked, found = asked + len(chances), found + sum(c < 0.05 for c in chances)
    assert asked == 900 and 18 <= found <= 72                                                # 45, but they are related


# ---------- Kronos ----------

class Known:
    """In the place of Kronos: simulates 20 closes from the size of the last moves. `view` is the share of the real move that it
    knows, `width` how wide its range is compared with the right one, once it is widened like that of Kronos."""

    def __init__(self, bars, view=0.0, width=1.0, seed=0):
        self.bars, self.view, self.width, self.asked = bars, view, width, []
        self.settings, self.rng = KronosSettings(), np.random.default_rng([seed, 9])

    def paths(self, i, h):
        self.asked.append((i, h))
        past, last = np.diff(np.log(self.bars.close[i - 200:i + 1])), self.bars.close[i]
        real = np.log(self.bars.close[i + 1:i + h + 1] / last)
        steps = self.rng.normal(0, past.std() * self.width * (1 - self.view ** 2) ** 0.5, (20, h))
        closes = last * np.exp(self.view * real + steps.cumsum(axis=1))
        middle = np.median(closes, axis=0)
        return middle + (closes - middle) / np.sqrt(WIDER[0] + WIDER[1] * np.arange(1, h + 1))


LONG = walk(30_000, seed=7)


def test_a_forecast_with_the_right_width_and_no_view():
    found = accuracy(LONG, Known(LONG), HORIZONS, 0, len(LONG))
    assert found["forecasts"] == 602 and found["should"] == 0.8                              # (30,000 - 480 - 48) / 49
    assert found["verdict"]["word"] == "No better than chance"
    assert [r["ok"] for r in found["verdict"]["reasons"]][:3] == [False, False, True]
    for score in found["horizons"]:
        assert abs(score["direction"] - 0.5) < 0.07 and abs(score["correlation"]) < 0.13
        assert abs(score["inside"] - found["should"]) < 0.06 and score["error"] > 1
        assert 0.95 < score["whole"] < 1.01                                                 # the usual moves must guess the width
        ranks = np.array(score["ranks"])
        assert len(ranks) == 21 and ranks.sum() == 602 and ranks.max() < 60                  # flat: 29 in each, give or take 16


def test_a_forecast_that_knows_something():
    found = accuracy(LONG, Known(LONG, view=0.7), HORIZONS, 0, len(LONG))
    assert found["verdict"]["word"] == "Better than chance" and [r["ok"] for r in found["verdict"]["reasons"][:2]] == [True, True]
    assert all(s["direction"] > 0.6 and s["correlation"] > 0.5 and s["error"] < 1 for s in found["horizons"])
    sure = found["horizons"][-1]["chances"]
    assert sure[0]["rose"] < 0.2 < 0.8 < sure[-1]["rose"] and sum(c["forecasts"] for c in sure) == 602


def test_the_range_is_judged_as_it_is_shown_and_the_rest_as_kronos_said_it():
    """The page puts every range around the last price. So where Kronos puts the middle must not count for the range, and how wide
    its own range is must not count for the direction."""
    starts = np.arange(1_000, 9_000, 24)
    ends = np.array([Known(LONG).paths(i, 24)[:, -1] for i in starts])
    middle, up = np.median(ends, axis=1, keepdims=True), 0.002 * LONG.close[starts][:, None]
    was, higher, wider = (research._score(LONG.close, starts, x, 24) for x in (ends, ends + up, middle + 1.5 * (ends - middle)))
    for name in ("direction", "error"):
        assert was[name] == pytest.approx(wider[name]) and was[name] != pytest.approx(higher[name], abs=.01)
    for name in ("inside", "whole", "ranks"):
        assert was[name] == pytest.approx(higher[name]) and was[name] != pytest.approx(wider[name], abs=.01)


@pytest.mark.parametrize("width, word", [(0.4, "too narrow"), (2.5, "too wide")])
def test_a_range_of_the_wrong_width(width, word):
    found = accuracy(LONG, Known(LONG, width=width), HORIZONS, 0, len(LONG))
    reason = found["verdict"]["reasons"][2]
    assert not reason["ok"] and word in reason["text"] and "80%" in reason["text"]
    assert found["horizons"][0]["whole"] > 1.05
    ends = np.array(found["horizons"][0]["ranks"])[[0, -1]].sum() / 602
    assert ends > 0.4 if width < 1 else ends < 0.02                                          # beside the paths, or never


def test_luck_rarely_looks_like_knowledge():
    words = [accuracy(bars, Known(bars, seed=seed), (1, 6, 12), 0, len(bars))["verdict"]["word"]
             for seed in range(120) for bars in [walk(1500, seed=100 + seed)]]
    assert words.count("Better than chance") <= 9                                            # 3 expected: one side of 5%


def test_forecasts_do_not_overlap_and_stay_between_the_limits():
    kronos, seen = Known(LONG), []
    accuracy(LONG, kronos, (1, 24), 5_001, 9_000, lambda *now: seen.append(now))
    asked = [i for i, _ in kronos.asked]
    assert asked[0] == 5_001 and set(np.diff(asked)) == {25} and {h for _, h in kronos.asked} == {24}
    assert len({i % 48 for i in asked}) == 48                                                 # at every half hour of the day
    assert 8_999 - 25 <= asked[-1] + 24 <= 8_999                                             # as far as there are real prices
    assert seen == [("Asking Kronos", k, len(asked)) for k in range(len(asked))]
    accuracy(LONG, early := Known(LONG), (1, 24), 0, 2_000)
    assert early.asked[0][0] == research.PAST                                                # from there on it knows usual moves


def test_prices_after_the_end_change_nothing():
    changed = LONG.close.copy()
    changed[9_000:] *= 1.5
    other = replace(LONG, close=changed)
    assert accuracy(LONG, Known(LONG), HORIZONS, 0, 9_000) == accuracy(other, Known(other), HORIZONS, 0, 9_000)


def test_the_usual_moves_were_over_when_the_forecast_was_made():
    starts, h, changed = np.array([5_000, 7_000]), 24, LONG.close.copy()
    ends = np.array([Known(LONG).paths(i, h)[:, -1] for i in starts])
    for i in starts:
        changed[i + 1:i + h] *= np.linspace(1, 1.2, h - 1)                                   # nothing but the way to the same end
    assert research._score(changed, starts, ends, h) == research._score(LONG.close, starts, ends, h)
    changed[starts - 100] *= 1.2
    assert research._score(changed, starts, ends, h) != research._score(LONG.close, starts, ends, h)


def test_long_files_are_sampled_evenly(monkeypatch):
    monkeypatch.setattr(research, "FORECASTS", 50)
    accuracy(LONG, kronos := Known(LONG), HORIZONS, 0, len(LONG))
    asked = np.array([i for i, _ in kronos.asked])
    assert len(asked) == 50 and np.diff(asked).min() >= 576 and asked[-1] >= len(LONG) - 2 * 48


def test_too_few_forecasts_are_refused():
    with pytest.raises(ValueError, match="only 29 forecasts"):
        accuracy(LONG, Known(LONG), HORIZONS, 0, research.PAST + 30 * 49 - 1)
    assert accuracy(LONG, Known(LONG), HORIZONS, 0, research.PAST + 30 * 49)["forecasts"] == 30


def test_the_distance_by_its_definition():
    rng = np.random.default_rng(6)
    x, y = rng.normal(size=(5, 7)), rng.normal(size=5)
    pairs = abs(x[:, :, None] - x[:, None, :]).sum(axis=(1, 2)) / (7 * 6)
    assert research._distance(x, y) == pytest.approx(np.abs(x - y[:, None]).mean(axis=1) - pairs / 2)


@pytest.mark.parametrize("ratios, words", [
    ((1.05, 1.13), "5% to 13% more"), ((1.1, 1.1), "10% more"), ((0.9, 0.95), "5% to 10% less"),
    ((0.98, 1.04), "between 2% less and 4% more")])
def test_ratios_in_words(ratios, words):
    assert research._against(np.array(ratios), "more", "less") == words


def test_kronos_is_judged_after_its_training_and_before_the_locked_prices():
    bars, lock = walk(60_000, start=CLEAN - 400 * DAY), None
    store = SimpleNamespace(holdout=lambda symbol: lock)
    first, last = validate.judged(bars, store)
    assert bars.utc[first] == CLEAN and (len(bars) - last) / (len(bars) - first) == pytest.approx(0.2, abs=0.001)
    lock = {"first": int(bars.utc[50_000]), "last": int(bars.utc[55_000]), "run": None, "runs": []}
    assert validate.judged(bars, store) == (first, 50_000)
    lock = {"first": int(bars.utc[-1]) + DAY, "last": int(bars.utc[-1]) + 9 * DAY, "run": None, "runs": []}
    assert validate.judged(bars, store) == (first, len(bars))                                # locked are other prices
    with pytest.raises(ValueError, match="newer prices"):
        validate.judged(walk(2_000, start=CLEAN - 400 * DAY), store)


# ---------- comparing runs ----------

def account(values, first=0, name="a"):
    day = (np.datetime64("2025-01-01") + np.arange(first, first + len(values))).astype(str).tolist()
    return {"curve": {"day": day, "net": list(values)}, "strategy": {"name": name}}


def test_runs_are_compared_on_the_days_they_share():
    moves = np.random.default_rng(8).normal(0, 0.01, 60)
    up, down, still = 100 * np.exp(np.cumsum(moves)), 100 * np.exp(-np.cumsum(moves)), np.full(60, 100.0)
    found = compare([account(up), account(down, 10), account(still, 5)])
    assert len(found["day"]) == 50 and found["day"][0] == "2025-01-11" and found["curves"].shape == (3, 50)
    assert found["curves"][0].tolist() == up[10:].tolist() and found["curves"][1].tolist() == down[:50].tolist()
    assert np.isnan(found["correlation"][0, 2])                                              # an account that never moves
    assert compare([account(up), account(down)])["correlation"][0, 1] == pytest.approx(-1)


@pytest.mark.parametrize("others, words", [
    ([account([])], "made no trades"), ([account(range(1, 61), 40)], "only 20 days in common"),
    ([account([*range(1, 59), 0, -5])], "lost its whole account")])
def test_runs_that_cannot_be_compared(others, words):
    with pytest.raises(ValueError, match=words):
        compare([account(range(100, 160)), *others])
