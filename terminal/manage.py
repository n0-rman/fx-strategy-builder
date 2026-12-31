"""Trades that are managed while they are open: stops that move, exits by time, limits on entries, several trades at once.

This is the key `manage` of a strategy, worked out bar by bar. Prices, costs and sizes come from terminal/engine.py, and an empty
plan gives the same trades as the engine itself. All rules, with trades worked out by hand, are in tests/oracle.md. Three of them
decide the rest:

  - What the close of a bar shows is done at the next open. A stop that is moved at a close counts from the next open on.
  - A price is always the one a trade could be closed at: the bid for a long, the ask for a short.
  - Whether a signal is traded is decided at its close, from the trades that are open then. One that is told to leave at the same
    close has made room. One that is stopped at the open has not: nobody can see an open and still be filled at it.
"""
from bisect import bisect_left
from dataclasses import dataclass
from math import inf

import numpy as np

from terminal.data import DAY, HOUR, WEEK, trading_days
from terminal.engine import TOUCH, Book

MOST_BARS = 10_000
# What the lines below `manage` may say. `default` is the value an editor begins with; a key that is left out does nothing.
KEYS = [
    {"key": "trail", "says": "The stop follows the best close at this distance and never moves back.", "kind": "distance",
     "default": "atr(14) * 2"},
    {"key": "break_even", "says": "Once a close is this many R ahead, the stop goes to the entry.", "kind": "number",
     "default": 1, "low": 0.1, "high": 100},
    {"key": "max_bars", "says": "Leaves at the next open after so many bars.", "kind": "whole", "default": 48, "low": 1,
     "high": MOST_BARS},
    {"key": "exit_hours", "says": "Leaves at the first open from the first hour on and enters nothing until the second, on the "
     "clock of the file.", "kind": "hours", "default": [21, 23], "low": 0, "high": 24},
    {"key": "exit_friday", "says": "Leaves at the first open on Friday from this hour on and enters nothing until Sunday.",
     "kind": "whole", "default": 20, "low": 0, "high": 23},
    {"key": "max_spread", "says": "No entry when the spread at the open is wider than so many pips.", "kind": "number",
     "default": 2, "low": 0.1, "high": 1000},
    {"key": "wait_after_exit", "says": "Bars without an entry after an exit.", "kind": "whole", "default": 4, "low": 0,
     "high": MOST_BARS},
    {"key": "wait_after_entry", "says": "Bars from one entry to the next, at least.", "kind": "whole", "default": 4, "low": 0,
     "high": MOST_BARS},
    {"key": "once_per", "says": "At most one entry in a trading day or week, which begins at 17:00 New York.", "kind": "choice",
     "default": "day", "choices": ["day", "week"]},
    {"key": "opposite", "says": "What a signal for the other side does to an open trade; reduce closes the oldest one.",
     "kind": "choice", "default": "ignore", "choices": ["ignore", "close", "reverse", "reduce"]},
    {"key": "add", "says": "More trades beside the open one, on the same side: at every signal, or once the close is add_step "
     "worse than the last entry.", "kind": "choice", "default": "signal", "choices": ["signal", "loss"]},
    {"key": "add_step", "says": "How much worse than the last entry the close has to be, for add: loss.",
     "kind": "distance", "default": "atr(14)"},
    {"key": "max_trades", "says": "Trades open at the same time, at most.", "kind": "whole", "default": 3, "low": 1, "high": 20},
    {"key": "after_loss", "says": "The risk of the next trade is multiplied by this after each loss in a row.", "kind": "number",
     "default": 2, "low": 1, "high": 10},
    {"key": "after_loss_most", "says": "The risk is never multiplied by more than this.", "kind": "number", "default": 4,
     "low": 1, "high": 100},
]
KNOWN = {one["key"]: one for one in KEYS}
DISTANCES = tuple(key for key, one in KNOWN.items() if one["kind"] == "distance")
WAYS_OUT = "trail", "break_even", "max_bars", "exit_hours", "exit_friday"


@dataclass(frozen=True)
class Plan:
    """The lines below `manage` with the numbers of one parameter set. None: that line is not there."""
    trail: np.ndarray | None = None                     # distances in price, one per bar; NaN where it is unknown
    break_even: float | None = None
    max_bars: int | None = None
    exit_hours: tuple | None = None                     # (from, to)
    exit_friday: int | None = None
    max_spread: float | None = None
    wait_after_exit: int | None = None
    wait_after_entry: int | None = None
    once_per: str | None = None
    opposite: str | None = None
    add: str | None = None
    add_step: np.ndarray | None = None
    max_trades: int | None = None
    after_loss: float | None = None
    after_loss_most: float | None = None
    enter: np.ndarray | None = None                     # bars whose close may open a trade, None for all; paper trading needs it

    def __post_init__(self):
        given = {key: [value] for key in KNOWN if (value := getattr(self, key)) is not None}
        if wrong := problems(given):
            raise ValueError("\n".join(f"{key}: {message}" for key, message in wrong))


