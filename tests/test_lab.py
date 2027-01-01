"""The lab: what it finds, what it must not claim, and that the locked prices reach none of it. All prices are invented."""
import shutil, threading, time
from collections import Counter
from dataclasses import replace

import numpy as np
import pandas as pd
import pytest
import test_api
from test_api import ASKS, CROSS, FAKE, FILE, HOUR, TRENDS, finished, get, post, prices, study

from terminal import blocks, lab, metrics, validate
from terminal.api import ROOT, Api
from terminal.data import load
from terminal.engine import Sizing, simulate
from terminal.store import Store
from terminal.strategy import load_instruments, load_yaml

api, root, stand_in = test_api.api, test_api.root, test_api.stand_in          # its fixtures
QUIET = lambda *_: None
LOOSE = {"train": {"profit_factor": {"least": 1.0}}, "check": {}}
AVERAGES = {"entry": ["Averages cross", "Price crosses average", "MACD crosses signal"], "filters": ["Strong trend"],
            "max_filters": 1, "stops": {"low": 1.5, "high": 3}, "targets": {"low": 2, "high": 4}, "sides": "both", "manage": {}}
ALL = dict.fromkeys(lab.CHANGES, True)


def dataset(file=FILE):
    return load(file["columns"], file["name"], file["symbol"], file["clock"], file["spread_unit"])


@pytest.fixture(scope="module")
def files():
    return {"walk": dataset().bars, "trends": dataset(TRENDS).bars}


@pytest.fixture
def market(tmp_path, files):
    costs = load_instruments(ROOT / "tests" / "instruments.yaml")["EURUSD"]
    return lambda name: lab.Market(files[name], Store(tmp_path / "lab.db"), costs, Sizing(), 10_000)


def hunt(market, **given):
    asked = {"template": AVERAGES, "criteria": LOOSE, "minutes": 240, "tries": 40, "keep": 5, "seed": 1, "progress": QUIET}
    return lab.search(market, **asked | given)


# ---------- the building blocks ----------

def test_the_blocks_are_what_was_asked_for():
    roles = Counter(b.role for b in blocks.BLOCKS)
    assert roles["entry"] >= 25 and roles["filter"] >= 15
    assert {b.group for b in blocks.BLOCKS} == {"trend", "momentum", "breakout", "reversal", "volatility", "volume", "time",
                                                "shapes"}
    names = [name for b in blocks.BLOCKS for name in b.numbers]
    assert len(names) == len(set(names)) and len({b.name for b in blocks.BLOCKS}) == len(blocks.BLOCKS)


@pytest.mark.parametrize("block", blocks.BLOCKS, ids=lambda b: b.name)
def test_every_block_is_mirrored(block, files):
    """Turned upside down, the prices must give the short signals where they gave the long ones."""
    bars, fired = files["walk"], np.zeros(2)
    upside = replace(bars, open=2.2 - bars.open, high=2.2 - bars.low, low=2.2 - bars.high, close=2.2 - bars.close)
    for end in (0, 1):                                  # with the lowest and the highest of its numbers
        params = "".join(f"  {name}: {span[end]}\n" for name, span in block.numbers.items())
        strategy = load_yaml(f'entry_long: "{block.long}"\nentry_short: "{block.short}"\nstop: "atr(14)"\ntarget_r: 2\n'
                             + (params and f"params:\n{params}"))
        here, there = (strategy.signals(one, strategy.defaults) for one in (bars, upside))
        fired += here.long.sum(), here.short.sum()
        for one, other in ((here.long, there.short), (here.short, there.long)):
            assert (one != other).mean() < 0.002        # rounding may decide a bar where both sides are equal
    assert (fired > 3).all()


def test_what_is_built_in_can_be_used(api):
    assert [t["name"] for t in blocks.TEMPLATES] == ["Simple", "Careful", "Trend", "Reversal"]
    for template in blocks.TEMPLATES:
        assert blocks.checked(template["template"]) == template["template"]
    for design in blocks.DESIGNS:
        for stage in design["stages"]:
            assert api.stage(stage)["kind"] == stage["kind"]
        if design["input"] == "search":
            assert api.hunt(design["search"])["tries"] == design["search"]["tries"]


def test_a_candidate_is_a_strategy_like_any_other():
    template = {**AVERAGES, "manage": {"max_bars": 48, "trail": "atr(14) * 3", "exit_hours": [21, 23]}}
    rng = np.random.default_rng(0)
    for text in (blocks.candidate(rng, template) for _ in range(30)):
        strategy = load_yaml(text)
        assert strategy.defaults in strategy.grid() and len(strategy.name) <= 80 and "max_bars" in text
        assert 1.5 <= strategy.defaults["stop_size"] <= 3 and 2 <= strategy.defaults["target_size"] <= 4
    one_side = load_yaml(blocks.candidate(rng, {**AVERAGES, "sides": "short"}))
    assert "entry_short" in one_side.rules and "entry_long" not in one_side.rules


