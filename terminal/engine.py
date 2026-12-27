"""Turns signals into trades and money. The rules, with trades worked out by hand, are in tests/oracle.md.

Prices in the file are bid prices; the ask is the bid plus the spread. A long buys at the ask and is closed at the bid, a short
sells at the bid and is closed at the ask. What is decided at the close of bar i fills at the open of bar i + 1. Inside a bar
nobody knows whether the high or the low came first, so when stop and target were both touched the stop counts.
"""
from bisect import bisect_left
from dataclasses import dataclass, replace
from functools import lru_cache
from math import nan, sqrt

import numpy as np
import pandas as pd

TOUCH = 1e-9                                            # prices this close have met; rounding alone would hide some exact touches
YEAR, VOL_DAYS = 365, 28


@dataclass(frozen=True)
class Signals:
    """What a strategy decided at each close, one value per bar. Stop and target are distances in price from the entry fill."""
    long: np.ndarray                                    # enter at the next open
    short: np.ndarray
    exit_long: np.ndarray                               # leave at the next open
    exit_short: np.ndarray
    stop: np.ndarray                                    # NaN means no trade
    target: np.ndarray                                  # NaN means none: a strategy that needs one must not signal without it


@dataclass(frozen=True)
class Costs:
    pip: float                                          # size of a pip in price
    spread: float                                       # pips
    slippage: float                                     # pips per fill, always against the trade; none at a target
    commission: float                                   # money per lot and side
    lot: float                                          # units
    funding_long: float                                 # percent per year you pay for holding overnight, negative if you earn
    funding_short: float
    file_spread: bool = False                           # use the price file's own spread; `spread` then only fills holes
    spread_factor: float = 1.0

    def times(self, factor):
        """The same costs, `factor` times as high. Funding you earn does not grow."""
        paid = lambda rate: rate * factor if rate > 0 else rate
        return replace(self, spread_factor=self.spread_factor * factor, slippage=self.slippage * factor,
                       commission=self.commission * factor, funding_long=paid(self.funding_long),
                       funding_short=paid(self.funding_short))

    def check(self, price):
        """Raises when the costs belong to another instrument: with EURUSD settings a yen pair would cost almost nothing."""
        if not 1e-6 * price <= self.pip <= 5e-4 * price:
            raise ValueError(f"A pip of {self.pip:g} does not fit a price of {price:g}. Choose the instrument this price file "
                             "belongs to, or correct the pip: 0.0001 for most pairs, 0.01 for yen pairs, 0.1 for gold.")


@dataclass(frozen=True)
class Sizing:
    kind: str = "risk"                                  # "risk": lose this share of the account at the stop
    risk: float = 0.01                                  # "volatility": position value = account * vol_target / yearly volatility
    vol_target: float = 0.10
    max_leverage: float = 30.0                          # position value / account, for both kinds


@dataclass(slots=True)
class Trade:
    side: int                                           # 1 long, -1 short
    signal: int                                         # bar whose close decided the entry
    entry_bar: int
    exit_bar: int
    entry: float                                        # fill prices, spread and slippage included
    exit: float
    stop: float                                         # price levels, on the side of the market that triggers them
    target: float
    units: float
    risk: float                                         # money lost if the stop fills exactly at its level
    balance: float                                      # account before the trade
    gross: float
    spread: float
    slippage: float
    commission: float
    funding: float
    net: float
    r: float
    mae: float                                          # worst and best result in R at the prices it could have been closed at
    mfe: float
    reason: str                                         # stop, gap (past the stop at an open), target, signal, end
    capped: bool                                        # size cut by the leverage limit
    both: bool                                          # stop and target touched in the same bar, counted as stop


@dataclass(frozen=True)
class Result:
    trades: list
    equity: np.ndarray                                  # one value per bar of the run, open positions valued at the close
    gross_equity: np.ndarray                            # the same trades before costs
    skipped: dict                                       # reason -> number of entry signals refused for it
    start: int                                          # bar index of the first equity value


