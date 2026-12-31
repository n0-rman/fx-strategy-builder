"""Looking closer: the longer statistics of a run, and the facts, cuts and removal of price files. The expected numbers are
worked out by hand."""
from dataclasses import replace

import numpy as np
import pytest
import test_api
from test_api import FILE, TRENDS, finished, get, post, study

from terminal import research, validate
from terminal.data import MIN_BARS, Bars, DataError, Dataset, part, statistics
from terminal.engine import Result, Trade

api, root, stand_in = test_api.api, test_api.root, test_api.stand_in          # its fixtures
HOUR, DAY = 3600, 86400
MONDAY = 1_704_067_200 + 12 * HOUR                      # 1 January 2024, 12:00 UTC


def trade(n, net, side=1, held=0, reason="stop", risk=100.0):
    """Trade `n`, over `held` bars after bar `n`, with the net result in money."""
    return Trade(side, n, n, n + held, 1.0, 1.0, 1.0, 1.0, 1.0, risk, 10_000.0, net, 0, 0, 0, 0, net, net / risk,
                 -0.5, 1.5, reason, False, False)


def made(times):
    n = len(times)
    flat = np.ones(n)
    return Bars(times, times, flat, flat, flat, flat, flat, flat * np.nan, HOUR, "EURUSD")


def looked(trades, equity, times=None, **net):
    times = MONDAY + DAY * np.arange(len(equity)) if times is None else times
    run = Result(trades, np.array(equity, float), np.array(equity, float), {}, 0)
    return research.closer(made(times), run, {"drawdown_days": 0} | net)


def row(found, name):
    return next(r for r in found["stats"] if r["name"] == name)


def test_statistics_by_side():
    # 40 trades: long wins of 200 and short losses of 100 take turns, then 10 long losses of 100
    trades = [trade(n, 200 if n % 2 == 0 else -100, 1 if n % 2 == 0 else -1, held=n % 2) for n in range(30)]
    trades += [trade(n, -100, held=4) for n in range(30, 40)]
    found = looked(trades, [10_000] * 45, drawdown_days=7)
    values = lambda name: [row(found, name)[side] for side in ("all", "long", "short")]
    assert values("Trades") == [40, 25, 15]
    assert values("Gross profit") == [3000, 3000, 0]
    assert values("Gross loss") == [-2500, -1000, -1500]
    assert values("Net profit") == [500, 2000, -1500]
    assert values("Won") == [0.375, None, None]                             # 15 of 40; 25 and 15 trades are too few
    assert values("Profit factor")[0] == pytest.approx(30 / 25)
    assert values("Average trade") == [12.5, None, None]
    assert values("Average win")[0] == 200 and values("Average loss")[0] == -100
    assert values("Largest win") == [200, 200, None] and values("Largest loss") == [-100, -100, -100]
    assert values("Longest run of losses") == [11, 10, 15] and values("Longest run of wins") == [1, 15, 0]
    assert values("Average time in a trade") == [1.375, 1.6, 1.0]          # (15 ones and 10 fours) / 40
    assert values("Longest time in a trade") == [4, 4, 1]
    assert values("Longest time without a new high") == [7, None, None]
    assert [r["kind"] for r in found["stats"][:3]] == ["count", "share", "money"]


def test_statistics_of_the_account():
    trades = [trade(0, 300 if n % 2 == 0 else -100) for n in range(30)]     # 3 R and -1 R in turn
    found = looked(trades, [10_000, 10_300, 10_200, 10_500, 10_400])       # Monday to Friday
    value = lambda name: row(found, name)["all"]
    assert value("Profit per day") == 600                                   # 3000 over 5 days
    assert value("Recovery factor") == 30                                   # 3000 over a fall of 100
    assert value("System quality number") == pytest.approx((1 / (2 * (30 / 29) ** 0.5)) * 30 ** 0.5)     # mean 1, sd 2.0342
    # 30 runs, 15 wins and 15 losses: expected 16, variance 450 * 420 / (900 * 29)
    assert value("Z-score of runs") == pytest.approx(14 / (450 * 420 / (900 * 29)) ** 0.5)
    # x = 0..4, y in hundreds = 0 3 2 5 4: Sxy = 10, Sxx = 10, Syy = 14.8
    assert value("R² of the account against a straight line") == pytest.approx(100 / 148)
    assert value("Largest loss in a day") == -100 and value("Months in profit") == 1.0


