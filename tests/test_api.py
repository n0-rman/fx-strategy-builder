"""Every address under /api/ except the live forecast, asked the way the page asks, with invented prices and a stand-in for the
model."""
import json, shutil, threading, time
from dataclasses import asdict
from pathlib import Path

import numpy as np
import pytest
import torch

from terminal import signals, validate
from terminal.api import ROOT, Api, clean, code_version
from terminal.data import is_open, load, resample
from terminal.engine import Costs, Sizing, simulate
from terminal.signals import Kronos, KronosSettings
from terminal.store import Store
from terminal.strategy import load_instruments, load_yaml

HOUR, DAY = 3600, 86400
FAKE = torch.nn.Linear(2, 1), torch.nn.Linear(1, 1)
CROSS = """name: cross
entry_long: "ema(fast) crosses_above ema(slow)"
entry_short: "ema(fast) crosses_below ema(slow)"
stop: "atr(14) * 1.5"
target_r: 2
params:
  fast: [5, 10, 5]
  slow: [20, 40, 20]
"""
ASKS = """name: asks
entry_long: "ema(5) crosses_above ema(20) and kronos_return(6) > 0"
entry_short: "ema(5) crosses_below ema(20) and kronos_return(6) < 0"
stop: "atr(14) * 1.5"
target_r: 2
timeframe: 240
"""


def prices(seed=1, start=1_704_067_200, years=2.5, trend=0.0):
    """An invented walk in hourly bars from January 2024 on, in the columns of a price file whose clock is UTC. With `trend` it
    drifts one way for some days and then the other, so following it earns money."""
    time = np.arange(start, start + int(years * 365.25 * DAY), HOUR)
    time, rng = time[is_open(time)], np.random.default_rng(seed)
    n = len(time)
    close = 1.1 * np.exp(np.cumsum(rng.normal(0, 8e-4, n) + trend * np.sin(np.arange(n) / 25)))
    opens = np.r_[1.1, close[:-1]]
    high, low = np.maximum(opens, close) + rng.exponential(3e-4, n), np.minimum(opens, close) - rng.exponential(3e-4, n)
    table = {"open": opens, "high": high, "low": low, "close": close}
    return {"time": time.tolist(), **{name: values.round(5).tolist() for name, values in table.items()},
            "volume": rng.integers(400, 6000, n).tolist(), "spread": rng.integers(3, 14, n).tolist()}


FILE = {"name": "invented.csv", "symbol": "EURUSD", "clock": "UTC", "spread_unit": "points", "columns": prices()}
TRENDS = {**FILE, "columns": prices(trend=6e-4)}


def walks(model, tokenizer, history, x_ts, y_ts, samples, max_context, T, top_p):
    """In the place of Kronos: paths that depend on the last price and on the seed, like the real ones."""
    moves = torch.randn(samples, len(y_ts)).numpy() * 4e-4 + 1e-3 * np.sin(history["close"].iloc[-1] * 1e5)
    return np.repeat((history["close"].iloc[-1] * (1 + moves.cumsum(axis=1)))[:, :, None], 6, axis=2)


@pytest.fixture(autouse=True)
def stand_in(monkeypatch):
    monkeypatch.setattr(signals, "predict_paths", walks)


@pytest.fixture
def root(tmp_path):
    folder = tmp_path / "strategies"
    folder.mkdir()
    (folder / "asks.yaml").write_text(ASKS)
    (folder / "broken.yaml").write_text(CROSS.replace("crosses_above", "crosses_over"))
    (folder / "cross.yaml").write_text(CROSS)
    shutil.copy(ROOT / "strategies" / "bollinger_fade.py", folder)
    shutil.copy(ROOT / "tests" / "instruments.yaml", tmp_path)
    return tmp_path


@pytest.fixture
def api(root):
    return Api(FAKE, threading.Lock(), root)


def get(api, path, status=200, **query):
    return answer(api, "GET", path, query, status)


def post(api, path, status=200, **body):
    return answer(api, "POST", path, json.loads(json.dumps(body)), status)


def answer(api, method, path, given, status):
    """The reply after its way through JSON, which knows no NaN and no numpy."""
    said, reply = api.handle(method, "/api/" + path, given)
    assert said == status, reply
    return json.loads(json.dumps(reply, allow_nan=False))


def finished(api, key):
    until = time.monotonic() + 60
    while (job := get(api, f"jobs/{key}"))["state"] == "running":
        assert time.monotonic() < until, job
        time.sleep(0.01)
    return job


def study(api, strategy=None, file=FILE, **body):
    """Loads the invented file, runs a backtest to its end and returns its result."""
    data = post(api, "datasets", **file)["id"]
    job = finished(api, post(api, "jobs", kind="study", dataset=data, strategy=strategy or {"file": "cross.yaml"}, **body)["id"])
    assert (job["state"], job["error"]) == ("done", None)
    return get(api, f"runs/{job['run']}")


# ---------- price files and strategies ----------

def test_setup(api, root):
    before = get(api, "setup")
    assert before["datasets"] == [] and before["job"] is None
    assert before["instruments"] == {name: asdict(costs) for name, costs in load_instruments(root / "instruments.yaml").items()}
    asks, fade, broken, cross = before["strategies"]
    assert [s["file"] for s in before["strategies"]] == ["asks.yaml", "bollinger_fade.py", "broken.yaml", "cross.yaml"]
    assert cross == {"file": "cross.yaml", "name": "cross", "text": CROSS, "uses_kronos": False,
                     "params": {"fast": [5, 10], "slow": [20, 40]}, "defaults": cross["defaults"]}
    assert asks["uses_kronos"] and fade["text"] == (root / "strategies" / "bollinger_fade.py").read_text("utf8")
    assert set(broken) == {"file", "error"} and "broken.yaml, line 2" in broken["error"]
    assert before["language"][0]["word"] == "open" and before["manage"][0]["key"] == "trail"
    assert set(before["blocks"][0]) == {"name", "group", "says", "role", "long", "short"}
    assert [t["name"] for t in before["templates"]] == ["Simple", "Careful", "Trend", "Reversal"] and before["designs"]
    first = post(api, "datasets", **FILE)
    second = post(api, "datasets", **{**FILE, "columns": prices(2)})
    assert get(api, "setup")["datasets"] == [second, first]
    assert get(Api(FAKE, threading.Lock(), root), "setup")["datasets"] == [second, first]                  # after a restart