@lru_cache
def rollovers(first, last):
    """When overnight funding falls due between two moments, and for how many nights: at 17:00 New York from Monday to Friday,
    on Wednesday for three, which pays for the weekend."""
    days = pd.bdate_range(pd.Timestamp(first, unit="s"), pd.Timestamp(last, unit="s"))
    moments = (days + pd.Timedelta(hours=17)).tz_localize("America/New_York")
    return moments.as_unit("s").asi8, np.where(days.weekday == 2, 3, 1)


def nights(bars, cut):
    """Nights that fell due up to the open of each bar, that moment included, and before its end. Only differences count."""
    utc = bars.utc[cut]
    moments, weights = rollovers(int(bars.utc[0]), int(bars.utc[-1]) + bars.step)
    due_from = lambda bar: np.cumsum(np.bincount(bar, weights, len(utc) + 1))[:-1]
    return due_from(np.searchsorted(utc, moments)), due_from(np.searchsorted(utc, moments - bars.step, side="right"))


def spreads(bars, costs, cut):
    """Spread of each bar and at each open, in price. An open belongs to two bars, and there the wider one counts."""
    own, fixed = bars.spread[cut], costs.spread * costs.pip
    spread = costs.spread_factor * (np.where(own > 0, own, fixed) if costs.file_spread else np.full(len(own), fixed))
    return spread, np.maximum(spread, np.r_[spread[:1], spread[:-1]])


def way_out_prices(bars, cut, side, spread, open_spread):
    """What a position can be closed at: at each open, at worst and at best in each bar, at each close. For a long that is the
    bid. For a short it is the ask times -1, so on both sides more is better and the stop lies below the target."""
    opens, high, low, close = (getattr(bars, name)[cut] for name in ("open", "high", "low", "close"))
    if side == -1:
        opens, high, low, close = -opens - open_spread, -low - spread, -high - spread, -close - spread
    return opens, np.minimum(opens, low), np.maximum(opens, high), close


def yearly_volatility(bars, i):
    """Known at the close of bar i: sqrt(365 / 28 * sum of the squared log returns of the closes of the last 28 days)."""
    first = np.searchsorted(bars.utc, bars.utc[i] - VOL_DAYS * 86400, side="right")
    if first == 0:                                      # the file does not go back that far
        return nan
    return sqrt(np.sum(np.diff(np.log(bars.close[first - 1:i + 1])) ** 2) * YEAR / VOL_DAYS)


def refusal(both, distance, reach, price, costs_to_enter, volatility):
    """Why an entry signal cannot be traded, None if it can."""
    if both:
        return "long and short at the same time"
    if not distance > 0:
        return "stop missing, zero or negative"
    if distance <= costs_to_enter + TOUCH:              # it would be touched the moment the position opens
        return "stop tighter than spread and slippage"
    if distance >= price:
        return "stop wider than the price itself"
    if reach <= 0:
        return "target zero or negative"
    if volatility is not None and not volatility > 0:
        return f"less than {VOL_DAYS} days of earlier prices to measure volatility"
    return None


def first_touch(worst, best, floor, roof, bar, last):
    """First bar from `bar` to `last` that falls to the floor or rises to the roof, else last + 1.
    Most trades are short, so it looks at a few bars and then at more and more."""
    size = 64
    while bar <= last:
        stretch = slice(bar, min(bar + size, last + 1))
        hit = (worst[stretch] <= floor) | (best[stretch] >= roof)
        k = int(hit.argmax())
        if hit[k]:
            return bar + k
        bar, size = bar + size, size * 4
    return last + 1


def way_out(prices, stop, target, j, last):
    """How a position opened at bar j ends: bar, whether at its open, price before slippage, reason, stop and target both touched.
    `last` is the first close with an exit signal, or the last close there is."""
    opens, worst, best, close = prices
    floor, roof = stop + TOUCH, target - TOUCH
    k = first_touch(worst, best, floor, roof, j, last)
    if k == len(opens):
        return k - 1, False, float(close[-1]), "end", False
    first = float(opens[k])                             # known to come before the bar's high and low
    if k > j and first <= floor:
        return k, True, first, "gap", False
    if k > j and first >= roof:
        return k, True, target, "target", False         # a better price than asked for is not assumed
    if k > last:
        return k, True, first, "signal", False
    if worst[k] <= floor:
        return k, False, stop, "stop", bool(best[k] >= roof)
    return k, False, target, "target", False


