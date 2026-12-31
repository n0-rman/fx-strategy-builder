"""Questions about trades and about Kronos: what went with the good trades, how good its forecasts were, which runs move together.

Small groups differ by luck alone, so the answers say how much luck gives. None of them is a result: whatever looks good here is
an idea for a new test.
"""
from itertools import pairwise
from math import sqrt

import numpy as np
import pandas as pd

from terminal import data, metrics
from terminal.expression import atr, change, rsi, sma
from terminal.metrics import MARGIN, MIN_TRADES, NORMAL
from terminal.signals import honest

SLICES = {"Volatility": data.VOLATILITY, "Trend": data.TREND, "Session": data.SESSIONS, "Weekday": data.WEEKDAYS}
SHUFFLES, UNSURE = 2000, 0.05                           # UNSURE: accepted chance of a false find, for all questions of a kind
PAST, FORECASTS = 480, 1000                             # bars that show which moves are usual; forecasts that settle a question
CHANCES = 0, 0.2, 0.4, 0.6, 0.8, 1
SHOULD = 0.8                                            # share of the prices that an honest range holds
SHARED = 30                                             # days two runs must have in common to be compared
HOLDS = ((0, "Same bar"), (1, "1 bar"), (2, "2 to 3 bars"), (4, "4 to 7 bars"), (8, "8 to 15 bars"), (16, "16 to 31 bars"),
         (32, "32 to 63 bars"), (64, "64 bars or more"))              # (bars from entry to exit, at least; name)
DOTS = 1000                                             # trades in the scatter of worst, best and final result


# ---------- trades ----------

def breakdowns(trades, seed=0):
    """The trades of a run by kind of market, session and weekday. `chance` is how often the same results, dealt out at random,
    differ as much between the groups."""
    if not trades:
        return []
    r, rng, out = np.array([t["r"] for t in trades]), np.random.default_rng([seed, 4]), []
    for name, order in SLICES.items():
        labels = np.array([t[name.lower()] or "" for t in trades])
        rows = _rows(r, labels, (*order, ""))
        chance = _dealt_out(r[labels != ""], labels[labels != ""], rng)
        if chance is None:
            note = "Too few trades to compare."
        elif chance >= UNSURE / len(SLICES):
            note = f"No difference beyond chance: dealt out at random, the trades differ as much {chance:.0%} of the time."
        else:
            note = (f"More than chance usually gives: dealt out at random, the trades differ as much {chance:.1%} of the time. A "
                    "filter made from this is a new idea. Test it on dates you have not looked at.")
        out.append({"name": name, "chance": chance, "note": note, "rows": rows})
    return out


def _rows(r, labels, order):
    """One row for every label of `order` that has a trade."""
    return [{"label": label or "Not known yet", "trades": len(x), "win_rate": float((x > 0).mean()),
             "expectancy_r": float(x.mean()), "total_r": float(x.sum())} for label in order if len(x := r[labels == label])]


