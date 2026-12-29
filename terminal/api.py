"""Everything under /api/ except the live forecast: price files, strategies, the job in the background, the research log and
paper trading.

Knows nothing about web servers: server.py hands over method, path, and query or body, and sends the reply."""
import hashlib, math, platform, re, secrets, threading, time, traceback
from dataclasses import asdict, replace
from functools import partial
from pathlib import Path

import numpy as np
import pandas as pd
import torch

from terminal import paper, research, validate
from terminal.data import future_times, load, resample
from terminal.engine import Costs, Sizing
from terminal.metrics import MIN_TRADES
from terminal.signals import WIDER, Kronos, KronosSettings, fingerprint
from terminal.store import Store, about
from terminal.strategy import COSTS, RISK, check_lookahead, load_folder, load_instruments, load_yaml

ROOT = Path(__file__).resolve().parent.parent
LIMITS = {**COSTS, "spread_factor": (0, 10), "risk": RISK[:2], "vol_target": (0.01, 1), "max_leverage": (1, 500),
          "equity": (100, 1e9), "written": (0, 1e11)}
CALLED = {"funding_long": "The overnight cost of a long", "funding_short": "The overnight cost of a short",
          "vol_target": "The wanted volatility", "max_leverage": "The largest leverage", "equity": "The account at the start"}
CHOICES = {"kind": ("risk", "volatility"), "file_spread": (True, False)}
SHOWN = "name", "text", "params", "defaults", "uses_kronos"
HORIZONS = 1, 3, 6, 12, 24, 48                          # bars ahead at which Kronos is judged


class Refused(ValueError):
    """A request that cannot be served, with the HTTP status that says why."""

    def __init__(self, message, status=400, field=None):
        super().__init__(message)
        self.status, self.field = status, field


class Cancelled(Exception):
    pass


class Job:
    """The run in the background as the page sees it."""

    def __init__(self, kind):
        self.id, self.kind, self.state, self.stop = secrets.token_hex(6), kind, "running", threading.Event()
        self.stage, self.done, self.total, self.began = "Starting", 0, 0, time.monotonic()
        self.error = self.problems = self.run = None

    def progress(self, stage, done, total):
        if self.stop.is_set():
            raise Cancelled
        if stage != self.stage:
            self.stage, self.began = stage, time.monotonic()
        self.done, self.total = done, total

    def view(self):
        spent = time.monotonic() - self.began
        left = spent / self.done * (self.total - self.done) if self.state == "running" and self.done and spent > 1 else None
        shown = {k: getattr(self, k) for k in ("id", "kind", "state", "stage", "done", "total", "error", "problems", "run")}
        return {**shown, "seconds_left": left}


def clean(value):
    """The same value as plain JSON: numpy becomes Python, NaN and infinity become null."""
    if isinstance(value, dict):
        return {str(k): clean(v) for k, v in value.items()}
    if isinstance(value, np.ndarray | np.generic):
        value = value.tolist()
    if isinstance(value, list | tuple):
        return [clean(v) for v in value]
    return None if isinstance(value, float) and not math.isfinite(value) else value


def code_version():
    """Another one whenever a file that can influence a result is another one."""
    digest = hashlib.sha256()
    for file in (ROOT / "fast_kronos.py", *sorted((ROOT / "terminal").glob("*.py"))):
        digest.update(file.read_bytes())
    return digest.hexdigest()[:12]


def section(body, name):
    """The part of a request with this name, {} if it was left out."""
    part = body.get(name) or {}
    if not isinstance(part, dict):
        raise Refused(f"{name!r} must hold names and values.", field=name)
    return part


def number(name, value):
    low, high = LIMITS[name]
    if isinstance(value, bool) or not isinstance(value, int | float) or not low <= value <= high:
        called, shown = CALLED.get(name, name.replace("_", " ").capitalize()), "{:.0%}" if name == "vol_target" else "{:,.10g}"
        raise Refused(f"{called} must be a number from {shown.format(low)} to {shown.format(high)}.", field=name)
    return float(value)


def settings(default, given):
    """`default` (Costs, Sizing or KronosSettings) with the values of a request; what it leaves out stays as it is."""
    for name, value in given.items():
        if name not in asdict(default):
            raise Refused(f"There is no setting {name!r} here.")
        if value not in CHOICES.get(name, (value,)):
            raise Refused(f"{name!r} must be one of {', '.join(map(str, CHOICES[name]))}.", field=name)
    return replace(default, **{name: number(name, value) if name in LIMITS else value for name, value in given.items()})