@pytest.mark.parametrize("change, says", [
    ({"entry": []}, "at least one entry"), ({"entry": ["Nothing"]}, 'no entry block "Nothing"'),
    ({"entry": "RSI"}, "list of names"), ({"entry": [["x"]]}, "list of names"),
    ({"filters": ["Averages cross"]}, "no filter block"), ({"max_filters": 4}, "from 0 to 3"),
    ({"max_filters": True}, "from 0 to 3"), ({"sides": "up"}, "both, long, short"),
    ({"stops": {"low": 3, "high": 1}}, "stops needs"), ({"stops": None}, "stops needs"),
    ({"targets": {"low": float("nan"), "high": 1}}, "targets needs"),
    ({"targets": {"low": 1, "high": 1e9}}, "targets needs"), ({"manage": [1]}, "names and values"),
    ({"manage": {"nothing": 1}}, "nothing"), ({"manage": {"max_bars": "x\nstop: 1"}}, "max_bars"),
    ({"code": "1"}, "has these parts")])
def test_templates_that_make_no_strategy(change, says):
    with pytest.raises(ValueError, match=says):
        blocks.checked({**AVERAGES, **change})


def test_other_defaults():
    for text in (CROSS, CROSS + "defaults:\n  fast: 5\n\n  slow: 20   # these\n", "defaults:\n  fast: 5\n  slow: 40\n" + CROSS):
        new = load_yaml(blocks.with_defaults(text, {"fast": 5, "slow": 20}))
        assert new.defaults == {"fast": 5, "slow": 20} and new.params == load_yaml(CROSS).params


# ---------- the prices the lab may see ----------

def test_the_figures_are_those_of_a_backtest(market):
    it = market("trends")
    strategy = load_yaml(CROSS)
    run = it.trade(it.signals(strategy, strategy.defaults), it.first(strategy), it.cut)
    days = it.days[run.start:run.start + len(run.equity)]
    known, found = metrics.figures(run.trades, days, run.equity), it.figures(run)
    assert set(found) == set(lab.STATS) and known["trades"] > 30
    assert {k: found[k] for k in found if k != "smooth"} == pytest.approx({k: known[k] for k in found if k != "smooth"})
    assert 0 < found["smooth"] <= 1 and lab.straight(np.arange(9.0)) == pytest.approx(1) and lab.straight(np.ones(9)) is None


def test_the_stretches_do_not_overlap_and_stop_before_the_lock(market, files):
    it, bars = market("walk"), files["walk"]
    start, _ = validate.newest_fifth(bars, 0)
    assert len(it.bars) == start and it.days[it.cut - 1] < it.days[it.cut]
    assert it.cut == pytest.approx(0.7 * start, abs=24)
    days, _ = it.daily(it.trade(it.signals(load_yaml(CROSS), {"fast": 5, "slow": 20}), it.cut, len(it.bars)))
    assert days[0] == it.days[it.cut]


def spoiled(columns, first):
    """The same file with other prices from bar `first` on."""
    return {name: values if name == "time" else [*values[:first], *(np.array(values[first:]) * (3 if name in ("volume", "spread")
            else 1.02)).round(5).tolist()] for name, values in columns.items()}


