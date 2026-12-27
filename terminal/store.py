"""The research log: one SQLite file with the price files, what Kronos said, every run, the locked prices and the paper sessions.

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

ARRAYS = [f.name for f in fields(Bars) if f.name not in ("step", "symbol")]
TABLES = """
CREATE TABLE IF NOT EXISTS forecasts (key TEXT PRIMARY KEY, samples INTEGER NOT NULL, closes BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS datasets (id TEXT PRIMARY KEY, about TEXT NOT NULL, arrays BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, created TEXT NOT NULL, kind TEXT NOT NULL, symbol TEXT, first INTEGER,
    last INTEGER, summary TEXT NOT NULL, spec TEXT NOT NULL, days BLOB, returns BLOB, result TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS holdouts (symbol TEXT PRIMARY KEY, first INTEGER NOT NULL, last INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS looks (symbol TEXT NOT NULL, run TEXT NOT NULL, PRIMARY KEY (symbol, run));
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
    return {name: json.loads(value) if name in ("summary", "spec", "result") else value for name, value in dict(row).items()}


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

    # ---- runs, the newest first

    def save_run(self, kind, spec, summary, result, daily=None):
        """Returns the id of the run. `daily` is (days, returns): what a study earned each day on prices it had not seen."""
        key, now, (days, returns) = secrets.token_hex(4), f"{datetime.now():%Y-%m-%d %H:%M}", daily or ([], [])
        first, last = (int(days[0]), int(days[-1])) if len(days) else (None, None)
        self._ask("INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                  key, now, kind, summary.get("symbol"), first, last, text(summary), text(spec),
                  np.asarray(days, np.int64).tobytes(), np.asarray(returns, np.float64).tobytes(), text(result))
        return key

    def run(self, key):
        found = self._one("SELECT id, created, kind, summary, spec, result FROM runs WHERE id = ?", key)
        return unpacked(found) if found else None

    def runs(self):
        """Every run without its spec and its result."""
        return [unpacked(row) for row in self._ask("SELECT id, created, kind, summary FROM runs ORDER BY rowid DESC")]

    def shown(self, symbol):
        """(moment, run): how far the runs and the tests of Kronos of this instrument have shown its prices, in UTC seconds, and
        the one that went furthest."""
        found = self._ask("SELECT summary, id FROM runs WHERE symbol = ?", symbol)
        return max(((json.loads(summary).get("until", 0), run) for summary, run in found), default=(0, None))

    def attempts(self, symbol, first, last):
        """[(days, returns)] of every earlier study of this instrument tried on some of the days from `first` to `last`."""
        found = self._ask("SELECT days, returns FROM runs WHERE kind = 'study' AND symbol = ? AND first <= ? AND last >= ?",
                          symbol, last, first)
        return [(np.frombuffer(days, np.int64), np.frombuffer(returns, np.float64)) for days, returns in found]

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
