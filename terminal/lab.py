"""The lab: many settings, many candidates, many markets, and what they are worth together.

Searching is trying. So the lab chooses by the older 70% of the prices it may see (`train`) and reports what the rest say
(`check`). It never reads the locked prices. Where none are locked yet it stops before the ones that would be. How many candidates
it tried is stored with every job, and the Deflated Sharpe Ratio of each later backtest on these dates counts them.
"""
import time
from collections import Counter
from dataclasses import replace
from functools import partial
from math import sqrt

import numpy as np
import pandas as pd

from terminal import blocks, data, metrics, research, validate
from terminal.engine import simulate
from terminal.metrics import MIN_SIDE, MIN_TRADES, YEAR
from terminal.strategy import load_yaml

STATS = {"trades": "trades", "win_rate": "share of wins", "expectancy_r": "average R", "profit_factor": "profit factor",
         "total_r": "sum of R", "money": "money", "growth": "growth", "max_drawdown": "deepest fall", "sharpe": "Sharpe Ratio",
         "per_year": "trades a year", "smooth": "smoothness"}
PARTS = {"train": "older", "check": "newer"}            # a stretch and what the page calls its prices
CHANGES = "prices", "spread", "slippage", "params", "start", "skip_entries", "skip_exits", "close_early"
SHARE, TOP, SAME, TOGETHER = 0.7, 20, 0.95, 0.7         # correlations: the same strategy twice; two that fall together
SHAKE, MISSED, LATEST = 0.1, 0.1, 0.2                   # how much bar moves differ; signals missed; the latest start, as a share
IDLE = 1000                                             # repeats in a row after which a template has nothing new
START = 10_000.0                                        # the account of a portfolio


class Cancelled(Exception):
    """The person stopped the job. `run` is the id of what it had found by then, if that was kept."""

    def __init__(self, run=None):
        super().__init__(run)
        self.run = run


def remembered_only(_, done, total):
    """In the place of the progress of new forecasts: the lab uses those that are stored and never starts a long wait."""
    raise ValueError(f"This needs at least {total:,} forecasts that Kronos has not made yet. Run a backtest of this strategy "
                     "with these settings first: it asks Kronos once, and the answers are kept.")


# ---------- one strategy on the prices the lab may see ----------

class Market:
    """The prices of one file that the lab may see, and what trading them costs. `cut` is the bar where the newer 30% begin."""

    def __init__(self, bars, store, costs, sizing, equity, kronos=None):
        costs.check(float(np.median(bars.close)))
        lock = store.holdout(bars.symbol)
        held = validate.locked_part(bars, lock) if lock else validate.to_lock(bars, 0, store)[0]
        self.bars, self.kronos = validate.up_to(held[0] if held else len(bars), bars, kronos)
        self.costs, self.sizing, self.equity = costs, sizing, equity
        self.days, end = data.trading_days(self.bars.utc), len(self.bars)
        self.begin = int(np.searchsorted(self.bars.utc, validate.CLEAN)) if kronos else 0
        near = min(self.begin + int((end - self.begin) * SHARE), end - 1)
        self.cut = int(np.searchsorted(self.days, self.days[near]))             # a trading day belongs to one stretch only
        self.until = int(self.bars.utc[-1]) + self.bars.step

    def first(self, strategy):
        """The first bar that counts for a strategy, whichever of its settings is used."""
        first = max(strategy.warmup(), self.begin)
        if not first + 2 <= self.cut <= len(self.bars) - 2:
            raise ValueError(f"The prices that are not locked are too few: {len(self.bars):,} bars, and the first signal can "
                             f"come after {first:,}. Load a longer history or use shorter periods.")
        return first

    def stretches(self):
        times = self.bars.time
        return {"train": times[[self.begin, self.cut - 1]].tolist(), "check": times[[self.cut, -1]].tolist()}

    def signals(self, strategy, params):
        return strategy.signals(self.bars, params, self.kronos)

    def trade(self, signals, start, end):
        return simulate(self.bars, signals, self.costs, self.sizing, self.equity, start, end)

    def trial(self, signals, start, end):
        """The figures of some signals on one stretch."""
        return self.figures(self.trade(signals, start, end))

    def halves(self, strategy, params):
        signals = self.signals(strategy, params)
        return {"train": self.trial(signals, self.first(strategy), self.cut),
                "check": self.trial(signals, self.cut, len(self.bars))}

    def figures(self, run):
        return figures(run, self.days[run.start:run.start + len(run.equity)])

    def daily(self, run):
        """(days, returns) of a run."""
        days, closes = metrics.day_ends(self.days[run.start:run.start + len(run.equity)], run.equity)
        return days, metrics.changes(self.equity, closes)