def _dealt_out(r, labels, rng):
    size = np.unique(labels, return_counts=True)[1]
    if len(r) < MIN_TRADES or len(size) < 2:
        return None
    r, begins = (r - r.mean())[np.argsort(labels, kind="stable")], np.cumsum(size) - size                 # group after group
    spread = lambda deals: (np.add.reduceat(deals, begins, axis=1) ** 2 / size).sum(axis=1)
    deals = [spread(rng.permuted(np.tile(r, (SHUFFLES // 10, 1)), axis=1)) for _ in range(10)]
    return float((1 + (np.concatenate(deals) >= spread(r[None]) - 1e-9).sum()) / (1 + SHUFFLES))


def features(bars, trades, kronos):
    """What was known at the signal, and whether it went with better trades: the average R in the lowest, middle and highest
    third, the correlation with R, and how often luck gives one as strong. Moves count in the direction of the trade."""
    at = np.searchsorted(bars.time, [t["signal"] for t in trades])
    r, side = np.array([t["r"] for t in trades]), np.array([t["side"] for t in trades])
    span, close = atr(bars, 14), bars.close
    usual = pd.Series(bars.volume).rolling(100).median().to_numpy()
    with np.errstate(all="ignore"):
        known = {
            "Volatility": (span / close)[at],
            "Distance from the 200-bar average": side * ((close - sma(bars, 200)) / span)[at],
            "RSI(14)": side * (rsi(bars, 14)[at] - 50),
            "Move of the last 24 bars": side * (change(bars, 24) * close / span)[at],
            "Volume against the usual": (bars.volume / usual)[at],
            "Spread against the range of a bar": (bars.spread / span)[at],
        }
    if kronos:
        closes = [kronos.cache.get(t["forecast"]) if t["forecast"] else None for t in trades]
        moves = [None if c is None else c[:, -1] / close[i] - 1 for c, i in zip(closes, at)]
        told = lambda measure: np.array([np.nan if m is None else measure(m) for m in moves], float)
        known |= {
            "Kronos: expected move": side * told(np.median),
            "Kronos: paths that agree": np.where(side > 0, told(lambda m: (m > 0).mean()), told(lambda m: (m < 0).mean())),
            "Kronos: width of the range": told(lambda m: np.subtract(*np.percentile(m, [90, 10]))),
        }
    out = []
    for name, x in known.items():
        there = np.isfinite(x)
        x, result, n = x[there], r[there], int(there.sum())
        if n < MIN_TRADES or x.min() == x.max() or result.min() == result.max():
            continue
        third, together = np.ceil(_ranks(x) / n * 3), _correlation(x, result)
        thirds = {word: float(result[third == k].mean()) if (third == k).any() else None
                  for k, word in enumerate(("low", "middle", "high"), 1)}
        out.append({"name": name, **thirds, "correlation": together, "chance": 2 * (1 - NORMAL.cdf(abs(together) * sqrt(n - 1)))})
    return out


def _ranks(x):
    return pd.Series(x).rank().to_numpy()


def _correlation(a, b):
    """Does more of `b` go with a higher rank of `a`? By rank, one wild value of `a` cannot decide it. `b` counts as it is: most
    losses are near -1 R and differ by their costs alone, and by rank that order would drown everything else. NaN if one of them
    never changes."""
    with np.errstate(invalid="ignore"):
        return float(np.corrcoef(_ranks(a), b)[0, 1])


# ---------- looking closer ----------

def closer(bars, run, net):
    """The longer look at a run of the engine, the "more" of a run result: statistics by side, growth by calendar month, results
    by holding time, hour and reason of the exit, and each trade's worst, best and final result. `net` are its net figures."""
    trades, days = run.trades, data.trading_days(bars.utc[run.start:run.start + len(run.equity)])
    start, closes = float(run.equity[0]), metrics.day_ends(days, run.equity)
    months = _months(start, *closes) if trades else []
    r, held = np.array([t.net / t.risk for t in trades]), np.array([t.exit_bar - t.entry_bar for t in trades], int)
    hour = bars.utc[[t.exit_bar for t in trades]] % data.DAY // data.HOUR
    hours = np.array([f"{h:02d}:00" for h in hour], str)
    hold = np.array([name for _, name in HOLDS])[np.searchsorted([least for least, _ in HOLDS], held, side="right") - 1]
    reason = np.array([t.reason for t in trades], str)
    dots = np.linspace(0, len(trades) - 1, min(len(trades), DOTS)).round().astype(int)
    return {"stats": _stats(trades, r, held, run.equity, closes[1], months, net),
            "months": {"years": months},
            "by": {"hold": _rows(r, hold, [name for _, name in HOLDS]), "exit_hour": _rows(r, hours, sorted(set(hours))),
                   "reason": _rows(r, reason, sorted(set(reason)))},
            "scatter": [[trades[i].mae, trades[i].mfe, trades[i].r] for i in dots]}


def _months(start, days, values):
    """The growth of the account in each calendar month and year of its trading days, None where it has none."""
    month = days.astype("datetime64[D]").astype("datetime64[M]").astype(int)          # months since January 1970

    def growth(period):
        last = np.flatnonzero(np.diff(period, append=period[-1:] + 1))
        return {int(k): float(x) if np.isfinite(x) else None
                for k, x in zip(period[last], metrics.changes(start, values[last]))}
    of_month, of_year = growth(month), growth(month // 12)
    return [{"year": 1970 + year, "months": [of_month.get(year * 12 + k) for k in range(12)], "total": total}
            for year, total in of_year.items()]


def _stats(trades, r, held, equity, closes, months, net):
    """Rows of {name, kind, all, long, short}; long and short are None for figures of the whole account."""
    money, side = np.array([t.net for t in trades], float), np.array([t.side for t in trades])
    columns = []
    for chosen in (side != 0, side > 0, side < 0):
        cash, x, bars = money[chosen], r[chosen], held[chosen]
        won, lost = cash[cash > 0], cash[cash < 0]
        of_r = metrics.of_trades(x)
        few = isinstance(of_r["win_rate"], str)                         # the same minimum of trades as the figures
        average, win, loss = [None] * 3 if few else [float(values.mean()) for values in (cash, won, lost)]
        columns.append([
            ("Trades", "count", len(x)), ("Won", "share", None if few else of_r["win_rate"]),
            ("Gross profit", "money", float(won.sum())), ("Gross loss", "money", float(lost.sum())),
            ("Net profit", "money", float(cash.sum())), ("Profit factor", "ratio", None if few else of_r["profit_factor"]),
            ("Average trade", "money", average), ("Average win", "money", win), ("Average loss", "money", loss),
            ("Largest win", "money", float(won.max()) if len(won) else None),
            ("Largest loss", "money", float(lost.min()) if len(lost) else None),
            ("Longest run of wins", "count", metrics.longest(x > 0)), ("Longest run of losses", "count", of_r["losing_streak"]),
            ("Average time in a trade", "bars", float(bars.mean()) if len(x) else None),
            ("Longest time in a trade", "bars", int(bars.max()) if len(x) else None)])
    rows = [{"name": name, "kind": kind, "all": every, "long": long, "short": short}
            for (name, kind, every), (_, _, long), (_, _, short) in zip(*columns)]
    profit, account = float(money.sum()), np.concatenate([equity[:1], closes])
    fall, days, enough = float((np.maximum.accumulate(equity) - equity).max()), np.diff(account), len(r) >= MIN_TRADES
    moved = [x for year in months for x in year["months"] if x is not None]
    spread = float(r.std(ddof=1)) if enough else 0.0
    whole = [("Profit per day", "money", profit / len(days) if len(days) else None),
             ("Recovery factor", "ratio", profit / fall if enough and fall > 0 else None),
             ("System quality number", "ratio", float(r.mean()) / spread * sqrt(len(r)) if spread > 1e-12 else None),
             ("Z-score of runs", "ratio", _runs(r)),
             ("R² of the account against a straight line", "ratio", _straightness(closes) if enough else None),
             ("Longest time without a new high", "days", net["drawdown_days"]),
             ("Months in profit", "share", sum(x > 0 for x in moved) / len(moved) if moved else None),
             ("Largest loss in a day", "money", float(days.min()) if len(days) and days.min() < 0 else None)]
    return rows + [{"name": name, "kind": kind, "all": value, "long": None, "short": None} for name, kind, value in whole]


def _runs(r):
    """Wald and Wolfowitz: how many standard errors the number of runs of wins and losses lies above what random order gives.
    Below zero, like follows like; above, they take turns. Trades that ended even are left out."""
    won = r[r != 0] > 0
    n, wins = len(won), int(won.sum())
    if n < MIN_TRADES or min(wins, n - wins) < metrics.MIN_SIDE:
        return None
    twice = 2 * wins * (n - wins)
    runs = 1 + int((won[1:] != won[:-1]).sum())
    return (runs - twice / n - 1) / sqrt(twice * (twice - n) / (n * n * (n - 1)))


def _straightness(account):
    """R² of the account against time: 1 is a straight line. None if it never moved."""
    if account.min() == account.max():
        return None
    return float(np.corrcoef(np.arange(len(account)), account)[0, 1] ** 2)


# ---------- Kronos ----------

def accuracy(bars, kronos, horizons, first, last, progress=lambda *_: None):
    """How good Kronos was on the bars from `first` up to `last`: the direction as it says it, the range as the page shows it, see
    `honest`. Each forecast starts one bar after the end of the one before it: forecasts that overlap are right or wrong together,
    which makes luck look like skill. And the extra bar brings every hour of the day in its turn, not always the same few."""
    far = max(horizons)
    starts = np.arange(max(first, kronos.settings.history - 1, PAST), last - far, far + 1)
    if len(starts) < MIN_TRADES:
        raise ValueError(f"These prices have room for only {len(starts)} forecasts that do not overlap. It takes {MIN_TRADES} to "
                         "judge Kronos. Load a longer history.")
    if len(starts) > FORECASTS:
        starts = starts[np.linspace(0, len(starts) - 1, FORECASTS).astype(int)]
    n, samples, paths = len(starts), kronos.settings.samples, []
    for done, i in enumerate(starts.tolist()):
        progress("Asking Kronos", done, n)
        paths.append(kronos.paths(i, far))
    paths = np.array(paths, float)
    scores = [_score(bars.close, starts, paths[:, :, h - 1], h) for h in horizons]
    luck = {"direction": MARGIN * 0.5 / sqrt(n), "correlation": MARGIN / sqrt(n - 1),
            "inside": MARGIN * sqrt(SHOULD * (1 - SHOULD) / n)}
    return {"forecasts": n, "first": int(bars.time[starts[0]]), "last": int(bars.time[starts[-1] + far]), "samples": samples,
            "should": SHOULD, "luck": luck, "horizons": scores, "verdict": _judge(scores, n, luck)}


def _score(close, starts, ends, h):
    """The forecasts `h` bars ahead against what happened. Moves are measured in units of the usual one before each forecast, so
    that a few wild weeks do not decide everything."""
    last, past = close[starts], starts[:, None] - np.arange(PAST - h + 1)
    before = close[past] / close[past - h] - 1                                # the moves of h bars that were over by then
    unit = np.sqrt((before ** 2).mean(axis=1))
    said, real = (ends / last[:, None] - 1) / unit[:, None], (close[starts + h] / last - 1) / unit
    middle, moved, shown = np.median(said, axis=1), real != 0, honest(said.T, 0, h).T
    low, high = np.percentile(shown, [10, 90], axis=1, method="weibull")
    without_view = np.hstack([before, -before]) / unit[:, None]
    bucket = np.minimum(np.searchsorted(CHANCES, (said > 0).mean(axis=1), side="right"), len(CHANCES) - 1) - 1
    chances = [{"from": a, "to": b, "forecasts": int((bucket == k).sum()),
                "rose": float((real > 0)[bucket == k].mean()) if (bucket == k).any() else None}
               for k, (a, b) in enumerate(pairwise(CHANCES))]
    return {"h": h, "direction": float((np.sign(middle) == np.sign(real))[moved].mean()),
            "correlation": _correlation(middle, _ranks(real)), "error": float(np.abs(middle - real).mean() / np.abs(real).mean()),
            "inside": float(((real >= low) & (real <= high)).mean()),
            "whole": float(_distance(shown, real).mean() / _distance(without_view, real).mean()),
            "ranks": np.bincount((shown < real[:, None]).sum(axis=1), minlength=ends.shape[1] + 1).tolist(), "chances": chances}


def _distance(simulated, real):
    """How far simulated outcomes (n, paths) are from the real ones, 0 is perfect (CRPS). It rewards being near and being honest
    about how sure the forecast is, and does not depend on the number of paths."""
    simulated, m = np.sort(simulated, axis=1), simulated.shape[1]
    apart = (simulated * (2 * np.arange(1, m + 1) - m - 1)).sum(axis=1) / (m * (m - 1))
    return np.abs(simulated - real[:, None]).mean(axis=1) - apart


def _judge(scores, n, luck):
    """The word, one sentence, and every reason with whether it speaks for Kronos."""
    direction, together, error, inside, whole = (np.array([s[name] for s in scores]) for name in (
        "direction", "correlation", "error", "inside", "whole"))
    strict = NORMAL.inv_cdf(1 - UNSURE / 2 / len(scores)) / MARGIN            # with every distance tried luck gets another chance
    knows, reasons = bool(np.nan_to_num(together).max() > strict * luck["correlation"]), []
    say = lambda ok, text: reasons.append({"ok": bool(ok), "text": text})
    low, high = f"{direction.min():.0%}", f"{direction.max():.0%}"
    say(knows, f"The direction was right {low if low == high else f'{low} to {high}'} of the time. Luck alone gives "
        f"{0.5 - luck['direction']:.0%} to {0.5 + luck['direction']:.0%}." + (
            " Where it expected more, more came, and that is rarely luck." if knows else ""))
    say(error.max() < 1, f"The price it expected missed by {_against(error, 'more', 'less')} than expecting no change.")
    unsure = strict * luck["inside"]
    width = "too narrow" if inside.min() < SHOULD - unsure else "too wide" if inside.max() > SHOULD + unsure else ""
    say(not width, f"The range held the price {inside[0]:.0%} of the time at the shortest distance and {inside[-1]:.0%} at the "
        f"longest. It should hold it {SHOULD:.0%}" + (f", so it is {width}." if width else "."))
    say(whole.max() < 1, f"As a whole it was {_against(whole, 'further off', 'closer')} than a range made of the usual moves of "
        "the days before.")
    return {"word": "Better than chance" if knows else "No better than chance", "reasons": reasons,
            "text": f"{n:,} forecasts, one after the other so that none overlaps the next, all on prices newer than the training "
                    "of the model."}


def _against(ratios, more, less):
    """Ratios to a simple alternative in words: 1.05 and 1.13 become "5% to 13% more"."""
    low, high = (round((x - 1) * 100) for x in (ratios.min(), ratios.max()))
    if low < 0 < high:
        return f"between {-low}% {less} and {high}% {more}"
    near, far = sorted((abs(low), abs(high)))
    return (f"{far}%" if near == far else f"{near}% to {far}%") + f" {more if high > 0 else less}"


# ---------- runs ----------

def compare(runs):
    """The accounts of some run results on the days they have in common, and how much their daily results move together."""
    for run in runs:
        if not run["curve"]["day"]:
            raise ValueError(f"{run['strategy']['name']} made no trades, so there is nothing to compare.")
    accounts = [dict(zip(run["curve"]["day"], run["curve"]["net"])) for run in runs]
    day = sorted(set.intersection(*map(set, accounts)))
    if len(day) < SHARED:
        raise ValueError(f"These runs have only {len(day)} days in common. It takes {SHARED} to compare them.")
    curves = np.array([[account[d] for d in day] for account in accounts])
    if (curves <= 0).any():
        raise ValueError("One of these runs lost its whole account, so its daily results cannot be compared.")
    with np.errstate(invalid="ignore"):                 # an account that never moves has no correlation: NaN
        correlation = np.corrcoef(np.diff(np.log(curves)))
    return {"day": day, "curves": curves, "correlation": correlation}
