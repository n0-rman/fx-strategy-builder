"""Is the edge real? Tunes a strategy on old prices, trades it on prices it has not seen, and asks how much of the result is luck.

Time only runs forwards here. The settings for a stretch are chosen on the prices before it, the heatmap stops where the first
unseen stretch begins, and the newest prices are cut off before anything is worked out: they stay locked until they are opened.
"""
from collections import Counter
from dataclasses import asdict
from itertools import pairwise
from math import ceil, sqrt
from typing import NamedTuple

import numpy as np
import pandas as pd

from terminal import data, manage, metrics, research
from terminal.engine import Result, Signals, Sizing, simulate
from terminal.metrics import MARGIN, MIN_SIDE, MIN_TRADES, NORMAL, YEAR
from terminal.strategy import check_lookahead

DAY = 86400
CLEAN = 1_719_792_000                                   # 1 July 2024 in UTC: Kronos was trained on prices up to June 2024
ENOUGH, BUSY = 100, 200                                 # trades a verdict needs; trades a year from which windows last 3 months
RANDOM_RUNS, RANDOM_DAYS, PICKS = 1000, 200, 5000
FUTURES, RUIN, RUIN_TRADES = 5000, 0.30, 500
LEVELS = 50, 75, 90, 95, 99                             # percentiles of the drawdown
OPENED = "Tried once, with the settings chosen before them. They cannot be used for a test again."
KEPT = "Kept back for one last test: open them once, when you have stopped changing the strategy. No figure uses them."
TRIED = "This run was tried on them once. The result is in the list of runs. They cannot be used for a test again."
SEEN = "Another run already looked at these prices, so they can no longer prove anything. Paper trading on newer ones can."
ELSEWHERE = "Not worked out for the last test. The run that it belongs to has it."


class Stretch(NamedTuple):
    """Bars from `start` up to `end` and the settings they are traded with. None as settings: the strategy stays out."""
    start: int
    end: int
    params: dict | None
    signals: Signals | None
    note: str = ""


def study(bars, strategy, costs, sizing, kronos, store, equity=10_000.0, progress=lambda *_: None, seed=0):
    """Everything about one strategy on one price file: the run result of docs/architecture.md without what only the caller knows
    (id, created, kind, spec, data). Two parts are extra and for the store: `daily` holds the unseen returns, to recognise later
    tries, and `until` is the end of the last bar that was used, so that nobody locks these prices as new later."""
    grid, first = strategy.grid(), strategy.warmup()
    clean = int(np.searchsorted(bars.utc, CLEAN)) if strategy.uses_kronos else 0
    lock = store.holdout(bars.symbol)
    held, looked = locked_part(bars, lock), lock and lock["run"]
    check_length(bars, first, clean, held)
    if not lock:
        held, looked = to_lock(bars, clean, store)
    seen, oracle = up_to(held[0] if held else len(bars), bars, kronos)
    ask(seen, strategy, oracle, grid, progress)
    months, cuts = plan(seen, strategy, oracle, costs, sizing)
    if not cuts and not lock:                           # too short to keep anything back, so nothing gets locked either
        held, (seen, oracle) = None, up_to(len(bars), bars, kronos)
        ask(seen, strategy, oracle, grid, progress)
    begin, cuts, basis = (first, cuts, "unseen") if cuts else (max(first, clean), [len(seen)], "all")
    signals = lambda params: None if params is None else strategy.signals(seen, params, oracle)

    table = train(seen, signals, grid, begin, cuts, costs, sizing, progress)
    if basis == "unseen":                               # the last column, everything before the locked prices, freezes `used`
        chosen = [choose(grid, strategy.defaults, column) for column in table["score"].T]
        used = chosen[-1][0]
        check_traded(strategy, seen, oracle, [params for params, _ in chosen], progress)
        stretches = [Stretch(a, b, params, signals(params), note) for (a, b), (params, note) in zip(pairwise(cuts), chosen)]
    else:
        used = strategy.defaults
        stretches = [Stretch(begin, len(seen), used, signals(used))]

    progress("Trading the test windows", 0, 1)
    run, result = trade(seen, strategy, oracle, stretches, costs, sizing, equity)
    net, why = result["figures"]["net"], result["why"]
    enough = net["trades"] >= MIN_TRADES
    if not enough:
        why |= dict.fromkeys(("random", "monte_carlo", "deflated"), f"Needs {MIN_TRADES} trades, so far {net['trades']}.")
    elif basis == "all":
        why["deflated"] = "Only a result on unseen prices can be corrected for the number of versions tried."
    result["daily"], result["deflated"], result["until"] = None, None, int(seen.utc[-1]) + seen.step
    if basis == "unseen":
        days, closes = metrics.daily(seen, run.start, run.equity)
        result["daily"] = days, metrics.changes(equity, closes)
        if enough:
            result["deflated"] = corrected(result["daily"], bars.symbol, store)
    result |= {
        "strategy": about(strategy, used), "basis": basis,
        "windows": windows(seen, stretches, run.trades, months, basis),
        "funnel": strategy.parts(seen, strategy.defaults, oracle),
        "heatmap": heatmap(strategy, grid, table, seen.time[[begin, cuts[0] - 1]].tolist()),
        "baselines": {"random": random_entries(seen, stretches, run.trades, costs, seed, progress) if enough else None,
                      "without_kronos": without_kronos(seen, strategy, stretches, costs, sizing, net["years"], seed),
                      "buy_hold": buy_and_hold(seen, run, costs, equity)},
        "monte_carlo": futures(run.trades, net["per_year"], seed, progress) if enough else None,
        "holdout": holdout(bars, held, lock, looked),
        "breakdowns": research.breakdowns(result["trades"], seed), "features": research.features(seen, result["trades"], oracle),
        "more": research.closer(seen, run, net),
    }
    if strategy.uses_kronos and not result["baselines"]["without_kronos"]:
        why["without_kronos"] = "The Kronos conditions of this strategy cannot be taken out."
    if enough and not result["monte_carlo"]:
        why["monte_carlo"] = f"Needs {MIN_TRADES} times with open trades, and a pause without one between them."
    if not result["heatmap"]:
        why["heatmap"] = "This strategy has no settings to vary."
    result["verdict"] = verdict(result, basis == "unseen" and lost_money(net, stretches, table))
    old = simulate(seen, signals(strategy.defaults), costs, sizing, start=first, end=clean).trades if clean > first + 1 else []
    result["warnings"] = warnings(result, sizing, len(old))
    if held and not lock:                               # only now, so that a cancelled run leaves nothing behind
        store.lock_holdout(bars.symbol, int(bars.utc[held[0]]), int(bars.utc[held[1] - 1]))
        if looked:
            store.open_holdout(bars.symbol, looked)
    return result