def figures(run, days):
    """The STATS of a run of the engine: those of a backtest without the slow ones, None where too little stands behind them."""
    r, years = np.array([t.r for t in run.trades]), float(days[-1] - days[0] + 1) / YEAR
    won, lost, closes = r[r > 0], r[r < 0], np.r_[run.equity[0], metrics.day_ends(days, run.equity)[1]]
    enough, account = len(r) >= MIN_TRADES and min(len(won), len(lost)) >= MIN_SIDE, metrics.of_account(days, run.equity, years)
    found = {**account, "trades": len(r), "total_r": float(r.sum()), "per_year": len(r) / years, "smooth": straight(closes),
             **dict.fromkeys(("win_rate", "expectancy_r", "profit_factor"))}
    if enough:
        found |= {"win_rate": len(won) / len(r), "expectancy_r": float(r.mean()), "profit_factor": float(won.sum() / -lost.sum())}
    return {name: None if isinstance(found[name], str) else found[name] for name in STATS}


def straight(values):
    """How well a straight line describes the values: R², 1 is perfect. None if they never move."""
    if len(values) < 3 or values.min() == values.max():
        return None
    return float(np.corrcoef(np.arange(len(values)), values)[0, 1] ** 2)


def score(run):
    """The average R in standard errors, by which a backtest chooses its settings too."""
    r = np.array([t.r for t in run.trades])
    return float(r.mean() / r.std(ddof=1) * sqrt(len(r))) if len(r) >= MIN_TRADES and r.std() > 0 else -np.inf


def fails(stats, wanted, part):
    """Which figure of a stretch keeps a candidate out, "" if none does. A figure that is not known fulfils nothing."""
    for name, limits in wanted.items():
        value = stats[name]
        if value is None or not limits.get("least", -np.inf) <= value <= limits.get("most", np.inf):
            return f"{STATS[name]} on the {PARTS[part]} prices"
    return ""


def attempt(market, text, criteria):
    """(reason, None) if the strategy in a text does not meet the criteria, or ("", what the collection keeps of it). The cheapest
    questions come first: most candidates end there."""
    strategy = load_yaml(text)
    first, signals = market.first(strategy), market.signals(strategy, strategy.defaults)
    if signals.plan is None and np.count_nonzero((signals.long | signals.short)[first:market.cut]) < MIN_TRADES:
        return f"fewer than {MIN_TRADES} trades on the older prices", None      # with a plan one signal may open several
    old = market.trade(signals, first, market.cut)
    if len(old.trades) < MIN_TRADES:
        return f"fewer than {MIN_TRADES} trades on the older prices", None
    train = market.figures(old)
    if why := fails(train, criteria.get("train", {}), "train"):
        return why, None
    new = market.trade(signals, market.cut, len(market.bars))
    check = market.figures(new)
    if why := fails(check, criteria.get("check", {}), "check"):
        return why, None
    return "", kept(market, strategy, old, new, train, check)


def kept(market, strategy, old, new, train, check):
    """A strategy as the collection keeps it. `since` is the first day of the newer prices."""
    (days, returns), (later, more) = market.daily(old), market.daily(new)
    return {"name": strategy.name, "text": strategy.text, "train": train, "check": check, "score": score(old), "older": len(days),
            "days": np.r_[days, later], "returns": np.r_[returns, more], "since": str(np.datetime64(int(later[0]), "D"))}


