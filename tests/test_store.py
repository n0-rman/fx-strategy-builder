"""The research log: what goes in comes out unchanged, nothing is forgotten, and several threads and servers can share it."""
import threading
from dataclasses import fields

import numpy as np
import pytest

from terminal.data import Bars, Dataset
from terminal.store import Store, about

HOUR = 3600


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "runs" / "terminal.db")


def dataset(key="ab12", name="prices.csv", n=50, spread=True, quality=()):
    rng, time = np.random.default_rng(int(key, 16)), np.arange(n, dtype=np.int64) * HOUR + 1_700_000_000
    close = 1.1 + rng.normal(0, 1e-3, n).cumsum()
    bars = Bars(time + HOUR, time, close - 1e-4, close + 2e-4, close - 3e-4, close, rng.integers(1, 999, n).astype(float),
                rng.random(n) * 1e-4 if spread else np.full(n, np.nan), HOUR, "EURUSD")
    return Dataset(key, name, "EURUSD", "UTC+1", bars, list(quality))


def test_forecasts_keep_their_shape_and_type(store):
    closes = np.random.default_rng(0).normal(1.1, 0.01, (20, 12)).astype(np.float32)
    assert store.get("k") is None
    store.put("k", closes)
    found = Store(store.path).get("k")                  # another program on the same file, for example after a restart
    assert found.shape == (20, 12) and found.dtype == np.float32
    np.testing.assert_array_equal(found, closes)
    store.put("k", closes[:10] + 1)
    np.testing.assert_array_equal(store.get("k"), closes[:10] + 1)


@pytest.mark.parametrize("spread", [True, False])
def test_a_price_file_comes_back_bit_for_bit(store, spread):
    quality = [{"check": "gaps", "severity": "warn", "count": 2, "message": "2 gaps.", "examples": [1_700_003_600]}]
    given = dataset(spread=spread, quality=quality)
    store.save_dataset(given)
    found = store.dataset("ab12")
    assert (found.id, found.name, found.symbol, found.clock, found.quality) == ("ab12", "prices.csv", "EURUSD", "UTC+1", quality)
    for field in fields(Bars):
        value, was = getattr(found.bars, field.name), getattr(given.bars, field.name)
        if isinstance(was, np.ndarray):
            assert value.dtype == was.dtype
            np.testing.assert_array_equal(value, was)
        else:
            assert value == was and type(value) is type(was)
    assert store.dataset("none") is None


def test_price_files_are_listed_with_the_last_one_first(store):
    first, second = dataset(), dataset("cd34", "other.csv", 70)
    for one in (first, second):
        store.save_dataset(one)
    assert store.datasets() == [about(second), about(first)]
    assert store.datasets()[0] == {"id": "cd34", "name": "other.csv", "symbol": "EURUSD", "step": HOUR, "clock": "UTC+1",
                                   "first": 1_700_003_600, "last": 1_700_003_600 + 69 * HOUR, "bars": 70, "quality": []}
    store.save_dataset(dataset(name="the same prices.csv"))
    assert [(d["id"], d["name"]) for d in store.datasets()] == [("ab12", "the same prices.csv"), ("cd34", "other.csv")]


def test_runs_are_kept_and_listed_with_the_newest_first(store):
    result = {"trades": [{"n": 1, "r": 0.1 + 0.2, "target": None}], "text": "ü – \"quoted\""}
    one = store.save_run("study", {"seed": 0}, {"symbol": "EURUSD", "name": "a"}, result)
    two = store.save_run("holdout", {"seed": 1}, {"symbol": "EURUSD", "name": "b"}, {})
    found = store.run(one)
    assert {k: found[k] for k in ("id", "kind", "spec", "summary", "result")} == {
        "id": one, "kind": "study", "spec": {"seed": 0}, "summary": {"symbol": "EURUSD", "name": "a"}, "result": result}
    assert len(found["created"]) == len("2026-12-27 12:35")
    assert [(r["id"], r["kind"], r["summary"]["name"]) for r in store.runs()] == [(two, "holdout", "b"), (one, "study", "a")]
    assert set(store.runs()[0]) == {"id", "created", "kind", "summary"}
    assert store.run("none") is None


def test_a_result_with_undefined_numbers_is_refused(store):
    with pytest.raises(ValueError):
        store.save_run("study", {}, {}, {"sharpe": float("nan")})
    assert store.runs() == []


def test_earlier_tries_on_overlapping_days(store):
    def tried(first, last, kind="study", symbol="EURUSD"):
        days = np.arange(first, last + 1)
        store.save_run(kind, {}, {"symbol": symbol}, {}, (days, days / 1000))

    for first, last in ((100, 200), (150, 300), (201, 250), (50, 99)):
        tried(first, last)
    tried(100, 200, kind="holdout")                     # a look at the locked prices is not another try on these days
    tried(100, 200, symbol="GBPUSD")
    store.save_run("study", {}, {"symbol": "EURUSD"}, {})        # a file too short for unseen prices
    found = store.attempts("EURUSD", 100, 200)
    assert [(int(days[0]), int(days[-1])) for days, _ in found] == [(100, 200), (150, 300)]
    np.testing.assert_array_equal(found[1][1], np.arange(150, 301) / 1000)
    assert [len(store.attempts("EURUSD", *days)) for days in ((99, 99), (100, 100), (301, 400), (0, 1000))] == [1, 1, 0, 4]
    assert store.attempts("USDJPY", 100, 200) == []


