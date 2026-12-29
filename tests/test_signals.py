"""Kronos as a signal: what the model is given, what comes out, and that neither the future nor the order of asking matters."""
import copy, hashlib, json, os, subprocess, sys, threading
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
import torch

import fast_kronos
from terminal import signals
from terminal.data import FIELDS, WEEK, Bars
from terminal.signals import Kronos, KronosSettings, fingerprint, honest

HALF_HOUR, DAY = 1800, 86400
MONDAY = 1_767_571_200                 # 2026-01-05 00:00 UTC
DEVICE = "mps" if torch.backends.mps.is_available() else "cpu"
WEIGHTS = "NeoQuasar/Kronos-base", "NeoQuasar/Kronos-Tokenizer-base"
FAKE = torch.nn.Linear(2, 1), torch.nn.Linear(1, 1)


class Memory(dict):
    """The smallest thing that can be the cache."""
    put = dict.__setitem__


def bars_at(time, seed=1, price=1.1):
    """A random walk at these times, on a clock two hours ahead of UTC."""
    rng, n = np.random.default_rng(seed), len(time)
    close = price * np.exp(np.cumsum(rng.normal(0, 5e-4, n)))
    start, wick = np.r_[price, close[:-1]], rng.uniform(0, 4e-4, (2, n))
    return Bars(time, time - 7200, start, np.maximum(start, close) + wick[0], np.minimum(start, close) - wick[1], close,
                rng.integers(50, 900, n).astype(float), np.full(n, np.nan), HALF_HOUR, "TEST")


def market(weeks=8):
    """Half-hour bars that trade from Sunday 22:00 to Friday 22:00."""
    time = np.arange(MONDAY, MONDAY + weeks * WEEK, HALF_HOUR)
    since_monday = (time - MONDAY) % WEEK / 3600
    return bars_at(time[(since_monday < 4 * 24 + 22) | (since_monday >= 6 * 24 + 22)])


BARS = market()
WEEKENDS = np.flatnonzero(np.diff(BARS.time) > DAY)      # the last bar of each week
FRIDAY = int(WEEKENDS[5])


def ask(*rows, bars=BARS):
    where = np.zeros(len(bars), bool)
    where[list(rows)] = True
    return where


def make(bars=BARS, cache=None, model=FAKE, lock=None, kind=Kronos, on_progress=None, **settings):
    cache, lock = Memory() if cache is None else cache, lock or threading.Lock()
    return kind(bars, KronosSettings(**{"history": 200, **settings}), cache, model, lock, on_progress)


@pytest.fixture
def calls(monkeypatch):
    """Stands in for the model: the answer is a hash of everything it is given, plus torch's random numbers as in the real one."""
    seen = []

    def predict(model, tokenizer, df, x_timestamp, y_timestamp, samples, **settings):
        seen.append(SimpleNamespace(df=df, past=x_timestamp, future=y_timestamp, samples=samples, settings=settings,
                                    seed=torch.initial_seed()))
        given = b"".join(a.to_numpy().tobytes() for a in (df, x_timestamp, y_timestamp)) + repr((samples, settings)).encode()
        rng = np.random.default_rng(list(hashlib.sha256(given).digest()))
        paths = rng.normal(0, 1e-3, (samples, len(y_timestamp), 6))
        paths[:, :, 3] += 1e-3 * torch.rand(samples, len(y_timestamp), device=DEVICE).cpu().numpy()
        return df["close"].iloc[-1] * (1 + paths)

    monkeypatch.setattr(signals, "predict_paths", predict)
    return seen


# ---------- what goes in and what comes out ----------

def test_the_model_is_given_the_bars_up_to_the_signal(calls):
    make(temperature=0.8, top_p=0.95, samples=30).paths(700, 12)
    call, = calls
    assert list(call.df) == ["open", "high", "low", "close", "volume"]
    for name in call.df:
        assert call.df[name].tolist() == getattr(BARS, name)[501:701].tolist()
    assert call.past.tolist() == pd.to_datetime(BARS.time[501:701], unit="s").tolist()
    assert len(call.future) == 12 and call.future.iloc[0] > call.past.iloc[-1]
    assert (call.samples, call.settings) == (30, dict(max_context=512, T=0.8, top_p=0.95))


