"""What a run says: figures of its trades, figures of its account, and how much of a good Sharpe Ratio may be luck.

A trade is measured in R, its result divided by the money it put at risk, so every trade counts the same.
A figure that cannot be known, or would mislead because too little stands behind it, is None, and `why` says what is missing.
"""
from math import e, sqrt
from statistics import NormalDist

import numpy as np
import pandas as pd

from terminal import data

NORMAL = NormalDist()
EULER = 0.5772156649
YEAR = 365.25                                           # days
MARGIN = 1.96                                           # standard errors to either side of a 95% range
MIN_TRADES, MIN_SIDE, MIN_DAYS, MIN_LOSING_DAYS = 30, 10, 250, 10       # with less than this, a figure mostly shows luck
AVERAGES = ("win_rate", "avg_win_r", "avg_loss_r", "expectancy_r", "expectancy_low", "expectancy_high", "profit_factor",
            "streak_low", "streak_high")
RATIOS = ("sharpe", "sharpe_margin", "sortino")


def figures(trades, days, equity, gross=False):
    """Every figure of a run. `equity` is the account at each bar, beginning with the account before the first trade, and `days`
    the trading day of each value. With `gross` the trades count before costs; `equity` must then be the gross curve."""
    years = float(days[-1] - days[0] + 1) / YEAR
    r = np.array([(t.gross if gross else t.net) / t.risk for t in trades])
    found = {**of_trades(r, spells(trades)), **of_account(days, equity, years), "years": years, "per_year": len(r) / years}
    why = {name: reason for name, reason in found.items() if isinstance(reason, str)}
    return {**found, **dict.fromkeys(why), "why": why}


def spells(trades):
    """The number of the spell each trade belongs to. Trades that were open together win and lose together, so they are one."""
    out, over, number = [0] * len(trades), -1, -1
    for i in sorted(range(len(trades)), key=lambda i: trades[i].entry_bar):
        number += trades[i].entry_bar >= over
        out[i], over = number, max(over, trades[i].exit_bar)
    return np.array(out, int)


def standard_error(r, spell):
    """How far the average R is off by luck. Only whole spells are independent of each other."""
    n, off = len(r), np.bincount(spell, r - r.mean())
    if len(off) == n:
        return float(r.std(ddof=1)) / sqrt(n)
    return sqrt(len(off) / (len(off) - 1) * float(off @ off)) / n


def of_trades(r, spell=None):
    """Figures of the trades, given in R. A text in the place of a figure is the reason why it is missing. Without their `spells`
    the trades count as independent."""
    won, lost, n = r[r > 0], r[r < 0], len(r)
    spell = np.arange(n) if spell is None else spell
    found = {"trades": n, "wins": len(won), "losses": len(lost), "total_r": float(r.sum()), "losing_streak": longest(r < 0)}
    for have, need, what in ((n, MIN_TRADES, "trades"), (len(won), MIN_SIDE, "winning trades"),
                             (len(lost), MIN_SIDE, "losing trades"),
                             (len(set(spell.tolist())), MIN_TRADES, "trades that were not open together")):
        if have < need:
            return {**found, **dict.fromkeys(AVERAGES, f"Needs {need} {what}, so far {have}.")}
    mean, margin = float(r.mean()), MARGIN * standard_error(r, spell)
    low, high = usual_streaks(r < 0)
    return {**found, "win_rate": len(won) / n, "avg_win_r": float(won.mean()), "avg_loss_r": float(lost.mean()),
            "expectancy_r": mean, "expectancy_low": mean - margin, "expectancy_high": mean + margin,
            "profit_factor": float(won.sum() / -lost.sum()), "streak_low": low, "streak_high": high}


def of_account(days, equity, years):
    """Figures of the account, missing ones as in `of_trades`. The depth of a fall is measured bar by bar, the rest at the end of
    each trading day."""
    start, end, fall = float(equity[0]), float(equity[-1]), float(drawdowns(equity).max())
    closes = day_ends(days, equity)[1]
    under = closes < np.maximum.accumulate(np.concatenate([[start], closes]))[1:]
    stretch, returns = longest(under), changes(start, closes)
    found = {"money": end - start, "growth": end / start - 1, "max_drawdown": fall, "drawdown_days": stretch,
             "recovered": not (stretch and under[-stretch:].all())}
    if len(returns) < MIN_DAYS:
        found |= dict.fromkeys(RATIOS, f"Needs {MIN_DAYS} trading days, so far {len(returns)}.")
    elif equity.min() <= 0:
        found |= dict.fromkeys(RATIOS, "The account was lost.")
    elif returns.std() < 1e-12:
        found |= dict.fromkeys(RATIOS, "The account did not move.")
    else:
        mean, yearly, losing = float(returns.mean()), sqrt(len(returns) / years), int((returns < 0).sum())
        found |= {"sharpe": mean / float(returns.std(ddof=1)) * yearly, "sharpe_margin": MARGIN / sqrt(years),
                  "sortino": mean / sqrt(np.mean(np.minimum(returns, 0) ** 2)) * yearly if losing >= MIN_LOSING_DAYS else
                  f"Needs {MIN_LOSING_DAYS} losing days, so far {losing}."}
    if years < 1:
        found["calmar"] = f"Needs a year, so far {years * 12:.0f} months."
    elif fall == 0:
        found["calmar"] = "The account never fell."
    else:
        found["calmar"] = (max(end / start, 0) ** (1 / years) - 1) / fall
    return found