@pytest.mark.parametrize("locked", [False, True])
def test_the_locked_prices_reach_nothing(root, tmp_path_factory, files, locked):
    """Every job of the lab on two files that differ only from the first locked price on, before and after a lock exists."""
    first = validate.newest_fifth(files["trends"], 0)[0]
    said = []
    for columns in (TRENDS["columns"], spoiled(TRENDS["columns"], first)):
        api = Api(FAKE, threading.Lock(), shutil.copytree(root, tmp_path_factory.mktemp("lab") / "root"))
        data = post(api, "datasets", **{**TRENDS, "columns": columns})["id"]
        if locked:
            api.store.lock_holdout("EURUSD", int(files["trends"].utc[first]), int(files["trends"].utc[-1]))
        base = {"dataset": data, "strategy": {"text": CROSS}}
        go = lambda api=api, **body: get(api, f"runs/{finished(api, post(api, 'jobs', **body)['id'])['run']}")
        run = go(kind="study", **base)
        found = {"tune": go(kind="tune", **base), "noise": go(kind="noise", run=run["id"], changes=ALL, times=20),
                 "markets": go(kind="markets", run=run["id"], datasets=[data]),
                 "search": go(kind="search", dataset=data, template=AVERAGES, criteria=LOOSE, tries=15, minutes=60),
                 "workflow": go(kind="workflow", dataset=data, input="collection", stages=[
                     {"kind": "validate", "criteria": LOOSE}, {"kind": "tune"}, {"kind": "walk", "least": -1},
                     {"kind": "noise", "changes": {"prices": True}, "times": 20, "least": 0}])}
        for one in found.values():                      # ids and what describes the whole file differ, nothing else may
            for name in ("id", "created", "spec", "data"):
                del one[name]
            one["kept"] = len(one.get("kept", []))
            for row in one.get("rows", []):
                assert row.pop("dataset")["id"] == data and row["stats"]["trades"] > 30
        for entry in get(api, "collection"):
            post(api, "collection", action="weigh", id=entry["id"], weight=1)
        shown = get(api, "portfolio")
        found |= {"collection": [(e["name"], e["train"], e["check"]) for e in get(api, "collection")],
                  "portfolio": [shown[name] for name in ("stats", "check", "correlation", "months")]}
        assert found["collection"] and found["portfolio"][0]
        end = int(files["trends"].utc[first - 1]) + HOUR
        kinds = "tune", "noise", "markets", "search", "workflow"
        assert {r["summary"]["until"] for r in api.store.runs(*kinds)} == {end} == {api.store.shown("EURUSD")[0]}
        said.append(found)
    assert said[0] == said[1]


# ---------- the generator ----------

def test_a_search_finds_a_planted_pattern(market):
    """These prices drift one way for some days and then the other, so following them earns money, also later."""
    result, found, stopped = hunt(market("trends"))
    assert result["tried"] == 40 and not stopped and 1 < len(found) <= 5
    assert result["passed"] + sum(n for why, n in result["refused"].items() if "same days" not in why) == 40
    assert all(one["train"]["total_r"] > 0 and one["check"]["total_r"] > 0 for one in found)
    assert "more than luck usually gives" in result["luck"] and f"{len(found)} of {len(found)} made money" in result["luck"]
    assert [one["score"] for one in found] == sorted((one["score"] for one in found), reverse=True)


def test_random_prices_are_not_declared_proven(api):
    """The best of many useless candidates looks good on the prices that chose it. A backtest knows how many there were."""
    data = post(api, "datasets", **FILE)["id"]
    template = next(t["template"] for t in blocks.TEMPLATES if t["name"] == "Simple")
    criteria = {"train": {"trades": {"least": 60}, "profit_factor": {"least": 1.0}}}
    free = {"spread": 0, "slippage": 0, "commission": 0, "funding_long": 0, "funding_short": 0}
    body = {"dataset": data, "costs": free}
    job = finished(api, post(api, "jobs", kind="search", template=template, criteria=criteria, tries=150, minutes=60, keep=3,
                             **body)["id"])
    result = get(api, f"runs/{job['run']}")
    assert "luck alone can explain that" in result["luck"] and result["kept"]
    text = get(api, f"collection/{result['kept'][0]}")["text"]
    run = study(api, {"text": text}, costs=free)
    assert run["verdict"]["word"] != "Passes these tests"
    if run["deflated"]:
        assert run["deflated"]["attempts"] == 151 and run["deflated"]["value"] < 0.95


def test_the_same_seed_finds_the_same(market):
    plain = lambda given: (given[0], [(one["text"], one["train"], one["returns"].tolist()) for one in given[1]])
    first = plain(hunt(market("trends"), tries=15))
    assert first == plain(hunt(market("trends"), tries=15)) != plain(hunt(market("trends"), tries=15, seed=2))


def test_the_newer_prices_only_choose_when_they_are_told_to(market):
    free = hunt(market("trends"), tries=20)
    strict = hunt(market("trends"), tries=20, criteria={**LOOSE, "check": {"trades": {"most": 0}}})
    assert free[1] and not strict[1] and strict[0]["refused"]["trades on the newer prices"] == free[0]["passed"]
    told = hunt(market("trends"), tries=20, criteria={**LOOSE, "check": {"total_r": {"least": 0}}})
    assert "confirm nothing" in told[0]["luck"] and "None met the criteria" in strict[0]["luck"]


def test_a_search_ends_when_the_time_is_over_or_nothing_is_new(market, monkeypatch):
    clock = iter(range(0, 10**6, 20))
    monkeypatch.setattr(lab.time, "monotonic", lambda: next(clock))
    assert hunt(market("walk"), minutes=1)[0]["tried"] == 2                 # 20 seconds each
    monkeypatch.undo()
    narrow = {**AVERAGES, "entry": ["Awesome turns"], "max_filters": 0, "stops": {"low": 1, "high": 1.25},
              "targets": {"low": 2, "high": 2}}
    assert hunt(market("walk"), template=narrow)[0]["tried"] == 2           # there are only two


