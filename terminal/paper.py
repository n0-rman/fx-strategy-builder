"""Paper trading: a finished backtest goes on with its settings frozen, on the prices made after the person pressed Start.

Nothing here knows a broker, and nothing can place an order. A session holds what cannot be worked out again: when the person
pressed Start and Stop, and the bars each price file brought, with the moment they came in. Everything else is traded again from
the start each time, by the code that trades a backtest, so no figure can drift away from the record.
"""
from dataclasses import replace
from math import isclose

import numpy as np

from terminal import data, metrics, validate
from terminal.data import FIELDS, PRICES
from terminal.engine import simulate

ALERT, LIMIT = "95", "99"                               # percentiles of the deepest fall within a year, see validate.futures
SHARED, FEW, SHARE = 50, 5, 0.01                        # bars a file must share with the known ones; how many of them may differ
ROUNDING = 1e-9


# ---------- the record ----------

def start(session, now):
    """Trading begins, or begins again: the fall is counted from zero. A stretch that the limit had stopped ends here."""
    earlier = stop(session, now)["periods"] if session["periods"] else []
    return {**session, "periods": [*earlier, {"from": now, "to": None}]}


def stop(session, now):
    *earlier, last = session["periods"]
    return {**session, "periods": [*earlier, {**last, "to": last["to"] or now}]}


def known(session, bars):
    """The bars of the backtest and those that came in since."""
    came = [file["bars"] for file in session["files"] if "bars" in file]
    join = lambda name, old: np.concatenate([old, *(np.array(new[name], old.dtype) for new in came)])
    return replace(bars, **{name: join(name, getattr(bars, name)) for name in FIELDS})


def take(session, bars, new, name, now):
    """The session with what a price file adds to the bars it knows. Those stay as they are for good, whatever the file says
    about them. A file that does not fit is refused, and the session remembers why."""
    new = new.part(1, None)                             # a longer bar at the beginning of a file can lack its first hours
    begin, end = np.searchsorted(new.utc, [bars.utc[-1], now - new.step], side="right")
    if begin >= end:
        return session
    old, again = bars.part(np.searchsorted(bars.utc, new.utc[0]), None), new.cut(begin)
    _, i, j = np.intersect1d(old.utc, again.utc, return_indices=True)
    moved = np.any([getattr(old, price)[i] != getattr(again, price)[j] for price in PRICES], axis=0)
    differ, refused = len(old) - len(i) + int(moved.sum()), None       # a bar only the file has fills a hole of an earlier one
    if len(i) < SHARED:
        refused = (f"It has {len(i)} bars in common with the prices this session knows, and {SHARED} are needed to compare them. "
                   f"Load a file that begins well before {str(np.datetime64(int(bars.time[-1]), 's'))[:10]}.")
    elif (old.time[i] != again.time[j]).any():
        refused = "It is on another clock than the price file of the backtest."
    elif differ > max(FEW, SHARE * len(old)):
        refused = (f"{differ:,} of {len(old):,} bars are not the ones this session knows, so it seems to come from another "
                   "source. Load a file from the source of the backtest.")
    came = {field: getattr(new, field)[begin:end].tolist() for field in FIELDS}
    came["spread"] = [None if np.isnan(x) else x for x in came["spread"]]
    entry = {"at": now, "name": name} | ({"refused": refused} if refused else {"differ": differ, "bars": came})
    return {**session, "files": [*session["files"], entry]}


def history(session):
    """What happened, the oldest first: Start and Stop as the person pressed them, price files, alerts and automatic stops."""
    periods, files = session["periods"], session["files"]
    begun = {period["from"] for period in periods}
    return sorted([
        *({"at": moment, "kind": "start"} for moment in begun),
        *({"at": period["to"], "kind": "stop"} for period in periods if period["to"] and period["to"] not in begun),
        *({"at": f["at"], "kind": "refused", "name": f["name"], "text": f["refused"]} if "refused" in f else
          {"at": f["at"], "kind": "prices", "name": f["name"], "differ": f["differ"], "bars": len(f["bars"]["time"]),
           "last": f["bars"]["time"][-1]} for f in files),
        *session["result"]["events"]], key=lambda entry: entry["at"])