def entry(market, strategy):
    """The same for a strategy that a person puts in, whatever it did."""
    first, signals = market.first(strategy), market.signals(strategy, strategy.defaults)
    old, new = market.trade(signals, first, market.cut), market.trade(signals, market.cut, len(market.bars))
    return kept(market, strategy, old, new, market.figures(old), market.figures(new))


# ---------- the optimizer ----------

def best_settings(market, strategy, progress):
    """[(score, settings)] of every set of settings with enough trades on the older prices, the best first."""
    grid, first = strategy.grid(), market.first(strategy)
    table = validate.train(market.bars, lambda params: market.signals(strategy, params), grid, first, [market.cut], market.costs,
                           market.sizing, progress)
    scores = table["score"][:, 0]
    return [(float(scores[i]), grid[i]) for i in np.argsort(-scores, kind="stable") if np.isfinite(scores[i])]


def tune(market, strategy, progress):
    """Every setting on the older prices, and what the best of them did on the newer ones, which did not choose them."""
    best, tried = best_settings(market, strategy, progress), len(strategy.grid())
    row = lambda params: {"params": params, **market.halves(strategy, params)}
    top = []
    for i, (_, params) in enumerate(best[:TOP]):
        progress("Trading the best on the newer prices", i, min(len(best), TOP))
        top.append(row(params))
    if not top:
        note = f"No setting had {MIN_TRADES} trades on the older prices, so none can be compared."
    else:
        held = sum(one["check"]["total_r"] > 0 for one in top)
        note = (f"The best of {tried:,} settings on the older prices always looks good there. On the newer prices, which did not "
                f"choose them, {held} of the {len(top)} best made money. Every setting counts as a try in later backtests.")
    return {"stretches": market.stretches(), "original": row(strategy.defaults), "top": top, "tried": tried, "note": note}


# ---------- the generator ----------

def search(market, template, criteria, minutes, tries, keep, seed, progress):
    """(result, what to keep, stopped): random candidates, chosen by their criteria and ranked by the older prices. The same seed
    makes the same candidates in the same order; only `minutes` makes the end depend on the clock."""
    rng, began, seen, idle = np.random.default_rng([seed, 5]), time.monotonic(), set(), 0
    tried, passed, refused, pool, stopped = 0, 0, Counter(), [], False
    try:
        while tried < tries and idle < IDLE:
            spent = (time.monotonic() - began) / 60 / minutes
            if spent >= 1:
                break
            progress("Trying candidates", tried, max(tried + 1, min(tries, int(tried / spent))) if tried else tries)
            text = blocks.candidate(rng, template)
            if text in seen:
                idle += 1
                continue
            seen.add(text)
            idle, tried = 0, tried + 1
            why, one = attempt(market, text, criteria)
            if why:
                refused[why] += 1
                continue
            passed += 1
            pool.append(one)
            if len(pool) >= 2 * keep + 100:             # so that a long search does not fill the memory
                pool = unlike(pool, keep, refused)
    except Cancelled:
        stopped = True
    chosen = unlike(pool, keep, refused)
    return {"tried": tried, "passed": passed, "refused": dict(refused.most_common()), "stretches": market.stretches(),
            "luck": luck(market, tried, chosen, criteria.get("check"))}, chosen, stopped


def unlike(pool, keep, refused):
    """The best of the pool on the older prices, without those that trade nearly the same days as a better one."""
    out, olds = [], []
    for one in sorted(pool, key=lambda one: -one["score"]):
        if len(out) == keep:
            break
        old = one["returns"][:one["older"]]             # all end on the same day, some begin later
        if any(np.corrcoef(old[-n:], other[-n:])[0, 1] > SAME for other in olds if (n := min(len(old), len(other)))):
            refused["trades the same days as a better one"] += 1
        else:
            out.append(one)
            olds.append(old)
    return out