def open_holdout(bars, strategy, costs, sizing, kronos, store, equity, study, progress=lambda *_: None):
    """Trades the settings a study froze on the locked prices, once, and judges the study again. The result describes the locked
    prices alone; only its verdict and the Deflated Sharpe Ratio are about the study."""
    lock, used = store.holdout(bars.symbol), study["strategy"]["used"]
    held = locked_part(bars, lock)
    if study["basis"] != "unseen" or not held:
        raise ValueError("This run kept no prices back, so there is nothing to open.")
    if study["id"] in lock["runs"]:
        raise ValueError("This run has already been tried on the locked prices. Look for its result in the list of runs.")
    if used is None:
        raise ValueError("No setting had made money before the locked prices, so the strategy would stay out of them.")
    known, oracle = up_to(held[1], bars, kronos)
    ask(known, strategy, oracle, [used], progress)      # what the study asked is remembered, so only the locked prices are new
    stretch = Stretch(*held, used, strategy.signals(known, used, oracle))

    progress("Trading the locked prices", 0, 1)
    run, result = trade(known, strategy, oracle, [stretch], costs, sizing, equity)
    days = np.array(study["curve"]["day"], "datetime64[D]").astype(int)
    unseen = days, metrics.changes(equity, np.array(study["curve"]["net"], float))
    result |= {
        "strategy": about(strategy, used), "basis": "unseen",
        "windows": windows(known, [stretch], run.trades, None, "holdout"),
        "funnel": [], "heatmap": None, "monte_carlo": None,
        "baselines": {"random": None, "without_kronos": None, "buy_hold": buy_and_hold(known, run, costs, equity)},
        "deflated": study["deflated"] and corrected(unseen, bars.symbol, store),
        "holdout": holdout(bars, held, lock, lock["run"]), "breakdowns": research.breakdowns(result["trades"]),
        "features": research.features(known, result["trades"], oracle),
        "more": research.closer(known, run, result["figures"]["net"]),
    }
    result["why"] |= dict.fromkeys(("heatmap", "monte_carlo", "random", "without_kronos"), ELSEWHERE)
    if not result["deflated"]:
        result["why"]["deflated"] = study["why"].get("deflated", ELSEWHERE)
    if not lock["run"]:                                 # the first look; every later one is marked as seen before
        result["holdout"] |= {"state": "opened", "run": study["id"], "note": OPENED}
    result["verdict"] = verdict({**study, "deflated": result["deflated"]}, study["verdict"]["word"] == "Lost money", result)
    result["warnings"] = warnings(result, sizing, 0, MIN_TRADES)
    store.open_holdout(bars.symbol, study["id"])
    return result


def corrected(unseen, symbol, store):
    """The Deflated Sharpe Ratio of unseen (days, returns): corrected for the earlier studies on some of the same days, and for
    the candidates and settings the lab has tried on them."""
    period = symbol, int(unseen[0][0]), int(unseen[0][-1])
    return metrics.deflated_sharpe(unseen, store.attempts(*period), store.tried(*period))


# ---------- which bars are used for what ----------

def later(moment, months):
    """The same day of the month and time of day, some calendar months later."""
    return int((pd.Timestamp(moment, unit="s") + pd.DateOffset(months=months)).timestamp())


def judged(bars, store):
    """(start, end) of the bars Kronos can be judged on: newer than its training and not kept back for the last test."""
    clean, lock = int(np.searchsorted(bars.utc, CLEAN)), store.holdout(bars.symbol)
    if clean == len(bars):
        raise ValueError("Kronos learned from prices up to June 2024, and this file has none after that. Load newer prices.")
    held = locked_part(bars, lock) if lock else newest_fifth(bars, clean)
    return clean, held[0] if held else len(bars)


def locked_part(bars, lock):
    """(start, end) of the bars that are locked for this instrument, None if this file has none of them. A longer bar that begins
    before the locked prices and ends among them is one of them."""
    if not lock:
        return None
    start = int(np.searchsorted(bars.utc + bars.step, lock["first"], side="right"))
    end = int(np.searchsorted(bars.utc, lock["last"], side="right"))
    return (start, end) if start < end else None