def problems(given):
    """[(key, message)] for what is out of range, missing or does not go together. `given` is {key: every value it can take}; the
    values of a distance are not looked at."""
    out = []
    say = lambda key, message: out.append((key, message))
    most = lambda key: max(given.get(key, [0]))
    for key, values in given.items():
        one = KNOWN[key]
        if one["kind"] == "choice" and values[0] not in one["choices"]:
            say(key, f'This must be {", ".join(one["choices"][:-1])} or {one["choices"][-1]}, not "{str(values[0])[:20]}".')
        if "low" in one:
            low, high, whole = one["low"], one["high"], one["kind"] != "number"
            bad = [x for x in np.ravel(values) if not low <= x <= high or (whole and x != int(x))]
            if bad:
                say(key, f"This must be a {'whole number' if whole else 'number'} from {low} to {high}, not {bad[0]:g}.")
    if out:                                             # what follows would only repeat it
        return out
    if any((a - b) % 24 == 0 for a, b in given.get("exit_hours", [])):
        say("exit_hours", "These two hours are the same. Write from and to, for example [21, 23].")
    if most("max_trades") > 1 and "add" not in given:
        say("max_trades", "Nothing adds a second trade. Write add: signal or add: loss, or delete this.")
    if "add" in given and most("max_trades") < 2:
        say("add", "This adds nothing as long as only one trade may be open. Write max_trades: 2 or more.")
    if given.get("add") == ["loss"] and "add_step" not in given:
        say("add", 'add: loss needs the distance to the last entry. Write, for example, add_step: "atr(14)".')
    if "add_step" in given and given.get("add") != ["loss"]:
        say("add_step", "Only add: loss uses this. Write that, or delete this.")
    if "after_loss" in given and "after_loss_most" not in given:
        say("after_loss", "Without a limit the risk grows until the account is gone. Write, for example, after_loss_most: 4.")
    if "after_loss_most" in given and "after_loss" not in given:
        say("after_loss_most", "This limits after_loss, which is not there. Write, for example, after_loss: 2, or delete this.")
    if given.get("opposite") == ["reverse"] and most("wait_after_exit") > 0:
        say("wait_after_exit", "opposite: reverse enters at the open where it leaves, and this forbids that. Write "
                               "opposite: close, or delete this.")
    return out


def ways_out(signals):
    """(exit_long, exit_short, plan): what closes the trades of these signals, without anything that opens, adds or forbids one,
    so that other entries can be closed the same way. A signal for the other side becomes an exit rule if it closes trades."""
    plan, leave_long, leave_short = signals.plan, signals.exit_long, signals.exit_short
    if plan is None:
        return leave_long, leave_short, None
    if plan.opposite not in (None, "ignore"):
        leave_long, leave_short = leave_long | signals.short & ~signals.long, leave_short | signals.long & ~signals.short
    kept = {key: value for key in WAYS_OUT if (value := getattr(plan, key)) is not None}
    return leave_long, leave_short, Plan(**kept) if kept else None


def closed_time(time, begin, period, length):
    """(opens at which every trade has to go, opens at which none may begin). The time comes round every `period` seconds, first
    at `begin`, and lasts for `length`. If no bar opens in it, trades go at the first open after it."""
    since = time - begin
    times = since // period
    return np.diff(times, prepend=times[:1]) > 0, since % period < length


def calendar(bars, plan, cut):
    """(opens at which every trade has to go, opens at which none may begin, the day or week of each bar for `once_per`)."""
    time, spells, day = bars.time[cut], [], None
    if plan.exit_hours:
        first, last = plan.exit_hours
        spells.append(closed_time(time, first * HOUR, DAY, (last - first) % 24 * HOUR))
    if plan.exit_friday is not None:                    # until Sunday; 2 January 1970 was a Friday
        begin = plan.exit_friday * HOUR
        spells.append(closed_time(time, DAY + begin, WEEK, 2 * DAY - begin))
    if plan.once_per:
        day = trading_days(bars.utc[cut])
        day = (day + 3) // 7 if plan.once_per == "week" else day
    nothing = np.zeros(len(time), bool)
    return *(np.any([nothing, *spell], axis=0) for spell in (zip(*spells) if spells else ((), ()))), day


def multiple(trades, plan):
    """What the risk of the next trade is multiplied by, after the losses in a row that the closed trades end with."""
    times = 1.0
    for trade in reversed(trades if plan.after_loss else []):
        if trade.net >= 0 or times >= plan.after_loss_most:
            break
        times = min(times * plan.after_loss, plan.after_loss_most)
    return times