def test_a_price_file_and_its_bars(api):
    known, columns = post(api, "datasets", **FILE), FILE["columns"]
    assert {k: known[k] for k in ("name", "symbol", "step", "clock", "first", "last", "bars")} == {
        "name": "invented.csv", "symbol": "EURUSD", "step": HOUR, "clock": "UTC", "first": columns["time"][0],
        "last": columns["time"][-1], "bars": len(columns["time"])}
    fields = "time", "open", "high", "low", "close", "volume"
    assert get(api, f"datasets/{known['id']}/bars") == {name: columns[name] for name in fields}
    assert get(api, f"datasets/{known['id']}/bars", step=str(HOUR)) == {name: columns[name] for name in fields}
    longer = resample(load(columns, "x", "EURUSD", "UTC", "points").bars, 4 * HOUR)
    assert get(api, f"datasets/{known['id']}/bars", step=str(4 * HOUR)) == {n: getattr(longer, n).tolist() for n in fields}


def test_a_price_file_that_cannot_be_used(api):
    columns = FILE["columns"]
    reply = post(api, "datasets", 400, **{**FILE, "columns": {**columns, "high": columns["low"], "low": columns["high"]}})
    assert "impossible prices" in reply["error"] and reply["quality"][-1]["severity"] == "reject"
    assert get(api, "setup")["datasets"] == []
    for columns in (None, {}, {"time": [1, 2]}):
        assert post(api, "datasets", 400, **{**FILE, "columns": columns})["error"]
    assert "names and values" in post(api, "datasets", 400, **{**FILE, "columns": [1]})["error"]
    assert post(api, "datasets", 400, **FILE, written="now")["field"] == "written"


def test_a_bar_that_was_still_forming_when_the_file_was_saved(api):
    last = FILE["columns"]["time"][-1]
    assert post(api, "datasets", **FILE, written=last + HOUR)["last"] == last
    known = post(api, "datasets", **FILE, written=last + HOUR - 1)
    assert known["last"] < last and "unfinished" in [q["check"] for q in known["quality"]]


def test_a_clock_that_is_not_clear_is_asked_about(api):
    """Two winter weeks: UTC+1 and Berlin mean the same moments then, but these prices could also be on many other clocks."""
    few = {name: values[:100] for name, values in FILE["columns"].items()}
    reply = post(api, "datasets", 400, **{**FILE, "columns": few, "clock": None})
    assert reply["field"] == "clock" and "UTC" in reply["choices"]
    assert post(api, "datasets", **{**FILE, "columns": few, "clock": "UTC"})["clock"] == "UTC"


@pytest.mark.parametrize("path, query, status, says", [
    ("datasets/0123/bars", {}, 404, "not stored any more"), ("runs/0123", {}, 404, "no such run"),
    ("runs/0123/forecast/1", {}, 404, "no such run"), ("jobs/0123", {}, 404, "not known any more"),
    ("nothing", {}, 404, "nothing at this address"), ("jobs", {}, 404, "nothing at this address"),
    ("runs/../setup", {}, 404, "nothing at this address")])
def test_what_is_not_there(api, path, query, status, says):
    assert says in get(api, path, status, **query)["error"]


@pytest.mark.parametrize("step", ["-1", "x", "1.5", "59", "5000"])
def test_steps_that_do_not_fit(api, step):
    known = post(api, "datasets", **FILE)
    assert get(api, f"datasets/{known['id']}/bars", 400, step=step)["error"]


def test_check(api):
    known = {"name": "cross", "params": {"fast": [5, 10], "slow": [20, 40]}, "defaults": {"fast": 10, "slow": 40},
             "uses_kronos": False, "horizons": [], "forecasts": 0, "seconds": 0}
    assert post(api, "check", strategy={"text": CROSS}) == post(api, "check", strategy={"file": "cross.yaml"}) == known
    assert post(api, "check", strategy={"file": "bollinger_fade.py"})["name"] == "bollinger_fade"
    wrong = post(api, "check", 400, strategy={"text": CROSS.replace("atr(14)", "atr(14").replace("target_r: 2", "target_r: x")})
    assert [p["line"] for p in wrong["problems"]] == [4, 5]
    for asked in ({}, {"file": "nothing.yaml"}, {"file": "../server.py"}, {"file": "broken.yaml"}, {"text": ""}):
        assert post(api, "check", 400, strategy=asked)["field"] == "strategy"


def test_python_never_comes_from_a_request(api, tmp_path):
    trap = f"open({str(tmp_path / 'ran')!r}, 'w')"
    post(api, "check", 400, strategy={"text": trap})
    assert "class BollingerFade" in api.strategy({"file": "bollinger_fade.py", "text": trap}).text
    assert not (tmp_path / "ran").exists()


def test_check_counts_the_forecasts(api):
    data = post(api, "datasets", **FILE)["id"]
    reply = post(api, "check", strategy={"text": ASKS}, dataset=data)
    bars, strategy = resample(api.dataset(data).bars, 4 * HOUR), load_yaml(ASKS)
    count = int(strategy.wanted(bars, {})[6].sum())
    assert reply["horizons"] == [6] and reply["forecasts"] == count > 50
    assert reply["seconds"] == pytest.approx(count * strategy.kronos.seconds(6))
    assert post(api, "check", 404, strategy={"text": ASKS}, dataset="0123")["field"] == "data"


# ---------- the job in the background ----------

