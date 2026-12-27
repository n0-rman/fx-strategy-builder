"""Price files: every fault a real export can have is found, the clock is worked out or asked for, and no label looks ahead."""
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np
import pytest

from terminal.data import (DAY, FIELDS, PRICES, SESSIONS, WEEK, Bars, DataError, future_times, is_open, load, regimes, resample,
                           sessions, trading_days)

HALF_HOUR, HOUR = 1800, 3600
UTC, NEW_YORK, LONDON, TOKYO = timezone.utc, ZoneInfo("America/New_York"), ZoneInfo("Europe/London"), ZoneInfo("Asia/Tokyo")
CLOCKS = {"UTC": 0, "UTC+2": 2, "UTC-5": -5, "UTC+5:30": 5.5, "UTC-3:30": -3.5, "Europe/London": LONDON,
          "Europe/Berlin": ZoneInfo("Europe/Berlin"), "America/New_York": NEW_YORK, "New York +7h": NEW_YORK,
          "America/Chicago": ZoneInfo("America/Chicago"), "Australia/Sydney": ZoneInfo("Australia/Sydney")}


# ---------- a made-up market; its hours and clocks come from datetime, so they can disagree with the module ----------

def seconds(*when, zone=UTC):
    return int(datetime(*when, tzinfo=zone).timestamp())


SUNDAY = seconds(2025, 1, 5)


def trades(t, opening=17, closing=17, pause=False):
    """Sunday 17:00 to Friday 17:00 New York. Gold opens at 18:00 and pauses for an hour every day."""
    d = datetime.fromtimestamp(t, NEW_YORK)
    if d.weekday() == 5 or (d.weekday() == 6 and d.hour < opening) or (d.weekday() == 4 and d.hour >= closing):
        return False
    return not (pause and d.hour == 17)


def market(weeks, step=HALF_HOUR, start=SUNDAY, **hours):
    return np.array([t for t in range(start, start + weeks * WEEK, step) if trades(t, **hours)])