def luck(market, tried, chosen, checked):
    """What the best of as many useless candidates would have shown, in words. Half the time it shows more than the usual best, so
    the best one kept is measured against what luck passes only once in twenty searches."""
    days = market.days[market.begin:market.cut]
    number, years = max(2, len(np.unique(days[(days + 3) % 7 < 5]))), float(days[-1] - days[0] + 1) / YEAR
    yearly = sqrt(number / (number - 1) / years)
    usual, rare = (yearly * x for x in (metrics.best_by_luck(tried), metrics.NORMAL.inv_cdf(0.95 ** (1 / max(tried, 1)))))
    said = (f"{tried:,} candidates were tried. The best of {tried:,} useless ones would show a Sharpe Ratio of about "
            f"{usual:.1f} on the older prices, and rarely more than {rare:.1f}.")
    if not chosen:
        return said + " None met the criteria."
    best = max((one["train"]["sharpe"] for one in chosen if one["train"]["sharpe"] is not None), default=None)
    if best is not None:
        said += f" The best one kept shows {best:.1f}" + (
            ": luck alone can explain that." if best <= rare else
            ", more than luck usually gives. Only a backtest can confirm it.")
    if checked:
        return said + " The newer prices were part of the choice, so they confirm nothing."
    held = sum(one["check"]["total_r"] > 0 for one in chosen)
    return said + f" On the newer prices, which did not choose them, {held} of {len(chosen)} made money."


# ---------- a slightly different market ----------

def noise(market, strategy, params, changes, times, seed, progress):
    """The same strategy in many slightly different markets. It says how much the result hangs on details that nobody can rely on,
    and nothing about whether the strategy was found by luck."""
    first, end, signals = market.first(strategy), len(market.bars), market.signals(strategy, params)
    run = market.trade(signals, first, end)
    original, day = market.figures(run), metrics.day_ends(market.days[first:], run.equity)[0]
    held = np.mean([max(1, t.exit_bar - t.entry_bar) for t in run.trades]) if run.trades else np.inf
    accounts, found = [], []
    for k in range(times):
        progress("Trading other versions of the market", k, times)
        varied = vary(market, strategy, params, signals, changes, held, np.random.default_rng([seed, 6, k]))
        accounts.append(np.r_[np.full(varied.start - first, market.equity), varied.equity])
        found.append(market.figures(varied))
    ends = np.array([metrics.day_ends(market.days[first:], account)[1] for account in accounts])
    low, mid, high = np.percentile(ends, [5, 50, 95], axis=0)
    known = {name: [one[name] for one in found if one[name] is not None] for name in STATS}
    profitable = float(np.mean([one["money"] > 0 for one in found]))
    return {"original": original, "changes": changes, "times": times, "profitable": profitable,
            "bands": {"day": day.astype("datetime64[D]").astype(str), "low": low, "mid": mid, "high": high,
                      "original": metrics.day_ends(market.days[first:], run.equity)[1]},
            "spread": {name: np.percentile(values, [5, 50, 95]) if values else [None] * 3 for name, values in known.items()},
            "verdict": steady(original, profitable, times)}