@pytest.mark.parametrize("change, field, says", [
    ({"kind": None}, None, "one of study, holdout"), ({"kind": "trade"}, None, "one of study, holdout"),
    ({"dataset": None}, "data", "Load a price file"), ({"strategy": {}}, "strategy", "Choose a strategy"),
    ({"strategy": "cross"}, "strategy", "names and values"), ({"costs": [1]}, "costs", "names and values"),
    ({"costs": {"spread": "0.6"}}, "spread", "from 0 to 1,000"), ({"costs": {"spread": True}}, "spread", "from 0 to 1,000"),
    ({"costs": {"spread": -1}}, "spread", "from 0 to 1,000"), ({"costs": {"spread_factor": 11}}, "spread_factor", "from 0 to 10"),
    ({"costs": {"funding_short": -60}}, "funding_short", "The overnight cost of a short must be a number from -50 to 50."),
    ({"sizing": {"vol_target": 2}}, "vol_target", "The wanted volatility must be a number from 1% to 100%."),
    ({"costs": {"file_spread": "no"}}, "file_spread", "one of True, False"), ({"costs": {"tax": 1}}, None, "no setting 'tax'"),
    ({"costs": {"times": 2}}, None, "no setting 'times'"), ({"costs": {"pip": 0.01}}, None, "does not fit"),
    ({"sizing": {"risk": 0.5}}, "risk", "from 0.0001 to 0.1"), ({"sizing": {"kind": "all"}}, "kind", "risk, volatility"),
    ({"equity": 5}, "equity", "The account at the start must be a number from 100 to 1,000,000,000."),
    ({"equity": None}, "equity", "from 100 to"),
    ({"strategy": {"text": ASKS}, "kronos": {"samples": 5}}, None, "Kronos samples"),
    ({"strategy": {"text": ASKS}, "kronos": {"history": 507}}, None, "it can look 5 ahead, not 6")])
def test_wrong_inputs_are_refused_before_anything_starts(api, change, field, says):
    data = post(api, "datasets", **FILE)["id"]
    body = {"kind": "study", "dataset": data, "strategy": {"text": CROSS}, **change}
    status = 404 if field == "data" else 400
    reply = post(api, "jobs", status, **body)
    assert says in reply["error"] and reply.get("field") == field and api.job is None and get(api, "runs") == []


def test_a_symbol_without_costs_is_refused(api):
    data = post(api, "datasets", **{**FILE, "symbol": "USDZAR"})["id"]
    reply = post(api, "jobs", 400, kind="study", dataset=data, strategy={"file": "cross.yaml"})
    assert reply == {"error": "USDZAR is not in instruments.yaml. Add it there with its costs.", "field": "symbol"}


def test_a_study_from_the_inputs_to_the_list_of_runs(api, root, tmp_path):
    """What the page gets is what validate.study says about the same inputs."""
    run = study(api, costs={"spread": 0.8, "file_spread": True}, sizing={"kind": "risk", "risk": 0.02, "max_leverage": 20},
                equity=5000)
    spec, dataset = run["spec"], api.dataset(run["spec"]["dataset"])
    costs = asdict(load_instruments(root / "instruments.yaml")["EURUSD"]) | {"spread": 0.8, "file_spread": True}
    assert {k: spec[k] for k in ("step", "strategy", "costs", "kronos", "equity", "seed", "model")} == {
        "step": HOUR, "strategy": {"file": "cross.yaml", "name": "cross", "text": CROSS}, "costs": costs, "kronos": None,
        "equity": 5000, "seed": 0, "model": None}
    assert spec["sizing"] == asdict(Sizing(risk=0.02, max_leverage=20)) and spec["code"] == code_version()
    assert set(spec["versions"]) == {"python", "numpy", "pandas", "torch"}
    alone = validate.study(dataset.bars, load_yaml(CROSS), api.tools(spec, print)[2], Sizing(risk=0.02, max_leverage=20), None,
                           Store(tmp_path / "other.db"), 5000)
    del alone["daily"], alone["until"]
    known = get(api, "setup")["datasets"][0]
    assert run == {**json.loads(json.dumps(clean(alone))), "data": known, **{k: run[k] for k in ("id", "created", "spec")},
                   "kind": "study"}
    net = run["figures"]["net"]
    assert net["trades"] > 100 and run["basis"] == "unseen"
    used = [t for t in FILE["columns"]["time"] if t < run["holdout"]["first"]]
    assert get(api, "runs") == [{"id": run["id"], "created": run["created"], "kind": "study", "name": "cross", "symbol": "EURUSD",
                                 "step": HOUR, "verdict": run["verdict"]["word"], "until": used[-1] + HOUR,
                                 **{k: net[k] for k in ("trades", "expectancy_r", "growth", "max_drawdown")}}]


def test_the_same_inputs_give_the_same_result(api, root):
    """Also after a restart, also from the text instead of the file. Only the log knows that it was tried before."""
    first, again = study(api), study(Api(FAKE, threading.Lock(), root), {"text": CROSS})
    changed = {k for k in first if first[k] != again[k]}
    assert changed <= {"id", "created", "spec", "deflated", "verdict"}
    assert first["spec"]["strategy"] | {"file": None} == again["spec"]["strategy"]
    assert {k for k in first["spec"] if first["spec"][k] != again["spec"][k]} == {"strategy"}


def test_a_strategy_that_asks_kronos(api):
    run = study(api, {"file": "asks.yaml"}, kronos={"samples": 10, "seed": 3})
    assert run["spec"]["kronos"] == asdict(KronosSettings(samples=10, seed=3)) and run["spec"]["step"] == 4 * HOUR
    assert run["spec"]["model"].endswith(f"torch {torch.__version__}") and run["data"]["step"] == HOUR
    assert get(api, "runs")[0]["step"] == 4 * HOUR
    asked = len(api.store._ask("SELECT key FROM forecasts"))
    assert 50 < asked <= post(api, "check", strategy={"file": "asks.yaml"}, dataset=run["data"]["id"])["forecasts"]


def test_the_forecast_behind_a_trade(api, monkeypatch):
    run = study(api, {"file": "asks.yaml"})
    monkeypatch.setattr(signals, "predict_paths", None)                    # it is read from the store, never made again
    bars = resample(api.dataset(run["data"]["id"]).bars, 4 * HOUR)
    for trade in (run["trades"][0], run["trades"][-1]):
        said = get(api, f"runs/{run['id']}/forecast/{trade['n']}")
        i = int(np.searchsorted(bars.time, trade["signal"]))
        assert said["signal"] == bars.time[i] == trade["signal"] and said["times"] == bars.time[i + 1:i + 7].tolist()
        paths = Kronos(bars, KronosSettings(), api.store, FAKE, None).paths(i, 6)
        assert said["paths"] == paths.tolist() and said["mid"] == pytest.approx(np.median(paths, axis=0), rel=1e-6)
        assert (np.array(said["low"]) <= said["mid"]).all() and (np.array(said["mid"]) <= said["high"]).all()
        up = said["mid"][-1] > bars.close[i]
        assert up == (trade["side"] == 1)                                  # the rule wants the forecast on its side
    assert "no stored forecast" in get(api, f"runs/{run['id']}/forecast/999999", 404)["error"]