def at_step(bars, step):
    """The bars at another timeframe, in seconds; nothing given takes them as they are."""
    if step in (None, "", bars.step):
        return bars
    if not str(step).isdecimal():
        raise Refused("`step` is a number of seconds, for example 1800.")
    return resample(bars, int(step))


class Api:
    def __init__(self, model, lock, root=ROOT, now=time.time):
        """`model` is (model, tokenizer), `lock` the one the live forecaster holds while it uses them, `now` the clock."""
        self.model, self.lock, self.root, self.code = model, lock, Path(root), code_version()
        self.store = Store(self.root / "runs" / "terminal.db")
        self.job, self.guard, self.paper_guard, self.now = None, threading.Lock(), threading.Lock(), now
        self.routes = [
            ("GET", "/api/setup", self.setup), ("POST", "/api/datasets", self.add_dataset),
            ("GET", r"/api/datasets/(\w+)/bars", self.bars), ("GET", r"/api/datasets/(\w+)/accuracy", self.record),
            ("POST", "/api/check", self.check),
            ("POST", "/api/jobs", self.start), ("GET", r"/api/jobs/(\w+)", self.watch),
            ("POST", r"/api/jobs/(\w+)/cancel", self.cancel), ("GET", "/api/runs", self.runs),
            ("GET", r"/api/runs/(\w+)", self.run), ("GET", r"/api/runs/(\w+)/forecast/(\d+)", self.replay),
            ("POST", "/api/compare", self.compare), ("GET", "/api/paper", self.papers), ("POST", "/api/paper", self.press),
        ]

    def handle(self, method, path, given):
        """(status, reply) for one request. `given` is the JSON body of a POST or the query of a GET."""
        for verb, pattern, action in self.routes:
            if verb == method and (match := re.fullmatch(pattern, path)):
                try:
                    return 200, clean(action(given, *match.groups()))
                except ValueError as e:
                    more = {k: getattr(e, k) for k in ("field", "choices", "problems", "quality") if getattr(e, k, None)}
                    return getattr(e, "status", 400), clean({"error": str(e), **more})
        return 404, {"error": "There is nothing at this address."}

    # ---- price files and strategies

    def setup(self, _):
        strategies = [{"file": e["file"], "error": e["error"]} if "error" in e else
                      {"file": e["file"], **{k: getattr(e["strategy"], k) for k in SHOWN}} for e in self.folder()]
        return {"strategies": strategies, "instruments": {name: asdict(costs) for name, costs in self.instruments().items()},
                "datasets": self.store.datasets(), "job": self.job.id if self.job and self.job.state == "running" else None}

    def folder(self):
        return load_folder(self.root / "strategies")

    def instruments(self):
        return load_instruments(self.root / "instruments.yaml")

    def add_dataset(self, body):
        """Stores a price file and hands it to paper trading. `written` is when it was saved, in seconds: a bar that was still
        forming then is left out."""
        written = None if body.get("written") is None else number("written", body["written"])
        dataset = load(section(body, "columns"), str(body.get("name") or "")[:200], str(body.get("symbol") or "")[:20],
                       body.get("clock"), body.get("spread_unit"), written)
        self.store.save_dataset(dataset)
        self.feed(dataset)
        return about(dataset)

    def dataset(self, key):
        dataset = self.store.dataset(str(key or ""))
        if dataset is None:
            raise Refused("This price file is not stored any more. Load it again." if key else "Load a price file.", 404, "data")
        return dataset

    def bars(self, query, key):
        bars = at_step(self.dataset(key).bars, query.get("step"))
        return {name: getattr(bars, name) for name in ("time", "open", "high", "low", "close", "volume")}

    def strategy(self, asked):
        """A fresh strategy from {file} or {text}. Python only ever comes from the strategies folder, never from a request."""
        file, text = asked.get("file"), asked.get("text")
        if text and not str(file).endswith(".py"):
            return load_yaml(str(text), file or "Your strategy")
        for entry in self.folder():
            if entry["file"] == file:
                if "error" in entry:
                    raise Refused(entry["error"], field="strategy")
                return entry["strategy"]
        missing = f"{file} is not in the strategies folder." if file else "Choose a strategy, or write one."
        raise Refused(missing, field="strategy")

    def check(self, body):
        """Can this strategy be used, and how many forecasts would its first run take on this price file?"""
        strategy, wanted = self.strategy(section(body, "strategy")), {}
        if body.get("dataset") and strategy.uses_kronos:
            bars = at_step(self.dataset(body["dataset"]).bars, strategy.timeframe)
            wanted = validate.wanted(bars, strategy, strategy.grid())
        return {**{k: getattr(strategy, k) for k in SHOWN if k != "text"}, "horizons": strategy.horizons(),
                "forecasts": sum(int(where.sum()) for where in wanted.values()),
                "seconds": sum(where.sum() * strategy.kronos.seconds(h) for h, where in wanted.items())}

    # ---- the job in the background

    def start(self, body):
        kinds = {"study": self.plan_study, "holdout": self.plan_holdout, "accuracy": self.plan_accuracy}
        plan = kinds.get(str(body.get("kind")))
        if not plan:
            raise Refused(f"`kind` must be one of {', '.join(kinds)}.")
        with self.guard:
            if self.job and self.job.state == "running":
                raise Refused("A run is still going. Wait for it to finish or cancel it.", 409)
            work = plan(body)                           # whatever can be refused is refused before the page moves on
            job = self.job = Job(body["kind"])
        threading.Thread(target=self.work, args=(job, work), daemon=True).start()
        return {"id": job.id}

    def work(self, job, work):
        """Does the work and says how it ended. Whatever happens, a run that is over must not stay "running"."""
        try:
            job.run, state = work(job.progress), "done"
        except Cancelled:
            state = "cancelled"
        except ValueError as e:
            job.error, job.problems, state = str(e), getattr(e, "problems", None), "failed"
        except BaseException as e:
            traceback.print_exc()
            job.error, state = f"The run stopped because of an error in the program: {type(e).__name__}: {e}", "failed"
        job.state = state

    def watch(self, _, key):
        if not self.job or self.job.id != key:
            raise Refused("This run is not known any more. Look in the list of runs.", 404)
        return self.job.view()

    def cancel(self, _, key):
        self.watch(_, key)
        self.job.stop.set()
        return self.job.view()

    def plan_study(self, body):
        dataset, asked, instruments = self.dataset(body.get("dataset")), section(body, "strategy"), self.instruments()
        strategy = self.strategy(asked)
        if dataset.symbol not in instruments:
            raise Refused(f"{dataset.symbol} is not in instruments.yaml. Add it there with its costs.", field="symbol")
        costs = settings(instruments[dataset.symbol], section(body, "costs"))
        costs.check(float(np.median(dataset.bars.close)))
        sizing = settings(Sizing(risk=strategy.risk), section(body, "sizing"))
        kronos = settings(strategy.kronos, section(body, "kronos"))
        for h in strategy.horizons():
            kronos.check(h)
        spec = {"dataset": dataset.id, "step": strategy.timeframe or dataset.bars.step,
                "strategy": {"file": asked.get("file"), "name": strategy.name, "text": strategy.text},
                "costs": asdict(costs), "sizing": asdict(sizing), "kronos": asdict(kronos) if strategy.uses_kronos else None,
                "equity": number("equity", body.get("equity", 10_000)), "seed": 0, **self.versions(strategy.uses_kronos)}
        return partial(self.study, spec)

    def versions(self, uses_kronos):
        """What a result depends on besides its inputs."""
        return {"code": self.code, "model": fingerprint(self.model) if uses_kronos else None,
                "versions": {"python": platform.python_version(), "numpy": np.__version__, "pandas": pd.__version__,
                             "torch": torch.__version__}}

    def tools(self, spec, progress, session=None):
        """What a run needs, made again from its spec alone, so that a repeat cannot differ from the original. For a paper
        session the bars that came in since are added."""
        strategy = self.strategy(spec["strategy"])
        if strategy.text != spec["strategy"]["text"]:
            raise Refused(f"{strategy.file} has changed since this run. Start a new run with the new version.", 409)
        bars, kronos = self.prices(spec, progress, session)
        return bars, strategy, Costs(**spec["costs"]), Sizing(**spec["sizing"]), kronos, self.store, spec["equity"]

    def prices(self, spec, progress, session=None):
        bars = at_step(self.dataset(spec["dataset"]).bars, spec["step"])
        if session:
            bars = paper.known(session, bars)
        return bars, spec["kronos"] and Kronos(bars, KronosSettings(**spec["kronos"]), self.store, self.model, self.lock,
                                               partial(progress, "Asking Kronos"))

    def study(self, spec, progress):
        tools = self.tools(spec, progress)
        bars, strategy, _, _, kronos, *_ = tools
        if strategy.path:
            progress("Checking that the strategy cannot see the future", 0, 1)
            check_lookahead(strategy, bars, strategy.defaults, kronos)
        return self.keep("study", spec, validate.study(*tools, progress, spec["seed"]))

    def plan_holdout(self, body):
        run = self.run(None, str(body.get("run")))
        if run["kind"] != "study":
            raise Refused("Only a backtest can be tried on the locked prices.")
        return partial(self.holdout, run)

    def holdout(self, run, progress):
        result = validate.open_holdout(*self.tools(run["spec"], progress), run, progress)
        spec = {**run["spec"], **self.versions(bool(run["spec"]["kronos"])), "study": run["id"]}
        return self.keep("holdout", spec, result)

    def plan_accuracy(self, body):
        """How good forecasts like the live ones would have been on a price file."""
        bars, asked = self.question(body.get("dataset"), body.get("step"))
        validate.judged(bars, self.store)
        return partial(self.accuracy, {**asked, **self.versions(True)})

    def question(self, key, step):
        """The bars and the spec of a test of Kronos, with the model, the settings and the range of the live forecaster."""
        dataset = self.dataset(key)
        bars = at_step(dataset.bars, step)
        return bars, {"dataset": dataset.id, "step": bars.step, "kronos": asdict(KronosSettings()),
                      "horizons": list(HORIZONS), "wider": list(WIDER), "model": fingerprint(self.model)}

    def record(self, query, key):
        """The last test of Kronos on a price file. One of another model or with other settings does not count."""
        _, asked = self.question(key, query.get("step"))
        for run in self.store.runs():
            if run["kind"] == "accuracy" and run["summary"]["dataset"] == key:
                found = self.run(None, run["id"])
                if asked.items() <= found["spec"].items():
                    return {"run": found}
        return {"run": None}

    def accuracy(self, spec, progress):
        (bars, kronos), dataset = self.prices(spec, progress), self.dataset(spec["dataset"])
        first, end = validate.judged(bars, self.store)
        result = research.accuracy(bars, kronos, spec["horizons"], first, end, progress)
        summary = {"name": "Kronos", "symbol": bars.symbol, "step": bars.step, "verdict": result["verdict"]["word"],
                   "until": int(bars.utc[end - 1]) + bars.step, "dataset": dataset.id, "forecasts": result["forecasts"]}
        return self.store.save_run("accuracy", spec, summary, clean({**result, "data": about(dataset)}))

    def keep(self, kind, spec, result):
        """Puts a finished backtest into the research log and returns its id."""
        net, daily, dataset = result["figures"]["net"], result.pop("daily", None), self.dataset(spec["dataset"])
        summary = {"name": spec["strategy"]["name"], "symbol": dataset.symbol, "step": spec["step"],
                   "verdict": result["verdict"]["word"], "until": result.pop("until", 0),
                   **{k: net[k] for k in ("trades", "expectancy_r", "growth", "max_drawdown")}}
        return self.store.save_run(kind, spec, clean(summary), clean({**result, "data": about(dataset)}), daily)

    # ---- the research log

    def runs(self, _):
        """The backtests, newest first. A test of Kronos belongs to its price file, see `record`."""
        return [{**{k: r[k] for k in ("id", "created", "kind")}, **r["summary"]} for r in self.store.runs()
                if r["kind"] != "accuracy"]

    def run(self, _, key):
        """A run as it was stored, except that its locked prices may have been opened since."""
        run = self.store.run(key)
        if run is None:
            raise Refused("There is no such run.", 404)
        result = run["result"]
        if result.get("holdout", {}).get("state") == "locked":
            lock = self.store.holdout(result["data"]["symbol"])
            if lock and lock["run"]:
                result["holdout"] |= {"state": "seen", "run": lock["run"]}
                note = validate.TRIED if key in lock["runs"] else validate.SEEN
                for said, words in (result["holdout"], "note"), (result["verdict"]["reasons"][-1], "text"):
                    said[words] = said[words].replace(validate.KEPT, note)
        return {**result, **{k: run[k] for k in ("id", "created", "kind", "spec")}}

    def replay(self, _, key, n):
        """What Kronos said when it decided trade `n`, read back from the store and never worked out again."""
        run = self.run(None, key)
        trade = next((t for t in run.get("trades", []) if t["n"] == int(n)), None)
        closes = self.store.get(trade["forecast"]) if trade and trade["forecast"] else None
        if closes is None:
            raise Refused("There is no stored forecast for this trade.", 404)
        bars = at_step(self.dataset(run["spec"]["dataset"]).bars, run["spec"]["step"])
        past = bars.time[:np.searchsorted(bars.time, trade["signal"], side="right")]
        low, mid, high = np.percentile(closes, [10, 50, 90], axis=0)
        return {"signal": trade["signal"], "times": future_times(past.tolist(), closes.shape[1], bars.step),
                "low": low, "mid": mid, "high": high, "paths": closes}

    def compare(self, body):
        keys = body.get("runs")
        if not isinstance(keys, list) or not 2 <= len(set(map(str, keys))) == len(keys) <= 6:
            raise Refused("Choose two to six different runs.")
        runs = [self.run(None, str(key)) for key in keys]
        if any(run["kind"] == "accuracy" for run in runs):
            raise Refused("Only backtests can be compared.")
        return {"runs": keys, **research.compare(runs)}

    # ---- paper trading

    def papers(self, _):
        """Every session as it stood after the last price file, the newest first."""
        return [self.view(session) for session in self.store.papers()]

    def view(self, session):
        run, result = self.run(None, session["id"]), session["result"]
        state = "stopped" if session["periods"][-1]["to"] else "error" if session["error"] else result["state"]
        return {**result, "run": run["id"], "name": run["strategy"]["name"], "symbol": run["data"]["symbol"],
                "step": run["spec"]["step"], "limits": run["monte_carlo"]["year_drawdown_r"], "state": state,
                "error": session["error"], "age": self.now() - result["ended"], "log": paper.history(session)}

    def press(self, body):
        """Start or Stop. It counts from the moment it was pressed, even if a price file is still being read then."""
        now, action, key = math.ceil(self.now()), body.get("action"), body.get("run")
        if action not in ("start", "stop"):
            raise Refused("`action` must be start or stop.")
        with self.paper_guard:
            if action == "start":
                self.begin(str(key), now)
            else:                                       # without a run it stops every session
                sessions = [session for session in self.store.papers() if key in (None, session["id"])]
                if key is not None and not sessions:
                    raise Refused("This backtest is not being traded on paper, so there is nothing to stop.", 404)
                for session in sessions:
                    if not session["periods"][-1]["to"]:
                        self.follow(paper.stop(session, now))
            return self.papers(None)

    def begin(self, key, now):
        run, session = self.run(None, key), self.store.paper(key)
        if run["kind"] != "study":
            raise Refused("Only a backtest can be traded on paper.")
        if not run["monte_carlo"]:
            raise Refused(f"Paper trading needs a backtest with at least {MIN_TRADES} trades, to know how far the strategy falls "
                          f"in a normal year. This one has {run['figures']['net']['trades']}.")
        if run["strategy"]["used"] is None:
            raise Refused("No setting had made money before the newest prices of this backtest, so there is nothing to trade.")
        if session and self.view(session)["state"] not in ("limit", "stopped"):
            raise Refused("This backtest is already being traded on paper.", 409)
        new = {"id": key, "periods": [], "files": [], "result": None}
        session = self.trade_on(paper.start(session or new, now))
        if session["result"]["ended"] > now:
            raise Refused("The prices of this backtest end later than now. Check the clock of this computer.")
        self.store.save_paper(session)

    def feed(self, dataset):
        """Hands a price file to the sessions of its pair and timeframe. One that was stopped only waits for the price that
        closes what was open."""
        now = math.ceil(self.now())
        with self.paper_guard:
            for session in self.store.papers():
                run, stopped = self.run(None, session["id"]), session["periods"][-1]["to"]
                if (run["data"]["symbol"], run["data"]["step"]) != (dataset.symbol, dataset.bars.step):
                    continue
                step = run["spec"]["step"]
                known = paper.known(session, at_step(self.dataset(run["spec"]["dataset"]).bars, step))
                if not stopped or known.utc[-1] < stopped:
                    self.follow(paper.take(session, known, at_step(dataset.bars, step), dataset.name, now))

    def follow(self, session):
        """Trades a session on and keeps it. If that is not possible it says why, and what it had done stays. Whatever fails, the
        price file or the Stop that led here still counts."""
        try:
            session = self.trade_on(session)
        except ValueError as e:
            session = {**session, "error": str(e)}
        except Exception as e:
            traceback.print_exc()
            session = {**session, "error": f"{type(e).__name__}: {e}. The next price file tries again."}
        self.store.save_paper(session)

    def trade_on(self, session):
        """The session with everything it has done by now, traded again from its start."""
        run = self.run(None, session["id"])
        spec, done = run["spec"], session["result"]
        if spec["kronos"] and spec["model"] != fingerprint(self.model):
            raise Refused("Kronos has changed since this run. Start a new run with the new version.", 409)
        bars, strategy, costs, sizing, kronos, _, equity = self.tools(spec, lambda *_: None, session)
        result = clean(paper.replay(session, bars, strategy, kronos, costs, sizing, equity, run["strategy"]["used"],
                                    run["monte_carlo"]["year_drawdown_r"]))
        if done and not paper.kept(done["trades"], result["trades"]):
            raise Refused("The program now gets other results for trades that were already recorded. They stay as they were, but "
                          "this session cannot go on. Start one from a new backtest.", 409)
        return {**session, "result": result, "error": None}