def test_a_cancelled_search_keeps_what_it_has(api, monkeypatch):
    data, real = post(api, "datasets", **TRENDS)["id"], lab.attempt
    count = iter(range(1000))

    def attempt(*given):
        if next(count) == 12:
            api.job.stop.set()
        return real(*given)
    monkeypatch.setattr(lab, "attempt", attempt)
    job = finished(api, post(api, "jobs", kind="search", dataset=data, template=AVERAGES, criteria=LOOSE, tries=1000)["id"])
    run = get(api, f"runs/{job['run']}")
    assert job["state"] == "cancelled" and run["tried"] == 13 and run["kept"]
    assert {e["id"] for e in get(api, "collection")} == set(run["kept"])
    assert api.store.tried("EURUSD", 0, 10**6) == 13


def test_strategies_that_trade_the_same_days_are_kept_once():
    rng, refused = np.random.default_rng(0), Counter()
    a, b = rng.normal(0, 1, (2, 200))
    made = lambda score, returns: {"score": score, "returns": np.r_[returns, rng.normal(0, 1, 50)], "older": len(returns)}
    pool = [made(1, a), made(3, a + 0.1 * b), made(2, b), made(0.5, b[20:] * 2)]
    assert [one["score"] for one in lab.unlike(pool, 5, refused)] == [3, 2] and sum(refused.values()) == 2
    assert [one["score"] for one in lab.unlike(pool, 1, refused)] == [3]


def test_what_is_not_known_meets_no_limit():
    stats = dict.fromkeys(lab.STATS) | {"trades": 40}
    assert lab.fails(stats, {"trades": {"least": 40, "most": 40}}, "train") == ""
    assert lab.fails(stats, {"trades": {"least": 41}}, "check") == "trades on the newer prices"
    assert lab.fails(stats, {"sharpe": {"least": -9}}, "train") == "Sharpe Ratio on the older prices"


# ---------- the optimizer ----------

def test_tune_ranks_by_the_older_prices(api):
    data = post(api, "datasets", **TRENDS)["id"]
    body = {"dataset": data, "strategy": {"text": CROSS}}
    run = get(api, f"runs/{finished(api, post(api, 'jobs', kind='tune', **body)['id'])['run']}")
    assert run["tried"] == 4 == len(run["top"]) and run["original"]["params"] == {"fast": 10, "slow": 40}
    assert run["original"] in run["top"] and set(run["original"]["check"]) == set(lab.STATS)
    assert run["stretches"]["train"][1] < run["stretches"]["check"][0] and "of the 4 best" in run["note"]
    done = study(api, {"text": CROSS}, TRENDS)
    assert done["deflated"]["attempts"] == 5 and "Corrected for 5 versions" in str(done["verdict"]["reasons"])
    assert get(api, f"runs/{done['id']}/latest", kind="tune") == {"run": run}
    other = study(api, {"text": CROSS + "risk_per_trade: 0.02"}, TRENDS)
    assert get(api, f"runs/{other['id']}/latest", kind="tune") == {"run": None}
    fixed = CROSS.replace("[5, 10, 5]", "5").replace("[20, 40, 20]", "20")
    assert "no settings to vary" in post(api, "jobs", 400, kind="tune", **{**body, "strategy": {"text": fixed}})["error"]


# ---------- a slightly different market ----------

def test_shaken_bars_are_still_bars(files):
    bars = files["walk"]
    other = lab.shaken(bars, np.random.default_rng(0))
    assert (other.high >= np.maximum(other.open, other.close) - 1e-12).all()
    assert (other.low <= np.minimum(other.open, other.close) + 1e-12).all()
    moves, real = np.diff(np.log(other.close)), np.diff(np.log(bars.close))
    ratio = moves[np.abs(real) > 1e-6] / real[np.abs(real) > 1e-6]
    assert ratio.std() == pytest.approx(lab.SHAKE, rel=0.05) and ratio.min() > 0 and other.close[0] != bars.close[0]


def test_settings_move_by_a_tenth():
    strategy = load_yaml(CROSS.replace("target_r: 2", "target_r: size") + "  size: [1.5, 2.5, 0.5]\n")
    found = [lab.moved(strategy, {"fast": 5, "slow": 40, "size": 2}, np.random.default_rng(k)) for k in range(300)]
    assert {one["fast"] for one in found} == {5} and {one["slow"] for one in found} == set(range(36, 45))
    assert 1.8 <= min(one["size"] for one in found) < 1.85 and 2.15 < max(one["size"] for one in found) <= 2.2