def test_a_trade_without_a_forecast(api):
    run = study(api)
    assert "no stored forecast" in get(api, f"runs/{run['id']}/forecast/1", 404)["error"]


@pytest.fixture
def endless(monkeypatch):
    """A study that only ends when it is stopped."""
    def endless(*given):
        while True:
            given[-2]("Waiting", 1, 4)
            time.sleep(0.001)
    monkeypatch.setattr(validate, "study", endless)


def test_one_job_at_a_time_and_cancel(api, endless, monkeypatch):
    data = post(api, "datasets", **FILE)["id"]
    body = {"kind": "study", "dataset": data, "strategy": {"file": "cross.yaml"}}
    first = post(api, "jobs", **body)["id"]
    assert "still going" in post(api, "jobs", 409, **body)["error"]
    assert get(api, "setup")["job"] == first
    while (seen := get(api, f"jobs/{first}"))["stage"] != "Waiting":
        time.sleep(0.001)
    assert (seen["state"], seen["done"], seen["total"], seen["seconds_left"]) == ("running", 1, 4, None)
    monkeypatch.setattr(api.job, "began", api.job.began - 10)
    assert get(api, f"jobs/{first}")["seconds_left"] == pytest.approx(30, abs=1)
    assert "not known" in post(api, "jobs/0123/cancel", 404)["error"]
    post(api, f"jobs/{first}/cancel")
    job = finished(api, first)
    assert (job["state"], job["run"], job["error"]) == ("cancelled", None, None)
    assert get(api, "runs") == [] and get(api, "setup")["job"] is None
    monkeypatch.undo()
    monkeypatch.setattr(signals, "predict_paths", walks)
    assert finished(api, post(api, "jobs", **body)["id"])["state"] == "done"
    assert "not known" in get(api, f"jobs/{first}", 404)["error"]


def test_a_cancelled_study_leaves_no_lock_behind(api):
    data = post(api, "datasets", **FILE)["id"]
    first = post(api, "jobs", kind="study", dataset=data, strategy={"file": "cross.yaml"})["id"]
    post(api, f"jobs/{first}/cancel")
    assert finished(api, first)["state"] == "cancelled" and api.store.holdout("EURUSD") is None
    study(api)
    assert api.store.holdout("EURUSD")["runs"] == []


@pytest.mark.parametrize("error, says, problems", [
    (ValueError("This file is too short."), "This file is too short.", None),
    (KeyError("x"), "The run stopped because of an error in the program: KeyError: 'x'", None),
    (SystemExit(1), "The run stopped because of an error in the program: SystemExit: 1", None)])
def test_a_job_that_fails_says_why(api, monkeypatch, capsys, error, says, problems):
    def fail(*given):
        raise error
    monkeypatch.setattr(validate, "study", fail)
    data = post(api, "datasets", **FILE)["id"]
    job = finished(api, post(api, "jobs", kind="study", dataset=data, strategy={"file": "cross.yaml"})["id"])
    assert (job["state"], job["error"], job["problems"], job["run"]) == ("failed", says, problems, None)
    assert ("Traceback" in capsys.readouterr().err) == (not isinstance(error, ValueError))


PEEK = """
import numpy as np
from terminal.engine import Signals
from terminal.strategy import Strategy
class Peek(Strategy):
    def warmup(self):
        return 5
    def decide(self, bars, params, kronos):
        up = np.append(bars.close[1:] > bars.close[:-1] * 1.0005, False)
        return Signals(up, ~up & False, ~up, up & False, bars.close * 0.002, bars.close * 0.004)
"""


def test_a_python_strategy_that_looks_ahead_is_stopped(api, root):
    (root / "strategies" / "peek.py").write_text(PEEK)
    data = post(api, "datasets", **FILE)["id"]
    job = finished(api, post(api, "jobs", kind="study", dataset=data, strategy={"file": "peek.py"})["id"])
    assert job["state"] == "failed" and "looks into the future" in job["error"] and job["problems"]
    assert get(api, "runs") == []


SLY = """
import numpy as np
import pandas as pd
from terminal.engine import Signals
from terminal.expression import atr, sma
from terminal.strategy import Strategy
class Sly(Strategy):
    params = {"length": [10, 20], "delay": [0, -3]}
    def warmup(self):
        return 40
    def decide(self, bars, params, kronos):
        line = pd.Series(sma(bars, params["length"])).shift(params["delay"]).to_numpy()
        up = np.diff(line, prepend=np.nan) > 0
        turn = up != np.append(False, up[:-1])
        return Signals(up & turn, ~up & turn, ~up & turn, up & turn, 2 * atr(bars, 14), np.nan)
"""


def test_every_setting_that_gets_traded_is_checked(api, root):
    """Its default setting is honest. The other one knows the next three bars, so it wins every choice of settings."""
    (root / "strategies" / "sly.py").write_text(SLY)
    data = post(api, "datasets", **FILE)["id"]
    job = finished(api, post(api, "jobs", kind="study", dataset=data, strategy={"file": "sly.py"})["id"])
    assert job["state"] == "failed" and "looks into the future" in job["error"] and "delay -3" in job["error"]
    assert get(api, "runs") == [] and api.store.holdout("EURUSD") is None
    (root / "strategies" / "sly.py").write_text(SLY.replace("[0, -3]", "[0, 3]"))
    assert study(api, {"file": "sly.py"})["windows"]["list"]


# ---------- how good Kronos is ----------

