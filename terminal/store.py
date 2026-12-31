"""The research log: one SQLite file with the price files, what Kronos said, every run, the locked prices, the collection of
strategies and the paper sessions.

Nothing here deletes a run or a lock. A forgotten try would make the next one look like the first, and a lost lock would let the
last test be taken twice.
"""
import json, secrets, sqlite3, threading
from dataclasses import fields
from datetime import datetime
from io import BytesIO
from pathlib import Path

import numpy as np

from terminal.data import Bars, Dataset

BACKTESTS = "study", "holdout"
ARRAYS = [f.name for f in fields(Bars) if f.name not in ("step", "symbol")]
TABLES = """
CREATE TABLE IF NOT EXISTS forecasts (key TEXT PRIMARY KEY, samples INTEGER NOT NULL, closes BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS datasets (id TEXT PRIMARY KEY, about TEXT NOT NULL, arrays BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, created TEXT NOT NULL, kind TEXT NOT NULL, symbol TEXT, first INTEGER,
    last INTEGER, summary TEXT NOT NULL, spec TEXT NOT NULL, days BLOB, returns BLOB, result TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS holdouts (symbol TEXT PRIMARY KEY, first INTEGER NOT NULL, last INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS looks (symbol TEXT NOT NULL, run TEXT NOT NULL, PRIMARY KEY (symbol, run));
CREATE TABLE IF NOT EXISTS collection (id TEXT PRIMARY KEY, created TEXT NOT NULL, name TEXT NOT NULL, symbol TEXT NOT NULL,
    step INTEGER NOT NULL, dataset TEXT NOT NULL, text TEXT NOT NULL, source TEXT NOT NULL, train TEXT NOT NULL,
    "check" TEXT NOT NULL, since TEXT NOT NULL, weight REAL, days BLOB NOT NULL, returns BLOB NOT NULL,
    UNIQUE (symbol, step, text));
CREATE TABLE IF NOT EXISTS papers (id TEXT PRIMARY KEY, session TEXT NOT NULL);
"""


def about(dataset):
    """A price file without its prices, as the page and the run results describe it. The times are on the file's own clock."""
    bars = dataset.bars
    return {"id": dataset.id, "name": dataset.name, "symbol": dataset.symbol, "step": bars.step, "clock": dataset.clock,
            "first": int(bars.time[0]), "last": int(bars.time[-1]), "bars": len(bars), "quality": dataset.quality}


def text(value):
    return json.dumps(value, allow_nan=False)           # NaN is not JSON: whoever has one left turns it into null first


def unpacked(row):
    packed = "summary", "spec", "result", "train", "check"
    return {name: json.loads(value) if name in packed else value for name, value in dict(row).items()}


def moment():
    return f"{datetime.now():%Y-%m-%d %H:%M}"