@pytest.mark.parametrize("name", lab.CHANGES)
def test_each_change_does_something(market, name):
    it, strategy = market("trends"), load_yaml(CROSS + 'exit_long: "rsi(14) > 70"\nexit_short: "rsi(14) < 30"\n')
    only = dict.fromkeys(lab.CHANGES, False) | {name: True}
    given = it, strategy, strategy.defaults, only, 20, 0, QUIET
    result = lab.noise(*given)
    low, mid, high = (np.array(result["bands"][band]) for band in ("low", "mid", "high"))
    assert (low <= mid).all() and (mid <= high).all() and low[-1] < high[-1] and len(low) == len(result["bands"]["day"])
    assert result["original"] == lab.noise(*given)["original"] and (lab.noise(*given)["bands"]["low"] == low).all()
    if name in ("spread", "slippage"):                  # never better than what was entered
        assert high[-1] < result["bands"]["original"][-1]
    trades = result["spread"]["trades"][1]
    if name == "skip_entries":
        assert trades < result["original"]["trades"]


def test_noise_in_words():
    assert lab.steady({"money": -1}, 1, 20)["word"] == "Lost money"
    words = [lab.steady({"money": 1}, share, 20)["word"] for share in (1, 0.8, 0.5)]
    assert words == ["Holds up", "Mostly holds up", "Falls apart"]


def test_noise_and_markets_of_a_backtest(api):
    run = study(api, file=TRENDS)
    data, pound = run["data"]["id"], post(api, "datasets", **{**TRENDS, "symbol": "GBPUSD"})["id"]
    odd = post(api, "datasets", **{**FILE, "symbol": "USDZAR"})["id"]
    yen = post(api, "datasets", **{**FILE, "symbol": "USDJPY"})["id"]       # its prices do not fit a yen pair
    noise = get(api, f"runs/{finished(api, post(api, 'jobs', kind='noise', run=run['id'], changes=ALL, times=20)['id'])['run']}")
    assert noise["times"] == 20 and noise["changes"] == ALL and 0 <= noise["profitable"] <= 1
    assert noise["spec"]["params"] == run["strategy"]["used"]
    keys = [data, pound, odd, yen]
    markets = get(api, f"runs/{finished(api, post(api, 'jobs', kind='markets', run=run['id'], datasets=keys)['id'])['run']}")
    assert [row["dataset"]["id"] for row in markets["rows"]] == keys
    assert [row.get("error", "")[:14] for row in markets["rows"]] == ["", "", "USDZAR is not ", "A pip of 0.01 "]
    assert markets["rows"][1]["stats"]["money"] > 0 and len(markets["rows"][1]["curve"]["day"]) > 100
    assert markets["verdict"]["word"] == "Too few"
    assert get(api, f"runs/{run['id']}/latest", kind="noise") == {"run": noise}
    assert get(api, f"runs/{run['id']}/latest", kind="markets") == {"run": markets}
    assert get(api, f"runs/{run['id']}/latest", kind="tune") == {"run": None}
    until = api.store.shown("GBPUSD")
    assert until[1] == markets["id"] and until[0] < TRENDS["columns"]["time"][-1] and api.store.shown("USDZAR") == (0, None)
    assert [r["id"] for r in get(api, "runs")] == [run["id"]]               # the list has backtests only
    for path, body in (("compare", {"runs": [run["id"], noise["id"]]}), ("jobs", {"kind": "holdout", "run": noise["id"]}),
                       ("jobs", {"kind": "noise", "run": noise["id"], "changes": ALL}),
                       ("paper", {"action": "start", "run": noise["id"]})):
        assert "nly" in post(api, path, 400, **body)["error"]
    assert "stays" in post(api, f"datasets/{pound}/remove", 409)["error"]


def test_kronos_only_remembers_here(api, monkeypatch):
    run = study(api, {"file": "asks.yaml"})
    asked, real = [], test_api.walks
    monkeypatch.setattr("terminal.signals.predict_paths", lambda *a, **k: (asked.append(1), real(*a, **k))[1])
    ask = {"kind": "noise", "run": run["id"], "times": 20}
    for change in ("prices", "params"):
        assert "thousands of new forecasts" in post(api, "jobs", 400, **ask, changes={change: True})["error"]
    job = finished(api, post(api, "jobs", **ask, changes={"spread": True, "skip_entries": True})["id"])
    assert job["state"] == "done" and not asked
    more = ASKS.replace("ema(5)", "ema(fast)") + "params:\n  fast: [6, 8, 1]\n"
    job = finished(api, post(api, "jobs", kind="tune", dataset=run["data"]["id"], strategy={"text": more})["id"])
    assert job["state"] == "failed" and "has not made yet" in job["error"] and len(asked) == 1
    study(api, {"text": more})
    job = finished(api, post(api, "jobs", kind="tune", dataset=run["data"]["id"], strategy={"text": more})["id"])
    result = get(api, f"runs/{job['run']}")
    assert result["stretches"]["train"][0] >= validate.CLEAN                # nothing that Kronos may have learned by heart
    assert "without Kronos" in post(api, "jobs", 400, kind="workflow", dataset=run["data"]["id"], input="collection",
                                    stages=[{"kind": "tune"}])["error"]