# ---------- what it did ----------

def replay(session, bars, strategy, kronos, costs, sizing, equity, used, limits):
    """Trades the session from its start to the last bar it knows. `used` are the settings the backtest froze and `limits` its
    `year_drawdown_r`. A bar counts if it opened after Start was pressed. After a Stop, what is open is closed at the first price
    that comes. A fall beyond the limit, counted in R after every closed trade, lets nothing more be opened."""
    n, place = len(bars), lambda moment: len(bars) if moment is None else int(np.searchsorted(bars.utc, moment))
    first = place(session["periods"][0]["from"])
    if kronos:
        kronos.first = max(kronos.first, first - 1)     # a cross looks one bar back; asking about older ones only takes time
    signals = strategy.signals(bars, used, kronos)
    enter, leave, events = np.zeros(n, bool), np.zeros(n, bool), []

    def allowed():
        """The signals without the entries that `enter` forbids. A plan is told which bars those are: it can add a trade without a
        signal, and a signal for the other side may still close one."""
        left = {"plan": replace(signals.plan, enter=enter)} if signals.plan else {
            "long": signals.long & enter, "short": signals.short & enter}
        return replace(signals, **left, exit_long=signals.exit_long | leave, exit_short=signals.exit_short | leave)
    for period in session["periods"]:
        a, b = place(period["from"]), place(period["to"])
        enter[a:b - 1] = True                           # what the close of bar b - 1 decides would open after the Stop
        leave[b - 1] |= period["to"] is not None
        state, total, highest, fall = "running" if a < n else "waiting", 0.0, 0.0, 0.0
        for t in simulate(bars, allowed(), costs, sizing, equity, first).trades if a < n else []:
            if t.reason == "end":
                break
            if t.signal < a:                            # an earlier period; a plan may look back at it
                continue
            total += t.r
            highest, before = max(highest, total), state
            fall = highest - total
            state = "limit" if fall > limits[LIMIT] + ROUNDING else "alert" if fall > limits[ALERT] + ROUNDING else "running"
            if state not in ("running", before):
                events.append({"at": int(bars.utc[t.exit_bar]), "kind": state, "fall": fall})
            if state == "limit":
                inside = t.reason in ("stop", "moved", "target")        # else at the open, and not even a trade the other way may
                enter[t.exit_bar - (not inside):] = False               # begin there; others that are open go on
                break
        if period["to"]:
            state = "stopped"
    found = {"state": state, "fall": fall, "events": events, "last": int(bars.time[-1]), "ended": int(bars.utc[-1]) + bars.step,
             "figures": None, "why": {}, "curve": None, "trades": [], "open": None}
    if first == n:
        return found

    stretch = validate.Stretch(first, n, used, allowed())
    run = validate.trade_through(bars, [stretch], costs, sizing, equity)
    closed = [t for t in run.trades if t.reason != "end"]
    still = run.trades[len(closed):]                    # the trade that is open now, if there is one
    for t in closed:
        own = signals.exit_long if t.side == 1 else signals.exit_short
        if t.reason == "signal" and not own[t.exit_bar - 1]:
            t.reason = "hand"
    for t in still:                                     # it was not closed, so the account has not paid for that yet
        run.equity[-1] += (t.slippage + t.commission) / 2
    days, rows = data.trading_days(bars.utc[first:]), validate.rows(bars, strategy, kronos, [stretch], run.trades)
    net, gross = metrics.figures(closed, days, run.equity), metrics.figures(closed, days, run.gross_equity, gross=True)
    why = gross.pop("why") | net.pop("why")
    return found | {"figures": {"net": net, "gross": gross}, "why": why, "curve": validate.curve(days, run),
                    "trades": rows[:len(closed)], "open": rows[-1] if still else None}


def kept(before, after):
    """Whether every trade recorded before is still there and came out the same."""
    return len(after) >= len(before) and all(
        old["signal"] == new["signal"] and isclose(old["r"], new["r"], abs_tol=1e-6) for old, new in zip(before, after))