def test_signals_by_hand(monkeypatch):
    """Ten futures that end at 96 to 104 and 205 after a last close of 100. The first step and other columns must not matter."""
    paths = np.full((10, 2, 6), 1e6)
    paths[:, 1, 3] = [103, 96, 205, 99, 100, 101, 98, 104, 97, 102]
    monkeypatch.setattr(signals, "predict_paths", lambda *a, **k: paths)
    kronos = make(replace(BARS, close=np.full(len(BARS), 100.0)), samples=10)
    where = ask(700)
    assert kronos.ret(2, where)[700] == pytest.approx(100.5 / 100 - 1)            # halfway between 100 and 101
    assert kronos.prob_up(2, where)[700] == 0.5                                   # 101 to 104 and 205; 100 itself is not above
    assert kronos.width(2, where)[700] == pytest.approx((114.1 - 96.9) / 100)     # 104 + 0.1 * 101 and 96 + 0.9


def test_the_range_a_person_sees(monkeypatch):
    """Three futures at 90, 95 and 101 after a last close of 100. The middle goes to 100, the others were 5 below it and 6 above
    it. The further ahead, the further away they go: 2, 3 and 7 times as far."""
    monkeypatch.setattr(signals, "WIDER", (3, 1))
    shown = honest(np.repeat([[90.0], [95.0], [101.0]], 3, axis=1), 100, np.array([1, 6, 46]))
    assert shown == pytest.approx(np.array([[90, 85, 65], [100, 100, 100], [112, 118, 142]]))


def test_only_the_bars_asked_for_are_forecast(calls):
    kronos = make()
    for signal in (kronos.ret, kronos.prob_up, kronos.width):
        out = signal(12, ask(0, 198, 199, 700))                                   # 198 has one bar of history too few
        assert np.flatnonzero(~np.isnan(out)).tolist() == [199, 700]
    assert len(calls) == 2 == kronos.misses
    assert np.isnan(kronos.ret(12, ask())).all() and len(calls) == 2


def test_closed_hours_come_from_the_last_four_weeks(calls):
    """The calendar is an input of the model, so another calendar is another question even when the window is the same."""
    sunday = pd.Timestamp(BARS.time[FRIDAY + 1], unit="s")
    make().paths(FRIDAY, 3)
    assert calls[-1].future.tolist() == [sunday, sunday + pd.Timedelta("30min"), sunday + pd.Timedelta("60min")]
    for weeks_ago, opened in ((3, True), (5, False)):                             # one odd Saturday bar
        time = BARS.time.copy()
        time[WEEKENDS[5 - weeks_ago] + 1] = saturday = BARS.time[WEEKENDS[5 - weeks_ago]] + 4 * HALF_HOUR
        kronos = make(replace(BARS, time=time))
        kronos.paths(FRIDAY, 3)
        assert (calls[-1].future.iloc[0] == pd.Timestamp(saturday + weeks_ago * WEEK, unit="s")) == opened
        assert (kronos.key(FRIDAY, 3) != make().key(FRIDAY, 3)) == opened


# ---------- the future cannot reach a signal ----------

def drift(bars, end, to):
    factor = np.r_[np.ones(end), np.linspace(1, to, len(bars) - end + 1)[1:]]
    prices = {name: getattr(bars, name) * factor for name in ("open", "high", "low", "close")}
    return replace(bars, volume=np.where(factor == 1, bars.volume, bars.volume * 7), **prices)


def round_the_clock(bars, end):
    later = bars_at(bars.time[end - 1] + HALF_HOUR * np.arange(1, len(bars) - end + 2000), seed=9, price=bars.close[end - 1])
    return replace(bars, **{name: np.r_[getattr(bars, name)[:end], getattr(later, name)] for name in FIELDS})