# ---------- the workflow ----------

def test_a_workflow_from_a_search_to_the_collection(api):
    data = post(api, "datasets", **TRENDS)["id"]
    other = post(api, "datasets", **{**TRENDS, "symbol": "GBPUSD", "columns": prices(5, trend=6e-4)})["id"]
    stages = [{"kind": "validate"}, {"kind": "tune"}, {"kind": "walk", "least": 0},
              {"kind": "noise", "changes": {"prices": True, "spread": True}, "times": 20, "least": 0.5},
              {"kind": "markets", "datasets": [other], "least": 1}]
    search = {"template": AVERAGES, "criteria": LOOSE, "tries": 12, "minutes": 60, "keep": 4}
    job = finished(api, post(api, "jobs", kind="workflow", dataset=data, input="search", search=search, stages=stages, keep=2,
                             rank="profit_factor")["id"])
    run = get(api, f"runs/{job['run']}")
    assert [stage["kind"] for stage in run["stages"]] == ["search", *(stage["kind"] for stage in stages)]
    assert all(a["out"] == b["in"] for a, b in zip(run["stages"], run["stages"][1:])) and run["stages"][0]["in"] == 12
    assert 1 <= len(run["kept"]) <= 2
    kept = [get(api, f"collection/{key}") for key in run["kept"]]
    ranks = [one["train"]["profit_factor"] for one in kept]
    assert ranks == sorted(ranks, reverse=True) and {one["source"] for one in kept} <= {"found", "tuned"}
    assert run["tried"] > 12 and api.store.tried("EURUSD", 0, 10**6) == run["tried"]           # what tuning tried counts too
    assert api.store.shown("GBPUSD")[1] == run["id"]


def test_a_search_survives_the_end_of_the_server(api):
    data = post(api, "datasets", **TRENDS)["id"]
    post(api, "jobs", kind="search", dataset=data, template=AVERAGES, tries=1_000_000, minutes=5)
    while api.job.done < 3:
        time.sleep(0.01)
    api.close()
    run = get(api, f"runs/{api.job.run}")
    assert api.job.state == "cancelled" and run["tried"] >= 3 and api.store.tried("EURUSD", 0, 10**6) == run["tried"]


def test_a_cancelled_workflow_keeps_the_last_finished_stage(market):
    it = market("trends")
    given = [{**one, "id": str(i)} for i, one in enumerate(hunt(it, tries=20)[1])]

    def progress(stage, done, total):
        if stage.startswith("Stage 2"):
            raise lab.Cancelled
    stages = [{"kind": "validate", "criteria": LOOSE}, {"kind": "walk", "least": 99}]
    result, found, stopped = lab.workflow(it, given, stages, 50, "sharpe", progress)
    assert stopped and len(result["stages"]) == 1 and {one["id"] for one in found} == {one["id"] for one in given}


@pytest.mark.parametrize("change, says", [
    ({"kind": "search", "template": None}, "has these parts"), ({"kind": "search", "tries": 0}, "The number of candidates"),
    ({"kind": "search", "tries": 1.5}, "whole number"), ({"kind": "search", "minutes": "5"}, "from 0.2 to 240"),
    ({"kind": "search", "keep": 101}, "from 1 to 100"),
    ({"kind": "search", "criteria": {"train": {"luck": {}}}}, "no figure 'luck'"),
    ({"kind": "search", "criteria": {"train": {"sharpe": {"least": "1"}}}}, "least and most"),
    ({"kind": "search", "criteria": {"check": {"sharpe": {"above": 1}}}}, "least and most"),
    ({"kind": "search", "criteria": {"check": [1]}}, "names and values"),
    ({"kind": "workflow", "input": "x"}, "search or collection"),
    ({"kind": "workflow", "stages": []}, "1 to 10 stages"), ({"kind": "workflow", "stages": [{"kind": []}]}, "A stage is one of"),
    ({"kind": "workflow", "rank": ["sharpe"]}, "`rank`"), ({"kind": "workflow", "input": "collection"}, "has no strategy"),
    ({"kind": "workflow", "stages": [{"kind": "noise"}]}, "at least one thing"),
    ({"kind": "workflow", "stages": [{"kind": "noise", "changes": {"moon": True}}]}, "true or false"),
    ({"kind": "workflow", "stages": [{"kind": "markets"}]}, "'datasets' must be a list"),
    ({"kind": "noise", "run": "0123"}, "no such run"), ({"kind": "markets", "run": None}, "no such run")])