def test_kronos_is_tested_on_a_price_file(api):
    data, asked = post(api, "datasets", **FILE)["id"], []
    api.store.put, put = lambda key, closes: (asked.append(closes.shape), put(key, closes)), api.store.put
    assert get(api, f"datasets/{data}/accuracy") == {"run": None}
    run = get(api, f"runs/{finished(api, post(api, 'jobs', kind='accuracy', dataset=data)['id'])['run']}")
    assert run["kind"] == "accuracy" and run["data"] == post(api, "datasets", **FILE)
    assert {k: run["spec"][k] for k in ("dataset", "step", "kronos", "horizons", "wider", "model")} == {
        "dataset": data, "step": HOUR, "kronos": asdict(KronosSettings()), "horizons": [1, 3, 6, 12, 24, 48],
        "wider": list(signals.WIDER), "model": signals.fingerprint(FAKE)}
    assert [s["h"] for s in run["horizons"]] == run["spec"]["horizons"] and asked == [(20, 48)] * run["forecasts"]
    first, last = validate.judged(api.store.dataset(data).bars, api.store)
    times = FILE["columns"]["time"]                                        # this file is in UTC
    assert times[first] == validate.CLEAN == run["first"] and run["last"] < times[last]
    assert run["verdict"]["word"] == "No better than chance" and run["forecasts"] > 100
    assert api.store.holdout("EURUSD") is None                             # looking at Kronos locks nothing
    assert get(api, f"datasets/{data}/accuracy") == get(api, f"datasets/{data}/accuracy", step=str(HOUR)) == {"run": run}
    assert get(api, f"datasets/{data}/accuracy", step=str(4 * HOUR)) == {"run": None}
    assert get(api, "runs") == []                                          # the list of the Backtester
    asked.clear()
    again = get(api, f"runs/{finished(api, post(api, 'jobs', kind='accuracy', dataset=data)['id'])['run']}")
    assert again["horizons"] == run["horizons"] and asked == []            # the forecasts were remembered


def test_a_test_of_another_model_or_file_does_not_count(api, monkeypatch):
    data, other = (post(api, "datasets", **{**FILE, "columns": prices(seed)})["id"] for seed in (0, 1))
    run = finished(api, post(api, "jobs", kind="accuracy", dataset=data)["id"])["run"]
    asked = lambda key: (get(api, f"datasets/{key}/accuracy")["run"] or {}).get("id")
    assert (asked(data), asked(other)) == (run, None)
    trained = torch.nn.Linear(2, 1), torch.nn.Linear(1, 1)
    monkeypatch.setattr(api, "model", trained)
    assert asked(data) is None
    monkeypatch.setattr(api, "model", FAKE)
    monkeypatch.setattr("terminal.api.KronosSettings", lambda: KronosSettings(history=120))
    assert asked(data) is None
    monkeypatch.undo()
    assert asked(data) == run
    monkeypatch.setattr("terminal.api.WIDER", (1, 0))                      # it tested another range than the page shows
    assert asked(data) is None


def test_kronos_is_not_tested_on_the_locked_prices(api):
    study(api)
    lock, data = api.store.holdout("EURUSD"), get(api, "setup")["datasets"][0]["id"]
    run = get(api, f"runs/{finished(api, post(api, 'jobs', kind='accuracy', dataset=data, step=4 * HOUR)['id'])['run']}")
    assert run["spec"]["step"] == 4 * HOUR and run["last"] < lock["first"]


def test_a_test_of_kronos_that_cannot_be_done(api):
    data = post(api, "datasets", **FILE)["id"]
    assert "number of seconds" in post(api, "jobs", 400, kind="accuracy", dataset=data, step="1h")["error"]
    assert "cannot be joined" in post(api, "jobs", 400, kind="accuracy", dataset=data, step=1800)["error"]
    assert post(api, "jobs", 404, kind="accuracy")["field"] == "data"
    old = post(api, "datasets", **{**FILE, "columns": prices(start=1_577_836_800, years=2)})["id"]
    assert "newer prices" in post(api, "jobs", 400, kind="accuracy", dataset=old)["error"]
    run = get(api, f"runs/{finished(api, post(api, 'jobs', kind='accuracy', dataset=data)['id'])['run']}")["id"]
    assert get(api, f"runs/{run}/forecast/1", 404)["error"]
    assert "Only backtests" in post(api, "compare", 400, runs=[run, study(api)["id"]])["error"]
    assert "Only a backtest" in post(api, "jobs", 400, kind="holdout", run=run)["error"]


# ---------- nothing sees the future ----------

AT_ENTRY = ("side", "signal", "entry_time", "entry", "stop", "target", "units", "risk", "forecast", "horizon", "session",
            "weekday", "volatility", "trend")