FUTURES = {"removed": lambda bars, end: bars.cut(end), "up": lambda bars, end: drift(bars, end, 1.3),
           "down": lambda bars, end: drift(bars, end, 0.7), "round the clock": round_the_clock}


def known(kind, bars, last):
    """Every key and signal of the bars up to `last`, bit for bit, from a cache of its own."""
    kronos, where = make(bars, kind=kind), ask(*range(max(199, last - 2), last + 1), bars=bars)
    return [kronos.key(i, 12) for i in np.flatnonzero(where)] + [
        signal(12, where)[:last + 1].tobytes() for signal in (kronos.ret, kronos.prob_up, kronos.width)]


def futures_noticed(kind):
    """Which other futures change something that was already known. Nothing may, unless the code looks ahead."""
    return {name for last in (199, 700, FRIDAY) for name, future in FUTURES.items()
            if known(kind, future(BARS, last + 1), last) != known(kind, BARS, last)}


def test_another_future_changes_nothing(calls):
    assert futures_noticed(Kronos) == set()


class WindowEndsLate(Kronos):
    def _inputs(self, i, h):
        return super()._inputs(min(i + 1, len(self.bars) - 1), h)


class ScaledByWholeFile(Kronos):
    def _inputs(self, i, h):
        prices, past, future = super()._inputs(i, h)
        return prices / self.table.mean(axis=0), past, future


class CalendarOfWholeFile(Kronos):
    def _inputs(self, i, h):
        prices, past, _ = super()._inputs(i, h)
        later = past[-1] + HALF_HOUR * np.arange(1, 1000)
        return prices, past, later[np.isin(later % WEEK, self.bars.time % WEEK)][:h]


class CalendarMissingFromKey(CalendarOfWholeFile):
    def key(self, i, h):
        return hashlib.sha256(b"".join(part.tobytes() for part in self._inputs(i, h)[:2])).hexdigest()


@pytest.mark.parametrize("kind, noticed", [
    (WindowEndsLate, set(FUTURES)), (ScaledByWholeFile, set(FUTURES)),
    (CalendarOfWholeFile, {"removed", "round the clock"}), (CalendarMissingFromKey, {"removed", "round the clock"})])
def test_the_check_above_catches_a_planted_leak(calls, kind, noticed):
    assert futures_noticed(kind) == noticed


# ---------- same question, same answer ----------

def test_the_order_of_asking_does_not_matter(calls):
    rows = [300, 301, 700, FRIDAY, 1500]
    together = make().ret(12, ask(*rows))
    kronos = make()
    for i in reversed(rows):
        assert kronos.ret(12, ask(i))[i] == together[i]


def test_where_the_file_starts_does_not_matter(calls):
    late = make(BARS.part(300, len(BARS)))
    assert late.key(1200, 12) == make().key(1500, 12)
    assert np.array_equal(late.paths(1200, 12), make().paths(1500, 12))


def test_nothing_is_forecast_twice(calls):
    cache, where = Memory(), ask(300, 700, 1500)
    first = make(cache=cache)
    answers = [first.ret(12, where), first.prob_up(12, where), first.width(12, where)]
    again = make(cache=cache)
    assert all(np.array_equal(a, b, equal_nan=True) for a, b in zip(answers, [again.ret(12, where), again.prob_up(12, where),
                                                                              again.width(12, where)]))
    assert (first.misses, first.hits, again.misses, again.hits, len(calls)) == (3, 0, 0, 3, 3)
    assert np.array_equal(again.paths(700, 12), first.paths(700, 12)) and len(calls) == 3


@pytest.mark.parametrize("name", ["open", "high", "low", "close", "volume", "time"])
def test_any_changed_bar_in_the_window_is_a_new_question(name):
    changed = getattr(BARS, name).copy()
    changed[501] += 1e-9 if changed.dtype == float else 1
    assert make(replace(BARS, **{name: changed})).key(700, 12) != make().key(700, 12)