def printed(utc, clock):
    """What a file on this clock shows."""
    zone, extra = CLOCKS[clock], 7 * HOUR if clock == "New York +7h" else 0
    if isinstance(zone, int | float):
        return utc + int(zone * HOUR)
    ahead = {h: int(datetime.fromtimestamp(h * HOUR, zone).utcoffset().total_seconds()) for h in set((utc // HOUR).tolist())}
    return utc + np.array([ahead[h] for h in (utc // HOUR).tolist()]) + extra


def export(utc, clock="UTC+2", price=1.1, decimals=5, spread=lambda rng, n: rng.integers(1, 10, n), seed=1):
    """The columns of a price file with these bars: a random walk, more ticks at some hours, a spread of 1 to 9 points."""
    rng, n = np.random.default_rng(seed), len(utc)
    close = price * np.exp(np.cumsum(rng.normal(0, 4e-4, n)))
    start = np.r_[price, close[:-1]]
    wick = rng.uniform(0, 3e-4, (2, n)) * price
    columns = dict(open=start, high=np.maximum(start, close) + wick[0], low=np.minimum(start, close) - wick[1], close=close)
    ticks = 1500 + 1000 * np.sin(utc % DAY / DAY * 2 * np.pi)
    return dict(time=printed(utc, clock), **{k: np.round(v, decimals) for k, v in columns.items()},
                volume=np.round(ticks * rng.uniform(0.8, 1.2, n)), spread=spread(rng, n).astype(float))


def read(columns, clock=None, spread_unit=None, written=4e9, symbol="EURUSD"):
    """`load`, given what arrives from the page: lists, with null for an empty cell."""
    lists = {k: [None if x != x else x for x in np.asarray(v).tolist()] for k, v in columns.items()}
    return load(lists, "file.csv", symbol, clock, spread_unit, written)


def rows(columns, keep):
    return {k: v[keep] for k, v in columns.items()}


def put(columns, field, where, value):
    columns = {k: v.copy() for k, v in columns.items()}
    columns[field] = columns[field].astype(float)
    columns[field][where] = value
    return columns


def scale(columns, where, factor):
    for field in PRICES:
        columns = put(columns, field, where, columns[field][where] * factor)
    return columns


def swap(columns, where):
    return put(put(columns, "high", where, columns["low"][where]), "low", where, columns["high"][where])


def freeze(columns, start, end):
    for field in PRICES:
        columns = put(columns, field, slice(start, end), columns["close"][start])
    return columns


def add(columns, *extra, **changes):
    """The same rows again at the end of the file, perhaps with other values."""
    return {k: np.r_[v, v[list(extra)] + changes.get(k, 0)] for k, v in columns.items()}


YEAR = market(48)
FILE = export(YEAR)
T, N = FILE["time"], len(YEAR)
TUESDAY = int(np.searchsorted(T, seconds(2025, 6, 10, 8)))
SHUFFLED = np.random.default_rng(3).permutation(N)
MONTHS = np.array([datetime.fromtimestamp(t, UTC).month for t in T.tolist()])
EVENING = np.array([datetime.fromtimestamp(t, NEW_YORK).hour >= 20 for t in YEAR.tolist()])


# ---------- a good file ----------

def test_a_good_file_becomes_bars():
    dataset = read(FILE)
    bars = dataset.bars
    assert (dataset.name, dataset.symbol, dataset.clock) == ("file.csv", "EURUSD", "UTC+2")
    assert (bars.symbol, bars.step, len(bars)) == ("EURUSD", 1800, N)
    assert np.array_equal(bars.time, T) and np.array_equal(bars.utc, YEAR) and bars.time.dtype == bars.utc.dtype == np.int64
    for field in (*PRICES, "volume"):
        assert (getattr(bars, field) == FILE[field]).all() and getattr(bars, field).dtype == np.float64
    assert bars.spread == pytest.approx(FILE["spread"] * 1e-5)
    assert [(q["check"], q["severity"]) for q in dataset.quality] == [("clock", "note"), ("spread", "note")]
    assert json.loads(json.dumps(dataset.quality)) == dataset.quality


def test_the_id_depends_on_the_bars_and_nothing_else():
    same, backwards = read(FILE).id, slice(None, None, -1)
    assert len(same) == 16 and int(same, 16)
    assert {read(columns).id for columns in (rows(FILE, backwards), rows(FILE, SHUFFLED), add(FILE, 5, 700))} == {same}
    versions = add(FILE, 5, 5, close=np.array([1e-5, 2e-5]), high=1e-3)
    assert read(versions).id == read(rows(versions, backwards)).id != same
    others = [read(put(FILE, "close", 777, FILE["close"][777] + 1e-5)), read(put(FILE, "spread", 5, 99)), read(FILE, "UTC+1"),
              read(FILE, symbol="GBPUSD"), read(rows(FILE, slice(1, None)))]
    assert len({same, *(d.id for d in others)}) == 6


# ---------- faults that are repaired or listed ----------

def left_out(check, i):
    """One bar with this fault is left out, which leaves a hole."""
    return {check: ("warn", 1, T[i]), "gaps": ("note", 1, T[i])}


@pytest.mark.parametrize("fault, found", [
    (add(FILE, 1000, 2000), {"order": ("note", 1, T[1000]), "duplicates": ("note", 2, T[1000])}),
    (add(FILE, 1000, 2000, high=1e-3), {"order": ("note", 1, T[1000]), "duplicates": ("warn", 2, T[1000])}),
    (put(FILE, "close", slice(100, 141), np.nan), {"unreadable": ("warn", 41, T[100]), "gaps": ("warn", 41, T[100])}),
    (put(FILE, "time", 300, np.nan), {"unreadable": ("warn", 1, T[299]), "gaps": ("note", 1, T[300])}),     # the bar before it
    (put(FILE, "high", 300, np.inf), left_out("unreadable", 300)),
    (swap(FILE, 5000), left_out("prices", 5000)),
    (scale(FILE, 7000, 10), left_out("prices", 7000)),
    (scale(FILE, 7000, 0.1), left_out("prices", 7000)),
    (put(FILE, "low", 7000, 0), left_out("prices", 7000)),
    (put(FILE, "open", 7000, FILE["high"][7000] + 1e-5), left_out("prices", 7000)),
    (scale(FILE, slice(N // 2, None), 0.72), {"level": ("warn", 1, T[N // 2])}),                            # a crash can be true
    (add(FILE, 3000, time=420), {"order": ("note", 1, T[3000] + 420), "timeframe": ("warn", 1, T[3000] + 420)}),
    (rows(FILE, np.arange(N) != TUESDAY), {"gaps": ("note", 1, T[TUESDAY])}),
    (rows(FILE, np.r_[:TUESDAY, TUESDAY + 16:N]), {"gaps": ("warn", 16, T[TUESDAY])}),
    (rows(FILE, np.r_[:TUESDAY, TUESDAY + 240:N]), {"gaps": ("warn", 240, T[TUESDAY])}),
    (rows(FILE, np.arange(N) % 61 != 7), {"gaps": ("warn", 189, T[7])}),                                    # many small holes
    (rows(FILE, ~EVENING), {"pause": ("warn", EVENING.sum(), T[EVENING][0])}),                              # in every week
    (freeze(FILE, 9000, 9011), {"stuck": ("warn", 1, T[9000])}),
    (put(freeze(FILE, 9000, 9011), "high", slice(9000, 9011), FILE["close"][9000] + 1e-4), {}),             # it moved
    (put(FILE, "high", 8000, FILE["high"][8000] + 0.006), {"spikes": ("warn", 1, T[8000])}),
    (put(FILE, "low", 8000, FILE["low"][8000] - 0.012), {"spikes": ("warn", 1, T[8000])}),
    (put(FILE, "volume", slice(None), 0), {"volume": ("warn", N)}),
    (put(FILE, "volume", slice(50, 53), np.nan), {"volume": ("note", 3, T[50])}),
    (add(FILE, 238, time=2 * HOUR), {"order": ("note", 1, T[238] + 2 * HOUR), "closed": ("note", 1, T[238] + 2 * HOUR)}),
    (add(FILE, *range(200, 240), time=DAY), {"order": ("note", 1, T[200] + DAY), "closed": ("warn", 40, T[200] + DAY)}),
    (rows(FILE, slice(None, None, -1)), {"order": ("note", N)}),
    (rows(FILE, SHUFFLED), {"order": ("note", (np.diff(SHUFFLED) < 0).sum(), T[SHUFFLED][1:][np.diff(SHUFFLED) < 0][0])}),
])
def test_faults_are_repaired_or_listed(fault, found):
    """Every finding with its first example, and nothing else."""
    quality = [q for q in read(fault).quality if q["check"] not in ("clock", "spread")]
    assert {q["check"]: (q["severity"], q["count"], *q["examples"][:1]) for q in quality} == found
    assert not any(q["message"].startswith("1 bars") or " 1 bars" in q["message"] or len(q["examples"]) > 5 for q in quality)


def test_repairs_leave_the_other_bars_alone():
    broken = put(swap(scale(FILE, 7000, 10), 5000), "close", slice(100, 110), np.nan)
    broken = add(add(broken, 1, 2, 3), 3000, time=420)                  # three bars twice, one between two others
    broken = rows(broken, np.random.default_rng(4).permutation(N + 4))
    assert read(broken).id == read(rows(FILE, ~np.isin(np.arange(N), [5000, 7000, *range(100, 110)]))).id


def test_of_two_versions_the_one_with_more_ticks_is_kept():
    for more, kept in ((500, 2e-5), (-500, 0)):
        bars = read(add(FILE, 1000, close=2e-5, high=1e-3, volume=more)).bars
        assert len(bars) == N and bars.close[1000] == pytest.approx(FILE["close"][1000] + kept)


def test_weekends_filled_with_the_last_price_are_left_out():
    grid = np.arange(YEAR[0], YEAR[-1] + 1, HALF_HOUR)
    last, real = np.searchsorted(YEAR, grid, side="right") - 1, np.isin(grid, YEAR)
    filled = {**{f: np.where(real, FILE[f][last], FILE["close"][last]) for f in PRICES}, "time": printed(grid, "UTC+2"),
              **{f: np.where(real, FILE[f][last], 0) for f in ("volume", "spread")}}
    dataset = read(filled)
    assert dataset.id == read(FILE).id
    assert (dataset.quality[0]["check"], dataset.quality[0]["count"]) == ("filler", (~real).sum())


def test_rounding_noise_is_no_fault():
    """Arithmetic in a spreadsheet moves the last of 16 digits, and a high ends up below the close."""
    top = np.maximum(FILE["open"], FILE["close"])
    dataset = read(put(FILE, "high", slice(None), top * (1 - 2e-16)))
    assert [q["check"] for q in dataset.quality] == ["clock", "spread"] and (dataset.bars.high == top).all()


def test_a_fast_move_with_the_ticks_of_news_is_no_fault():
    """Up to a point: 300 pips in half an hour are worth a look, whatever the volume."""
    for wick, listed in ((0.006, False), (0.03, True)):
        news = put(put(FILE, "high", 8000, FILE["high"][8000] + wick), "volume", 8000, 9000)
        assert ("spikes" in {q["check"] for q in read(news).quality}) == listed


def test_quiet_minutes_do_not_make_a_file_useless():
    """Without a tick there is no bar. Eight percent of a file may be missing like that, but not in longer holes."""
    utc = market(6, 300)
    there = np.random.default_rng(7).random(len(utc)) > 0.08
    there[[0, -1]] = True
    gaps = read(rows(export(utc), there), "UTC+2").quality[1]
    assert (gaps["check"], gaps["severity"], gaps["count"]) == ("gaps", "warn", (~there).sum())
    assert "8% of the file" in gaps["message"]


def test_a_year_with_fewer_ticks_is_mentioned():
    utc = market(100, HOUR)
    columns = export(utc, "New York +7h")
    columns["volume"] *= np.where(utc < seconds(2026, 1, 1), 1, 3)
    note = {q["check"]: q for q in read(columns).quality}["volume level"]
    assert note["severity"] == "note" and "ticks in 2026 but" in note["message"] and "in 2025." in note["message"]


def test_christmas_and_new_year_are_no_holes():
    utc = market(8, start=seconds(2025, 11, 23))
    utc = utc[~np.isin([datetime.fromtimestamp(t, NEW_YORK).strftime("%m-%d") for t in utc.tolist()], ["12-25", "01-01"])]
    dataset = read(export(utc, "Europe/Berlin"), "Europe/Berlin")
    gaps = {q["check"]: q for q in dataset.quality}["gaps"]
    assert (gaps["severity"], gaps["count"]) == ("note", 96) and "96 around Christmas" in gaps["message"]


# ---------- files that cannot be used ----------

@pytest.mark.parametrize("fault, check, words", [
    (put(FILE, "close", slice(100, 300), np.nan), "unreadable", "200 of"),
    (put(FILE, "time", slice(None), T * 1000), "unreadable", "readable time"),              # milliseconds
    (add(FILE, *range(1000, 1030), close=1e-5, high=1e-3), "duplicates", "two sources"),
    (swap(FILE, slice(None)), "prices", "right columns"),
    (scale(FILE, slice(None), -1), "prices", "impossible prices"),
    (scale(FILE, slice(5000, 5200), 0), "prices", "200 bars have impossible prices"),
    (scale(FILE, slice(N // 2, None), 100), "level", datetime.fromtimestamp(T[N // 2], UTC).strftime("%Y-%m-%d")),
    (rows(FILE, (T % HOUR == 0) | ~np.isin(MONTHS, [6, 7, 8])), "timeframe", "2025-06-01 23:00"),
    (rows(FILE, (T % HOUR == 0) | (np.arange(N) < N - 144)), "timeframe", "71 are not"),    # hourly in the last three days
    (add(FILE, *range(0, 3000, 100), time=420), "timeframe", "30 are not"),
    (rows(FILE, MONTHS != 6), "gaps", "without holes"),
    (add(FILE, 0, time=-30 * 365 * DAY), "gaps", "wrong date"),
])
def test_files_that_cannot_be_used_say_why(fault, check, words):
    with pytest.raises(DataError, match=words) as e:
        read(fault, clock="UTC+2")
    assert [q["check"] for q in e.value.quality if q["severity"] == "reject"] == [check] and not e.value.choices
    assert e.value.quality[-1]["examples"] or check == "unreadable"


@pytest.mark.parametrize("columns, field, words", [
    ([1, 2], "time", "no column for time"),
    ({k: v for k, v in FILE.items() if k != "low"}, "low", "no column for low"),
    ({**FILE, "low": 5}, "low", "no column for low"),
    ({**FILE, "low": FILE["low"][1:]}, None, "not equally long"),
    ({**FILE, "low": [10 ** 400] * N}, None, "more than 300 digits"),
    ({k: [] for k in FILE}, None, "Only 0 bars"),
    ({k: [[1], {"a": 2}, "x", None] * 20 for k in FILE}, None, "80 of 80 rows"),
    (rows(FILE, slice(0, 2)), None, "Only 2 bars"),
    (rows(FILE, slice(0, 63)), None, "Only 63 bars"),
    ({**FILE, "time": T[0] + np.arange(N) * 5}, None, "5-second bars"),
    (rows(FILE, np.arange(0, N, 240)), None, "7-day bars"),
])
def test_columns_that_make_no_file(columns, field, words):
    if isinstance(columns, dict):
        columns = {k: v.tolist() if isinstance(v, np.ndarray) else v for k, v in columns.items()}
    with pytest.raises(DataError, match=words) as e:
        load(columns, "x", "EURUSD", "UTC+2")
    assert e.value.field == field


def test_64_bars_are_enough():
    assert len(read(rows(FILE, slice(0, 64)), "UTC+2").bars) == 64


def test_the_instrument_has_to_be_named():
    with pytest.raises(DataError, match="instrument") as e:
        read(FILE, symbol="")
    assert e.value.field == "symbol"


def test_a_bar_that_was_still_forming_is_left_out():
    end = int(YEAR[-1]) + HALF_HOUR
    assert len(read(FILE, written=end).bars) == N
    unfinished = read(FILE, written=end - 1)
    assert (unfinished.bars.time == T[:-1]).all() and unfinished.id == read(rows(FILE, slice(0, -1))).id
    found = {q["check"]: q for q in unfinished.quality}["unfinished"]
    assert (found["severity"], found["count"], found["examples"]) == ("note", 1, [T[-1]])
    ahead = {q["check"]: q for q in read(FILE, written=end - 3 * HOUR).quality}["unfinished"]
    assert (ahead["severity"], ahead["count"]) == ("warn", 6)
    for columns, written in ((FILE, 0), ({**FILE, "time": T + 520 * WEEK}, None)):          # by default it was saved just now
        with pytest.raises(DataError, match="Only 0 bars") as e:
            read(columns, "UTC+2", written=written)
        assert e.value.quality[-1]["count"] == N


# ---------- the clock ----------

@pytest.mark.parametrize("clock", CLOCKS)
def test_the_clock_is_found(clock):
    """48 weeks hold both changes of summer time, on their different dates in America and Europe."""
    columns = export(YEAR, clock)
    dataset = read(columns)
    assert dataset.clock == clock and (dataset.bars.utc == YEAR).all() and (dataset.bars.time == columns["time"]).all()
    assert [q["check"] for q in dataset.quality] == ["clock", "spread"]


@pytest.mark.parametrize("step, clock", [(300, "UTC-3:30"), (900, "Europe/London"), (HOUR, "UTC+5:30"), (HOUR, "UTC"),
                                         (4 * HOUR, "New York +7h"), (DAY, "New York +7h")])
def test_other_timeframes(step, clock):
    utc = market(14, step)
    if step > HOUR:                                     # these are lined up with the day of the clock, which has summer time
        days = [seconds(2025, 1, 6) + d * DAY for d in range(300) if d % 7 < 5]
        utc = np.array([seconds(*datetime.fromtimestamp(d - DAY, UTC).timetuple()[:3], 17, zone=NEW_YORK) + s
                        for d in days for s in range(0, DAY, step)])
    dataset = read(export(utc, clock))
    assert dataset.bars.step == step and (dataset.bars.utc == utc).all()
    assert [q["check"] for q in dataset.quality] == ["clock", "spread"]


def test_a_long_bar_begins_when_the_market_opens():
    """In summer the market opens at 23:00 on this clock. The 4-hour bar around that is printed as 20:00 and belongs to Monday."""
    utc = market(48, HOUR)
    file = resample(read(export(utc, "UTC+2")).bars, 4 * HOUR)
    bars = read({f: getattr(file, f) for f in FIELDS if f != "utc"}, "UTC+2", "price").bars
    assert (bars.time == file.time).all() and (bars.utc == file.utc).all()
    assert set(((trading_days(bars.utc) + 3) % 7).tolist()) == {0, 1, 2, 3, 4}


def test_hours_that_never_trade_are_no_holes():
    gold = market(48, opening=18, pause=True)
    dataset = read(export(gold, "New York +7h", 2650, 2), symbol="XAUUSD")
    assert dataset.clock == "New York +7h" and (dataset.bars.utc == gold).all()
    assert [(q["check"], q["severity"]) for q in dataset.quality] == [("clock", "note"), ("pause", "note"), ("spread", "note")]


def test_an_unclear_clock_is_asked_for_and_not_guessed():
    """In winter Berlin is on UTC+1. New York +6h is as well, but not on the three days before its own clocks change."""
    utc = market(12, start=seconds(2025, 10, 27))
    for part in (utc, utc[-400:]):                      # clocks that disagree; too few weekends
        with pytest.raises(DataError, match="Which clock") as e:
            read(export(part, "Europe/Berlin"))
        assert e.value.field == "clock" and set(e.value.choices) == {"UTC+1", "Europe/Berlin", "New York +6h"}
    answered = read(export(utc, "Europe/Berlin"), "Europe/Berlin")
    assert answered.clock == "Europe/Berlin" and (answered.bars.utc == utc).all()
    assert answered.quality[0]["severity"] == "note"


def test_no_question_when_every_answer_means_the_same():
    utc = market(5)
    dataset = read(export(utc, "Europe/Berlin"))
    assert (dataset.bars.utc == utc).all() and "same moments" in dataset.quality[0]["message"]


@pytest.mark.parametrize("hours", [{"closing": 16}, {"opening": 18}, {"opening": 18, "closing": 16}])
def test_other_trading_hours_lead_to_a_question(hours):
    """Seen from its closing time alone, or its opening time alone, such a file would be on a clock an hour off."""
    utc = market(48, **hours)
    columns = export(utc, "Europe/Berlin")
    with pytest.raises(DataError, match="fit no clock I know") as e:
        read(columns)
    assert "Europe/Berlin" in e.value.choices
    answered = read(columns, "Europe/Berlin")
    assert (answered.bars.utc == utc).all() and answered.quality[0]["severity"] == "warn"
    assert "weekly closing and opening times fit" in answered.quality[0]["message"]


def test_a_clock_that_changes_part_way_is_asked_for():
    columns = export(YEAR, "UTC")
    columns["time"] += np.where(np.arange(N) < TUESDAY, 0, HOUR)
    with pytest.raises(DataError, match="fit no clock I know") as e:
        read(columns)
    assert e.value.field == "clock" and {"UTC", "UTC+1"} <= set(e.value.choices)


def test_no_window_of_a_file_gets_a_wrong_clock():
    rng, right = np.random.default_rng(2), 0
    for _ in range(150):
        clock, weeks = rng.choice(list(CLOCKS)), rng.integers(3, 30)
        first = rng.integers(0, N - 240 * weeks)
        utc = YEAR[first:first + 240 * weeks]
        columns = export(utc, clock)
        try:
            assert (read(columns).bars.utc == utc).all()
            right += 1
        except DataError as e:
            assert e.field == "clock" and any((read(columns, choice).bars.utc == utc).all() for choice in e.choices)
    assert right > 120


def test_a_chosen_clock_is_checked():
    wrong = read(FILE, "UTC-10")
    assert {q["check"]: q["severity"] for q in wrong.quality[:3]} == {"clock": "warn", "closed": "warn", "pause": "warn"}
    assert wrong.quality[0]["message"] == "You chose UTC-10, but the weekly closing and opening times fit UTC+2."
    for unknown in ("Mars", "UTC+15", "UTC+", "UTC+٣", "New York", "Europe", "../UTC", "tzlocal()", "dateutil/Europe/Berlin",
                    "\0", "x" * 5000, 5, ["UTC"]):
        with pytest.raises(DataError, match="I don't know the clock") as e:
            read(FILE, unknown)
        assert e.value.field == "clock" and e.value.choices == ["UTC+2"]


def test_a_clock_that_never_shows_a_time_of_the_file_is_not_used():
    """On 30 March 2025 clocks in Berlin went from 2:00 to 3:00. A bar in between would get the same moment as the next one."""
    columns = export(YEAR, "Europe/Berlin")
    columns = add(columns, 0, 1, time=seconds(2025, 3, 30, 2) - columns["time"][0])
    for clock, words in ((None, "These fit: Europe/Berlin"), ("Europe/Berlin", "never shows")):
        with pytest.raises(DataError, match=words) as e:
            read(columns, clock)
        assert e.value.field == "clock"


# ---------- the spread ----------

def between(low, high, unit):
    return lambda rng, n: rng.integers(low, high, n) * unit


@pytest.mark.parametrize("price, decimals, spread, unit, size, message", [
    (1.1, 5, between(1, 10, 1), None, 1e-5, "read as points: 0.50 pips"),
    (1.1, 4, between(1, 4, 1), None, 1e-4, "read as points: 2.00 pips"),                    # without a tenth of a pip
    (1.1, 6, between(1, 10, 1), None, 1e-5, "read as points: 0.50 pips"),                   # halfway between bid and ask
    (1.1, 5, between(3, 8, 0.1), None, 1e-4, "read as pips: 0.50 pips"),                    # less than a point, if in points
    (1.1, 5, between(8, 13, 1e-5), None, 1, "read as price: 1.00 pips"),
    (150, 3, between(8, 13, 1), None, 1e-3, "read as points: 1.00 pips"),
    (150, 4, between(8, 13, 1), None, 1e-3, "read as points: 1.00 pips"),
    (150, 3, between(8, 13, 0.1), "pips", 1e-2, "read as pips: 1.00 pips"),
    (2650, 2, between(24, 29, 1), None, 1e-2, "read as points: 2.60 pips"),
    (2650, 2, between(24, 29, 0.01), "price", 1, "read as price: 2.60 pips"),
    (1.1, 5, between(900, 1100, 1), "points", 1e-5, "That is a lot: check the unit."),
    (1.1, 5, between(3, 8, 0.1), "points", 1e-5, "less than the last digit of the price: check the unit."),
])
def test_the_spread_is_turned_into_a_price(price, decimals, spread, unit, size, message):
    utc = market(5)
    dataset = read(export(utc, price=price, decimals=decimals, spread=spread), spread_unit=unit)
    assert dataset.bars.spread == pytest.approx(export(utc, spread=spread)["spread"] * size)
    note = dataset.quality[-1]
    assert note["check"] == "spread" and message in note["message"]
    assert note["severity"] == ("warn" if "check the unit" in message else "note")
    assert f"A pip is { {1.1: '0.0001', 150: '0.01', 2650: '0.1'}[price]} here." in note["message"]


@pytest.mark.parametrize("price, decimals, spread, choices", [
    (150, 3, between(8, 13, 0.1), ["points", "pips"]),
    (2650, 2, between(24, 29, 0.01), ["pips", "price"]),
    (1.1, 5, between(10, 11, 1), ["points", "pips"]),                                       # always 10
    (1.1, 5, between(2000, 4000, 1), ["points", "pips", "price"]),                          # no unit makes sense
])
def test_an_unclear_spread_is_asked_for(price, decimals, spread, choices):
    columns = export(market(5), price=price, decimals=decimals, spread=spread)
    for unit, words in ((None, "Which unit"), ("dollars", "points, pips or price"), (["pips"], "points, pips or price")):
        with pytest.raises(DataError, match=words) as e:
            read(columns, spread_unit=unit)
        assert e.value.field == "spread_unit" and e.value.choices == (["points", "pips", "price"] if unit else choices)
        assert [q["check"] for q in e.value.quality] == ["clock"]


def test_bars_without_a_spread():
    some = read(put(put(FILE, "spread", 5, 0), "spread", 6, np.nan))
    assert np.isnan(some.bars.spread).nonzero()[0].tolist() == [5, 6]
    assert some.quality[-1]["count"] == 2 and some.quality[-1]["examples"] == [T[5], T[6]]
    for columns in ({k: v for k, v in FILE.items() if k != "spread"}, put(FILE, "spread", slice(None), 0)):
        none = read(columns)
        assert np.isnan(none.bars.spread).all() and "has no spread" in none.quality[-1]["message"]


# ---------- the times after the last bar ----------

@pytest.mark.parametrize("clock", ["UTC", "Europe/Berlin", "New York +7h"])
@pytest.mark.parametrize("end", [(2025, 2, 14, 21), (2025, 7, 16, 9), (2025, 9, 5, 20), (2025, 11, 28, 21, 30)])
@pytest.mark.parametrize("weeks", [2, 4, 48])
def test_forecast_times_are_the_next_bars(clock, end, weeks):
    """Also after a year of history, in which the market opened at other hours in summer than in winter."""
    utc = market(52)
    last = int(np.searchsorted(utc, seconds(*end), side="right"))
    times = printed(utc, clock)
    assert future_times(times[max(0, last - 240 * weeks):last].tolist(), 300, HALF_HOUR) == times[last:last + 300].tolist()


def test_forecast_times_without_a_week_of_history():
    times = T[:300].tolist()
    assert future_times(times, 3, HALF_HOUR) == [times[-1] + HALF_HOUR * i for i in (1, 2, 3)]


def test_forecast_times_that_cannot_be_known():
    with pytest.raises(ValueError, match="too few bars at regular times"):
        future_times([0, 9 * DAY + 60], 100, 60)


# ---------- longer bars ----------

def small(utc, **changes):
    n = len(utc)
    values = dict(open=np.arange(n) + 10., high=np.arange(n) + 13., low=np.arange(n) + 8., close=np.arange(n) + 11.,
                  volume=np.full(n, 2.), spread=np.arange(n) * 1e-5)
    return Bars(np.array(utc), np.array(utc), **{**values, **changes}, step=HALF_HOUR, symbol="EURUSD")


def test_longer_bars_by_hand():
    noon = seconds(2025, 3, 4, 12)
    bars = small([noon + i * HALF_HOUR for i in (1, 2, 3, 6, 7)], spread=np.array([np.nan, 1., 4., 3., np.nan]))
    hours = resample(bars, HOUR)
    assert (hours.step, hours.symbol) == (HOUR, "EURUSD")
    assert hours.time.tolist() == [noon, noon + HOUR, noon + 3 * HOUR]
    assert hours.utc.tolist() == [noon + HALF_HOUR, noon + HOUR, noon + 3 * HOUR]           # when the first price was made
    assert (hours.open.tolist(), hours.high.tolist()) == ([10, 11, 13], [13, 15, 17])
    assert (hours.low.tolist(), hours.close.tolist()) == ([8, 9, 11], [11, 13, 15])
    assert hours.volume.tolist() == [2, 4, 4] and np.isnan(hours.spread[0]) and hours.spread[1:].tolist() == [2.5, 3]
    assert hours.time.dtype == hours.utc.dtype == np.int64 and hours.volume.dtype == np.float64
    assert resample(bars, HALF_HOUR) is bars


@pytest.mark.parametrize("step", [HOUR, 4 * HOUR, DAY])
@pytest.mark.parametrize("clock", ["UTC+2", "New York +7h"])
def test_longer_bars_never_change_once_they_are_there(step, clock):
    """At every moment around a weekend: exactly the bars that no later price touches, with the values they keep."""
    bars = read(export(YEAR, clock)).bars
    day = [(datetime.fromtimestamp(t, NEW_YORK) + timedelta(hours=7)).date().toordinal() - 719163 for t in YEAR.tolist()]
    label = np.array(day) * DAY if step == DAY else bars.time // step * step
    whole = resample(bars, step)
    assert (whole.time == np.unique(label)[:len(whole)]).all()
    friday = int(np.searchsorted(YEAR, seconds(2025, 6, 13, 21)))
    for end in range(friday - 60, friday + 60):
        longer = resample(bars.cut(end), step)
        assert len(longer) == len(set(label[:end].tolist()) - set(label[end:].tolist()))
        assert all(np.array_equal(getattr(longer, f), getattr(whole.cut(len(longer)), f)) for f in FIELDS)
    k = 77
    members = label == whole.time[k]
    assert whole.utc[k] == YEAR[members][0] and whole.close[k] == bars.close[members][-1]
    assert whole.high[k] == bars.high[members].max() and whole.low[k] == bars.low[members].min()
    assert whole.volume[k] == bars.volume[members].sum()


def test_a_day_is_a_trading_day():
    days = resample(read(export(YEAR, "UTC")).bars, DAY)
    assert {datetime.fromtimestamp(t, UTC).weekday() for t in days.time.tolist()} == {0, 1, 2, 3, 4}
    assert all(datetime.fromtimestamp(t, NEW_YORK).hour == 17 for t in days.utc.tolist())


@pytest.mark.parametrize("step", [900, 2700, 5 * HOUR, 2 * DAY, 0])
def test_timeframes_that_do_not_fit(step):
    with pytest.raises(ValueError, match="30-minute bars cannot be joined"):
        resample(small([0, HALF_HOUR]), step)


# ---------- the New York calendar ----------

EVERY = np.arange(seconds(2025, 1, 1), seconds(2026, 2, 1), HALF_HOUR)                      # weekends as well


def test_trading_days_and_open_hours():
    local = [datetime.fromtimestamp(t, NEW_YORK) for t in EVERY.tolist()]
    assert trading_days(EVERY).tolist() == [(d + timedelta(hours=7)).toordinal() - 719163 for d in local]
    assert is_open(EVERY).tolist() == [trades(t) for t in EVERY.tolist()]
    edge = seconds(2025, 7, 1, 17, zone=NEW_YORK)
    assert np.diff(trading_days(np.array([edge - 1, edge]))).tolist() == [1]


def session(t):
    york, london, tokyo = (datetime.fromtimestamp(t, zone).hour for zone in (NEW_YORK, LONDON, TOKYO))
    if york >= 17:
        return "Rollover" if tokyo < 9 else "Asia"
    if york < 8:
        return "London" if london >= 8 else "Asia"
    return "Overlap" if london < 17 else "New York"


def test_sessions():
    assert [SESSIONS[i] for i in sessions(EVERY)] == [session(t) for t in EVERY.tolist()]


@pytest.mark.parametrize("day, starts", [                       # UTC hours; in March and October only one side is on summer time
    ((2026, 1, 14), (22, 0, 8, 13, 17)), ((2026, 3, 18), (21, 0, 8, 12, 17)),
    ((2026, 7, 15), (21, 0, 7, 12, 16)), ((2026, 10, 28), (21, 0, 8, 12, 17))])
def test_sessions_start_at_the_hours_of_their_cities(day, starts):
    begin = seconds(*day) - DAY + starts[0] * HOUR              # the trading day starts on the evening before
    index = sessions(np.arange(begin, begin + DAY, 60))
    first = np.flatnonzero(np.diff(index, prepend=-1))
    assert index[first].tolist() == [0, 1, 2, 3, 4] and ((begin + first * 60) % DAY).tolist() == [h * HOUR for h in starts]
    assert sessions(np.array([begin - 1])).tolist() == [4]


# ---------- the kind of market ----------

LONG = read(export(market(64, HOUR), "New York +7h", seed=5)).bars


def by_hand(bars, i):
    """The labels of bar `i`, worked out slowly from the bars of the trading days before it."""
    day = lambda t: (datetime.fromtimestamp(t, NEW_YORK) + timedelta(hours=7)).date()
    today, closes, moves, before = day(int(bars.utc[i])), {}, {}, None
    for t, close in zip(bars.utc[:i].tolist(), bars.close[:i].tolist()):
        if (d := day(t)) == today:
            break
        moves[d] = moves.get(d, 0) + (np.log(close / before) ** 2 if before else 0)
        closes[d] = before = close
    closes, moves = list(closes.values()), list(moves.values())
    if len(closes) < 280:
        return -1, -1
    wild = [sum(moves[k - 19:k + 1]) for k in range(len(moves) - 260, len(moves))]
    straight = [abs(closes[k] - closes[k - 20]) / sum(abs(closes[j] - closes[j - 1]) for j in range(k - 19, k + 1))
                for k in range(len(closes) - 260, len(closes))]
    place = sum(w <= wild[-1] * (1 + 1e-9) for w in wild)                                   # 1 is the quietest, 260 the wildest
    return 0 if place <= 260 / 3 else 1 if place <= 520 / 3 else 2, int(straight[-1] > np.median(straight))


def test_regimes_by_hand():
    found = regimes(LONG)
    assert set(found) == {"volatility", "trend"} and all(len(v) == len(LONG) for v in found.values())
    checked = [0, 24, 6700, 6719, 6720, 6743, 6744, *range(6750, len(LONG), 37)]
    assert [(found["volatility"][i], found["trend"][i]) for i in checked] == [by_hand(LONG, i) for i in checked]
    assert set(found["volatility"][6720:]) == {0, 1, 2} and set(found["trend"][6720:]) == {0, 1}


def test_regimes_do_not_look_ahead():
    whole, rng = regimes(LONG), np.random.default_rng(6)
    for i in (6800, 7001, 7300, 7443):
        noise = np.where(np.arange(len(LONG)) > i, rng.uniform(0.5, 2, len(LONG)), 1)
        other = replace(LONG, **{f: getattr(LONG, f) * noise for f in (*PRICES, "volume", "spread")})
        for labels in (regimes(other), regimes(LONG.cut(i + 1))):
            assert all((labels[k][:i + 1] == whole[k][:i + 1]).all() for k in whole)
        assert any((regimes(other)[k] != whole[k]).any() for k in whole)