def simulate(bars, signals, costs, sizing, equity=10_000.0, start=0, end=None):
    """Trades the signals of bars[start:end]: starts without a position and closes what is still open at the last close.
    Inside, all prices of a short are times -1: see way_out_prices."""
    cut = slice(start, end)
    opens, close, long, short = bars.open[cut], bars.close[cut], signals.long[cut], signals.short[cut]
    n, slip, fee = len(opens), costs.slippage * costs.pip, costs.commission / costs.lot
    spread, open_spread = spreads(bars, costs, cut)
    by_open, by_end = nights(bars, cut)
    sides = {side: (way_out_prices(bars, cut, side, spread, open_spread), [*np.flatnonzero(leave[cut]).tolist(), n - 1],
                    rate / 100 / YEAR)
             for side, leave, rate in ((1, signals.exit_long, costs.funding_long), (-1, signals.exit_short, costs.funding_short))}
    trades, skipped, exit_bars = [], {}, []
    money, gross_money = [float(equity)], [float(equity)]                       # the account after each trade
    floating, gross_floating = np.zeros(n), np.zeros(n)                         # result of the open position at each close
    free = 0                                                                    # first close that may decide an entry
    for i in np.flatnonzero(long | short).tolist():
        j, balance = i + 1, money[-1]
        if i < free or j == n:
            continue
        if balance <= 0:
            break
        side = 1 if long[i] else -1
        prices, leave, rate = sides[side]
        distance, reach = float(signals.stop[start + i]), float(signals.target[start + i])
        paid = float(open_spread[j])
        entry = side * float(opens[j]) + slip + (paid if side == 1 else 0.0)
        price = abs(entry)
        volatility = yearly_volatility(bars, start + i) if sizing.kind == "volatility" else None
        problem = refusal(long[i] and short[i], distance, reach, price, paid + slip, volatility)
        if problem:
            skipped[problem] = skipped.get(problem, 0) + 1
            continue
        units = balance * sizing.risk / distance if volatility is None else balance * sizing.vol_target / volatility / price
        limit = balance * sizing.max_leverage / price
        capped, units = units > limit, min(units, limit)

        stop, target, last = entry - distance, entry + reach, leave[bisect_left(leave, j)]
        k, at_open, level, reason, both = way_out(prices, stop, target, j, last)
        free = min(k, last)                                                     # an exit signal makes room at the same open

        slip_out = 0.0 if reason == "target" else slip
        leaving, risk, nightly = level - slip_out, units * distance, units * price * rate
        if side == -1:                                                          # pays the spread when it buys, at the exit
            paid = float((open_spread if at_open else spread)[k])
        spread_cost, slippage, commission = units * paid, units * (slip + slip_out), units * fee * 2
        funding = nightly * float((by_open if at_open else by_end)[k] - by_open[j]) + 0.0       # 0.0 also when it would be -0.0
        gross = units * (leaving - entry) + spread_cost + slippage
        net = gross - spread_cost - slippage - commission - funding

        held = slice(j, k)
        floating[held] = units * (prices[3][held] - entry) - units * fee - nightly * (by_end[held] - by_open[j])
        gross_floating[held] = units * side * (close[held] - opens[j])
        # Of the exit bar only the open surely came before the exit, unless the position was held to the last close.
        seen, sure = slice(j, k + (reason == "end")), [leaving] if at_open else [leaving, float(prices[0][k])]
        mae = (float(prices[1][seen].min(initial=min(sure))) - entry) / distance
        mfe = (float(prices[2][seen].max(initial=max(sure))) - entry) / distance

        trades.append(Trade(side, start + i, start + j, start + k, side * entry, side * leaving, side * stop, side * target,
                            units, risk, balance, gross, spread_cost, slippage, commission, funding, net, net / risk,
                            mae, mfe, reason, capped, both))
        exit_bars.append(k)
        money.append(balance + net)
        gross_money.append(gross_money[-1] + gross)
    stretches = np.diff([0, *exit_bars, n])                                     # bars from one exit to the next
    return Result(trades, np.repeat(money, stretches) + floating, np.repeat(gross_money, stretches) + gross_floating,
                  skipped, start)