def test_what_the_lab_did_is_known_but_not_listed(store):
    days = lambda first, last: ([first, last], [])
    mine = store.save_run("study", {}, {"symbol": "EURUSD", "until": 50}, {})
    found = store.save_run("search", {}, {"symbol": "EURUSD", "until": 70, "tried": 500}, {}, days(100, 200))
    store.save_run("tune", {}, {"symbol": "EURUSD", "until": 60, "tried": 25}, {}, days(190, 300))
    store.save_run("search", {}, {"symbol": "GBPUSD", "until": 90, "tried": 7}, {}, days(100, 200))
    abroad = store.save_run("markets", {}, {"symbol": "EURUSD", "until": 10, "others": {"USDJPY": 80, "GBPUSD": 40}}, {})
    assert [r["id"] for r in store.runs()] == [mine]
    assert store.runs("search", "markets")[0]["id"] == abroad and len(store.runs("search")) == 2
    assert [store.tried("EURUSD", *span) for span in ((0, 99), (150, 160), (195, 400), (301, 400))] == [0, 500, 525, 0]
    assert store.shown("EURUSD") == (70, found) and store.shown("USDJPY") == (80, abroad)
    assert store.shown("GBPUSD")[0] == 90 and store.shown("USDCHF") == (0, None)
    assert len(store.attempts("EURUSD", 0, 1000)) == 0


def test_the_collection_keeps_a_text_once(store):
    given = {"name": "a", "symbol": "EURUSD", "step": HOUR, "dataset": "ab12", "text": "one", "source": "found",
             "since": "2024-01-02", "train": {"trades": 40, "sharpe": None}, "check": {"trades": 9}, "days": [5, 6],
             "returns": [0.1, -0.2]}
    first = store.add_entry(**given)
    assert store.add_entry(**{**given, "name": "b"}) == first != store.add_entry(**{**given, "step": 60})
    again = Store(store.path)
    found = again.entry(first)
    assert {k: found[k] for k in given if k not in ("days", "returns")} == {
        k: given[k] for k in given if k not in ("days", "returns")} and found["weight"] is None
    assert found["days"].tolist() == [5, 6] and found["returns"].tolist() == [0.1, -0.2]
    assert [e["step"] for e in again.entries()] == [60, HOUR] and not {"text", "days", "returns"} & set(again.entries()[0])
    store.change_entry(first, "c", 0.5)
    assert (again.entry(first)["name"], again.entry(first)["weight"]) == ("c", 0.5)
    assert store.needs("ab12") and not store.needs("cd34")
    for entry in store.entries():
        store.remove_entry(entry["id"])
    assert again.entries() == [] and again.entry(first) is None and not store.needs("ab12")


def test_the_first_lock_stays_and_every_look_is_remembered(store):
    assert store.holdout("EURUSD") is None
    store.lock_holdout("EURUSD", 1000, 2000)
    store.lock_holdout("EURUSD", 1500, 9000)
    store.lock_holdout("GBPUSD", 5, 6)
    assert store.holdout("EURUSD") == {"first": 1000, "last": 2000, "run": None, "runs": []}
    for run in ("b", "a", "b"):
        store.open_holdout("EURUSD", run)
    again = Store(store.path)
    assert again.holdout("EURUSD") == {"first": 1000, "last": 2000, "run": "b", "runs": ["b", "a"]}
    assert again.holdout("GBPUSD") == {"first": 5, "last": 6, "run": None, "runs": []}


def test_paper_sessions_are_replaced_not_doubled(store):
    store.save_paper({"id": "one", "state": "running", "events": []})
    store.save_paper({"id": "two", "state": "running"})
    store.save_paper({"id": "one", "state": "stopped", "events": ["kill"]})
    assert store.papers() == [{"id": "two", "state": "running"}, {"id": "one", "state": "stopped", "events": ["kill"]}]
    assert store.paper("one")["events"] == ["kill"] and store.paper("none") is None


def test_several_threads_and_a_second_server_at_once(store):
    other, wrong = Store(store.path), []

    def work(log, who):
        try:
            for i in range(60):
                closes = np.full((10, 4), who * 100 + i, np.float32)
                log.put(f"{who} {i}", closes)
                if not np.array_equal(log.get(f"{who} {i}"), closes):
                    wrong.append((who, i))
                if i % 20 == 0:
                    log.save_run("study", {"who": who}, {"symbol": "EURUSD"}, {"i": i}, ([i], [0.1]))
                    log.save_dataset(dataset(f"{who:x}{i:02x}"))
        except Exception as e:
            wrong.append((who, repr(e)))

    threads = [threading.Thread(target=work, args=(store if who % 2 else other, who)) for who in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert wrong == []
    assert len(store.runs()) == len(other.datasets()) == 24 and len(store.attempts("EURUSD", 0, 100)) == 24
    assert all(store.get(f"{who} {i}")[0, 0] == who * 100 + i for who in range(8) for i in range(60))