def test_every_setting_is_a_new_question():
    keys = [make(**change).key(700, 12) for change in ({}, dict(history=201), dict(samples=21), dict(seed=1),
                                                       dict(temperature=0.9), dict(top_p=0.8), dict(model=(FAKE[0], FAKE[0])))]
    assert len({*keys, make().key(700, 13)}) == len(keys) + 1
    assert make(temperature=1).key(700, 12) == keys[0]


def test_the_fingerprint_notices_a_changed_model(monkeypatch, tmp_path):
    base, look = fingerprint(FAKE), fingerprint.__wrapped__                       # the undecorated function never remembers
    assert fingerprint(FAKE) is base and look(copy.deepcopy(FAKE)) == base
    for part in (0, 1):
        tuned = copy.deepcopy(FAKE)
        tuned[part].weight.data[0, 0] += 1e-3
        assert look(tuned) != base
    assert look((copy.deepcopy(FAKE[0]).half(), FAKE[1])) != base
    with monkeypatch.context() as other:
        other.setattr(torch, "__version__", "1.0")
        assert look(FAKE) != base
    (tmp_path / "fast_kronos.py").write_bytes((signals.ROOT / "fast_kronos.py").read_bytes() + b"\n")
    monkeypatch.setattr(signals, "ROOT", tmp_path)
    assert look(FAKE) != base


# ---------- sharing the model with the live forecaster ----------

def random_state():
    return [torch.get_rng_state().tolist(), torch.mps.get_rng_state().tolist() if DEVICE == "mps" else None]


class BusyLock:
    """A live forecast finishes while we wait for the lock: the random state has moved on when we get in."""
    def __enter__(self):
        torch.rand(7), torch.rand(7, device=DEVICE)
        self.before = random_state()

    def __exit__(self, *error):
        self.after = random_state()


def test_random_numbers_are_seeded_inside_the_lock_and_put_back(calls):
    alone, lock = make().paths(700, 12), BusyLock()
    assert np.array_equal(make(lock=lock).paths(700, 12), alone)
    assert lock.before == lock.after


def test_every_bar_has_its_own_luck(calls):
    """With one seed for all bars a lucky draw would tilt the whole backtest the same way."""
    for _ in range(2):
        make().ret(12, ask(300, 301, 700))
    seeds = [call.seed for call in calls]
    assert seeds[:3] == seeds[3:] and len(set(seeds)) == 3


# ---------- progress and cancelling ----------

def test_progress_counts_new_forecasts_and_may_stop_the_run(calls):
    cache, steps = Memory(), []
    make(cache=cache, on_progress=lambda *step: steps.append(step)).ret(12, ask(300, 301))
    assert steps == [(1, 2), (2, 2)]

    def stop(done, total):
        assert total == 4                                                        # two of the six are known already
        if done == 3:
            raise InterruptedError

    where = ask(300, 301, 302, 303, 304, 305)
    with pytest.raises(InterruptedError):
        make(cache=cache, on_progress=stop).ret(12, where)
    rest = make(cache=cache)
    rest.ret(12, where)
    assert (rest.hits, rest.misses) == (5, 1)                                    # what was finished before the stop is kept


# ---------- messages ----------

@pytest.mark.parametrize("settings, message", [
    (dict(history=10), "Kronos history must be a whole number from 40 to 511, not 10. 100 bars is a good start."),
    (dict(history="200"), "Kronos history must be a whole number"),
    (dict(history=512), "Kronos history must be a whole number"),
    (dict(samples=5), "Kronos samples must be a whole number from 10 to 100, not 5"),
    (dict(samples=20.5), "Kronos samples must be a whole number"),
    (dict(seed=-1), "Kronos seed must be a whole number from 0"),
    (dict(seed=True), "Kronos seed must be a whole number"),
    (dict(temperature=0), "Kronos temperature must be a number from 0.1 to 2, not 0. 1 is normal."),
    (dict(temperature=float("nan")), "Kronos temperature must be a number"),
    (dict(top_p=1.5), "Kronos top_p must be a number from 0.1 to 1, not 1.5"),
    (dict(top_p=None), "Kronos top_p must be a number"),
])
def test_settings_that_cannot_work(settings, message):
    with pytest.raises(ValueError) as error:
        KronosSettings(**settings)
    assert message in str(error.value)