def test_too_little_to_say():
    found = looked([trade(0, 100)], [10_000, 10_100])
    values = {r["name"]: r["all"] for r in found["stats"]}
    assert values["Net profit"] == 100 and values["Largest loss"] is None and values["Largest loss in a day"] is None
    for name in ("Won", "Profit factor", "Average trade", "Recovery factor", "System quality number", "Z-score of runs",
                 "R² of the account against a straight line"):
        assert values[name] is None, name
    empty = looked([], [10_000, 10_000])
    assert empty["months"] == {"years": []} and empty["scatter"] == [] and empty["by"] == {"hold": [], "exit_hour": [],
                                                                                          "reason": []}
    assert empty["stats"][0]["all"] == 0


def test_months_and_groups():
    day = lambda date: int(np.datetime64(date + "T12:00", "s").astype(int))
    times = np.array([day(d) for d in ("2023-12-28", "2023-12-29", "2024-01-31", "2024-03-01")])
    trades = [trade(0, 100, held=0), trade(0, -50, held=1, reason="target"), trade(1, 100, held=2, reason="target")]
    found = looked(trades, [10_000, 11_000, 9_900, 10_395], times)
    first, second = found["months"]["years"]
    assert first["year"] == 2023 and first["months"][:11] == [None] * 11
    assert first["months"][11] == first["total"] == pytest.approx(0.1)
    assert second["months"] == [pytest.approx(-0.1), None, pytest.approx(0.05), *[None] * 9]
    assert second["total"] == pytest.approx(-0.055)                         # 10,395 after 11,000
    assert row(found, "Months in profit")["all"] == pytest.approx(2 / 3)
    assert [(g["label"], g["trades"]) for g in found["by"]["hold"]] == [("Same bar", 1), ("1 bar", 1), ("2 to 3 bars", 1)]
    assert [(g["label"], g["trades"]) for g in found["by"]["exit_hour"]] == [("12:00", 3)]
    stop, target = found["by"]["reason"]
    assert (stop["label"], stop["total_r"]) == ("stop", 1.0)
    assert (target["label"], target["win_rate"], target["expectancy_r"]) == ("target", 0.5, 0.25)
    assert found["scatter"] == [[-0.5, 1.5, 1.0], [-0.5, 1.5, -0.5], [-0.5, 1.5, 1.0]]


def test_the_scatter_is_spread_over_the_run():
    trades = [replace(trade(0, 100), r=n) for n in range(2500)]
    dots = looked(trades, [10_000, 10_000])["scatter"]
    assert len(dots) == 1000 and dots[0][2] == 0 and dots[-1][2] == 2499


def test_a_study_and_its_holdout_have_more(api):
    run = study(api, file=TRENDS)
    more = run["more"]
    assert row(more, "Trades")["all"] == run["figures"]["net"]["trades"] == len(more["scatter"])
    assert row(more, "Net profit")["all"] == pytest.approx(run["figures"]["net"]["money"])
    assert sum(g["trades"] for g in more["by"]["hold"]) == len(run["trades"])
    last = get(api, f"runs/{finished(api, post(api, 'jobs', kind='holdout', run=run['id'])['id'])['run']}")
    assert row(last["more"], "Trades")["all"] == len(last["trades"])


# ---------- price files ----------

def dataset(n=200, step=HOUR, start=MONDAY - 12 * HOUR):
    """Hourly bars from a Monday at 00:00 UTC: bodies of 1 pip except one of 101, each 3 pips from high to low."""
    times = start + step * np.arange(n)
    opens = np.full(n, 1.1)
    closes = opens + 0.0001
    closes[5] = opens[5] + 0.0101
    spread = np.where(np.arange(n) < 100, 0.0002, np.nan)
    bars = Bars(times, times, opens, np.maximum(opens, closes) + 0.0001, np.minimum(opens, closes) - 0.0001, closes,
                np.ones(n), spread, step, "EURUSD")
    return Dataset("whole", "made.csv", "EURUSD", "UTC", bars, [{"check": "gaps", "severity": "note", "count": 3,
                                                                 "message": "Missing: 3 bars.", "examples": []}])