def test_wrong_requests_are_refused_before_anything_starts(api, change, says):
    data = post(api, "datasets", **FILE)["id"]
    body = {"dataset": data, "template": AVERAGES, "input": "search", "search": {"template": AVERAGES},
            "stages": [{"kind": "tune"}]}
    status = 404 if "no such" in says else 400
    assert says in post(api, "jobs", status, **{**body, **change})["error"] and api.job is None


# ---------- the collection and the portfolio ----------

def test_the_collection(api):
    data = post(api, "datasets", **TRENDS)["id"]
    act = lambda status=200, **body: post(api, "collection", status, dataset=data, **body)
    one, = act(action="add", strategy={"text": CROSS})
    assert {k: one[k] for k in ("name", "symbol", "step", "dataset", "source", "weight")} == {
        "name": "cross", "symbol": "EURUSD", "step": HOUR, "dataset": data, "source": "yours", "weight": None}
    assert not {"text", "days", "returns"} & set(one) and one["train"]["trades"] > 30
    assert get(api, f"collection/{one['id']}") == {**one, "text": CROSS}
    assert len(act(action="add", strategy={"file": "cross.yaml"})) == 1                        # the same text is there once
    many = act(action="import", entries=[{"name": " Second  one ", "text": CROSS + "risk_per_trade: 0.02"},
                                         {"name": "x" * 80, "text": CROSS + "risk_per_trade: 0.03"}])
    assert [e["name"] for e in many] == ["x" * 80, "Second one", "cross"] and many[0]["source"] == "imported"
    assert act(action="rename", id=one["id"], name="Mine")[2]["name"] == "Mine"
    assert act(action="weigh", id=one["id"], weight=0.5)[2]["weight"] == 0.5
    assert act(action="weigh", id=one["id"], weight=None)[2]["weight"] is None
    assert len(act(action="remove", ids=[many[0]["id"], many[1]["id"]])) == 1
    assert api.store.tried("EURUSD", 0, 10**6) == 4 and get(api, "runs") == []                 # looking at a result is a try
    assert "stays" in post(api, f"datasets/{data}/remove", 409)["error"]


@pytest.mark.parametrize("change, says, status", [
    ({"action": "sell"}, "`action`", 400), ({"action": "add", "strategy": {"file": "bollinger_fade.py"}}, "Python file", 400),
    ({"action": "add", "strategy": {"file": "bollinger_fade.py", "text": CROSS}}, "Python file", 400),
    ({"action": "add", "strategy": {"text": CROSS}, "source": "stolen"}, "`source`", 400),
    ({"action": "add", "strategy": {"text": CROSS}, "source": ["found"]}, "`source`", 400),
    ({"action": "import", "entries": {}}, "`entries`", 400), ({"action": "import", "entries": [1]}, "`entries`", 400),
    ({"action": "import", "entries": [{"name": "a", "text": CROSS}, {"name": "b", "text": "import os"}]}, "b", 400),
    ({"action": "import", "entries": [{"name": "a", "text": CROSS}, {"name": "b", "text": CROSS.replace("40, 20", "5000, 4980")}
                                      ]}, "too few", 400),
    ({"action": "import", "entries": [{"name": "a"}]}, "must be text", 400),
    ({"action": "import", "entries": [{"name": "x" * 81, "text": CROSS}]}, "1 to 80 letters", 400),
    ({"action": "remove", "ids": "all"}, "'ids' must be a list", 400),
    ({"action": "remove", "ids": [1]}, "'ids' must be a list", 400),
    ({"action": "rename", "id": "0123", "name": "a"}, "not in the collection", 404),
    ({"action": "weigh", "id": None, "weight": 1}, "not in the collection", 404)])
def test_what_the_collection_refuses(api, change, says, status):
    data = post(api, "datasets", **FILE)["id"]
    assert says in post(api, "collection", status, **{"dataset": data, **change})["error"] and get(api, "collection") == []


def test_weights_and_names_are_checked(api):
    data = post(api, "datasets", **FILE)["id"]
    key = post(api, "collection", action="add", dataset=data, strategy={"text": CROSS})[0]["id"]
    for body in ({"action": "weigh", "weight": -1}, {"action": "weigh", "weight": "1"}, {"action": "weigh", "weight": True},
                 {"action": "rename", "name": ""}, {"action": "rename", "name": 5}, {"action": "rename", "name": "x" * 81}):
        assert post(api, "collection", 400, id=key, **body)["error"]