def vary(market, strategy, params, signals, changes, held, rng):
    """One other version: the engine's result with each of the wanted changes made at random."""
    first, end = market.first(strategy), len(market.bars)
    bars, costs, start = market.bars, market.costs, first
    if changes["prices"]:
        bars = shaken(bars, rng)
    if changes["params"]:
        params = moved(strategy, params, rng)
    if changes["prices"] or changes["params"]:
        signals = strategy.signals(bars, params, market.kronos)
    if changes["spread"]:                               # up to twice as wide; it is never better than what was entered
        costs = replace(costs, spread_factor=costs.spread_factor * (1 + rng.random()))
    if changes["slippage"]:                             # up to half a spread more at every fill
        costs = replace(costs, slippage=costs.slippage + costs.spread / 2 * rng.random())
    if changes["start"]:
        start += int((end - first) * LATEST * rng.random())
    missed = lambda chance: rng.random(end) < chance
    if changes["skip_entries"]:
        gone = missed(MISSED)
        signals = replace(signals, long=signals.long & ~gone, short=signals.short & ~gone)
    if changes["skip_exits"]:
        gone = missed(MISSED)
        signals = replace(signals, exit_long=signals.exit_long & ~gone, exit_short=signals.exit_short & ~gone)
    if changes["close_early"]:                          # about one trade in ten ends at some moment before its time
        more = missed(MISSED / held)
        signals = replace(signals, exit_long=signals.exit_long | more, exit_short=signals.exit_short | more)
    return simulate(bars, signals, costs, market.sizing, market.equity, start, end)


def shaken(bars, rng):
    """The same bars with every move a little larger or smaller. All prices of a bar are measured from the close before it and
    scaled alike, so the high stays above open and close and the low below them."""
    factor = np.maximum(rng.normal(1, SHAKE, len(bars)), 0.1)
    before = np.r_[bars.open[:1], bars.close[:-1]]
    move = lambda values: factor * np.log(values / before)
    close = np.cumsum(move(bars.close))
    base = np.r_[0, close[:-1]]
    price = lambda logs: bars.open[0] * np.exp(logs)
    return replace(bars, open=price(base + move(bars.open)), high=price(base + move(bars.high)), low=price(base + move(bars.low)),
                   close=price(close))


def moved(strategy, params, rng):
    """The settings, each up to 10% away. A setting that only takes whole numbers keeps to them, so small ones stay."""
    out = {}
    for name, value in params.items():
        if all(isinstance(v, int) for v in strategy.params[name]):
            most = abs(value) // 10
            out[name] = value + int(rng.integers(-most, most + 1))
        else:
            out[name] = value * float(rng.uniform(0.9, 1.1))
    return out


def steady(original, profitable, times):
    share = f"{profitable:.0%} of {times} versions of the market made money."
    if original["money"] <= 0:
        return {"word": "Lost money", "text": f"It lost money before anything was changed. {share}"}
    if profitable >= 0.95:
        return {"word": "Holds up", "text": f"{share} The result does not hang on small details. It can still be luck."}
    if profitable >= 0.8:
        return {"word": "Mostly holds up", "text": f"{share} Small details can cost it its profit."}
    return {"word": "Falls apart", "text": f"{share} The profit hangs on details that will be different next time."}


# ---------- other markets ----------

def markets(places, strategy, params, symbol, progress):
    """The same settings on other price files. `places` is [(about, open)]: `open()` gives the Market or raises ValueError with
    the reason why there is none."""
    rows = []
    for i, (about, open_market) in enumerate(places):
        progress("Trading the other markets", i, len(places))
        row = {"dataset": about, "stats": None, "curve": {"day": [], "net": []}}
        try:
            market = open_market()
            first = market.first(strategy)
            run = market.trade(market.signals(strategy, params), first, len(market.bars))
            curve = validate.curve(market.days[first:], run)
            row |= {"stats": market.figures(run), "curve": {name: curve[name] for name in ("day", "net")}}
        except ValueError as e:
            row["error"] = str(e)
        rows.append(row)
    return {"rows": rows, "verdict": elsewhere(rows, symbol)}


def elsewhere(rows, symbol):
    others = [row["stats"] for row in rows if row["stats"] and row["dataset"]["symbol"] != symbol]
    judged = [stats for stats in others if stats["trades"] >= MIN_TRADES]
    if not judged:
        return {"word": "Not known", "text": f"No other instrument had {MIN_TRADES} trades, so this says nothing yet."}
    won = sum(stats["money"] > 0 for stats in judged)
    text = f"It made money on {won} of {len(judged)} other instrument{'s' if len(judged) > 1 else ''} with the same settings. "
    if len(judged) < 3:
        return {"word": "Too few", "text": text + "It takes three to tell anything."}
    word = "Works elsewhere" if won >= 0.75 * len(judged) else "Mixed" if won >= 0.5 * len(judged) else "Only here"
    return {"word": word, "text": text + ("Pairs with a currency in common move together, so they are not independent witnesses."
                                          if word != "Only here" else "What works on one pair alone is often luck.")}