def to_lock(bars, clean, store):
    """((start, end), run): the bars to lock for this instrument, and the run that has already shown them, None if they are
    untouched. Prices that a run on a short file or a test of Kronos has shown are left out, if a quarter remains without them."""
    start, end = newest_fifth(bars, clean)
    until, run = store.shown(bars.symbol)
    after = max(start, int(np.searchsorted(bars.utc, until)))
    return ((after, end), None) if end - after >= (end - start) / 4 else ((start, end), run)


def newest_fifth(bars, clean):
    """(start, end) of the bars to lock: the last fifth of the time the strategy can be judged on, at most six months."""
    begin, end = int(bars.utc[clean]), int(bars.utc[-1]) + bars.step
    return int(np.searchsorted(bars.utc, max(end - (end - begin) / 5, later(end, -6)))), len(bars)


def check_length(bars, first, clean, locked):
    """Raises unless something can be traded before the locked prices, or in the whole file if there are none."""
    end, part = (locked[0], "the part of this file before its locked prices") if locked else (len(bars), "this file")
    if end < first + 2:
        raise ValueError(f"The slowest part of the strategy needs {first} bars to settle, but {part} has only {end}. "
                         "Load a longer history or use shorter periods.")
    if end < clean + 2:
        raise ValueError(f"Kronos learned from prices up to June 2024, and {part} has none after that, so this strategy cannot "
                         "be judged on it. Load newer prices or take the Kronos conditions out.")


def check_traded(strategy, bars, kronos, chosen, progress):
    """Raises if a Python strategy sees the future with one of the settings it is traded with. The text language cannot."""
    other = {str(params): params for params in chosen if params not in (None, strategy.defaults)} if strategy.path else {}
    for i, params in enumerate(other.values()):
        progress("Checking that the strategy cannot see the future", i, len(other))
        check_lookahead(strategy, bars, params, kronos)


def up_to(end, bars, kronos):
    """The first `end` bars, and Kronos for them alone. Its answers are shared through the cache."""
    bars = bars.cut(end)
    return bars, kronos and type(kronos)(bars, kronos.settings, kronos.cache, kronos.model, kronos.lock, kronos.on_progress)


def wanted(bars, strategy, grid, progress=lambda *_: None):
    """{h: bool array}: the bars where any of the settings asks Kronos."""
    found = {}
    for i, params in enumerate(grid):
        progress("Finding the bars to ask Kronos about", i, len(grid))
        for h, where in strategy.wanted(bars, params).items():
            found[h] = found.get(h, False) | where
    return found


def ask(bars, strategy, kronos, grid, progress):
    """Every forecast that any of the settings needs, at once, so that the wait has a true total. Later calls find them ready."""
    if strategy.uses_kronos:
        for h, where in wanted(bars, strategy, grid, progress).items():
            kronos.ret(h, where)


def plan(bars, strategy, kronos, costs, sizing):
    """(months, cuts): the length of the test windows, and the bars where they begin followed by the end of the last one. No cuts
    if not even two fit. A third of the time is kept for choosing settings, and Kronos must not know the prices of a window."""
    start, end, first = int(bars.utc[0]), int(bars.utc[-1]) + bars.step, strategy.warmup()
    begin = int(max(start + (end - start) / 3, CLEAN if strategy.uses_kronos else 0))
    cut = int(np.searchsorted(bars.utc, begin))
    if later(begin, 2 * 3) > end or cut < first + 2:
        return None, []
    early = simulate(bars, strategy.signals(bars, strategy.defaults, kronos), costs, sizing, start=first, end=cut)
    months = 3 if len(early.trades) * YEAR * DAY >= BUSY * (begin - start) else 6
    edges = [begin]
    while (edge := later(begin, months * len(edges))) <= end:
        edges.append(edge)
    if len(edges) < 3:
        return None, []
    if end - edges[-1] >= months * 15 * DAY:            # what is left over makes a shorter window, or else a longer last one
        edges.append(end)
    edges[-1] = end
    return months, np.searchsorted(bars.utc, edges).tolist()


# ---------- choosing settings ----------

def train(bars, signals, grid, begin, cuts, costs, sizing, progress):
    """What every set of settings did before each cut: arrays [set, cut] of trades, average R and score, the average in standard
    errors. Every entry is a simulation of its own that closes what is open at the cut, so no later price can reach it."""
    table = {name: np.full((len(grid), len(cuts)), np.nan) for name in ("trades", "average", "score")}
    for i, params in enumerate(grid):
        decided = signals(params)
        for k, cut in enumerate(cuts):
            progress("Trying every setting on the older prices", i * len(cuts) + k, len(grid) * len(cuts))
            r = np.array([t.r for t in simulate(bars, decided, costs, sizing, start=begin, end=cut).trades])
            table["trades"][i, k] = len(r)
            if len(r) >= MIN_TRADES and r.std() > 0:
                table["average"][i, k], table["score"][i, k] = r.mean(), r.mean() / r.std(ddof=1) * sqrt(len(r))
    return table