def daily(bars, start, equity):
    """(days, values): the account at the end of each trading day, for an account that begins at bar `start`."""
    return day_ends(data.trading_days(bars.utc[start:start + len(equity)]), equity)


def day_ends(days, values):
    """The last value of each day from Monday to Friday. What moves on a weekend day shows on the Monday after it."""
    last = np.flatnonzero(np.diff(days, append=days[-1] + 1))
    last = last[(days[last] + 3) % 7 < 5]               # day 0, 1 January 1970, was a Thursday
    return days[last], values[last]


def changes(start, values):
    """The return of each day of an account that began with `start`."""
    before = np.concatenate([[start], values[:-1]])
    return values / np.where(before == 0, np.nan, before) - 1


def drawdowns(values):
    """How far each value lies below the highest one so far, as a share of it."""
    return 1 - values / np.maximum.accumulate(values)


def longest(flags):
    """Length of the longest run of True."""
    return int(np.diff(np.flatnonzero(np.concatenate([[True], ~flags, [True]]))).max()) - 1


def usual_streaks(lost, runs=1000):
    """The longest losing streak of the same trades in random order: 5th and 95th percentile."""
    now = most = np.zeros(runs, int)
    for column in np.random.default_rng(0).permuted(np.tile(lost, (runs, 1)), axis=1).T:
        now = (now + 1) * column
        most = np.maximum(most, now)
    return (int(x) for x in np.percentile(most, [5, 95], method="nearest"))


def score(trades):
    """The average R in standard errors, by which settings are chosen. None if too little stands behind it."""
    r, spell = np.array([t.r for t in trades]), spells(trades)
    if len(r) < MIN_TRADES or spell.max() + 1 < MIN_TRADES or not (error := standard_error(r, spell)) > 0:
        return None
    return float(r.mean()) / error


# ---------- luck of the best of several tries: Bailey and Lopez de Prado, "The Deflated Sharpe Ratio" ----------

def deflated_sharpe(returns, others, searched=0):
    """The chance that the Sharpe Ratio beats what the best of all tries would show by luck. None if the account did not move.
    `returns` and each of `others`, the earlier runs on overlapping dates, are (days, daily returns).

    `searched` is how many candidates and settings the lab has tried on overlapping dates. Only their number is known, not their
    daily returns, so each one counts as a try of its own that has nothing in common with the others. That is the most they can be
    worth: many of them move alike, and tries that move alike leave less room for luck. The error is on the safe side and
    small, because the hurdle grows with the root of the logarithm of the number: the best of 1,000 useless tries reaches 3.3
    standard errors and that of 10,000 reaches 3.9. Counting too few would pass luck off as skill, and nothing later would
    notice."""
    days, values = returns
    if len(values) < 3 or values.std() == 0:
        return None
    tries, effective = (n + searched for n in count_tries([returns, *others]))
    off = (values - values.mean()) / values.std()
    hurdle = best_by_luck(effective) / sqrt(len(values) - 1)
    yearly = hurdle * sqrt(len(values) / float(days[-1] - days[0] + 1) * YEAR)
    note = "First run on these dates, so there is nothing to correct for."
    if tries > 1:
        note = (f"You have tried {tries:,} versions on these dates. The best of {tries:,} useless ones would show a Sharpe Ratio "
                f"of about {yearly:.1f}.")
    return {"value": chance_above(hurdle, float(values.mean() / values.std()), len(values), float(np.mean(off ** 3)),
                                  float(np.mean(off ** 4))),
            "attempts": tries, "effective": effective, "luck_sharpe": yearly, "note": note}


def count_tries(runs):
    """(tries, what they are worth): runs that move alike are partly the same try, and a repeat of a run is none at all."""
    table = pd.concat([pd.Series(values, days) for days, values in runs], axis=1)
    alike = table.loc[:, table.std() > 0].corr(min_periods=MIN_TRADES).fillna(0).to_numpy()
    kept = []
    for i in range(len(alike)):
        if all(alike[i, j] < 0.9999 for j in kept):
            kept.append(i)
    n = len(kept)
    mean = max(0.0, (alike[np.ix_(kept, kept)].sum() - n) / (n * (n - 1))) if n > 1 else 1.0
    return n, float(mean + (1 - mean) * n)


def best_by_luck(n):
    """The best result to expect from `n` useless tries, in standard errors. `n` need not be a whole number."""
    if n < 1.0001:
        return 0.0
    return max(0.0, (1 - EULER) * NORMAL.inv_cdf(1 - 1 / n) + EULER * NORMAL.inv_cdf(1 - 1 / (n * e)))


def chance_above(hurdle, sharpe, days, skew, kurtosis):
    """How likely the true Sharpe Ratio is above `hurdle`, both per day. The kurtosis of a normal distribution is 3."""
    spread = max(1 - skew * sharpe + (kurtosis - 1) / 4 * sharpe ** 2, 1e-9)
    return NORMAL.cdf((sharpe - hurdle) * sqrt((days - 1) / spread))