# ---------- one after the other ----------

def workflow(market, given, stages, keep, rank, progress, begun=None):
    """(result, what to keep, stopped). `given` are entries of the collection, `begun` is what `search` returned instead. Each
    stage lets some of them through. A job that is stopped keeps what passed the last finished stage."""
    rows, tried, stopped = [], 0, False
    if begun:
        found, given, stopped = begun
        tried = found["tried"]
        rows.append({"kind": "search", "in": tried, "out": len(given), "note": found["luck"]})
    try:
        for number, stage in enumerate(stages if not stopped else [], 1):
            through, reasons, said = [], Counter(), f"Stage {number} of {len(stages)}, {stage['kind']}"
            for i, one in enumerate(given):
                tell = partial(_tell, progress, said, i, len(given))
                tell()
                why, new, count = STAGES[stage["kind"]](market, one, stage, tell)
                tried += count
                if why:
                    reasons[why] += 1
                else:
                    through.append(new)
            note = ", ".join(f"{n} out: {why}" for why, n in reasons.most_common(3)) or "All got through."
            rows.append({"kind": stage["kind"], "in": len(given), "out": len(through), "note": note})
            given = through
    except Cancelled:
        stopped = True
    side = 1 if rank == "max_drawdown" else -1
    value = lambda one: np.inf if one["train"][rank] is None else side * one["train"][rank]
    return {"stages": rows, "tried": tried}, sorted(given, key=value)[:keep], stopped


def _tell(progress, said, done, total, *_):
    """Progress of a stage as a whole. What runs inside it reports too, so that a cancel is quick, but in steps of its own."""
    progress(said, done, total)


# Every stage: (why it is out or "", the strategy as it goes on, how many new settings were tried).

def again(market, one, stage, progress):
    why, new = attempt(market, one["text"], stage["criteria"])
    return why, new and {**one, **new}, 0


def tuned(market, one, stage, progress):
    strategy = load_yaml(one["text"])
    best = best_settings(market, strategy, progress)
    count = len(strategy.grid()) if len(strategy.grid()) > 1 else 0
    if not best or best[0][0] <= 0:
        return "no setting made money on the older prices", None, count
    if best[0][1] == strategy.defaults:
        return "", one, count
    why, new = attempt(market, blocks.with_defaults(one["text"], best[0][1]), {})
    name = f"{one['name'][:55]}, tuned to {'/'.join(map(str, best[0][1].values()))}"[:80]
    return why, new and {**new, "name": name, "source": "tuned"}, count


def walked(market, one, stage, progress):
    """Windows that are traded with settings chosen before them, as in a backtest."""
    strategy, bars, first = load_yaml(one["text"]), market.bars, market.first(load_yaml(one["text"]))
    _, cuts = validate.plan(bars, strategy, None, market.costs, market.sizing)
    if not cuts:
        return "too short for two test windows", None, 0
    grid, signals = strategy.grid(), lambda params: market.signals(strategy, params)
    table = validate.train(bars, signals, grid, first, cuts[:-1], market.costs, market.sizing, progress)
    chosen = [validate.choose(grid, strategy.defaults, column)[0] for column in table["score"].T]
    windows = [validate.Stretch(a, b, params, None if params is None else signals(params))
               for a, b, params in zip(cuts, cuts[1:], chosen)]
    r = np.array([t.r for t in validate.trade_through(bars, windows, market.costs, market.sizing, market.equity).trades])
    if len(r) < MIN_TRADES:
        return f"fewer than {MIN_TRADES} trades in the test windows", None, 0
    return "" if r.mean() > stage["least"] else f"{stage['least']:g} R a trade or less in the test windows", one, 0