def choose(grid, defaults, scores):
    """(settings, note) for the prices after a cut, from the score of each set before it. None as settings means stay out."""
    if np.isfinite(scores).sum() < len(grid) / 2:
        return defaults, f"Not tuned: too few settings had {MIN_TRADES} trades before it, so the default settings were used."
    best = int(np.nanargmax(scores))
    if scores[best] <= 0:
        return None, "Stayed out: no setting had made money before it."
    return grid[best], ""


def lost_money(net, stretches, table):
    """100 unseen trades that lost, or most windows skipped because nothing had made money before them. The older trades that
    decided this must be 100 too: with fewer, losing is close to a coin flip even for a strategy that works."""
    out = [k for k, s in enumerate(stretches) if s.params is None]
    return bool((net["trades"] >= ENOUGH and net["total_r"] <= 0)
                or (2 * len(out) > len(stretches) and table["trades"][:, out].max() >= ENOUGH))


# ---------- trading ----------

def trade_through(bars, stretches, costs, sizing, equity):
    """Trades one stretch after the other. Each is a simulation of its own: it starts without a position and with the account the
    one before it ended with."""
    trades, skipped, net, gross, before_costs = [], Counter(), [], [], equity
    for s in stretches:
        if s.params is None:
            idle = np.full(s.end - s.start, equity)
            run = Result([], idle, idle, {}, s.start)
        else:
            run = simulate(bars, s.signals, costs, sizing, equity, s.start, s.end)
        trades += run.trades
        skipped.update(run.skipped)
        net.append(run.equity)
        gross.append(run.gross_equity - equity + before_costs)
        equity, before_costs = float(net[-1][-1]), float(gross[-1][-1])
    return Result(trades, np.concatenate(net), np.concatenate(gross), dict(skipped), stretches[0].start)


def trade(bars, strategy, kronos, stretches, costs, sizing, equity):
    """Trades the stretches: (the engine's result, the parts of the run result that describe it)."""
    run = trade_through(bars, stretches, costs, sizing, equity)
    twice = trade_through(bars, stretches, costs.times(2), sizing, equity)
    days = data.trading_days(bars.utc[run.start:run.start + len(run.equity)])
    net, gross = metrics.figures(run.trades, days, run.equity), metrics.figures(run.trades, days, run.gross_equity, gross=True)
    why = gross.pop("why") | net.pop("why")
    stress = metrics.figures(twice.trades, days, twice.equity)
    bill = {name: float(sum(getattr(t, name) for t in run.trades)) for name in ("spread", "slippage", "commission", "funding")}
    bill_r = gross["total_r"] - net["total_r"]
    room = gross["total_r"] / bill_r if bill_r > 0 and gross["total_r"] > 0 else None
    if room is None:
        why["edge_over_costs"] = "It made nothing before costs." if gross["total_r"] <= 0 else "It paid no costs."
    inside = np.zeros(len(run.equity), bool)
    for t in run.trades:
        inside[t.entry_bar - run.start:t.exit_bar - run.start + 1] = True
    return run, {
        "figures": {"net": net, "gross": gross}, "why": why,
        "costs": {**bill, "total": sum(bill.values()), "in_r": bill_r / len(run.trades) if run.trades else None},
        "counts": {"skipped": run.skipped, "capped": sum(t.capped for t in run.trades), "both": sum(t.both for t in run.trades),
                   "in_market": float(inside.mean())},
        "curve": curve(days, run), "trades": rows(bars, strategy, kronos, stretches, run.trades),
        "stress": {"factor": 2, **{name: stress[name] for name in ("expectancy_r", "total_r", "growth", "trades")},
                   "edge_over_costs": room},
    }


def curve(days, run):
    """The account at the end of each trading day, and the deepest fall below an earlier high during that day."""
    day, last = metrics.day_ends(days, np.arange(len(days)))
    if not run.trades or not len(last):
        return {"day": [], "net": [], "gross": [], "drawdown": []}
    fall = np.maximum.reduceat(metrics.drawdowns(run.equity), np.concatenate([[0], last[:-1] + 1]))
    return {"day": day.astype("datetime64[D]").astype(str).tolist(), "net": run.equity[last].tolist(),
            "gross": run.gross_equity[last].tolist(), "drawdown": fall.tolist()}


def rows(bars, strategy, kronos, stretches, trades):
    """The trade list. Session and weekday are those of the entry, the state of the market is what was known at the signal."""
    session, weekday, regime = data.sessions(bars.utc), (data.trading_days(bars.utc) + 3) % 7, data.regimes(bars)
    word = lambda words, i: words[int(i)] if i >= 0 else None
    out = []
    for s in stretches:
        asked = strategy.wanted(bars, s.params) if strategy.uses_kronos and s.params is not None else {}
        for t in trades:
            if not s.start <= t.signal < s.end:
                continue
            i, j = t.signal, t.entry_bar
            h = next((h for h, where in asked.items() if where[i]), None)
            row = asdict(t) | {"n": len(out) + 1, "signal": int(bars.time[i]), "entry_time": int(bars.time[j]),
                               "exit_time": int(bars.time[t.exit_bar]), "bars": t.exit_bar - j,
                               "target": None if np.isnan(t.target) else t.target, "session": data.SESSIONS[int(session[j])],
                               "weekday": data.WEEKDAYS[int(weekday[j])],
                               "volatility": word(data.VOLATILITY, regime["volatility"][i]),
                               "trend": word(data.TREND, regime["trend"][i]), "horizon": h,
                               "forecast": None if h is None else kronos.key(i, h)}
            out.append({name: value for name, value in row.items() if name not in ("entry_bar", "exit_bar", "balance")})
    return out