def one_of(key, days, returns, weight=1, since="2024-02-01"):
    return {"id": key, "weight": weight, "since": since, "days": np.array(days), "returns": np.array(returns, float), "text": ""}


def test_a_portfolio_by_hand():
    monday = 19723                                      # 1 January 2024
    days = [monday + 7 * week + day for week in range(10) for day in range(5)]
    rise, fall = np.tile([0.01, -0.01], 25), np.tile([-0.01, 0.01], 25)
    a, b = one_of("a", days, rise, 2), one_of("b", days[5:] + [days[-1] + 3], [*fall[5:], 0.5], 1, "2024-02-05")
    found = lab.portfolio([a, b])
    assert list(found["curve"]["day"]) == [str(np.datetime64(day, "D")) for day in days[5:]]   # the days they share
    whole = 2 * rise[5:] + fall[5:]
    assert found["curve"]["net"] == pytest.approx(10_000 * np.cumprod(1 + whole))
    assert found["curve"]["parts"]["a"] == pytest.approx(10_000 * np.cumprod(1 + 2 * rise[5:]))
    assert found["stats"]["growth"] == pytest.approx(np.prod(1 + whole) - 1) and found["stats"]["days"] == 45
    assert found["stats"]["max_drawdown"] == pytest.approx(max(found["curve"]["drawdown"]))
    assert found["correlation"][0, 1] == pytest.approx(-1) and found["alike"] == []
    assert found["since"] == "2024-02-05" and found["check"] is None       # 25 days from then on are too few
    assert [year["year"] for year in found["months"]["years"]] == [2024]
    twice = lab.portfolio([a, one_of("c", days, rise * 3)])
    assert twice["alike"][0][:2] == ["c", "a"] and not {"text", "days", "returns"} & set(twice["entries"][0])


def test_a_portfolio_that_is_none():
    assert lab.portfolio([])["stats"] is None and "weight" in lab.portfolio([])["note"]
    apart = lab.portfolio([one_of("a", range(19723, 19800), np.ones(77)), one_of("b", range(19790, 19900), np.ones(110))])
    assert apart["stats"] is None and "only 10 days in common" in apart["note"] and len(apart["entries"]) == 2


# ---------- what later backtests know ----------

def test_searching_counts_against_the_result():
    mine = np.arange(500), np.random.default_rng(0).normal(1e-3, 1e-2, 500)
    values = [metrics.deflated_sharpe(mine, [], n) for n in (0, 10, 1000)]
    assert [one["attempts"] for one in values] == [1, 11, 1001] == [one["effective"] for one in values]
    assert values[0]["value"] > values[1]["value"] > values[2]["value"] and "1,001 versions" in values[2]["note"]
    assert values[2]["luck_sharpe"] > values[1]["luck_sharpe"] > values[0]["luck_sharpe"] == 0


# ---------- the instruments ----------

@pytest.mark.parametrize("symbol, price, digits", [
    ("EURUSD", 1.1, 5), ("GBPUSD", 1.27, 5), ("USDJPY", 150, 3), ("USDCHF", 0.88, 5), ("USDCAD", 1.37, 5), ("AUDUSD", 0.65, 5),
    ("NZDUSD", 0.6, 5), ("EURGBP", 0.85, 5), ("EURJPY", 163, 3), ("GBPJPY", 191, 3), ("XAUUSD", 2400, 2)])
def test_every_instrument_can_be_loaded_and_traded(symbol, price, digits):
    """Gold also rests for an hour every day and opens an hour later on Sunday; the clock is found all the same."""
    columns = {name: list(values) for name, values in FILE["columns"].items()}
    for name in ("open", "high", "low", "close"):
        columns[name] = (np.array(columns[name]) / 1.1 * price).round(digits).tolist()
    if symbol == "XAUUSD":
        rest = pd.to_datetime(columns["time"], unit="s", utc=True).tz_convert("America/New_York").hour == 17
        columns = {name: [x for x, gone in zip(values, rest) if not gone] for name, values in columns.items()}
    known = load(columns, "x", symbol, None, "points")
    assert known.bars.symbol == symbol and (known.bars.time == known.bars.utc).all()
    costs = load_instruments(ROOT / "instruments.yaml")[symbol]
    costs.check(price)
    spread = next(q["message"] for q in known.quality if q["check"] == "spread")
    assert f"A pip is {costs.pip:g} here" in spread
    strategy = load_yaml(CROSS)
    run = simulate(known.bars, strategy.signals(known.bars, strategy.defaults), costs, Sizing(), start=strategy.warmup())
    assert len(run.trades) > 100 and all(t.commission < 0.2 * t.risk for t in run.trades)