def test_history_and_horizon_share_512_bars(calls):
    assert make().paths(700, 312).shape == (20, 312)
    for h, message in ((313, "200 bars of history it can look 312 ahead, not 313"), (0, "1 or more, not 0"), (1.5, "not 1.5")):
        for question in (lambda h: make().ret(h, ask()), lambda h: make().paths(700, h), KronosSettings(history=200).check):
            with pytest.raises(ValueError, match=message):
                question(h)


def test_questions_that_make_no_sense():
    for i in (198, len(BARS), -1):
        with pytest.raises(ValueError, match=f"Bar {i} does not have the 200 bars of history"):
            make().key(i, 12)
    for where in (ask(5)[:-1], np.zeros(len(BARS)), [700]):
        with pytest.raises(ValueError, match="one True or False per bar"):
            make().ret(12, where)


# ---------- the real model ----------

ROWS = [199, 700, FRIDAY]


@pytest.fixture(scope="module")
def kronos_model():
    return fast_kronos.load_kronos(*WEIGHTS)


def real_paths(model, bars=BARS, rows=ROWS, lock=None, **settings):
    kronos = make(bars, model=model, lock=lock, **settings)
    return {i: hashlib.sha256(kronos.paths(i, 12).tobytes()).hexdigest() for i in rows}


@pytest.mark.model
def test_real_forecasts_ignore_future_order_and_process(kronos_model):
    truth = real_paths(kronos_model)
    assert real_paths(kronos_model, rows=ROWS[::-1]) == truth
    for last in ROWS:
        for future in FUTURES.values():
            assert real_paths(kronos_model, future(BARS, last + 1), [last]) == {last: truth[last]}
    env = {**os.environ, "PYTHONPATH": str(fast_kronos.ROOT)}
    other = subprocess.run([sys.executable, __file__], env=env, capture_output=True, text=True, check=True)
    assert json.loads(other.stdout.splitlines()[-1]) == [fingerprint(kronos_model), list(truth.values())]


@pytest.mark.model
def test_real_forecasts_follow_the_past_and_the_seed(kronos_model):
    truth = real_paths(kronos_model, rows=[700])
    close = BARS.close.copy()
    close[650] += 5e-4
    assert real_paths(kronos_model, replace(BARS, close=close), [700]) != truth
    assert real_paths(kronos_model, rows=[700], seed=1) != truth


@pytest.mark.model
def test_real_model_shared_with_a_live_forecast(kronos_model):
    """Both sides must get the numbers they get when they are alone."""
    lock, rows = threading.Lock(), range(700, 712)

    def live(out):
        kronos = make(model=kronos_model)
        prices, past, future = kronos._inputs(900, 12)
        clock = lambda times: pd.Series(pd.to_datetime(times, unit="s"))
        for _ in range(8):
            with lock:
                out.append(fast_kronos.predict_paths(*kronos_model, pd.DataFrame(prices, columns=signals.COLUMNS), clock(past),
                                                     clock(future), samples=20).tobytes())

    alone, together = [], []
    torch.manual_seed(5)
    live(alone)
    truth = real_paths(kronos_model, rows=rows)
    torch.manual_seed(5)
    thread = threading.Thread(target=live, args=(together,))
    thread.start()
    assert real_paths(kronos_model, rows=rows, lock=lock) == truth
    thread.join()
    assert together == alone and len(set(alone)) == 8


if __name__ == "__main__":             # the separate process of the test above
    model = fast_kronos.load_kronos(*WEIGHTS)
    print(json.dumps([fingerprint(model), list(real_paths(model).values())]))