# ---------- how much of it is luck ----------

def random_entries(bars, stretches, trades, costs, seed, progress):
    """The same trades entered on other days. For every trade: the results of many entries on random days of the same stretch, on
    the same side, at the same time of day in New York and with the same stop, target and exit rules. A random run then takes one
    of these results for each trade, so it always has as many trades as the strategy."""
    rng, n = np.random.default_rng([seed, 1]), len(trades)
    column = lambda name: np.array([getattr(t, name) for t in trades])
    real, side, signal, entry = column("r"), column("side"), column("signal"), column("entry")
    stop, target = abs(column("stop") - entry), abs(column("target") - entry)
    when = pd.to_datetime(bars.utc, unit="s", utc=True).tz_convert("America/New_York")
    clock = np.asarray(when.hour * 60 + when.minute)
    active = [s for s in stretches if s.params is not None]
    ways_out = [manage.ways_out(s.signals) for s in active]
    choices = [s.start + np.flatnonzero(clock[s.start:s.end - 1] == clock[i]) for s in active for i in signal[
        (signal >= s.start) & (signal < s.end)]]
    many = np.array([len(c) for c in choices])
    choices, begins = np.concatenate(choices), np.cumsum(many) - many

    results = np.full((RANDOM_DAYS, n), np.nan)
    for i, row in enumerate(results):
        progress("Entering at random times instead", i, RANDOM_DAYS)
        owner = np.full(len(bars), -1)                  # which trade is copied at a bar; if two fall on one bar, the later one
        owner[choices[begins + (rng.random(n) * many).astype(int)]] = np.arange(n)
        taken = np.flatnonzero(owner >= 0)
        long, short, stops, targets = (np.full(len(bars), blank) for blank in (False, False, np.nan, np.nan))
        long[taken], short[taken] = side[owner[taken]] == 1, side[owner[taken]] == -1
        stops[taken], targets[taken] = stop[owner[taken]], target[owner[taken]]
        for s, (leave_long, leave_short, plan) in zip(active, ways_out):
            signals = Signals(long, short, leave_long, leave_short, stops, targets, plan)
            for t in simulate(bars, signals, costs, Sizing(), start=s.start, end=s.end).trades:
                row[owner[t.signal]] = t.r
    never = np.isnan(results).all(axis=0)               # always blocked by another random trade: only the real result is known
    results[0, never] = real[never]
    results = np.sort(results, axis=0)                  # moves the empty places to the end
    pick = (rng.random((RANDOM_RUNS, n)) * (~np.isnan(results)).sum(axis=0)).astype(int)
    runs = results[pick, np.arange(n)].mean(axis=1)
    low, high = np.percentile(runs, [5, 95])
    return {"runs": RANDOM_RUNS, "better_than": float((runs < real.mean()).mean()), "expectancy_r": float(runs.mean()),
            "low": float(low), "high": float(high)}