def shaking(market, one, stage, progress):
    strategy = load_yaml(one["text"])
    found = noise(market, strategy, strategy.defaults, stage["changes"], stage["times"], 0, progress)
    return "" if found["profitable"] >= stage["least"] else (
        f"fewer than {stage['least']:.0%} of the changed markets made money"), one, 0


def travelling(market, one, stage, progress):
    strategy = load_yaml(one["text"])
    found = markets(stage["places"], strategy, strategy.defaults, market.bars.symbol, progress)
    won = [row["stats"] is not None and row["stats"]["money"] > 0 for row in found["rows"]]
    return "" if np.mean(won) >= stage["least"] else f"fewer than {stage['least']:.0%} of the other markets made money", one, 0


STAGES = {"validate": again, "tune": tuned, "walk": walked, "noise": shaking, "markets": travelling}


# ---------- the portfolio ----------

def portfolio(entries):
    """What the weighted entries of the collection did together. Each one trades alone with its own settings; the daily returns
    are multiplied by the weights and added, on the days that all of them have. Weights are not scaled: 1 is the risk an entry
    was tested with, so two of weight 1 risk twice as much as one."""
    shown = [{name: value for name, value in one.items() if name not in ("text", "days", "returns")} for one in entries]
    empty = {"entries": shown, "stats": None, "check": None, "since": None, "months": None, "correlation": [], "alike": [],
             "curve": {"day": [], "net": [], "drawdown": [], "parts": {}}, "note": "Give at least one strategy a weight."}
    if not entries:
        return empty
    table = pd.concat([pd.Series(one["returns"], one["days"]) for one in entries], axis=1, join="inner").sort_index()
    if len(table) < research.SHARED:
        return {**empty, "note": f"These strategies have only {len(table)} days in common. It takes {research.SHARED}."}
    days, parts = table.index.to_numpy(), table.to_numpy() * [one["weight"] for one in entries]
    keys, whole = [one["id"] for one in entries], parts.sum(axis=1)
    grow = lambda returns: START * np.cumprod(np.maximum(1 + np.nan_to_num(returns), 0), axis=0)
    net, since = grow(whole), max(one["since"] for one in entries)
    with np.errstate(invalid="ignore", divide="ignore"):                    # one that never moved has no correlation: NaN
        together = np.atleast_2d(np.corrcoef(table.to_numpy(), rowvar=False))
    alike = [[keys[i], keys[j], together[i, j]] for i in range(len(keys)) for j in range(i) if together[i, j] > TOGETHER]
    newer = days >= np.datetime64(since, "D").astype(int)
    return {**empty, "stats": of_days(days, whole), "since": since, "correlation": together, "alike": alike,
            "check": of_days(days[newer], whole[newer]) if newer.sum() >= research.SHARED else None,
            "months": {"years": research._months(START, days, net)},
            "curve": {"day": days.astype("datetime64[D]").astype(str), "net": net,
                      "drawdown": metrics.drawdowns(np.r_[START, net])[1:], "parts": dict(zip(keys, grow(parts).T))},
            "note": f"Prices before {since} chose these strategies, so only the days from then on can say anything about them, "
                    "and less if a workflow or a limit on the newer prices has used those too."}


def of_days(days, returns):
    """Figures of an account that is only known at the end of each day."""
    equity = START * np.cumprod(np.r_[1, np.maximum(1 + np.nan_to_num(returns), 0)])
    years = float(days[-1] - days[0] + 1) / YEAR
    found = metrics.of_account(np.r_[days[0], days], equity, years)
    found |= {"smooth": straight(equity), "years": years, "days": len(days)}
    return {name: None if isinstance(found[name], str) else found[name]
            for name in ("money", "growth", "max_drawdown", "sharpe", "sortino", "smooth", "years", "days")}