def test_statistics_of_a_price_file():
    groups = {g["name"]: {r[0]: r[1:] for r in g["rows"]} for g in statistics(dataset())["groups"]}
    assert list(groups) == ["series", "ranges", "spread", "gaps", "quality"]
    assert groups["series"]["Bars"] == [200] and groups["series"]["First bar"] == [MONDAY - 12 * HOUR, "time"]
    ranges = groups["ranges"]
    assert ranges["Body: average"] == [pytest.approx(1.5), "pips"]                  # (199 + 101) / 200
    assert ranges["Body: average of the largest 1%"] == [pytest.approx(51), "pips"]          # 101 and 1
    assert ranges["High to low: smallest"] == [pytest.approx(3), "pips"]
    assert groups["spread"]["Bars with a spread"] == [100] and groups["spread"]["Spread: average"] == [pytest.approx(2), "pips"]
    assert groups["gaps"]["Gap from a close to the next open: largest"] == [pytest.approx(101), "pips"]
    assert groups["gaps"]["Longest pause without a bar"] == [0, "hours"]
    assert groups["quality"] == {"Missing: 3 bars.": [3]}


def test_a_part_of_a_price_file():
    whole = dataset()
    start = int(whole.bars.time[0])
    cut = part(whole, first=start + 10 * HOUR, last=start + 149 * HOUR)
    assert len(cut.bars) == 140 and cut.bars.time[0] == start + 10 * HOUR and cut.id != whole.id
    assert [q["check"] for q in cut.quality] == ["gaps", "cut"] and len(whole.quality) == 1
    newest = part(whole, bars=MIN_BARS)
    assert newest.bars.time[0] == start + (200 - MIN_BARS) * HOUR
    assert part(whole, first=start + 10 * HOUR, last=start + 149 * HOUR).id == cut.id
    longer = part(dataset(600), first=start + HOUR, step=4 * HOUR)          # the first 4 hours lost a bar, so they go
    assert longer.bars.step == 4 * HOUR and longer.bars.time[0] == start + 4 * HOUR
    for asked in ({"bars": MIN_BARS - 1}, {"first": start + 190 * HOUR}, {"step": 4 * HOUR}, {}):
        with pytest.raises(DataError):
            part(whole, **asked)


def test_the_routes_of_a_price_file(api):
    key = post(api, "datasets", **FILE)["id"]
    groups = get(api, f"datasets/{key}/statistics")["groups"]
    assert [g["name"] for g in groups] == ["series", "ranges", "spread", "gaps", "quality"]
    cut = post(api, f"datasets/{key}/part", bars=500, step=4 * HOUR)
    assert (cut["bars"], cut["step"]) == (500, 4 * HOUR) and get(api, "setup")["datasets"][0] == cut
    assert "number of seconds" in post(api, f"datasets/{key}/part", 400, step="x")["error"]
    assert post(api, f"datasets/{key}/part", 400, bars=0)["field"] == "bars"
    post(api, "datasets/0123/part", 404, bars=100)
    assert [d["id"] for d in post(api, f"datasets/{cut['id']}/remove")] == [key]
    post(api, f"datasets/{cut['id']}/remove", 404)


def test_a_price_file_that_a_run_needs_stays(api):
    run = study(api)
    assert "stays" in post(api, f"datasets/{run['data']['id']}/remove", 409)["error"]
    assert get(api, "setup")["datasets"][0]["id"] == run["data"]["id"]


def test_a_price_file_that_the_collection_needs_stays(api):
    key = post(api, "datasets", **FILE)["id"]
    api.store.add_entry([], [], {}, {}, name="cross", symbol="EURUSD", step=HOUR, dataset=key, text="x", source="yours",
                        since=0)
    assert "collection" in post(api, f"datasets/{key}/remove", 409)["error"]


def test_a_shorter_file_is_no_way_round_the_locked_prices(api):
    run = study(api, file=TRENDS)
    lock = api.store.holdout("EURUSD")
    cut = post(api, f"datasets/{run['data']['id']}/part", first=lock["first"] - 3000 * HOUR)     # this file is in UTC
    bars = api.store.dataset(cut["id"]).bars
    start, end = validate.locked_part(bars, lock)
    assert bars.utc[start] == lock["first"] and end == len(bars)
    job = finished(api, post(api, "jobs", kind="study", dataset=cut["id"], strategy={"file": "cross.yaml"})["id"])
    again = get(api, f"runs/{job['run']}")
    assert api.store.holdout("EURUSD")["first"] == lock["first"]
    assert all(t["signal"] < lock["first"] for t in again["trades"])
    only = post(api, f"datasets/{run['data']['id']}/part", first=lock["first"])
    job = finished(api, post(api, "jobs", kind="study", dataset=only["id"], strategy={"file": "cross.yaml"})["id"])
    assert job["state"] == "failed" and "locked prices" in job["error"]