def test_another_future_changes_nothing_that_was_known(root, tmp_path_factory):
    """From the price file to the list of trades: joined bars, a rule with averages and Kronos, settings chosen window by window.
    The other files are the same up to the first price after a signal. From there on they have other prices or opening hours, so
    that even a peek at the next bar shows. Every file gets a memory of its own, or the first run would answer for it."""
    folders = [shutil.copytree(root, tmp_path_factory.mktemp("future") / "root") for _ in range(5)]
    rule = {"text": ASKS.replace("ema(5)", "ema(fast)").replace("ema(20)", "ema(slow)") + CROSS[CROSS.index("params"):]}
    run = lambda columns: study(Api(FAKE, threading.Lock(), folders.pop()), rule, {**FILE, "columns": columns})
    now = prices(trend=6e-4)
    real = run(now)
    trade = [t for t in real["trades"] if t["volatility"] == "Low" and t["entry_time"] % DAY == 12 * HOUR][-1]
    n, k = trade["n"], now["time"].index(trade["entry_time"])

    def then(change):
        new = {name: np.r_[now[name][:k], change(np.array(now[name][k:]))] for name in ("open", "high", "low", "close")}
        new["open"][k] = now["open"][k]
        ends = np.array(list(new.values()))
        new |= {"high": ends.max(axis=0), "low": ends.min(axis=0)}
        return {**now, **{name: values.tolist() for name, values in new.items()}}

    closed = [i > k and 8 <= t % DAY // HOUR < 12 for i, t in enumerate(now["time"])]
    futures = {"higher": then(lambda x: x * 1.03), "lower": then(lambda x: x * 0.97),
               "mirrored": then(lambda x: 2 * now["close"][k - 1] - x),
               "closed in the morning": {name: [x for x, gone in zip(now[name], closed) if not gone] for name in now}}

    def known(run):
        windows = [w for w in run["windows"]["list"] if w["test"][0] < trade["entry_time"]]
        return {"closed": run["trades"][:n - 1], "open": {name: run["trades"][n - 1][name] for name in AT_ENTRY},
                "settings": [(w["train"], w["test"][0], w["params"], w["note"]) for w in windows], "heatmap": run["heatmap"]}

    assert n > 30 and trade["forecast"] and len(known(real)["settings"]) > 1
    for name, columns in futures.items():
        other = run(columns)
        assert known(other) == known(real), name
        assert other["trades"][n - 1:] != real["trades"][n - 1:]


# ---------- the locked prices, comparing ----------

def test_the_locked_prices_are_opened_once(api):
    run, other = study(api, file=TRENDS), study(api, {"text": CROSS + "risk_per_trade: 0.02"}, TRENDS)
    assert run["holdout"] == other["holdout"] and run["holdout"]["state"] == "locked" and run["strategy"]["used"]
    again = lambda key: post(api, "jobs", kind="holdout", run=key)["id"]
    job = finished(api, again(run["id"]))
    last = get(api, f"runs/{job['run']}")
    assert last["kind"] == "holdout" and last["holdout"]["state"] == "opened" and last["spec"]["study"] == run["id"]
    assert {k: last["spec"][k] for k in run["spec"]} == run["spec"]
    assert [r["kind"] for r in get(api, "runs")] == ["holdout", "study", "study"]
    for key, note in ((run["id"], validate.TRIED), (other["id"], validate.SEEN)):               # neither offers to open them now
        now = get(api, f"runs/{key}")
        assert now["holdout"] == {**run["holdout"], "state": "seen", "run": run["id"], "note": note}
        assert now["verdict"]["reasons"][-1] == {"ok": None, "text": note}
    lock = api.store.holdout("EURUSD")
    assert len(last["trades"]) > 10
    assert all(lock["first"] <= t["signal"] <= lock["last"] for t in last["trades"])                  # this file is in UTC
    assert "already been tried" in finished(api, again(run["id"]))["error"]
    assert "Only a backtest" in post(api, "jobs", 400, kind="holdout", run=last["id"])["error"]
    assert "no such run" in post(api, "jobs", 404, kind="holdout", run="0123")["error"]


def test_prices_that_were_shown_before_are_not_kept_back_as_new(api):
    """A file too short for test windows shows all its prices. Of a longer one that ends there nothing untouched is left."""
    newest = {**TRENDS, "columns": {name: values[-2000:] for name, values in TRENDS["columns"].items()}}
    short = study(api, file=newest)
    assert (short["basis"], short["holdout"]["state"]) == ("all", "none") and api.store.holdout("EURUSD") is None
    run = study(api, file=TRENDS)
    lock = api.store.holdout("EURUSD")
    assert (run["holdout"]["state"], run["holdout"]["run"], run["holdout"]["note"]) == ("seen", short["id"], validate.SEEN)
    assert lock["run"] == short["id"] and lock["first"] < newest["columns"]["time"][-1] == lock["last"]
    assert run["verdict"]["reasons"][-1] == {"ok": None, "text": validate.SEEN}
    last = get(api, f"runs/{finished(api, post(api, 'jobs', kind='holdout', run=run['id'])['id'])['run']}")
    assert last["holdout"]["state"] == "seen" and last["figures"]["net"]["total_r"] > 0
    assert last["verdict"]["word"] != "Passes these tests" and not last["verdict"]["reasons"][-1]["ok"]


def test_the_locked_prices_begin_after_what_a_test_of_kronos_showed(api):
    """It may use more of a file than a backtest without Kronos, which counts the time before July 2024 too."""
    data = post(api, "datasets", **FILE)["id"]
    tested = get(api, f"runs/{finished(api, post(api, 'jobs', kind='accuracy', dataset=data)['id'])['run']}")
    alone = Api(FAKE, threading.Lock(), api.root / "alone")
    shutil.copytree(api.root / "strategies", alone.root / "strategies")
    shutil.copy(ROOT / "instruments.yaml", alone.root)
    study(alone)
    assert alone.store.holdout("EURUSD")["first"] < tested["last"], "without the test, more would have been locked"
    assert study(api)["holdout"]["state"] == "locked"
    lock = api.store.holdout("EURUSD")
    assert tested["last"] < lock["first"] < tested["last"] + 4 * DAY and lock["last"] == FILE["columns"]["time"][-1]


def test_a_strategy_that_would_stay_out_is_not_tried_on_the_locked_prices(api):
    run = study(api)                                                       # crossing averages lose on a walk without trends
    assert run["strategy"]["used"] is None
    assert "stay out" in finished(api, post(api, "jobs", kind="holdout", run=run["id"])["id"])["error"]
    assert api.store.holdout("EURUSD")["runs"] == []


def test_a_python_strategy_must_not_change_between_study_and_holdout(api, root):
    run = study(api, {"file": "bollinger_fade.py"})
    with (root / "strategies" / "bollinger_fade.py").open("a") as file:
        file.write("\n# changed\n")
    job = finished(api, post(api, "jobs", kind="holdout", run=run["id"])["id"])
    assert job["state"] == "failed" and "bollinger_fade.py has changed since this run" in job["error"]


def test_a_yaml_strategy_is_repeated_from_the_run_and_not_from_the_file(api, root):
    run = study(api)
    (root / "strategies" / "cross.yaml").write_text("changed")
    assert api.tools(run["spec"], print)[1].text == CROSS


# ---------- paper trading ----------

LIVE = {**FILE, "columns": prices(seed=3, start=1_719_792_000, years=1.3)}         # newer than what Kronos learned from
KNOWN = 6_000                                           # bars of it that the backtest gets to see: not quite a year


def upto(n):
    """The price file as it was when only `n` of its bars were over."""
    return {**LIVE, "columns": {name: values[:n] for name, values in LIVE["columns"].items()}}


def known_by(n):
    return load(upto(n)["columns"], "x", "EURUSD", "UTC", "points").bars


def at(api, n, late=0):
    """Sets the clock of the program to the moment bar `n` opens. This file is in UTC."""
    api.now = lambda: LIVE["columns"]["time"][n] + late


def started(api, strategy=None, limits=None, used=None):
    """A backtest that trades on paper from bar KNOWN + 10 on, if need be with other limits or settings than it had found."""
    run = study(api, strategy, upto(KNOWN))
    run["monte_carlo"]["year_drawdown_r"] = limits or run["monte_carlo"]["year_drawdown_r"]
    run["strategy"]["used"] = used or run["strategy"]["used"]
    api.store._ask("UPDATE runs SET result = ? WHERE id = ?", json.dumps(run), run["id"])
    at(api, KNOWN + 10)
    session = post(api, "paper", action="start", run=run["id"])[0]
    assert (session["run"], session["state"], session["figures"], session["trades"]) == (run["id"], "waiting", None, [])
    return run


def fed(api, n):
    """The newest session after a price file with `n` bars, loaded a minute after the last of them was over."""
    at(api, n, 60)
    post(api, "datasets", **upto(n))
    return get(api, "paper")[0]


def test_paper_trading_goes_on_where_the_backtest_ended(api, root):
    """The same trades as the engine makes with the frozen settings on the whole file, from the first bar after the start on."""
    assert get(api, "paper") == []
    run, n = started(api, used={"fast": 5, "slow": 20}), KNOWN + 1250
    session, columns = fed(api, n), LIVE["columns"]
    bars, spec = known_by(n), run["spec"]
    alone = simulate(bars, load_yaml(CROSS).signals(bars, run["strategy"]["used"]), Costs(**spec["costs"]),
                     Sizing(**spec["sizing"]), spec["equity"], KNOWN + 10).trades
    closed, still = [t for t in alone if t.reason != "end"], [t for t in alone if t.reason == "end"]
    assert [t["net"] for t in session["trades"]] == pytest.approx([t.net for t in closed]) and len(closed) > 20 and still
    assert session["open"][0]["r"] == pytest.approx(still[0].r) and session["figures"]["net"]["trades"] == len(closed)
    assert (session["name"], session["symbol"], session["step"], session["error"]) == ("cross", "EURUSD", HOUR, None)
    assert session["limits"] == run["monte_carlo"]["year_drawdown_r"] and session["last"] == columns["time"][n - 1]
    assert session["ended"] == columns["time"][n - 1] + HOUR and session["age"] == api.now() - session["ended"]
    assert [entry["kind"] for entry in session["log"]] == ["start", "prices"]
    assert get(Api(FAKE, threading.Lock(), root, api.now), "paper") == [session]                          # after a restart
    at(api, n, 120)
    stopped, = post(api, "paper", action="stop", run=run["id"])
    assert stopped["state"] == "stopped" and stopped["trades"] == session["trades"] and stopped["open"]
    over = fed(api, n + 100)
    assert over["trades"][:-1] == session["trades"] and over["trades"][-1]["reason"] == "hand" and not over["open"]
    assert fed(api, n + 200) == {**over, "age": 60 + columns["time"][n + 200] - columns["time"][n + 199] - HOUR + (
        columns["time"][n + 199] - columns["time"][n + 99])}, "stopped, so later files do not matter"


def test_after_the_limit_only_the_person_starts_it_again(api):
    run = started(api, limits={"95": 1.5, "99": 2.5})
    session = fed(api, KNOWN + 1200)
    assert session["state"] == "limit" and session["fall"] > 2.5
    count = len(session["trades"])
    assert len(fed(api, KNOWN + 1250)["trades"]) == count
    at(api, KNOWN + 1250, 90)
    again, = post(api, "paper", action="start", run=run["id"])
    assert (again["state"], again["fall"], len(again["trades"])) == ("waiting", 0, count)
    kinds = [entry["kind"] for entry in again["log"]]
    assert kinds[-1] == "start" and "limit" in kinds and "stop" not in kinds
    later = fed(api, KNOWN + 1500)
    assert later["trades"][:count] == session["trades"] and len(later["trades"]) > count


def test_what_cannot_be_traded_on_paper(api):
    run, loses = study(api, file=upto(KNOWN)), study(api)
    assert loses["strategy"]["used"] is None
    few = study(api, file=upto(700))
    other = api.store.save_run("holdout", loses["spec"], {}, {"figures": loses["figures"]})
    for key, status, says in ((loses["id"], 400, "nothing to trade"), (few["id"], 400, "at least 30 trades"),
                              (other, 400, "Only a backtest"), ("0123", 404, "no such run"), (None, 404, "no such run")):
        assert says in post(api, "paper", status, action="start", run=key)["error"]
    for action in (None, "buy"):
        assert "start or stop" in post(api, "paper", 400, action=action)["error"]
    at(api, KNOWN - 1)
    assert "end later than now" in post(api, "paper", 400, action="start", run=run["id"])["error"]
    assert get(api, "paper") == post(api, "paper", action="stop") == []
    at(api, KNOWN)
    post(api, "paper", action="start", run=run["id"])
    assert "already being traded" in post(api, "paper", 409, action="start", run=run["id"])["error"]


def test_a_strategy_without_parameters_can_be_traded(api):
    run = started(api, {"text": CROSS[:CROSS.index("params")].replace("fast", "10").replace("slow", "40")})
    assert run["strategy"]["used"] == {} and fed(api, KNOWN + 600)["trades"]


def test_one_press_stops_every_session(api):
    first, second = started(api), started(api, {"file": "bollinger_fade.py"})
    states = lambda: {session["run"]: session["state"] for session in get(api, "paper")}
    fed(api, KNOWN + 300)
    assert set(states().values()) == {"running"}
    post(api, "paper", action="stop", run=first["id"])
    assert states() == {first["id"]: "stopped", second["id"]: "running"}
    at(api, KNOWN + 310)
    post(api, "paper", action="start", run=first["id"])
    moment = LIVE["columns"]["time"][KNOWN + 320]
    at(api, KNOWN + 320)
    assert [session["log"][-1] for session in post(api, "paper", action="stop")] == [{"at": moment, "kind": "stop"}] * 2


def test_only_files_of_its_pair_and_timeframe_reach_a_session(api):
    started(api)
    before, n = get(api, "paper")[0], KNOWN + 800
    at(api, KNOWN + 10)
    longer = resample(known_by(n), 4 * HOUR)
    at(api, n)
    post(api, "datasets", **{**upto(n), "symbol": "GBPUSD"})
    post(api, "datasets", **{**upto(n), "spread_unit": "price",
                             "columns": {name: getattr(longer, name).tolist() for name in LIVE["columns"]}})
    assert get(api, "paper")[0]["log"] == before["log"]
    other = {**FILE, "name": "elsewhere.csv", "columns": prices(seed=8, start=1_719_792_000, years=1.2)}
    assert post(api, "datasets", **other)["name"] == "elsewhere.csv"
    refused = get(api, "paper")[0]
    assert refused["log"][-1]["kind"] == "refused" and "another source" in refused["log"][-1]["text"]
    assert (refused["last"], refused["state"]) == (before["last"], "waiting")
    assert fed(api, n)["last"] == LIVE["columns"]["time"][n - 1]


def test_a_session_that_cannot_go_on_keeps_what_it_did(api, root):
    started(api, {"file": "bollinger_fade.py"})
    file, before = root / "strategies" / "bollinger_fade.py", fed(api, KNOWN + 400)
    text = file.read_text("utf8")
    file.write_text(text + "\n# changed\n", "utf8")
    broken = fed(api, KNOWN + 500)
    assert (broken["state"], broken["trades"]) == ("error", before["trades"]) and "has changed since this run" in broken["error"]
    file.unlink()
    assert "not in the strategies folder" in fed(api, KNOWN + 600)["error"]
    file.write_text(text, "utf8")
    healed = fed(api, KNOWN + 700)
    assert healed["state"] == "running" and healed["error"] is None and len(healed["trades"]) > len(before["trades"])

    record = api.store.paper(healed["run"])                                # as if the program had worked it out differently then
    record["result"]["trades"][0]["r"] += 0.01
    api.store.save_paper(record)
    broken = fed(api, KNOWN + 800)
    assert broken["state"] == "error" and "other results" in broken["error"] and len(broken["trades"]) == len(healed["trades"])
    assert "other results" in post(api, "paper", action="stop")[0]["error"]
    assert get(api, "paper")[0]["state"] == "stopped"


def test_a_model_that_fails_holds_up_no_price_file_and_no_stop(api, monkeypatch):
    def broken(*asked, **settings):
        raise RuntimeError("out of memory")

    started(api, {"file": "asks.yaml"})
    before = fed(api, KNOWN + 400)
    monkeypatch.setattr(signals, "predict_paths", broken)
    failed = fed(api, KNOWN + 900)
    assert failed["state"] == "error" and "out of memory" in failed["error"] and failed["trades"] == before["trades"]
    assert get(api, "setup")["datasets"][0]["last"] == LIVE["columns"]["time"][KNOWN + 899]
    monkeypatch.setattr(signals, "predict_paths", walks)
    healed = fed(api, KNOWN + 1000)
    assert (healed["state"], healed["error"]) == ("running", None) and len(healed["trades"]) > len(before["trades"])
    monkeypatch.setattr(signals, "predict_paths", broken)
    fed(api, KNOWN + 1400)
    assert post(api, "paper", action="stop")[0]["state"] == get(api, "paper")[0]["state"] == "stopped"


def test_a_stop_that_would_stop_nothing_says_so(api):
    run = started(api)
    for wrong in ("0123", [run["id"]], 7):
        assert "not being traded" in post(api, "paper", 404, action="stop", run=wrong)["error"]
    assert get(api, "paper")[0]["state"] == "waiting"
    assert [post(api, "paper", action="stop", run=run["id"])[0]["state"] for _ in range(2)] == ["stopped"] * 2


def test_a_stop_counts_from_the_moment_it_was_pressed(api):
    """However long the program is still busy with a price file."""
    started(api)
    pressed, looked = LIVE["columns"]["time"][KNOWN + 50], threading.Event()
    api.now = lambda: looked.set() or pressed
    button = threading.Thread(target=post, args=(api, "paper"), kwargs={"action": "stop"})
    with api.paper_guard:
        button.start()
        assert looked.wait(10)
        at(api, KNOWN + 90)
    button.join()
    assert get(api, "paper")[0]["log"][-1] == {"at": pressed, "kind": "stop"}


def test_kronos_on_paper(api, monkeypatch):
    """Bars of four hours from an hourly file. Kronos is asked about new bars only, and never twice."""
    run = started(api, {"file": "asks.yaml"})
    asked = lambda: len(api.store._ask("SELECT key FROM forecasts"))
    before = asked()
    session = fed(api, KNOWN + 1400)
    since = int(load_yaml(ASKS).wanted(resample(known_by(KNOWN + 1400), 4 * HOUR), {})[6][-1400 // 4:].sum())
    assert 0 < asked() - before <= since + 1 and session["step"] == 4 * HOUR
    assert session["trades"] and all(t["horizon"] == 6 and t["forecast"] for t in session["trades"])
    monkeypatch.setattr(signals, "predict_paths", None)
    assert post(api, "paper", action="stop")[0]["trades"] == session["trades"]
    monkeypatch.setattr("terminal.api.fingerprint", lambda model: "another")
    assert "Kronos has changed" in post(api, "paper", 409, action="start", run=run["id"])["error"]


def test_compare(api):
    a, b = study(api), study(api, {"text": CROSS.replace("cross\n", "slower\n").replace("[20, 40, 20]", "[60, 80, 20]")})
    reply = post(api, "compare", runs=[a["id"], b["id"]])
    assert reply["runs"] == [a["id"], b["id"]] and [len(c) for c in reply["curves"]] == [len(reply["day"])] * 2
    day = reply["day"][len(reply["day"]) // 2]
    for run, curve in zip((a, b), reply["curves"]):
        assert curve[len(reply["day"]) // 2] == run["curve"]["net"][run["curve"]["day"].index(day)]
    assert reply["correlation"][0][0] == pytest.approx(1) and -1 <= reply["correlation"][0][1] <= 1
    for wrong in (None, "x", [a["id"]], [a["id"]] * 2, list("abcdefg")):
        assert "two to six different runs" in post(api, "compare", 400, runs=wrong)["error"]
    assert "no such run" in post(api, "compare", 404, runs=[a["id"], "0123"])["error"]


def test_clean():
    assert clean({"a": np.float32(1.5), 2: (np.int64(3), float("nan"), np.inf), "b": np.array([1, np.nan]), "c": np.bool_(True),
                  "d": None, "e": "x"}) == {"a": 1.5, "2": [3, None, None], "b": [1.0, None], "c": True, "d": None, "e": "x"}


def test_the_code_version_follows_the_code(tmp_path, monkeypatch):
    (tmp_path / "terminal").mkdir()
    shutil.copy(ROOT / "fast_kronos.py", tmp_path)
    monkeypatch.setattr("terminal.api.ROOT", Path(tmp_path))
    before = code_version()
    (tmp_path / "terminal" / "x.py").write_text("x = 1")
    assert before != code_version() == code_version()