def simulate(bars, signals, costs, sizing, equity=10_000.0, start=0, end=None):
    """engine.simulate for signals with a plan. It looks only at bars with a signal and at bars with an open trade. All open
    trades are on the same side. The result has the trades in the order in which they were closed."""
    cut, plan, book = slice(start, end), signals.plan, Book(bars, costs, sizing, equity, start, end)
    view = lambda values: None if values is None else memoryview(np.ascontiguousarray(values))    # plain numbers, like a list
    column = lambda values: None if values is None else view(values[cut])
    long, short, stops, targets = (column(getattr(signals, name)) for name in ("long", "short", "stop", "target"))
    leaves = {0: None, 1: column(signals.exit_long), -1: column(signals.exit_short)}
    prices = {side: [view(values) for values in book.prices[side]] for side in (1, -1)}
    trail, step, allowed = column(plan.trail), column(plan.add_step), column(plan.enter)
    gone, shut, day = (view(values) for values in calendar(bars, plan, cut))
    by_open, open_spread, n = view(book.by_open), view(book.open_spread), len(book.opens)
    wishes = [*np.flatnonzero(signals.long[cut] | signals.short[cut]).tolist(), n]
    # A test with twice the costs has to take the same trades, so the spread is compared as the market had it.
    widest = inf if plan.max_spread is None else plan.max_spread * costs.pip * costs.spread_factor + TOUCH
    wait_exit, wait_entry, most = plan.wait_after_exit or 0, plan.wait_after_entry or 0, plan.max_trades or 1

    held, side, i = [], 0, 0                            # open trades, the oldest first; their side; the last bar that is over
    rested = 0                                          # first close that may decide an entry again after an exit
    entered, entry, today = -inf, 0.0, None             # bar, price and day of the last entry
    while True:
        if not held:
            i = wishes[bisect_left(wishes, i)]
            if i >= n - 1 or book.money[-1] <= 0:
                break
        j, both = i + 1, long[i] and short[i]

        # The close of bar i decides which trades leave, and whether one is opened.
        why = ["signal" if leaves[side][i] else "time" if gone[j] or j - p.entry_bar == plan.max_bars else None for p in held]
        stay = why.count(None)
        wish = 0 if both and stay else 1 if long[i] else -1 if short[i] else 0
        if stay and wish == -side and plan.opposite not in (None, "ignore"):
            enter, first = wish if plan.opposite == "reverse" else 0, why.index(None)
            why = [reason or ("opposite" if k == first or plan.opposite != "reduce" else None) for k, reason in enumerate(why)]
        elif stay:
            again = wish == side if plan.add == "signal" else step and 0 < step[i] <= entry - prices[side][3][i] + TOUCH
            enter = side if stay < most and again else 0
        else:
            enter = wish
        if any(why):
            rested = i + wait_exit
        late = i < rested

        if held:                                        # the open of bar j
            first, left = prices[side][0][j], []
            for p, reason in zip(held, why):
                if first <= p.stop + TOUCH:
                    book.leave(p, j, True, first, "gap", False)
                elif first >= p.target - TOUCH:
                    book.leave(p, j, True, p.target, "target", False)
                elif reason:
                    book.leave(p, j, True, first, reason, False)
                else:
                    left.append(p)
            if len(left) < len(held):
                rested = i + wait_exit
            held = left

        if enter and (allowed is None or allowed[i]):
            problem = ("waiting after an exit" if late else "waiting after an entry" if j - entered < wait_entry else
                       f"already an entry this {plan.once_per}" if day and day[j] == today else
                       "in the hours when trades are closed" if shut[j] else
                       "spread wider than max_spread" if open_spread[j] > widest else None)
            now = prices[enter][0][j]
            balance = book.money[-1] + sum(p.units * (now - p.entry) - p.units * book.fee
                                           - p.nightly * (by_open[j] - by_open[p.entry_bar]) for p in held)
            if problem:
                book.refuse(problem)
            elif balance > 0 and (p := book.enter(i, enter, both, stops[i], targets[i], balance, sum(p.units for p in held),
                                                  multiple(book.trades, plan))):
                held.append(p)
                side, entered, entry, today = enter, j, p.entry, day and day[j]

        if held:                                        # inside bar j, and its close
            _, worst, best, close = prices[side]
            low, high, last, left = worst[j], best[j], close[j], []
            for p in held:
                if low <= p.stop + TOUCH:
                    moved = p.stop > p.entry - p.distance + TOUCH
                    book.leave(p, j, False, p.stop, "moved" if moved else "stop", high >= p.target - TOUCH)
                elif high >= p.target - TOUCH:
                    book.leave(p, j, False, p.target, "target", False)
                elif j == n - 1:
                    book.leave(p, j, False, last, "end", False)
                else:
                    left.append(p)
                    p.best = max(p.best, last)
                    if trail and trail[j] > 0:
                        p.stop = max(p.stop, p.best - trail[j])
                    if plan.break_even and last >= p.entry + plan.break_even * p.distance - TOUCH:
                        p.stop = max(p.stop, p.entry)
            if len(left) < len(held):
                rested = j + wait_exit
            held = left
        i = j
    return book.result()