def without_kronos(bars, strategy, stretches, costs, sizing, years, seed):
    """What the strategy does without its Kronos conditions, and whether the trades Kronos lets through are better than as many
    picked at random. Compared are trades that really follow one another: signals on neighbouring bars are the same trade."""
    plain = strategy.without_kronos() if strategy.uses_kronos else None
    if plain is None:
        return None
    r, kept = [], []
    for s in stretches:
        if s.params is not None:
            decided, passes = plain.signals(bars, s.params, None), False
            for t in sorted(simulate(bars, decided, costs, sizing, start=s.start, end=s.end).trades, key=lambda t: t.signal):
                name = "long" if t.side == 1 else "short"
                if getattr(decided, name)[t.signal]:    # a trade added to a loss has no signal; it goes with the one before it
                    passes = bool(getattr(s.signals, name)[t.signal])
                r.append(t.r)
                kept.append(passes)
    r, kept = np.array(r), np.array(kept, bool)
    n, k = len(r), int(kept.sum())
    better = None
    if n >= MIN_TRADES and 0 < k < n:
        rng = np.random.default_rng([seed, 3])
        picks = np.concatenate([rng.permuted(np.tile(r, (PICKS // 10, 1)), axis=1)[:, :k].mean(axis=1) for _ in range(10)])
        better = float((picks < r[kept].mean() - 1e-12).mean())
    return {"trades": n, "expectancy_r": float(r.mean()) if n >= MIN_TRADES else None, "total_r_year": float(r.sum()) / years,
            "kept": k, "better_than": better}


def buy_and_hold(bars, run, costs, equity):
    """Buying at the start with the whole account and no leverage, and holding to the end, funding included."""
    blank, nothing = np.full(len(bars), np.nan), np.zeros(len(bars), bool)
    long, stop = nothing.copy(), blank.copy()
    long[run.start], stop[run.start] = True, bars.close[run.start] * 0.9        # far away: only there to work out the size
    held = simulate(bars, Signals(long, nothing, nothing, nothing, stop, blank), costs, Sizing(risk=1.0, max_leverage=1.0),
                    equity, run.start, run.start + len(run.equity))
    days = data.trading_days(bars.utc[held.start:held.start + len(held.equity)])
    found = metrics.figures(held.trades, days, held.equity)
    return {name: found[name] for name in ("growth", "sharpe", "max_drawdown")}


def futures(trades, per_year, seed, progress):
    """Other orders of luck: 5,000 runs that draw from the trades at random. Drawdowns are measured after each trade. Trades that
    were open together win and lose together, so they are drawn as one. None if they were too rarely apart to draw from."""
    groups, over = [], -1
    for t in sorted(trades, key=lambda t: t.entry_bar):
        if t.entry_bar >= over:
            groups.append([])
        groups[-1].append((t.r, t.net / t.balance, t.risk / t.balance))
        over = max(over, t.exit_bar)
    if len(groups) < MIN_TRADES:
        return None
    rng, n, share = np.random.default_rng([seed, 2]), len(groups), len(groups) / len(trades)
    year = max(1, round(per_year * share))
    r, gain, risked = np.array([np.sum(group, axis=0) for group in groups]).T
    without_edge = gain - r.sum() / len(trades) * risked
    account = lambda moves: np.cumprod(np.maximum(1 + moves, 0), axis=1)        # a loss beyond the whole account ends it
    deepest = lambda path, start: (np.maximum(np.maximum.accumulate(path, axis=1), start) - path).max(axis=1)
    fall = lambda path: (1 - path / np.maximum(np.maximum.accumulate(path, axis=1), 1)).max(axis=1)
    falls, reshuffled, years, ruined, step = [], [], [], np.zeros(2), 250
    for done in range(0, FUTURES, step):
        progress(f"Drawing {FUTURES:,} possible futures", done, FUTURES)
        falls.append(fall(account(gain[rng.integers(0, n, (step, n))])))
        reshuffled.append(fall(account(rng.permuted(np.tile(gain, (step, 1)), axis=1))))
        years.append(deepest(np.cumsum(r[rng.integers(0, n, (step, year))], axis=1), 0))
        draw = rng.integers(0, n, (step, round(RUIN_TRADES * share)))
        ruined += [(account(moves[draw]).min(axis=1) <= 1 - RUIN).sum() for moves in (gain, without_edge)]
    percentiles = lambda values, levels: {str(level): float(np.percentile(np.concatenate(values), level)) for level in levels}
    return {"trades": len(trades), "runs": FUTURES, "seed": seed,
            "drawdown": percentiles(falls, LEVELS), "reshuffled": percentiles(reshuffled, LEVELS),
            "ruin": {"loss": RUIN, "trades": RUIN_TRADES, "measured": float(ruined[0] / FUTURES),
                     "no_edge": float(ruined[1] / FUTURES)},
            "year_drawdown_r": percentiles(years, (95, 99)),
            "note": "Drawdowns are measured after each trade, so they leave out open losses. Trades are drawn one by one, but in "
                    "real markets losses come in spells, so real drawdowns can be deeper." + (
                        " Trades that were open at the same time are drawn together." if share < 1 else "")}


# ---------- what the settings and windows did ----------

def about(strategy, used):
    return {"name": strategy.name, "text": strategy.text, "uses_kronos": strategy.uses_kronos, "defaults": strategy.defaults,
            "params": strategy.params, "used": used}


def windows(bars, stretches, trades, months, basis):
    note = {"unseen": "Each window is traded with settings chosen on the prices before it.",
            "holdout": "The locked prices, traded once with the settings chosen before them.",
            "all": "This file is too short for two test windows, so the default settings were traded on all of it. That says "
                   "nothing about prices they have not seen."}[basis]
    listed = []
    for s in stretches if basis != "all" else []:
        r = [t.r for t in trades if s.start <= t.signal < s.end]
        listed.append({"train": bars.time[[0, s.start - 1]].tolist(), "test": bars.time[[s.start, s.end - 1]].tolist(),
                       "params": s.params, "note": s.note, "trades": len(r), "total_r": float(sum(r)),
                       "expectancy_r": float(np.mean(r)) if len(r) >= MIN_TRADES else None})
    return {"first_unseen": listed[0]["test"][0] if listed else None, "months": months, "note": note, "list": listed}


def heatmap(strategy, grid, table, period):
    """The first two settings on the prices before the first unseen window, the others at their defaults, and whether the best
    pair stands alone, as a lucky one often does. A single setting makes a map of one row."""
    names = [*strategy.params]
    if not names:
        return None
    down, across = names[:2] if len(names) > 1 else (None, names[0])
    others = {name: strategy.defaults[name] for name in names[2:]}
    columns, lines = strategy.params[across], strategy.params[down] if down else [""]
    place = {tuple(params[name] for name in names): i for i, params in enumerate(grid)}
    ids = [[place.get((*((v,) if down else ()), w, *others.values())) for w in columns] for v in lines]
    pick = lambda name: np.array([[np.nan if i is None else table[name][i, 0] for i in line] for line in ids])
    trades, average, score = pick("trades"), pick("average"), pick("score")
    known = lambda x: None if np.isnan(x) else float(x)
    cells = [[{"trades": None if np.isnan(t) else int(t), "score": known(s), "expectancy_r": known(a)}
              for t, s, a in zip(*line)] for line in zip(trades, score, average)]
    best, state, note = judge_peak(average, score)
    return {"x": {"name": across, "values": columns}, "y": {"name": down or "", "values": lines}, "others": others,
            "first": period[0], "last": period[1], "cells": cells, "best": best, "state": state, "note": note}


def judge_peak(average, score):
    """([row, column], state, note) of the best setting. A lucky peak stands alone: the settings next to it do much worse."""
    if np.isnan(score).all():
        return None, "unclear", f"No setting had {MIN_TRADES} trades, so none can be compared."
    row, column = (int(i) for i in np.unravel_index(np.nanargmax(score), score.shape))
    height, error = average[row, column], average[row, column] / score[row, column]
    if height <= 0:
        return [row, column], "unclear", "No setting made money on these prices."
    near = np.pad(average, 1, constant_values=np.nan)[row:row + 3, column:column + 3]
    near[1, 1] = np.nan
    near = near[~np.isnan(near)]
    if len(near) < 3:
        state, note = "unclear", "Too few settings next to the best one had enough trades to compare."
    elif (np.median(near) < height / 2 or np.median(near) <= 0) and height - near.mean() > 2 * error:
        state, note = "isolated", "The settings next to the best one did much worse. It was probably luck."
    elif near.mean() <= 1.64 * error:
        state, note = "unclear", "Too few trades to tell a real pattern from luck."
    elif row in (0, len(score) - 1) or column in (0, score.shape[1] - 1):
        state, note = "unclear", "The best settings lie at the edge of the ones tried. Try values beyond them."
    else:
        state, note = "supported", "The settings next to the best one also made money, so it does not stand alone by luck."
    return [row, column], state, note


def holdout(bars, held, lock, looked):
    """The locked prices: `held` is where they are in this file, None if nowhere, and `looked` the run that has seen them."""
    if not held:
        day = lambda t: str(np.datetime64(t, "s"))[:10]
        note = ("This file is too short to keep prices back for a last test." if not lock else
                f"The prices locked for {bars.symbol}, {day(lock['first'])} to {day(lock['last'])}, are not in this file, so "
                "there is no last test here.")
        return {"state": "none", "first": None, "last": None, "note": note, "run": None}
    first, last = held
    note = SEEN if looked else KEPT
    if last < len(bars):
        note += f" The {len(bars) - last:,} newer bars after them are not used yet."
    return {"state": "seen" if looked else "locked", "first": int(bars.time[first]), "last": int(bars.time[last - 1]),
            "note": note, "run": looked}


# ---------- the verdict ----------

def verdict(result, lost, held=None):
    """The word, one or two plain sentences, and every reason with whether it speaks for the strategy (None: not known yet).
    `held` is the run on the locked prices, once they are opened."""
    net, before = result["figures"]["net"], result["figures"]["gross"]["total_r"]
    n, state, unseen = net["trades"], result["holdout"]["state"], result["basis"] == "unseen"
    reasons = reasons_for(result, held)
    others = all(reason["ok"] for reason in reasons[:-1])
    if unseen and lost:
        word, text = "Lost money", "It lost money on prices it had not seen."
        if n < ENOUGH or net["total_r"] > 0:
            text = "Nothing had made money before most of the test windows, so the strategy mostly stayed out."
        if before > 0 >= net["total_r"]:
            text += " It made money before costs; costs took it all."
    elif unseen and others and reasons[-1]["ok"]:
        word = "Passes these tests"
        text = ("It made money on prices it had not seen, after costs, and again on the locked ones. Luck alone rarely does "
                "that, but it is no promise.")
    else:
        word = "Not proven"
        if not n:
            text = "It never traded. " + blocked(result)
        elif not unseen:
            text = "This file is too short to test on prices the settings have not seen, so nothing here shows an edge."
        elif others and held:
            text = "It did well on the unseen prices, but " + (
                "an earlier run had already looked at the locked ones." if held["holdout"]["state"] == "seen" else
                "the locked ones brought too few trades to confirm it." if held["figures"]["net"]["trades"] < MIN_TRADES else
                "lost money on the locked ones, so it may have been luck.")
        elif others:
            text = "It holds up so far" + {
                "locked": ". The last test is the locked prices: open them once, when you have stopped changing the strategy.",
                "seen": ", but the locked prices were already used, so only newer prices could prove it.",
                "none": ", but this file has no locked prices for the last test."}[state]
        elif n < ENOUGH:
            text = f"{n} trades are too few to tell skill from luck." + pace(net)
        elif net["total_r"] > 0:
            text = "It made money on prices it had not seen, but luck could explain it." + pace(net)
        else:
            text = "It lost money on prices it had not seen."
    return {"word": word, "text": text, "reasons": reasons}


def reasons_for(result, held):
    """[{"ok", "text"}]: every rule of the verdict and how the strategy did on it. The last one is about the locked prices."""
    net, stress = result["figures"]["net"], result["stress"]
    n, mean, low, reasons = net["trades"], net["expectancy_r"], net["expectancy_low"], []
    say = lambda ok, text: reasons.append({"ok": ok, "text": text})
    say(n >= ENOUGH, f"{n} trades on {'unseen' if result['basis'] == 'unseen' else 'all'} prices; {ENOUGH} are needed.")
    if n >= MIN_TRADES and min(net["wins"], net["losses"]) < MIN_SIDE:
        say(False, f"{net['wins']} winning and {net['losses']} losing trades; {MIN_SIDE} of each are needed.")
    if mean is None:
        say(None, "Too few trades to work out an average.")
    elif mean <= 0:
        say(False, f"Loses {-mean:.2f} R per trade after costs.")
    else:
        odds = 1 - NORMAL.cdf(mean / margin_of(net))
        say(low > 0, f"Makes {mean:.2f} R per trade after costs. " + (
            "Even the low end of its 95% range is above zero." if low > 0 else
            f"Its 95% range, {low:+.2f} to {net['expectancy_high']:+.2f}, includes zero.") +
            f" A strategy with no edge would look this good {times_in_100(odds)}.")
    if deflated := result["deflated"]:
        tries = ("First run on these dates, so there is nothing to correct for" if deflated["attempts"] == 1 else
                 f"Corrected for {deflated['attempts']:,} versions tried on these dates")
        ok = deflated["value"] >= 0.95
        say(ok, f"{tries}: the chance that it beats luck is {deflated['value']:.0%}." + ("" if ok else " 95% is needed."))
    else:
        say(None, "Too few trades to correct for the number of versions tried." if result["basis"] == "unseen" else
            "Only a result on unseen prices can be corrected for the number of versions tried.")
    if random := result["baselines"]["random"]:
        beaten, needed = round(random["better_than"] * random["runs"]), ceil(0.95 * (random["runs"] + 1))
        say(beaten >= needed, f"Better than {beaten:,} of {random['runs']:,} runs with random entries." + (
            "" if beaten >= needed else f" {needed:,} are needed."))
    else:
        say(None, "Too few trades to compare with random entries.")
    if stress["expectancy_r"] is None:
        say(None, "Too few trades to test higher costs.")
    else:
        ok, room = stress["expectancy_r"] > 0, stress["edge_over_costs"]
        say(ok, ("Still makes money" if ok else "Loses money") + " at twice the costs." + (
            f" Costs can rise {room:.1f} times before the edge is gone." if room else ""))
    if held:
        found, state = held["figures"]["net"], held["holdout"]["state"]
        count, total = found["trades"], found["total_r"]
        if count < MIN_TRADES:
            text = f"Only {count} trades on the locked prices; {MIN_TRADES} are needed to judge them."
        else:
            text = (f"{'Made' if total > 0 else 'Lost'} {abs(total) / count:.2f} R per trade on the locked prices, over "
                f"{count} trades.")
        if state == "seen":
            text += " An earlier run had already looked at them, so they cannot prove this one."
        say(state == "opened" and count >= MIN_TRADES and total > 0, text)
    else:
        say(None, result["holdout"]["note"])
    return reasons


def margin_of(net):
    """The standard error behind the 95% range of the average."""
    return (net["expectancy_high"] - net["expectancy_low"]) / 2 / MARGIN


def pace(net):
    """How many trades would settle it, if the average stays what it is: enough to find it four times out of five."""
    if net["expectancy_r"] is None or net["expectancy_r"] <= 0 or net["expectancy_low"] > 0:
        return ""
    needed = net["trades"] * (2.8 * margin_of(net) / net["expectancy_r"]) ** 2
    return f" At this pace it takes about {two_digits(needed):,} trades to be sure."


def times_in_100(chance):
    return "less than once in 100 times" if chance < 0.005 else f"{round(chance * 100)} times in 100"


def two_digits(x):
    """A large number rounded to two digits: 537.2 becomes 540."""
    return int(float(f"{x:.1e}"))


def blocked(result):
    """What kept a strategy from trading: refused signals, windows it stayed out of, or the rarest part of each rule."""
    skipped, funnel = result["counts"]["skipped"], result["funnel"]
    if skipped:
        reason, _ = max(skipped.items(), key=lambda item: item[1])
        return f"All {sum(skipped.values()):,} signals were refused, most of them because of: {reason}."
    listed = result["windows"]["list"]
    if listed and all(window["params"] is None for window in listed):
        return "No setting had made money before any of the test windows, so it stayed out of all of them."
    rules = [rule for rule in funnel if "entry" in rule["rule"]] or funnel
    fired = sum(rule["fired"] for rule in rules)
    if fired:
        return f"Its rules fired {fired:,} times, but never where it could be tested."
    parts = [(rule["rule"], min(rule["parts"], key=lambda part: part["true"])) for rule in rules if rule["parts"]]
    return " ".join(f"{name} never fired, because {part['text']} was " + (
        f"true on only {part['true']:,} bars." if part["true"] else "never true.") for name, part in parts)


def warnings(result, sizing, old, needed=ENOUGH):
    """What the reader must know before trusting the figures. `old` counts the trades before July 2024."""
    counts, n, luck, out = result["counts"], result["figures"]["net"]["trades"], result["monte_carlo"], []
    if 0 < n < needed:
        out.append(f"With {n} trades the result is mostly luck. {needed} are needed.")
    if old:
        out.append(f"{old} trades fall before July 2024, when Kronos may have seen these prices. They are not counted.")
    if counts["both"] > 0.02 * n:
        out.append(f"{counts['both']} trades reached stop and target within the same bar. Which came first is unknown, so they "
                   "count as stopped. A shorter timeframe would show it.")
    if counts["capped"]:
        out.append(f"{counts['capped']} trades were smaller than planned, because a position may be at most "
                   f"{sizing.max_leverage:g} times the account. They risked less than you chose.")
    if luck and luck["ruin"]["measured"] > 0.05:
        out.append(f"Even if the measured edge is real, the chance of falling {RUIN:.0%} below the start within "
                   f"{RUIN_TRADES} trades is {luck['ruin']['measured']:.0%}. Risk less per trade.")
    return out