class Store:
    """Safe to use from several threads, and from a second server on the same file. What is not there is None."""

    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path, self.guard = Path(path), threading.Lock()
        self.db = sqlite3.connect(path, timeout=30, check_same_thread=False, autocommit=True)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode = WAL")    # readers and one writer do not wait for each other
        self.db.executescript(TABLES)

    def _ask(self, command, *values):
        with self.guard:
            return self.db.execute(command, values).fetchall()

    def _one(self, command, *values):
        return next(iter(self._ask(command, *values)), None)

    # ---- what Kronos said: the simulated closes of one forecast, by the hash of everything it depends on

    def get(self, key):
        found = self._one("SELECT samples, closes FROM forecasts WHERE key = ?", key)
        return np.frombuffer(found["closes"], np.float32).reshape(found["samples"], -1) if found else None

    def put(self, key, closes):
        self._ask("INSERT OR REPLACE INTO forecasts VALUES (?, ?, ?)", key, len(closes), np.asarray(closes, np.float32).tobytes())

    # ---- price files, the one loaded last first

    def save_dataset(self, dataset):
        packed = BytesIO()
        np.savez_compressed(packed, **{name: getattr(dataset.bars, name) for name in ARRAYS})
        self._ask("INSERT OR REPLACE INTO datasets VALUES (?, ?, ?)", dataset.id, text(about(dataset)), packed.getvalue())

    def dataset(self, key):
        found = self._one("SELECT about, arrays FROM datasets WHERE id = ?", key)
        if not found:
            return None
        known, arrays = json.loads(found["about"]), np.load(BytesIO(found["arrays"]))
        bars = Bars(**{name: arrays[name] for name in ARRAYS}, step=known["step"], symbol=known["symbol"])
        return Dataset(known["id"], known["name"], known["symbol"], known["clock"], bars, known["quality"])

    def datasets(self):
        return [json.loads(known) for known, in self._ask("SELECT about FROM datasets ORDER BY rowid DESC")]

    def needs(self, key):
        """Whether an entry of the collection was made from this price file, or a run names it anywhere in its spec. Paper
        sessions belong to runs, so they are covered."""
        return self._one("SELECT 1 FROM collection WHERE dataset = ? UNION ALL "
                         "SELECT 1 FROM runs, json_tree(spec) WHERE json_tree.value = ?", key, key) is not None

    def remove_dataset(self, key):
        self._ask("DELETE FROM datasets WHERE id = ?", key)

    # ---- runs, the newest first

    def save_run(self, kind, spec, summary, result, daily=None):
        """Returns the id of the run. `daily` is (days, returns): what a study earned each day on prices it had not seen. A job of
        the lab gives the first and the last day it looked at, and no returns."""
        key, now, (days, returns) = secrets.token_hex(4), moment(), daily or ([], [])
        first, last = (int(days[0]), int(days[-1])) if len(days) else (None, None)
        self._ask("INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                  key, now, kind, summary.get("symbol"), first, last, text(summary), text(spec),
                  np.asarray(days, np.int64).tobytes(), np.asarray(returns, np.float64).tobytes(), text(result))
        return key

    def run(self, key):
        found = self._one("SELECT id, created, kind, summary, spec, result FROM runs WHERE id = ?", key)
        return unpacked(found) if found else None

    def runs(self, *kinds):
        """The runs of these kinds without their specs and their results; the backtests if no kind is given."""
        kinds = kinds or BACKTESTS
        return [unpacked(row) for row in self._ask("SELECT id, created, kind, summary FROM runs WHERE kind IN "
                                                   f"({', '.join('?' * len(kinds))}) ORDER BY rowid DESC", *kinds)]

    def shown(self, symbol):
        """(moment, run): how far the runs, the tests of Kronos and the lab have shown the prices of this instrument, in UTC
        seconds, and the one that went furthest. A job that looks at several instruments says so in `others`: {symbol: moment}."""
        found = self._ask("SELECT summary, id FROM runs WHERE symbol = ? OR json_extract(summary, '$.others') IS NOT NULL",
                          symbol)
        until = lambda about: about.get("until", 0) if about.get("symbol") == symbol else about["others"].get(symbol, 0)
        return max((one for summary, run in found if (one := (until(json.loads(summary)), run))[0]), default=(0, None))

    def attempts(self, symbol, first, last):
        """[(days, returns)] of every earlier study of this instrument tried on some of the days from `first` to `last`."""
        found = self._ask("SELECT days, returns FROM runs WHERE kind = 'study' AND symbol = ? AND first <= ? AND last >= ?",
                          symbol, last, first)
        return [(np.frombuffer(days, np.int64), np.frombuffer(returns, np.float64)) for days, returns in found]

    def tried(self, symbol, first, last):
        """How many candidates and settings the lab has tried on this instrument, on some of the days from `first` to `last`."""
        found = self._ask("SELECT summary FROM runs WHERE kind != 'study' AND symbol = ? AND first <= ? AND last >= ?",
                          symbol, last, first)
        return sum(json.loads(summary).get("tried", 0) for summary, in found)

    # ---- the collection: strategies worth keeping, the newest first

    def add_entry(self, days, returns, train, check, **entry):
        """Adds a strategy and returns its id. `since` is the first day whose prices did not choose it. The same
        text for the same pair and timeframe is there once: then it is the id of that one, which stays as it is."""
        row = {**entry, "id": secrets.token_hex(4), "created": moment(), "train": text(train), "check": text(check),
               "days": np.asarray(days, np.int64).tobytes(), "returns": np.asarray(returns, np.float64).tobytes()}
        columns = ("id", "created", "name", "symbol", "step", "dataset", "text", "source", "train", "check", "since", "days",
                   "returns")
        self._ask(f"INSERT OR IGNORE INTO collection ({', '.join(f'"{name}"' for name in columns)}) "
                  f"VALUES ({', '.join('?' * len(columns))})", *(row[name] for name in columns))
        return self._one("SELECT id FROM collection WHERE symbol = ? AND step = ? AND text = ?",
                         row["symbol"], row["step"], row["text"])["id"]

    def entries(self):
        """Every entry without its text and its days."""
        return [unpacked(row) for row in self._ask('SELECT id, created, name, symbol, step, dataset, source, train, "check", '
                                                   "since, weight FROM collection ORDER BY rowid DESC")]

    def entry(self, key):
        found = self._one("SELECT * FROM collection WHERE id = ?", key)
        return found and {**unpacked(found), "days": np.frombuffer(found["days"], np.int64),
                          "returns": np.frombuffer(found["returns"], np.float64)}

    def change_entry(self, key, name, weight):
        self._ask("UPDATE collection SET name = ?, weight = ? WHERE id = ?", name, weight, key)

    def remove_entry(self, key):
        self._ask("DELETE FROM collection WHERE id = ?", key)

    # ---- the prices kept back for one last test

    def holdout(self, symbol):
        """{first, last: in UTC seconds, run: the first study that looked at them or None, runs: all that did}"""
        lock = self._one("SELECT first, last FROM holdouts WHERE symbol = ?", symbol)
        looked = [run for run, in self._ask("SELECT run FROM looks WHERE symbol = ? ORDER BY rowid", symbol)]
        return {**lock, "run": looked[0] if looked else None, "runs": looked} if lock else None

    def lock_holdout(self, symbol, first, last):
        """Locks these prices for good. If some are locked already, they stay the ones."""
        self._ask("INSERT OR IGNORE INTO holdouts VALUES (?, ?, ?)", symbol, first, last)

    def open_holdout(self, symbol, run):
        """Remembers that this study has looked at the locked prices."""
        self._ask("INSERT OR IGNORE INTO looks VALUES (?, ?)", symbol, run)

    # ---- paper trading, the newest session first

    def save_paper(self, session):
        """Adds a session, or replaces the one with the same id."""
        self._ask("INSERT INTO papers VALUES (?, ?) ON CONFLICT (id) DO UPDATE SET session = excluded.session",
                  session["id"], text(session))

    def paper(self, key):
        found = self._one("SELECT session FROM papers WHERE id = ?", key)
        return json.loads(found["session"]) if found else None

    def papers(self):
        return [json.loads(session) for session, in self._ask("SELECT session FROM papers ORDER BY rowid DESC")]
