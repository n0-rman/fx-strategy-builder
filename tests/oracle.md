# Engine rules and hand-calculated trades

The test oracle for `terminal/engine.py`. The numbers were worked out by hand from the rules below, before any engine code existed.
Compare prices, money and R with a tolerance of 1e-6.
Where `docs/architecture.md` says something else, it wins. That is so once: an undefined target there means no target, not no trade (rule 7).

## Rules

Marked **design** (already in the spec), **new** (the spec was silent) or **changed** (the spec was contradictory or had a hole).

**1. Prices and spread** (design, per-bar part new). File prices are bid. Every bar has one spread in price units, `spread[i]`. A fixed spread is
the same number on every bar, so there is one code path. A file column in points becomes `points * pip / 10`; a missing or non-positive value
falls back to the instrument's fixed spread. When bars are combined into a longer timeframe, take the mean.
Such a column behaves like the bar's average, not its minimum, first or last value.

**2. Spread at an open** (new). An open is the boundary between two bars, so it uses the wider of the two:
`open_spread[i] = max(spread[i-1], spread[i])`, and `spread[0]` on the first bar. High, low and close of bar `i` use `spread[i]`.
An average understates the spread at the moment it jumps; the wider bar is the cheap correction.

**3. Levels** (design). `D` is the stop distance at the signal bar. Both levels are measured from the real entry fill. The target distance is
`target_r * D`, or the strategy's own price distance at the signal bar.

**4. Triggers and fills** (design, completed). `slip` is the slippage in price units, a fixed amount, always against the trade.

| | long | short |
|---|---|---|
| entry fill | open + open_spread + slip | open - slip |
| stop level, target level | fill - D, fill + target distance | fill + D, fill - target distance |
| at an open: past the stop if | open <= stop | open + open_spread >= stop |
| ... fill | open - slip | open + open_spread + slip |
| at an open: past the target if | open >= target | open + open_spread <= target |
| ... fill | target | target |
| exit signal: fill at the next open | open - slip | open + open_spread + slip |
| inside a bar: stop hit if | low <= stop | high + spread >= stop |
| ... fill | stop - slip | stop + slip |
| inside a bar: target hit if | high >= target | low + spread <= target |
| ... fill | target | target |
| last bar of the data: fill | close - slip | close + spread + slip |
| spread paid | open_spread of the entry bar | that of the exit: open_spread if it left at an open, else spread |

A touch counts. Compare with a tolerance of 1e-9 in favour of a touch: without it about 6% of exact stop touches on whole-pip prices are missed by
floating point, while target touches are not. Fills are never pulled back into the bar's range.

**5. Order in every bar** (design, completed).
1. Funding that fell due up to and including this open.
2. Open position, at the open: past the stop, else past the target, else exit signal from the previous close.
3. If flat now, and rule 6 allows it: entry signal from the previous close.
4. Open position, including one just opened: stop, else target, on the bar's high and low. Both touched = stop.
5. Last bar of the data: whatever is still open is closed at the close.
6. Record equity.

A gap exit at the open stands even if the rest of the bar touches the other level, because the open is known to come first.

**6. Signals** (changed). A signal is good for the next open only and is never queued. Whether an entry signal is taken is decided at its own close: there is
no position, or that position's exit signal fired at the same close. So a strategy can reverse at one open, also when that open is past the old stop. But a
position that is stopped or reaches its target at an open does not make room for an entry at that same open: nobody can see an open and still be filled at it.
(The spec says both "entries while in a position are ignored" and "pending exits, then pending entries"; taken alone, the first drops every reversal on a
crossing.) An exit signal counts only if the position was open at that close, so one on the entry's own signal bar does nothing.
Long and short entry signals on the same bar: no trade, counted as skipped.

**7. Valid stop** (changed). `open_spread + slip < D < entry fill`. Anything else, or undefined, is no trade, counted as skipped. A tighter stop
is already hit at the fill and a broker refuses it; under the spec as written it would be filled at a better price than the market. `D` above the price
is someone typing 20 for 20 pips. An undefined or non-positive target distance is also no trade.

**8. Size and 1R** (design, completed). Balance = start + net of all closed trades, including one closed at this same open.
`size = min(balance * risk / D, max_leverage * balance / entry fill)`. Not rounded to lots. `1R = size * D`, the real size even when capped, costs not included.

**9. Money** (design, completed). All in the quote currency. With entry bid = open of the entry bar, and exit bid = the bid at which the exit
happened (the fill with slippage removed, and for a short the spread removed):
- `gross = direction * size * (exit bid - entry bid)`
- `spread = size * spread paid`, once per trade, at the moment it buys
- `slippage = size * slip * 2`, or `* 1` if it left at the target
- `commission = size / lot * commission * 2`; the setting is money per lot **per side**
- `funding = size * entry fill * rate / 365 * nights`; the rate is what you **pay** per year, negative if you earn
- `net = gross - spread - slippage - commission - funding`, and it must equal `direction * size * (exit fill - entry fill) - commission - funding`
- `R = net / 1R`

**10. Nights** (design, completed). A rollover is 17:00 America/New_York on Monday to Friday. Wednesday counts 3, the others 1, Saturday and Sunday none.
Count them on the calendar; many have no bar in the file (every Friday's, for one).
- Left at an open: `entry time < rollover <= exit time`.
- Left inside a bar or at the last close: `entry time < rollover < end of that bar`, where the end is opening time + bar length.

So leaving at exactly 17:00 pays, entering at exactly 17:00 does not, and a rollover inside a long bar is assumed to have been held.

**11. Equity** (new). At each close: balance, plus the open profit at the price you could close at now (close for a long, close + spread for a short),
minus the entry side's commission, minus funding so far. The starting balance is the first point and the first peak.

**12. Recorded time** (new). Always the opening time of the bar in which the fill happened, also inside a bar and at the last close.

**13. Lost account** (new). If the balance is zero or less after a trade, that loss is recorded in full and no trade follows.

**14. File clock** (new). Bar times are converted to UTC before anything uses them. Pick the clock under which the most weeks open at Sunday 17:00 New York, out of
fixed offsets UTC-12 to UTC+14 and New York + 0 to 12 hours (brokers that follow US summer time); UTC wins a tie. Show it with its count and let the user
change it.

**15. Instrument** (new). Pip, lot, commission and funding come from the instrument the user confirmed, never from a silent default. Refuse a pip / price outside
1e-6 to 5e-4: EURUSD is 9e-5, USDJPY 7e-5, gold 4e-5, but EURUSD settings on a yen pair 7e-7.

## Defaults

Unless a case says otherwise: 30-minute bars, times UTC, start equity 10000, risk 0.01, max leverage 30, pip 0.0001, lot 100000 units,
spread 1 pip on every bar, slippage 0, commission 0, funding 0, `D` = 0.0020, `target_r` = 2.
Slippage, commission and funding are 0 where a trade does not list them. `check` is the net worked out a second way, from the two fills.

## Trades

### 1. Long, target

The signal comes at a close of 1.0997; the fill is at the next open, 1.1000. Bar 2 reaches 1.10405: enough for a target wrongly measured from
that open (1.1040), not for the real one.

| bar | time | open | high | low | close | signal at the close | equity |
|---|---|---|---|---|---|---|---|
| 0 | Tue 2026-12-08 10:00 | 1.0990 | 1.1002 | 1.0988 | 1.0997 | enter long | 10000.00 |
| 1 | Tue 2026-12-08 10:30 | 1.1000 | 1.1012 | 1.0992 | 1.1010 | | 10045.00 |
| 2 | Tue 2026-12-08 11:00 | 1.1010 | 1.10405 | 1.1005 | 1.1030 | | 10145.00 |
| 3 | Tue 2026-12-08 11:30 | 1.1030 | 1.1046 | 1.1020 | 1.1040 | | 10200.00 |
| 4 | Tue 2026-12-08 12:00 | 1.1040 | 1.1050 | 1.1035 | 1.1045 | | 10200.00 |

```
entry bar 1, long      1.1000 + 0.0001 = 1.1001
stop                   1.1001 - 0.0020 = 1.0981
target                 1.1001 + 2 * 0.0020 = 1.1041
exit bar 3, target     1.1041 = 1.1041
size                   10000 * 0.01 / 0.0020 = 50000
1R                     50000 * 0.0020 = 100.00
gross                  50000 * (1.1041 - 1.1000) = 205.00
spread                 50000 * 0.0001 = 5.00
net                    205.00 - 5.00 = 200.00
R                      200.00 / 100.00 = 2.00
check                  50000 * (1.1041 - 1.1001) = 200.00
```

### 2. Long, stop

Bar 2's low of 1.09805 reaches the real stop, not one wrongly measured from the open (1.0980). Bar 3 would have reached the target.

| bar | time | open | high | low | close | signal at the close | equity |
|---|---|---|---|---|---|---|---|
| 0 | Tue 2026-12-08 10:00 | 1.0990 | 1.1002 | 1.0988 | 1.1000 | enter long | 10000.00 |
| 1 | Tue 2026-12-08 10:30 | 1.1000 | 1.1012 | 1.0992 | 1.0995 | | 9970.00 |
| 2 | Tue 2026-12-08 11:00 | 1.0995 | 1.0998 | 1.09805 | 1.0990 | | 9900.00 |
| 3 | Tue 2026-12-08 11:30 | 1.0990 | 1.1060 | 1.0985 | 1.1050 | | 9900.00 |

```
entry bar 1, long      1.1000 + 0.0001 = 1.1001
stop                   1.1001 - 0.0020 = 1.0981
target                 1.1001 + 2 * 0.0020 = 1.1041
exit bar 2, stop       1.0981 = 1.0981
size                   10000 * 0.01 / 0.0020 = 50000
1R                     50000 * 0.0020 = 100.00
gross                  50000 * (1.0981 - 1.1000) = -95.00
spread                 50000 * 0.0001 = 5.00
net                    -95.00 - 5.00 = -100.00
R                      -100.00 / 100.00 = -1.00
check                  50000 * (1.0981 - 1.1001) = -100.00
```

### 3. Stop and target touched in one bar

| bar | time | open | high | low | close | signal at the close | equity |
|---|---|---|---|---|---|---|---|
| 0 | Tue 2026-12-08 10:00 | 1.0990 | 1.1002 | 1.0988 | 1.1000 | enter long | 10000.00 |
| 1 | Tue 2026-12-08 10:30 | 1.1000 | 1.1012 | 1.0992 | 1.1010 | | 10045.00 |
| 2 | Tue 2026-12-08 11:00 | 1.1010 | 1.1050 | 1.0975 | 1.1030 | | 9900.00 |
| 3 | Tue 2026-12-08 11:30 | 1.1030 | 1.1034 | 1.1026 | 1.1031 | | 9900.00 |

```
entry bar 1, long      1.1000 + 0.0001 = 1.1001
stop                   1.1001 - 0.0020 = 1.0981
target                 1.1001 + 2 * 0.0020 = 1.1041
exit bar 2, stop       1.0981 = 1.0981
size                   10000 * 0.01 / 0.0020 = 50000
1R                     50000 * 0.0020 = 100.00
gross                  50000 * (1.0981 - 1.1000) = -95.00
spread                 50000 * 0.0001 = 5.00
net                    -95.00 - 5.00 = -100.00
R                      -100.00 / 100.00 = -1.00
check                  50000 * (1.0981 - 1.1001) = -100.00
```

### 4. Gap through the stop, over a weekend

Filled at Sunday's open, not at the stop.

| bar | time | open | high | low | close | signal at the close | equity |
|---|---|---|---|---|---|---|---|
| 0 | Fri 2026-12-04 21:00 | 1.0990 | 1.1002 | 1.0988 | 1.1000 | enter long | 10000.00 |
| 1 | Fri 2026-12-04 21:30 | 1.1000 | 1.1008 | 1.0996 | 1.1005 | | 10020.00 |
| 2 | Sun 2026-12-06 22:00 | 1.0950 | 1.0990 | 1.0945 | 1.0985 | | 9745.00 |
| 3 | Sun 2026-12-06 22:30 | 1.0985 | 1.0990 | 1.0980 | 1.0988 | | 9745.00 |

```
entry bar 1, long      1.1000 + 0.0001 = 1.1001
stop                   1.1001 - 0.0020 = 1.0981
target                 1.1001 + 2 * 0.0020 = 1.1041
exit bar 2, stop       1.0950 = 1.0950
size                   10000 * 0.01 / 0.0020 = 50000
1R                     50000 * 0.0020 = 100.00
gross                  50000 * (1.0950 - 1.1000) = -250.00
spread                 50000 * 0.0001 = 5.00
net                    -250.00 - 5.00 = -255.00
R                      -255.00 / 100.00 = -2.55
check                  50000 * (1.0950 - 1.1001) = -255.00
```

### 5a. Gap through the target

Filled at the target, not at the better open.

| bar | time | open | high | low | close | signal at the close | equity |
|---|---|---|---|---|---|---|---|
| 0 | Tue 2026-12-08 10:00 | 1.0990 | 1.1002 | 1.0988 | 1.1000 | enter long | 10000.00 |
| 1 | Tue 2026-12-08 10:30 | 1.1000 | 1.1012 | 1.0992 | 1.1010 | | 10045.00 |
| 2 | Tue 2026-12-08 11:00 | 1.1060 | 1.1065 | 1.1052 | 1.1058 | | 10200.00 |
| 3 | Tue 2026-12-08 11:30 | 1.1058 | 1.1062 | 1.1050 | 1.1055 | | 10200.00 |

```
entry bar 1, long      1.1000 + 0.0001 = 1.1001
stop                   1.1001 - 0.0020 = 1.0981
target                 1.1001 + 2 * 0.0020 = 1.1041
exit bar 2, target     1.1041 = 1.1041
size                   10000 * 0.01 / 0.0020 = 50000
1R                     50000 * 0.0020 = 100.00
gross                  50000 * (1.1041 - 1.1000) = 205.00
spread                 50000 * 0.0001 = 5.00
net                    205.00 - 5.00 = 200.00
R                      200.00 / 100.00 = 2.00
check                  50000 * (1.1041 - 1.1001) = 200.00
```

### 5b. Gap through the target, then the stop level in the same bar

The open came first, so it is still the target. "Both touched = stop" is for bars where the order is unknown.

| bar | time | open | high | low | close | signal at the close | equity |
|---|---|---|---|---|---|---|---|
| 0 | Tue 2026-12-08 10:00 | 1.0990 | 1.1002 | 1.0988 | 1.1000 | enter long | 10000.00 |
| 1 | Tue 2026-12-08 10:30 | 1.1000 | 1.1012 | 1.0992 | 1.1010 | | 10045.00 |
| 2 | Tue 2026-12-08 11:00 | 1.1060 | 1.1065 | 1.0975 | 1.0980 | | 10200.00 |
| 3 | Tue 2026-12-08 11:30 | 1.0980 | 1.0985 | 1.0970 | 1.0978 | | 10200.00 |

```
entry bar 1, long      1.1000 + 0.0001 = 1.1001
stop                   1.1001 - 0.0020 = 1.0981
target                 1.1001 + 2 * 0.0020 = 1.1041
exit bar 2, target     1.1041 = 1.1041
size                   10000 * 0.01 / 0.0020 = 50000
1R                     50000 * 0.0020 = 100.00
gross                  50000 * (1.1041 - 1.1000) = 205.00
spread                 50000 * 0.0001 = 5.00
net                    205.00 - 5.00 = 200.00
R                      200.00 / 100.00 = 2.00
check                  50000 * (1.1041 - 1.1001) = 200.00
```

### 6a. Short, stopped only because of the spread

The bid peaks at 1.10195, half a pip short of the stop. The ask reaches 1.10205. Bar 3 would have reached the target.

| bar | time | open | high | low | close | signal at the close | equity |
|---|---|---|---|---|---|---|---|
| 0 | Tue 2026-12-08 10:00 | 1.1010 | 1.1012 | 1.0998 | 1.1000 | enter short | 10000.00 |
| 1 | Tue 2026-12-08 10:30 | 1.1000 | 1.1008 | 1.0988 | 1.0990 | | 10045.00 |
| 2 | Tue 2026-12-08 11:00 | 1.0990 | 1.10195 | 1.0985 | 1.1010 | | 9900.00 |
| 3 | Tue 2026-12-08 11:30 | 1.1010 | 1.1012 | 1.0950 | 1.0955 | | 9900.00 |

```
entry bar 1, short     1.1000 = 1.1000
stop                   1.1000 + 0.0020 = 1.1020
target                 1.1000 - 2 * 0.0020 = 1.0960
exit bar 2, stop       1.1020 = 1.1020
size                   10000 * 0.01 / 0.0020 = 50000
1R                     50000 * 0.0020 = 100.00
gross                  50000 * (1.1000 - (1.1020 - 0.0001)) = -95.00
spread                 50000 * 0.0001 = 5.00
net                    -95.00 - 5.00 = -100.00
R                      -100.00 / 100.00 = -1.00
check                  50000 * (1.1000 - 1.1020) = -100.00
```

### 6b. Short, gapped through the stop on the ask only

The bid opens at 1.10195, below the stop; the ask opens at 1.10205, above it. Filled at the ask's open.

| bar | time | open | high | low | close | signal at the close | equity |
|---|---|---|---|---|---|---|---|
| 0 | Tue 2026-12-08 10:00 | 1.1010 | 1.1012 | 1.0998 | 1.1000 | enter short | 10000.00 |
| 1 | Tue 2026-12-08 10:30 | 1.1000 | 1.1008 | 1.0988 | 1.0990 | | 10045.00 |
| 2 | Tue 2026-12-08 11:00 | 1.10195 | 1.1030 | 1.1010 | 1.1015 | | 9897.50 |
| 3 | Tue 2026-12-08 11:30 | 1.1015 | 1.1018 | 1.1008 | 1.1012 | | 9897.50 |

```
entry bar 1, short     1.1000 = 1.1000
stop                   1.1000 + 0.0020 = 1.1020
target                 1.1000 - 2 * 0.0020 = 1.0960
exit bar 2, stop       1.10195 + 0.0001 = 1.10205
size                   10000 * 0.01 / 0.0020 = 50000
1R                     50000 * 0.0020 = 100.00
gross                  50000 * (1.1000 - 1.10195) = -97.50
spread                 50000 * 0.0001 = 5.00
net                    -97.50 - 5.00 = -102.50
R                      -102.50 / 100.00 = -1.025
check                  50000 * (1.1000 - 1.10205) = -102.50
```

### 6c. Short, target only when the ask gets there

Bar 2's bid low of 1.09595 is past the target, its ask low of 1.09605 is not. Bar 3's ask low of 1.0959 is.

| bar | time | open | high | low | close | signal at the close | equity |
|---|---|---|---|---|---|---|---|
| 0 | Tue 2026-12-08 10:00 | 1.1010 | 1.1012 | 1.0998 | 1.1000 | enter short | 10000.00 |
| 1 | Tue 2026-12-08 10:30 | 1.1000 | 1.1008 | 1.0988 | 1.0990 | | 10045.00 |
| 2 | Tue 2026-12-08 11:00 | 1.0990 | 1.0995 | 1.09595 | 1.0965 | | 10170.00 |
| 3 | Tue 2026-12-08 11:30 | 1.0965 | 1.0968 | 1.0958 | 1.0962 | | 10200.00 |
| 4 | Tue 2026-12-08 12:00 | 1.0962 | 1.0966 | 1.0955 | 1.0960 | | 10200.00 |

```
entry bar 1, short     1.1000 = 1.1000
stop                   1.1000 + 0.0020 = 1.1020
target                 1.1000 - 2 * 0.0020 = 1.0960
exit bar 3, target     1.0960 = 1.0960
size                   10000 * 0.01 / 0.0020 = 50000
1R                     50000 * 0.0020 = 100.00
gross                  50000 * (1.1000 - (1.0960 - 0.0001)) = 205.00
spread                 50000 * 0.0001 = 5.00
net                    205.00 - 5.00 = 200.00
R                      200.00 / 100.00 = 2.00
check                  50000 * (1.1000 - 1.0960) = 200.00
```

### 7. Stop hit on the entry bar

Entry and exit have the same time.

| bar | time | open | high | low | close | signal at the close | equity |
|---|---|---|---|---|---|---|---|
| 0 | Tue 2026-12-08 10:00 | 1.0990 | 1.1002 | 1.0988 | 1.1000 | enter long | 10000.00 |
| 1 | Tue 2026-12-08 10:30 | 1.1000 | 1.1004 | 1.0975 | 1.0990 | | 9900.00 |
| 2 | Tue 2026-12-08 11:00 | 1.0990 | 1.1050 | 1.0985 | 1.1048 | | 9900.00 |

```
entry bar 1, long      1.1000 + 0.0001 = 1.1001
stop                   1.1001 - 0.0020 = 1.0981
target                 1.1001 + 2 * 0.0020 = 1.1041
exit bar 1, stop       1.0981 = 1.0981
size                   10000 * 0.01 / 0.0020 = 50000
1R                     50000 * 0.0020 = 100.00
gross                  50000 * (1.0981 - 1.1000) = -95.00
spread                 50000 * 0.0001 = 5.00
net                    -95.00 - 5.00 = -100.00
R                      -100.00 / 100.00 = -1.00
check                  50000 * (1.0981 - 1.1001) = -100.00
```

### 8a. Exit signal, long

Filled at the next open. Bar 3 also touches both levels, but the position is already gone.

| bar | time | open | high | low | close | signal at the close | equity |
|---|---|---|---|---|---|---|---|
| 0 | Tue 2026-12-08 10:00 | 1.0990 | 1.1002 | 1.0988 | 1.1000 | enter long | 10000.00 |
| 1 | Tue 2026-12-08 10:30 | 1.1000 | 1.1012 | 1.0992 | 1.1010 | | 10045.00 |
| 2 | Tue 2026-12-08 11:00 | 1.1010 | 1.1020 | 1.1005 | 1.1018 | exit long | 10085.00 |
| 3 | Tue 2026-12-08 11:30 | 1.1015 | 1.1050 | 1.0970 | 1.1000 | | 10070.00 |

```
entry bar 1, long      1.1000 + 0.0001 = 1.1001
stop                   1.1001 - 0.0020 = 1.0981
target                 1.1001 + 2 * 0.0020 = 1.1041
exit bar 3, signal     1.1015 = 1.1015
size                   10000 * 0.01 / 0.0020 = 50000
1R                     50000 * 0.0020 = 100.00
gross                  50000 * (1.1015 - 1.1000) = 75.00
spread                 50000 * 0.0001 = 5.00
net                    75.00 - 5.00 = 70.00
R                      70.00 / 100.00 = 0.70
check                  50000 * (1.1015 - 1.1001) = 70.00
```

### 8b. Exit signal, short

A short buys back at the ask.

| bar | time | open | high | low | close | signal at the close | equity |
|---|---|---|---|---|---|---|---|
| 0 | Tue 2026-12-08 10:00 | 1.1010 | 1.1012 | 1.0998 | 1.1000 | enter short | 10000.00 |
| 1 | Tue 2026-12-08 10:30 | 1.1000 | 1.1008 | 1.0988 | 1.0990 | | 10045.00 |
| 2 | Tue 2026-12-08 11:00 | 1.0990 | 1.0994 | 1.0980 | 1.0983 | exit short | 10080.00 |
| 3 | Tue 2026-12-08 11:30 | 1.0985 | 1.1030 | 1.0950 | 1.0990 | | 10070.00 |

```
entry bar 1, short     1.1000 = 1.1000
stop                   1.1000 + 0.0020 = 1.1020
target                 1.1000 - 2 * 0.0020 = 1.0960
exit bar 3, signal     1.0985 + 0.0001 = 1.0986
size                   10000 * 0.01 / 0.0020 = 50000
1R                     50000 * 0.0020 = 100.00
gross                  50000 * (1.1000 - 1.0985) = 75.00
spread                 50000 * 0.0001 = 5.00
net                    75.00 - 5.00 = 70.00
R                      70.00 / 100.00 = 0.70
check                  50000 * (1.1000 - 1.0986) = 70.00
```

### 8c. Exit signal at the close of the bar in which the stop was hit

The stop came first, inside bar 2. Nothing is left to sell at bar 3's worse open.

| bar | time | open | high | low | close | signal at the close | equity |
|---|---|---|---|---|---|---|---|
| 0 | Tue 2026-12-08 10:00 | 1.0990 | 1.1002 | 1.0988 | 1.1000 | enter long | 10000.00 |
| 1 | Tue 2026-12-08 10:30 | 1.1000 | 1.1012 | 1.0992 | 1.1010 | | 10045.00 |
| 2 | Tue 2026-12-08 11:00 | 1.1010 | 1.1012 | 1.0975 | 1.0978 | exit long | 9900.00 |
| 3 | Tue 2026-12-08 11:30 | 1.0960 | 1.0970 | 1.0955 | 1.0965 | | 9900.00 |

```
entry bar 1, long      1.1000 + 0.0001 = 1.1001
stop                   1.1001 - 0.0020 = 1.0981
target                 1.1001 + 2 * 0.0020 = 1.1041
exit bar 2, stop       1.0981 = 1.0981
size                   10000 * 0.01 / 0.0020 = 50000
1R                     50000 * 0.0020 = 100.00
gross                  50000 * (1.0981 - 1.1000) = -95.00
spread                 50000 * 0.0001 = 5.00
net                    -95.00 - 5.00 = -100.00
R                      -100.00 / 100.00 = -1.00
check                  50000 * (1.0981 - 1.1001) = -100.00
```

### 8d. Exit signal on the entry's own signal bar

There was no position at that close, so it does nothing: the trade is opened and lives on.

| bar | time | open | high | low | close | signal at the close | equity |
|---|---|---|---|---|---|---|---|
| 0 | Tue 2026-12-08 10:00 | 1.0990 | 1.1002 | 1.0988 | 1.1000 | enter long + exit long | 10000.00 |
| 1 | Tue 2026-12-08 10:30 | 1.1000 | 1.1012 | 1.0992 | 1.1010 | | 10045.00 |
| 2 | Tue 2026-12-08 11:00 | 1.1010 | 1.1046 | 1.1005 | 1.1040 | | 10200.00 |

```
entry bar 1, long      1.1000 + 0.0001 = 1.1001
stop                   1.1001 - 0.0020 = 1.0981
target                 1.1001 + 2 * 0.0020 = 1.1041
exit bar 2, target     1.1041 = 1.1041
size                   10000 * 0.01 / 0.0020 = 50000
1R                     50000 * 0.0020 = 100.00
gross                  50000 * (1.1041 - 1.1000) = 205.00
spread                 50000 * 0.0001 = 5.00
net                    205.00 - 5.00 = 200.00
R                      200.00 / 100.00 = 2.00
check                  50000 * (1.1041 - 1.1001) = 200.00
```

### 9a. Funding over a Wednesday, long

Settings: funding long 3.65 % a year.

New York is on winter time, so 17:00 is 22:00 UTC. Wednesday counts three nights, booked at bar 3's open.

| bar | time | open | high | low | close | signal at the close | equity |
|---|---|---|---|---|---|---|---|
| 0 | Wed 2026-12-09 20:30 | 1.0990 | 1.1001 | 1.0988 | 1.0999 | enter long | 10000.00 |
| 1 | Wed 2026-12-09 21:00 | 1.0999 | 1.1010 | 1.0995 | 1.1005 | | 10025.00 |
| 2 | Wed 2026-12-09 21:30 | 1.1005 | 1.1012 | 1.1000 | 1.1010 | | 10050.00 |
| 3 | Wed 2026-12-09 22:00 | 1.1010 | 1.1022 | 1.1006 | 1.1020 | exit long | 10083.50 |
| 4 | Wed 2026-12-09 22:30 | 1.1019 | 1.1025 | 1.1015 | 1.1022 | | 10078.50 |

```
entry bar 1, long      1.0999 + 0.0001 = 1.1000
stop                   1.1000 - 0.0020 = 1.0980
target                 1.1000 + 2 * 0.0020 = 1.1040
exit bar 4, signal     1.1019 = 1.1019
size                   10000 * 0.01 / 0.0020 = 50000
1R                     50000 * 0.0020 = 100.00
nights                 3 = 3
gross                  50000 * (1.1019 - 1.0999) = 100.00
spread                 50000 * 0.0001 = 5.00
funding                50000 * 1.1000 * 0.0365 / 365 * 3 = 16.50
net                    100.00 - 5.00 - 16.50 = 78.50
R                      78.50 / 100.00 = 0.785
check                  50000 * (1.1019 - 1.1000) - 16.50 = 78.50
```

### 9b. Leaving at exactly 17:00 New York still pays

Settings: funding long 3.65 % a year.

| bar | time | open | high | low | close | signal at the close | equity |
|---|---|---|---|---|---|---|---|
| 0 | Wed 2026-12-09 20:30 | 1.0990 | 1.1001 | 1.0988 | 1.0999 | enter long | 10000.00 |
| 1 | Wed 2026-12-09 21:00 | 1.0999 | 1.1010 | 1.0995 | 1.1005 | | 10025.00 |
| 2 | Wed 2026-12-09 21:30 | 1.1005 | 1.1012 | 1.1000 | 1.1010 | exit long | 10050.00 |
| 3 | Wed 2026-12-09 22:00 | 1.1010 | 1.1022 | 1.1006 | 1.1020 | | 10033.50 |

```
entry bar 1, long      1.0999 + 0.0001 = 1.1000
stop                   1.1000 - 0.0020 = 1.0980
target                 1.1000 + 2 * 0.0020 = 1.1040
exit bar 3, signal     1.1010 = 1.1010
size                   10000 * 0.01 / 0.0020 = 50000
1R                     50000 * 0.0020 = 100.00
nights                 3 = 3
gross                  50000 * (1.1010 - 1.0999) = 55.00
spread                 50000 * 0.0001 = 5.00
funding                50000 * 1.1000 * 0.0365 / 365 * 3 = 16.50
net                    55.00 - 5.00 - 16.50 = 33.50
R                      33.50 / 100.00 = 0.335
check                  50000 * (1.1010 - 1.1000) - 16.50 = 33.50
```

### 9c. Entering at exactly 17:00 New York does not pay

Settings: funding long 3.65 % a year.

| bar | time | open | high | low | close | signal at the close | equity |
|---|---|---|---|---|---|---|---|
| 0 | Wed 2026-12-09 21:30 | 1.0990 | 1.1001 | 1.0988 | 1.0999 | enter long | 10000.00 |
| 1 | Wed 2026-12-09 22:00 | 1.0999 | 1.1008 | 1.0995 | 1.1004 | | 10020.00 |
| 2 | Wed 2026-12-09 22:30 | 1.1004 | 1.1012 | 1.1001 | 1.1010 | exit long | 10050.00 |
| 3 | Wed 2026-12-09 23:00 | 1.1009 | 1.1014 | 1.1003 | 1.1008 | | 10045.00 |

```
entry bar 1, long      1.0999 + 0.0001 = 1.1000
stop                   1.1000 - 0.0020 = 1.0980
target                 1.1000 + 2 * 0.0020 = 1.1040
exit bar 3, signal     1.1009 = 1.1009
size                   10000 * 0.01 / 0.0020 = 50000
1R                     50000 * 0.0020 = 100.00
nights                 0 = 0
gross                  50000 * (1.1009 - 1.0999) = 50.00
spread                 50000 * 0.0001 = 5.00
net                    50.00 - 5.00 = 45.00
R                      45.00 / 100.00 = 0.45
check                  50000 * (1.1009 - 1.1000) = 45.00
```

### 9d. A short that earns funding

Settings: funding short -1.825 % a year.

A negative rate is money received, so the funding cost is negative and net is higher.

| bar | time | open | high | low | close | signal at the close | equity |
|---|---|---|---|---|---|---|---|
| 0 | Wed 2026-12-09 20:30 | 1.1010 | 1.1012 | 1.0998 | 1.1000 | enter short | 10000.00 |
| 1 | Wed 2026-12-09 21:00 | 1.1000 | 1.1006 | 1.0992 | 1.0995 | | 10020.00 |
| 2 | Wed 2026-12-09 21:30 | 1.0995 | 1.0999 | 1.0988 | 1.0990 | | 10045.00 |
| 3 | Wed 2026-12-09 22:00 | 1.0990 | 1.0994 | 1.0980 | 1.0985 | exit short | 10078.25 |
| 4 | Wed 2026-12-09 22:30 | 1.0985 | 1.0990 | 1.0978 | 1.0982 | | 10078.25 |

```
entry bar 1, short     1.1000 = 1.1000
stop                   1.1000 + 0.0020 = 1.1020
target                 1.1000 - 2 * 0.0020 = 1.0960
exit bar 4, signal     1.0985 + 0.0001 = 1.0986
size                   10000 * 0.01 / 0.0020 = 50000
1R                     50000 * 0.0020 = 100.00
nights                 3 = 3
gross                  50000 * (1.1000 - 1.0985) = 75.00
spread                 50000 * 0.0001 = 5.00
funding                50000 * 1.1000 * -0.01825 / 365 * 3 = -8.25
net                    75.00 - 5.00 - -8.25 = 78.25
R                      78.25 / 100.00 = 0.7825
check                  50000 * (1.1000 - 1.0986) - -8.25 = 78.25
```

### 9e. Rollover inside a 4-hour bar

Settings: bars of 240 minutes, funding long 3.65 % a year.

17:00 New York is 22:00 UTC, inside bar 2, and so is the stop. The order is unknown, so the three nights are charged.

| bar | time | open | high | low | close | signal at the close | equity |
|---|---|---|---|---|---|---|---|
| 0 | Wed 2026-12-09 12:00 | 1.0990 | 1.1001 | 1.0988 | 1.0999 | enter long | 10000.00 |
| 1 | Wed 2026-12-09 16:00 | 1.0999 | 1.1010 | 1.0995 | 1.1005 | | 10025.00 |
| 2 | Wed 2026-12-09 20:00 | 1.1005 | 1.1008 | 1.0975 | 1.0985 | | 9883.50 |
| 3 | Thu 2026-12-10 00:00 | 1.0985 | 1.0990 | 1.0980 | 1.0988 | | 9883.50 |

```
entry bar 1, long      1.0999 + 0.0001 = 1.1000
stop                   1.1000 - 0.0020 = 1.0980
target                 1.1000 + 2 * 0.0020 = 1.1040
exit bar 2, stop       1.0980 = 1.0980
size                   10000 * 0.01 / 0.0020 = 50000
1R                     50000 * 0.0020 = 100.00
nights                 3 = 3
gross                  50000 * (1.0980 - 1.0999) = -95.00
spread                 50000 * 0.0001 = 5.00
funding                50000 * 1.1000 * 0.0365 / 365 * 3 = 16.50
net                    -95.00 - 5.00 - 16.50 = -116.50
R                      -116.50 / 100.00 = -1.165
check                  50000 * (1.0980 - 1.1000) - 16.50 = -116.50
```

### 10a. Funding across the US clock change in March

Settings: funding long 3.65 % a year.

New York changes on Sunday 2026-03-08. Friday's rollover is 22:00 UTC (no bar there: the week ends), Monday's is 21:00 UTC. Two nights.
A fixed 22:00 UTC finds only Friday's, a fixed 21:00 UTC only Monday's. The file has a hole on Sunday night, which must not matter.

| bar | time | open | high | low | close | signal at the close | equity |
|---|---|---|---|---|---|---|---|
| 0 | Fri 2026-03-06 21:00 | 1.0990 | 1.1001 | 1.0988 | 1.0999 | enter long | 10000.00 |
| 1 | Fri 2026-03-06 21:30 | 1.0999 | 1.1008 | 1.0995 | 1.1004 | | 10020.00 |
| 2 | Sun 2026-03-08 21:00 | 1.1006 | 1.1010 | 1.1000 | 1.1008 | | 10034.50 |
| 3 | Mon 2026-03-09 20:30 | 1.1008 | 1.1012 | 1.1002 | 1.1010 | | 10044.50 |
| 4 | Mon 2026-03-09 21:00 | 1.1010 | 1.1015 | 1.1005 | 1.1012 | exit long | 10049.00 |
| 5 | Mon 2026-03-09 21:30 | 1.1011 | 1.1016 | 1.1006 | 1.1010 | | 10044.00 |

```
entry bar 1, long      1.0999 + 0.0001 = 1.1000
stop                   1.1000 - 0.0020 = 1.0980
target                 1.1000 + 2 * 0.0020 = 1.1040
exit bar 5, signal     1.1011 = 1.1011
size                   10000 * 0.01 / 0.0020 = 50000
1R                     50000 * 0.0020 = 100.00
nights                 1 + 1 = 2
gross                  50000 * (1.1011 - 1.0999) = 60.00
spread                 50000 * 0.0001 = 5.00
funding                50000 * 1.1000 * 0.0365 / 365 * 2 = 11.00
net                    60.00 - 5.00 - 11.00 = 44.00
R                      44.00 / 100.00 = 0.44
check                  50000 * (1.1011 - 1.1000) - 11.00 = 44.00
```

### 10b. Funding across the US clock change in November

Settings: funding long 3.65 % a year.

New York changes on Sunday 2026-11-01. Friday's rollover is 21:00 UTC, Monday's 22:00 UTC, after the exit. One night. A fixed 21:00 UTC finds two.

| bar | time | open | high | low | close | signal at the close | equity |
|---|---|---|---|---|---|---|---|
| 0 | Fri 2026-10-30 20:00 | 1.0990 | 1.1001 | 1.0988 | 1.0999 | enter long | 10000.00 |
| 1 | Fri 2026-10-30 20:30 | 1.0999 | 1.1008 | 1.0995 | 1.1004 | | 10020.00 |
| 2 | Sun 2026-11-01 22:00 | 1.1006 | 1.1010 | 1.1000 | 1.1008 | | 10034.50 |
| 3 | Mon 2026-11-02 21:00 | 1.1008 | 1.1012 | 1.1002 | 1.1010 | exit long | 10044.50 |
| 4 | Mon 2026-11-02 21:30 | 1.1011 | 1.1016 | 1.1006 | 1.1010 | | 10049.50 |

```
entry bar 1, long      1.0999 + 0.0001 = 1.1000
stop                   1.1000 - 0.0020 = 1.0980
target                 1.1000 + 2 * 0.0020 = 1.1040
exit bar 4, signal     1.1011 = 1.1011
size                   10000 * 0.01 / 0.0020 = 50000
1R                     50000 * 0.0020 = 100.00
nights                 1 = 1
gross                  50000 * (1.1011 - 1.0999) = 60.00
spread                 50000 * 0.0001 = 5.00
funding                50000 * 1.1000 * 0.0365 / 365 * 1 = 5.50
net                    60.00 - 5.00 - 5.50 = 49.50
R                      49.50 / 100.00 = 0.495
check                  50000 * (1.1011 - 1.1000) - 5.50 = 49.50
```

### 11a. Commission and slippage, long at the target

Settings: slippage 0.5 pip, commission 3.50.

Slippage once (a target is a limit order), commission twice. The entry side's commission is in the equity from bar 1.

| bar | time | open | high | low | close | signal at the close | equity |
|---|---|---|---|---|---|---|---|
| 0 | Tue 2026-12-08 10:00 | 1.0990 | 1.1002 | 1.0988 | 1.1000 | enter long | 10000.00 |
| 1 | Tue 2026-12-08 10:30 | 1.1000 | 1.1012 | 1.0992 | 1.1010 | | 10040.75 |
| 2 | Tue 2026-12-08 11:00 | 1.1010 | 1.1046 | 1.1005 | 1.1040 | | 10196.50 |
| 3 | Tue 2026-12-08 11:30 | 1.1040 | 1.1045 | 1.1032 | 1.1038 | | 10196.50 |

```
entry bar 1, long      1.1000 + 0.0001 + 0.00005 = 1.10015
stop                   1.10015 - 0.0020 = 1.09815
target                 1.10015 + 2 * 0.0020 = 1.10415
exit bar 2, target     1.10415 = 1.10415
size                   10000 * 0.01 / 0.0020 = 50000
1R                     50000 * 0.0020 = 100.00
gross                  50000 * (1.10415 - 1.1000) = 207.50
spread                 50000 * 0.0001 = 5.00
slippage               50000 * 0.00005 = 2.50
commission             50000 / 100000 * 3.50 * 2 = 3.50
net                    207.50 - 5.00 - 2.50 - 3.50 = 196.50
R                      196.50 / 100.00 = 1.965
check                  50000 * (1.10415 - 1.10015) - 3.50 = 196.50
```

### 11b. Stop filled below the bar's low

Settings: slippage 0.5 pip, commission 3.50.

The bar's low is 1.09812 and the fill 1.0981. It is not pulled back into the bar.

| bar | time | open | high | low | close | signal at the close | equity |
|---|---|---|---|---|---|---|---|
| 0 | Tue 2026-12-08 10:00 | 1.0990 | 1.1002 | 1.0988 | 1.1000 | enter long | 10000.00 |
| 1 | Tue 2026-12-08 10:30 | 1.1000 | 1.1012 | 1.0992 | 1.1010 | | 10040.75 |
| 2 | Tue 2026-12-08 11:00 | 1.1010 | 1.1012 | 1.09812 | 1.0990 | | 9894.00 |
| 3 | Tue 2026-12-08 11:30 | 1.0990 | 1.0995 | 1.0985 | 1.0992 | | 9894.00 |

```
entry bar 1, long      1.1000 + 0.0001 + 0.00005 = 1.10015
stop                   1.10015 - 0.0020 = 1.09815
target                 1.10015 + 2 * 0.0020 = 1.10415
exit bar 2, stop       1.09815 - 0.00005 = 1.0981
size                   10000 * 0.01 / 0.0020 = 50000
1R                     50000 * 0.0020 = 100.00
gross                  50000 * (1.09815 - 1.1000) = -92.50
spread                 50000 * 0.0001 = 5.00
slippage               50000 * 0.00005 * 2 = 5.00
commission             50000 / 100000 * 3.50 * 2 = 3.50
net                    -92.50 - 5.00 - 5.00 - 3.50 = -106.00
R                      -106.00 / 100.00 = -1.06
check                  50000 * (1.0981 - 1.10015) - 3.50 = -106.00
```

### 11c. Short gapped through its stop, all price costs

Settings: slippage 0.5 pip, commission 3.50.

| bar | time | open | high | low | close | signal at the close | equity |
|---|---|---|---|---|---|---|---|
| 0 | Tue 2026-12-08 10:00 | 1.1010 | 1.1012 | 1.0998 | 1.1000 | enter short | 10000.00 |
| 1 | Tue 2026-12-08 10:30 | 1.1000 | 1.1008 | 1.0988 | 1.0990 | | 10040.75 |
| 2 | Tue 2026-12-08 11:00 | 1.1030 | 1.1035 | 1.1022 | 1.1028 | | 9836.50 |
| 3 | Tue 2026-12-08 11:30 | 1.1028 | 1.1032 | 1.1020 | 1.1025 | | 9836.50 |

```
entry bar 1, short     1.1000 - 0.00005 = 1.09995
stop                   1.09995 + 0.0020 = 1.10195
target                 1.09995 - 2 * 0.0020 = 1.09595
exit bar 2, stop       1.1030 + 0.0001 + 0.00005 = 1.10315
size                   10000 * 0.01 / 0.0020 = 50000
1R                     50000 * 0.0020 = 100.00
gross                  50000 * (1.1000 - 1.1030) = -150.00
spread                 50000 * 0.0001 = 5.00
slippage               50000 * 0.00005 * 2 = 5.00
commission             50000 / 100000 * 3.50 * 2 = 3.50
net                    -150.00 - 5.00 - 5.00 - 3.50 = -163.50
R                      -163.50 / 100.00 = -1.635
check                  50000 * (1.09995 - 1.10315) - 3.50 = -163.50
```

### 12a. Leverage cap

Risking 100 on a 3-pip stop would need 333333 units, 40 times the account. Capped at 30 times. 1R is what is really at risk, 75, so a clean stop is still -1R.

| bar | time | open | high | low | close | signal at the close | equity |
|---|---|---|---|---|---|---|---|
| 0 | Tue 2026-12-08 10:00 | 1.1995 | 1.2000 | 1.1994 | 1.1999 | enter long, D 0.0003 | 10000.00 |
| 1 | Tue 2026-12-08 10:30 | 1.1999 | 1.2003 | 1.1998 | 1.2001 | | 10025.00 |
| 2 | Tue 2026-12-08 11:00 | 1.2001 | 1.2002 | 1.1996 | 1.1998 | | 9925.00 |
| 3 | Tue 2026-12-08 11:30 | 1.1998 | 1.2001 | 1.1995 | 1.2000 | | 9925.00 |

```
entry bar 1, long      1.1999 + 0.0001 = 1.2000
stop                   1.2000 - 0.0003 = 1.1997
target                 1.2000 + 2 * 0.0003 = 1.2006
exit bar 2, stop       1.1997 = 1.1997
size                   min(10000 * 0.01 / 0.0003, 30 * 10000 / 1.2000) = 250000
1R                     250000 * 0.0003 = 75.00
gross                  250000 * (1.1997 - 1.1999) = -50.00
spread                 250000 * 0.0001 = 25.00
net                    -50.00 - 25.00 = -75.00
R                      -75.00 / 75.00 = -1.00
check                  250000 * (1.1997 - 1.2000) = -75.00
```

### 12b. Lost account

The same capped trade meets a 480-pip weekend gap. The loss is recorded in full and the next signal is not traded.

| bar | time | open | high | low | close | signal at the close | equity |
|---|---|---|---|---|---|---|---|
| 0 | Fri 2026-12-04 21:00 | 1.1995 | 1.2000 | 1.1994 | 1.1999 | enter long, D 0.0003 | 10000.00 |
| 1 | Fri 2026-12-04 21:30 | 1.1999 | 1.2003 | 1.1998 | 1.2001 | | 10025.00 |
| 2 | Sun 2026-12-06 22:00 | 1.1520 | 1.1530 | 1.1510 | 1.1525 | enter long | -2000.00 |
| 3 | Sun 2026-12-06 22:30 | 1.1525 | 1.1530 | 1.1515 | 1.1528 | | -2000.00 |

```
entry bar 1, long      1.1999 + 0.0001 = 1.2000
stop                   1.2000 - 0.0003 = 1.1997
target                 1.2000 + 2 * 0.0003 = 1.2006
exit bar 2, stop       1.1520 = 1.1520
size                   min(10000 * 0.01 / 0.0003, 30 * 10000 / 1.2000) = 250000
1R                     250000 * 0.0003 = 75.00
gross                  250000 * (1.1520 - 1.1999) = -11975.00
spread                 250000 * 0.0001 = 25.00
net                    -11975.00 - 25.00 = -12000.00
R                      -12000.00 / 75.00 = -160.00
check                  250000 * (1.1520 - 1.2000) = -12000.00
```

### 13a. Stop undefined or zero, then a valid one

Skipped: 2 no valid stop.

| bar | time | open | high | low | close | signal at the close | equity |
|---|---|---|---|---|---|---|---|
| 0 | Tue 2026-12-08 10:00 | 1.0990 | 1.1002 | 1.0988 | 1.1000 | enter long, D undefined | 10000.00 |
| 1 | Tue 2026-12-08 10:30 | 1.1000 | 1.1006 | 1.0994 | 1.1002 | enter long, D 0 | 10000.00 |
| 2 | Tue 2026-12-08 11:00 | 1.1002 | 1.1008 | 1.0996 | 1.1000 | enter long | 10000.00 |
| 3 | Tue 2026-12-08 11:30 | 1.1000 | 1.1012 | 1.0992 | 1.1010 | | 10045.00 |
| 4 | Tue 2026-12-08 12:00 | 1.1010 | 1.1046 | 1.1005 | 1.1040 | | 10200.00 |

```
entry bar 3, long      1.1000 + 0.0001 = 1.1001
stop                   1.1001 - 0.0020 = 1.0981
target                 1.1001 + 2 * 0.0020 = 1.1041
exit bar 4, target     1.1041 = 1.1041
size                   10000 * 0.01 / 0.0020 = 50000
1R                     50000 * 0.0020 = 100.00
gross                  50000 * (1.1041 - 1.1000) = 205.00
spread                 50000 * 0.0001 = 5.00
net                    205.00 - 5.00 = 200.00
R                      200.00 / 100.00 = 2.00
check                  50000 * (1.1041 - 1.1001) = 200.00
```

### 13b. Stop inside the spread, or wider than the price

Settings: slippage 0.5 pip.

0.00015 is exactly spread + slippage, so that stop would be hit at the fill. `D 20` is 20 pips typed as a price. Skipped: 3 no valid stop. No trades.

| bar | time | open | high | low | close | signal at the close | equity |
|---|---|---|---|---|---|---|---|
| 0 | Tue 2026-12-08 10:00 | 1.0990 | 1.1002 | 1.0988 | 1.1000 | enter long, D 0.00015 | 10000.00 |
| 1 | Tue 2026-12-08 10:30 | 1.1000 | 1.1006 | 1.0994 | 1.1002 | enter short, D 0.00015 | 10000.00 |
| 2 | Tue 2026-12-08 11:00 | 1.1002 | 1.1008 | 1.0996 | 1.1000 | enter long, D 20 | 10000.00 |
| 3 | Tue 2026-12-08 11:30 | 1.1000 | 1.1012 | 1.0992 | 1.1010 | | 10000.00 |

### 13c. Long and short signal on the same bar

Skipped: 1 both directions. No trades.

| bar | time | open | high | low | close | signal at the close | equity |
|---|---|---|---|---|---|---|---|
| 0 | Tue 2026-12-08 10:00 | 1.0990 | 1.1002 | 1.0988 | 1.1000 | enter long + enter short | 10000.00 |
| 1 | Tue 2026-12-08 10:30 | 1.1000 | 1.1046 | 1.0994 | 1.1040 | | 10000.00 |
| 2 | Tue 2026-12-08 11:00 | 1.1040 | 1.1044 | 1.0996 | 1.1000 | | 10000.00 |

### 14a. Long still open at the end of the data

Settings: slippage 0.5 pip, commission 3.50.

Closed like any market order: slippage and commission included, trade flagged. A signal on the last bar is never filled.

| bar | time | open | high | low | close | signal at the close | equity |
|---|---|---|---|---|---|---|---|
| 0 | Tue 2026-12-08 10:00 | 1.0990 | 1.1002 | 1.0988 | 1.1000 | enter long | 10000.00 |
| 1 | Tue 2026-12-08 10:30 | 1.1000 | 1.1012 | 1.0992 | 1.1010 | | 10040.75 |
| 2 | Tue 2026-12-08 11:00 | 1.1010 | 1.1020 | 1.1005 | 1.1015 | enter long | 10061.50 |

```
entry bar 1, long      1.1000 + 0.0001 + 0.00005 = 1.10015
stop                   1.10015 - 0.0020 = 1.09815
target                 1.10015 + 2 * 0.0020 = 1.10415
exit bar 2, end of data  1.1015 - 0.00005 = 1.10145
size                   10000 * 0.01 / 0.0020 = 50000
1R                     50000 * 0.0020 = 100.00
gross                  50000 * (1.1015 - 1.1000) = 75.00
spread                 50000 * 0.0001 = 5.00
slippage               50000 * 0.00005 * 2 = 5.00
commission             50000 / 100000 * 3.50 * 2 = 3.50
net                    75.00 - 5.00 - 5.00 - 3.50 = 61.50
R                      61.50 / 100.00 = 0.615
check                  50000 * (1.10145 - 1.10015) - 3.50 = 61.50
```

### 14b. Short still open at the end of the data

Settings: slippage 0.5 pip, commission 3.50.

| bar | time | open | high | low | close | signal at the close | equity |
|---|---|---|---|---|---|---|---|
| 0 | Tue 2026-12-08 10:00 | 1.1010 | 1.1012 | 1.0998 | 1.1000 | enter short | 10000.00 |
| 1 | Tue 2026-12-08 10:30 | 1.1000 | 1.1008 | 1.0988 | 1.0990 | | 10040.75 |
| 2 | Tue 2026-12-08 11:00 | 1.0990 | 1.0994 | 1.0980 | 1.0985 | | 10061.50 |

```
entry bar 1, short     1.1000 - 0.00005 = 1.09995
stop                   1.09995 + 0.0020 = 1.10195
target                 1.09995 - 2 * 0.0020 = 1.09595
exit bar 2, end of data  1.0985 + 0.0001 + 0.00005 = 1.09865
size                   10000 * 0.01 / 0.0020 = 50000
1R                     50000 * 0.0020 = 100.00
gross                  50000 * (1.1000 - 1.0985) = 75.00
spread                 50000 * 0.0001 = 5.00
slippage               50000 * 0.00005 * 2 = 5.00
commission             50000 / 100000 * 3.50 * 2 = 3.50
net                    75.00 - 5.00 - 5.00 - 3.50 = 61.50
R                      61.50 / 100.00 = 0.615
check                  50000 * (1.09995 - 1.09865) - 3.50 = 61.50
```

### 15. Reversal at one open, sized from the new balance

Bar 3's open closes the long, then opens the short. The short's size uses 10070, not 10000.

| bar | time | open | high | low | close | signal at the close | equity |
|---|---|---|---|---|---|---|---|
| 0 | Tue 2026-12-08 10:00 | 1.0990 | 1.1002 | 1.0988 | 1.1000 | enter long | 10000.00 |
| 1 | Tue 2026-12-08 10:30 | 1.1000 | 1.1012 | 1.0992 | 1.1010 | | 10045.00 |
| 2 | Tue 2026-12-08 11:00 | 1.1010 | 1.1020 | 1.1005 | 1.1018 | exit long + enter short | 10085.00 |
| 3 | Tue 2026-12-08 11:30 | 1.1015 | 1.1019 | 1.0990 | 1.1000 | | 10140.49 |
| 4 | Tue 2026-12-08 12:00 | 1.1000 | 1.1002 | 1.0970 | 1.0980 | | 10271.40 |
| 5 | Tue 2026-12-08 12:30 | 1.0980 | 1.0985 | 1.0972 | 1.0978 | | 10271.40 |

```
entry bar 1, long      1.1000 + 0.0001 = 1.1001
stop                   1.1001 - 0.0020 = 1.0981
target                 1.1001 + 2 * 0.0020 = 1.1041
exit bar 3, signal     1.1015 = 1.1015
size                   10000 * 0.01 / 0.0020 = 50000
1R                     50000 * 0.0020 = 100.00
gross                  50000 * (1.1015 - 1.1000) = 75.00
spread                 50000 * 0.0001 = 5.00
net                    75.00 - 5.00 = 70.00
R                      70.00 / 100.00 = 0.70
check                  50000 * (1.1015 - 1.1001) = 70.00
```

```
entry bar 3, short     1.1015 = 1.1015
stop                   1.1015 + 0.0020 = 1.1035
target                 1.1015 - 2 * 0.0020 = 1.0975
exit bar 4, target     1.0975 = 1.0975
size                   (10000 + 70) * 0.01 / 0.0020 = 50350
1R                     50350 * 0.0020 = 100.70
gross                  50350 * (1.1015 - (1.0975 - 0.0001)) = 206.435
spread                 50350 * 0.0001 = 5.035
net                    206.435 - 5.035 = 201.40
R                      201.40 / 100.70 = 2.00
check                  50350 * (1.1015 - 1.0975) = 201.40
```

### 15b. Reversal when the open is also past the old stop

The exit signal fired at bar 2's close, so the reversal was already decided. The long leaves at the open as a stop, the short enters at the same open.

| bar | time | open | high | low | close | signal at the close | equity |
|---|---|---|---|---|---|---|---|
| 0 | Tue 2026-12-08 10:00 | 1.0990 | 1.1002 | 1.0988 | 1.1000 | enter long | 10000.00 |
| 1 | Tue 2026-12-08 10:30 | 1.1000 | 1.1012 | 1.0992 | 1.1010 | | 10045.00 |
| 2 | Tue 2026-12-08 11:00 | 1.1010 | 1.1012 | 1.0990 | 1.0995 | exit long + enter short | 9970.00 |
| 3 | Tue 2026-12-08 11:30 | 1.0961 | 1.0965 | 1.0940 | 1.0950 | | 9849.00 |
| 4 | Tue 2026-12-08 12:00 | 1.0950 | 1.0952 | 1.0915 | 1.0925 | | 9996.00 |

```
entry bar 1, long      1.1000 + 0.0001 = 1.1001
stop                   1.1001 - 0.0020 = 1.0981
target                 1.1001 + 2 * 0.0020 = 1.1041
exit bar 3, stop       1.0961 = 1.0961
size                   10000 * 0.01 / 0.0020 = 50000
1R                     50000 * 0.0020 = 100.00
gross                  50000 * (1.0961 - 1.1000) = -195.00
spread                 50000 * 0.0001 = 5.00
net                    -195.00 - 5.00 = -200.00
R                      -200.00 / 100.00 = -2.00
check                  50000 * (1.0961 - 1.1001) = -200.00
```

```
entry bar 3, short     1.0961 = 1.0961
stop                   1.0961 + 0.0020 = 1.0981
target                 1.0961 - 2 * 0.0020 = 1.0921
exit bar 4, target     1.0921 = 1.0921
size                   (10000 - 200) * 0.01 / 0.0020 = 49000
1R                     49000 * 0.0020 = 98.00
gross                  49000 * (1.0961 - (1.0921 - 0.0001)) = 200.90
spread                 49000 * 0.0001 = 4.90
net                    200.90 - 4.90 = 196.00
R                      196.00 / 98.00 = 2.00
check                  49000 * (1.0961 - 1.0921) = 196.00
```

### 16a. A signal while in a position is dropped, not queued

Bar 1's signal finds a position at bar 2's open and is gone. After the stop inside bar 2 nothing is waiting, so bar 3 opens no trade.

| bar | time | open | high | low | close | signal at the close | equity |
|---|---|---|---|---|---|---|---|
| 0 | Tue 2026-12-08 10:00 | 1.0990 | 1.1002 | 1.0988 | 1.1000 | enter long | 10000.00 |
| 1 | Tue 2026-12-08 10:30 | 1.1000 | 1.1012 | 1.0992 | 1.0995 | enter long | 9970.00 |
| 2 | Tue 2026-12-08 11:00 | 1.0995 | 1.0998 | 1.0975 | 1.0988 | | 9900.00 |
| 3 | Tue 2026-12-08 11:30 | 1.0990 | 1.1040 | 1.0984 | 1.1035 | | 9900.00 |

```
entry bar 1, long      1.1000 + 0.0001 = 1.1001
stop                   1.1001 - 0.0020 = 1.0981
target                 1.1001 + 2 * 0.0020 = 1.1041
exit bar 2, stop       1.0981 = 1.0981
size                   10000 * 0.01 / 0.0020 = 50000
1R                     50000 * 0.0020 = 100.00
gross                  50000 * (1.0981 - 1.1000) = -95.00
spread                 50000 * 0.0001 = 5.00
net                    -95.00 - 5.00 = -100.00
R                      -100.00 / 100.00 = -1.00
check                  50000 * (1.0981 - 1.1001) = -100.00
```

### 16b. Back in after a stop inside a bar

The position is gone by bar 2's close, so bar 2's signal counts. The earliest way back in is bar 3's open. Sized from 9900.

| bar | time | open | high | low | close | signal at the close | equity |
|---|---|---|---|---|---|---|---|
| 0 | Tue 2026-12-08 10:00 | 1.0990 | 1.1002 | 1.0988 | 1.1000 | enter long | 10000.00 |
| 1 | Tue 2026-12-08 10:30 | 1.1000 | 1.1012 | 1.0992 | 1.0995 | | 9970.00 |
| 2 | Tue 2026-12-08 11:00 | 1.0995 | 1.0998 | 1.0975 | 1.0988 | enter long | 9900.00 |
| 3 | Tue 2026-12-08 11:30 | 1.0990 | 1.1002 | 1.0984 | 1.1000 | | 9944.55 |
| 4 | Tue 2026-12-08 12:00 | 1.1000 | 1.1035 | 1.0996 | 1.1030 | | 10098.00 |

```
entry bar 1, long      1.1000 + 0.0001 = 1.1001
stop                   1.1001 - 0.0020 = 1.0981
target                 1.1001 + 2 * 0.0020 = 1.1041
exit bar 2, stop       1.0981 = 1.0981
size                   10000 * 0.01 / 0.0020 = 50000
1R                     50000 * 0.0020 = 100.00
gross                  50000 * (1.0981 - 1.1000) = -95.00
spread                 50000 * 0.0001 = 5.00
net                    -95.00 - 5.00 = -100.00
R                      -100.00 / 100.00 = -1.00
check                  50000 * (1.0981 - 1.1001) = -100.00
```

```
entry bar 3, long      1.0990 + 0.0001 = 1.0991
stop                   1.0991 - 0.0020 = 1.0971
target                 1.0991 + 2 * 0.0020 = 1.1031
exit bar 4, target     1.1031 = 1.1031
size                   (10000 - 100) * 0.01 / 0.0020 = 49500
1R                     49500 * 0.0020 = 99.00
gross                  49500 * (1.1031 - 1.0990) = 202.95
spread                 49500 * 0.0001 = 4.95
net                    202.95 - 4.95 = 198.00
R                      198.00 / 99.00 = 2.00
check                  49500 * (1.1031 - 1.0991) = 198.00
```

### 16c. A gap exit does not make room for a signal from the close before

At bar 1's close the position was open and had no exit signal, so the new signal is dropped, although the stop goes at bar 2's open.

| bar | time | open | high | low | close | signal at the close | equity |
|---|---|---|---|---|---|---|---|
| 0 | Tue 2026-12-08 10:00 | 1.0990 | 1.1002 | 1.0988 | 1.1000 | enter long | 10000.00 |
| 1 | Tue 2026-12-08 10:30 | 1.1000 | 1.1012 | 1.0992 | 1.0995 | enter long | 9970.00 |
| 2 | Tue 2026-12-08 11:00 | 1.0960 | 1.0970 | 1.0955 | 1.0965 | | 9795.00 |
| 3 | Tue 2026-12-08 11:30 | 1.0965 | 1.1010 | 1.0960 | 1.1005 | | 9795.00 |

```
entry bar 1, long      1.1000 + 0.0001 = 1.1001
stop                   1.1001 - 0.0020 = 1.0981
target                 1.1001 + 2 * 0.0020 = 1.1041
exit bar 2, stop       1.0960 = 1.0960
size                   10000 * 0.01 / 0.0020 = 50000
1R                     50000 * 0.0020 = 100.00
gross                  50000 * (1.0960 - 1.1000) = -200.00
spread                 50000 * 0.0001 = 5.00
net                    -200.00 - 5.00 = -205.00
R                      -205.00 / 100.00 = -2.05
check                  50000 * (1.0960 - 1.1001) = -205.00
```

### 17a. Yen pair

Settings: pip 0.01, slippage 0.5 pip, commission 500, start equity 1000000.

The account is in yen, and so is the commission: 500 per lot per side. Entering 3.50 here would make it vanish.

| bar | time | open | high | low | close | signal at the close | equity |
|---|---|---|---|---|---|---|---|
| 0 | Tue 2026-12-08 10:00 | 149.90 | 150.02 | 149.88 | 150.00 | enter long, D 0.20 | 1000000.00 |
| 1 | Tue 2026-12-08 10:30 | 150.00 | 150.12 | 149.92 | 150.10 | | 1004000.00 |
| 2 | Tue 2026-12-08 11:00 | 150.10 | 150.45 | 150.05 | 150.40 | | 1019500.00 |
| 3 | Tue 2026-12-08 11:30 | 150.40 | 150.44 | 150.30 | 150.35 | | 1019500.00 |

```
entry bar 1, long      150.00 + 0.01 + 0.005 = 150.015
stop                   150.015 - 0.20 = 149.815
target                 150.015 + 2 * 0.20 = 150.415
exit bar 2, target     150.415 = 150.415
size                   1000000 * 0.01 / 0.20 = 50000
1R                     50000 * 0.20 = 10000.00
gross                  50000 * (150.415 - 150.00) = 20750.00
spread                 50000 * 0.01 = 500.00
slippage               50000 * 0.005 = 250.00
commission             50000 / 100000 * 500 * 2 = 500.00
net                    20750.00 - 500.00 - 250.00 - 500.00 = 19500.00
R                      19500.00 / 10000.00 = 1.95
check                  50000 * (150.415 - 150.015) - 500.00 = 19500.00
```

### 17b. Gold

Settings: pip 0.1, spread 3 pips, lot 100, commission 3.50.

One lot is 100 ounces, not 100000 units.

| bar | time | open | high | low | close | signal at the close | equity |
|---|---|---|---|---|---|---|---|
| 0 | Tue 2026-12-08 10:00 | 2598.00 | 2600.50 | 2597.00 | 2599.70 | enter long, D 10 | 10000.00 |
| 1 | Tue 2026-12-08 10:30 | 2599.70 | 2604.00 | 2596.00 | 2602.00 | | 10019.65 |
| 2 | Tue 2026-12-08 11:00 | 2602.00 | 2603.00 | 2588.00 | 2592.00 | | 9899.30 |
| 3 | Tue 2026-12-08 11:30 | 2592.00 | 2595.00 | 2589.00 | 2594.00 | | 9899.30 |

```
entry bar 1, long      2599.70 + 0.30 = 2600.00
stop                   2600.00 - 10 = 2590.00
target                 2600.00 + 2 * 10 = 2620.00
exit bar 2, stop       2590.00 = 2590.00
size                   10000 * 0.01 / 10 = 10
1R                     10 * 10 = 100.00
gross                  10 * (2590.00 - 2599.70) = -97.00
spread                 10 * 0.30 = 3.00
commission             10 / 100 * 3.50 * 2 = 0.70
net                    -97.00 - 3.00 - 0.70 = -100.70
R                      -100.70 / 100.00 = -1.007
check                  10 * (2590.00 - 2600.00) - 0.70 = -100.70
```

### 18a. Long stop touched exactly

The low equals the stop. In floating point 1.1018 + 0.0001 - 0.0020 comes out just below 1.0999, so a plain `low <= stop` misses it and the trade goes on to win.

| bar | time | open | high | low | close | signal at the close | equity |
|---|---|---|---|---|---|---|---|
| 0 | Tue 2026-12-08 10:00 | 1.1008 | 1.1020 | 1.1006 | 1.1018 | enter long | 10000.00 |
| 1 | Tue 2026-12-08 10:30 | 1.1018 | 1.1030 | 1.1010 | 1.1028 | | 10045.00 |
| 2 | Tue 2026-12-08 11:00 | 1.1028 | 1.1030 | 1.0999 | 1.1008 | | 9900.00 |
| 3 | Tue 2026-12-08 11:30 | 1.1008 | 1.1065 | 1.1005 | 1.1060 | | 9900.00 |

```
entry bar 1, long      1.1018 + 0.0001 = 1.1019
stop                   1.1019 - 0.0020 = 1.0999
target                 1.1019 + 2 * 0.0020 = 1.1059
exit bar 2, stop       1.0999 = 1.0999
size                   10000 * 0.01 / 0.0020 = 50000
1R                     50000 * 0.0020 = 100.00
gross                  50000 * (1.0999 - 1.1018) = -95.00
spread                 50000 * 0.0001 = 5.00
net                    -95.00 - 5.00 = -100.00
R                      -100.00 / 100.00 = -1.00
check                  50000 * (1.0999 - 1.1019) = -100.00
```

### 18b. Short stop touched exactly by the ask

| bar | time | open | high | low | close | signal at the close | equity |
|---|---|---|---|---|---|---|---|
| 0 | Tue 2026-12-08 10:00 | 1.1029 | 1.1031 | 1.1017 | 1.1019 | enter short | 10000.00 |
| 1 | Tue 2026-12-08 10:30 | 1.1019 | 1.1027 | 1.1007 | 1.1009 | | 10045.00 |
| 2 | Tue 2026-12-08 11:00 | 1.1009 | 1.1038 | 1.1005 | 1.1030 | | 9900.00 |
| 3 | Tue 2026-12-08 11:30 | 1.1030 | 1.1032 | 1.0970 | 1.0975 | | 9900.00 |

```
entry bar 1, short     1.1019 = 1.1019
stop                   1.1019 + 0.0020 = 1.1039
target                 1.1019 - 2 * 0.0020 = 1.0979
exit bar 2, stop       1.1039 = 1.1039
size                   10000 * 0.01 / 0.0020 = 50000
1R                     50000 * 0.0020 = 100.00
gross                  50000 * (1.1019 - (1.1039 - 0.0001)) = -95.00
spread                 50000 * 0.0001 = 5.00
net                    -95.00 - 5.00 = -100.00
R                      -100.00 / 100.00 = -1.00
check                  50000 * (1.1019 - 1.1039) = -100.00
```

### 18c. Target touched exactly

| bar | time | open | high | low | close | signal at the close | equity |
|---|---|---|---|---|---|---|---|
| 0 | Tue 2026-12-08 10:00 | 1.0990 | 1.1002 | 1.0988 | 1.1000 | enter long | 10000.00 |
| 1 | Tue 2026-12-08 10:30 | 1.1000 | 1.1012 | 1.0992 | 1.1010 | | 10045.00 |
| 2 | Tue 2026-12-08 11:00 | 1.1010 | 1.1041 | 1.1005 | 1.1036 | | 10200.00 |
| 3 | Tue 2026-12-08 11:30 | 1.1036 | 1.1038 | 1.0970 | 1.0975 | | 10200.00 |

```
entry bar 1, long      1.1000 + 0.0001 = 1.1001
stop                   1.1001 - 0.0020 = 1.0981
target                 1.1001 + 2 * 0.0020 = 1.1041
exit bar 2, target     1.1041 = 1.1041
size                   10000 * 0.01 / 0.0020 = 50000
1R                     50000 * 0.0020 = 100.00
gross                  50000 * (1.1041 - 1.1000) = 205.00
spread                 50000 * 0.0001 = 5.00
net                    205.00 - 5.00 = 200.00
R                      200.00 / 100.00 = 2.00
check                  50000 * (1.1041 - 1.1001) = 200.00
```

## Trades with one spread per bar

The spread column is in points: 10 points = 1 pip = 0.0001.

### 19a. Short stopped inside a bar by a widening spread

The bid peaks at 1.1016, four pips short of the stop. At 60 points the ask reaches 1.1022. The trade pays the exit bar's 60 points, not the entry's 10.

| bar | time | open | high | low | close | spread | signal at the close | equity |
|---|---|---|---|---|---|---|---|---|
| 0 | Tue 2026-12-08 20:30 | 1.1010 | 1.1012 | 1.0998 | 1.1000 | 10 | enter short | 10000.00 |
| 1 | Tue 2026-12-08 21:00 | 1.1000 | 1.1008 | 1.0992 | 1.1005 | 10 | | 9970.00 |
| 2 | Tue 2026-12-08 21:30 | 1.1005 | 1.1012 | 1.1001 | 1.1010 | 20 | | 9940.00 |
| 3 | Tue 2026-12-08 22:00 | 1.1010 | 1.1016 | 1.1006 | 1.1012 | 60 | | 9900.00 |
| 4 | Tue 2026-12-08 22:30 | 1.1012 | 1.1015 | 1.1008 | 1.1010 | 30 | | 9900.00 |

```
entry bar 1, short     1.1000 = 1.1000
stop                   1.1000 + 0.0020 = 1.1020
target                 1.1000 - 2 * 0.0020 = 1.0960
exit bar 3, stop       1.1020 = 1.1020
size                   10000 * 0.01 / 0.0020 = 50000
1R                     50000 * 0.0020 = 100.00
gross                  50000 * (1.1000 - (1.1020 - 0.0006)) = -70.00
spread                 50000 * 0.0006 = 30.00
net                    -70.00 - 30.00 = -100.00
R                      -100.00 / 100.00 = -1.00
check                  50000 * (1.1000 - 1.1020) = -100.00
```

### 19b. Long pays only the entry's spread

It sells at the bid, so the 60 points at the exit do not touch it.

| bar | time | open | high | low | close | spread | signal at the close | equity |
|---|---|---|---|---|---|---|---|---|
| 0 | Tue 2026-12-08 21:00 | 1.0990 | 1.1002 | 1.0988 | 1.1000 | 10 | enter long | 10000.00 |
| 1 | Tue 2026-12-08 21:30 | 1.1000 | 1.1012 | 1.0992 | 1.1010 | 10 | exit long | 10045.00 |
| 2 | Tue 2026-12-08 22:00 | 1.1012 | 1.1016 | 1.1004 | 1.1008 | 60 | | 10055.00 |

```
entry bar 1, long      1.1000 + 0.0001 = 1.1001
stop                   1.1001 - 0.0020 = 1.0981
target                 1.1001 + 2 * 0.0020 = 1.1041
exit bar 2, signal     1.1012 = 1.1012
size                   10000 * 0.01 / 0.0020 = 50000
1R                     50000 * 0.0020 = 100.00
gross                  50000 * (1.1012 - 1.1000) = 60.00
spread                 50000 * 0.0001 = 5.00
net                    60.00 - 5.00 = 55.00
R                      55.00 / 100.00 = 0.55
check                  50000 * (1.1012 - 1.1001) = 55.00
```

### 19c. An open uses the wider of its two bars

Bar 0 averaged 60 points and bar 1 30, so the entry at bar 1's open pays 60.

| bar | time | open | high | low | close | spread | signal at the close | equity |
|---|---|---|---|---|---|---|---|---|
| 0 | Tue 2026-12-08 22:00 | 1.0990 | 1.1002 | 1.0988 | 1.1000 | 60 | enter long | 10000.00 |
| 1 | Tue 2026-12-08 22:30 | 1.1000 | 1.1012 | 1.0992 | 1.1010 | 30 | | 10020.00 |
| 2 | Tue 2026-12-08 23:00 | 1.1010 | 1.1030 | 1.1006 | 1.1028 | 10 | exit long | 10110.00 |
| 3 | Tue 2026-12-08 23:30 | 1.1026 | 1.1030 | 1.1018 | 1.1022 | 5 | | 10100.00 |

```
entry bar 1, long      1.1000 + 0.0006 = 1.1006
stop                   1.1006 - 0.0020 = 1.0986
target                 1.1006 + 2 * 0.0020 = 1.1046
exit bar 3, signal     1.1026 = 1.1026
size                   10000 * 0.01 / 0.0020 = 50000
1R                     50000 * 0.0020 = 100.00
gross                  50000 * (1.1026 - 1.1000) = 130.00
spread                 50000 * 0.0006 = 30.00
net                    130.00 - 30.00 = 100.00
R                      100.00 / 100.00 = 1.00
check                  50000 * (1.1026 - 1.1006) = 100.00
```

### 19d. Short gapped through its stop by the spread alone

The bid opens at 1.1015, below the stop. With 60 points the ask opens at 1.1021, past it, and that is the fill.

| bar | time | open | high | low | close | spread | signal at the close | equity |
|---|---|---|---|---|---|---|---|---|
| 0 | Tue 2026-12-08 21:00 | 1.1010 | 1.1012 | 1.0998 | 1.1000 | 10 | enter short | 10000.00 |
| 1 | Tue 2026-12-08 21:30 | 1.1000 | 1.1014 | 1.0996 | 1.1012 | 10 | | 9935.00 |
| 2 | Tue 2026-12-08 22:00 | 1.1015 | 1.1017 | 1.1005 | 1.1008 | 60 | | 9895.00 |
| 3 | Tue 2026-12-08 22:30 | 1.1008 | 1.1010 | 1.1002 | 1.1005 | 30 | | 9895.00 |

```
entry bar 1, short     1.1000 = 1.1000
stop                   1.1000 + 0.0020 = 1.1020
target                 1.1000 - 2 * 0.0020 = 1.0960
exit bar 2, stop       1.1015 + 0.0006 = 1.1021
size                   10000 * 0.01 / 0.0020 = 50000
1R                     50000 * 0.0020 = 100.00
gross                  50000 * (1.1000 - 1.1015) = -75.00
spread                 50000 * 0.0006 = 30.00
net                    -75.00 - 30.00 = -105.00
R                      -105.00 / 100.00 = -1.05
check                  50000 * (1.1000 - 1.1021) = -105.00
```

### 19e. Short closed at the last close

The last bar's own 40 points.

| bar | time | open | high | low | close | spread | signal at the close | equity |
|---|---|---|---|---|---|---|---|---|
| 0 | Tue 2026-12-08 21:00 | 1.1010 | 1.1012 | 1.0998 | 1.1000 | 10 | enter short | 10000.00 |
| 1 | Tue 2026-12-08 21:30 | 1.1000 | 1.1004 | 1.0986 | 1.0990 | 10 | | 10045.00 |
| 2 | Tue 2026-12-08 22:00 | 1.0990 | 1.0994 | 1.0980 | 1.0985 | 40 | | 10055.00 |

```
entry bar 1, short     1.1000 = 1.1000
stop                   1.1000 + 0.0020 = 1.1020
target                 1.1000 - 2 * 0.0020 = 1.0960
exit bar 2, end of data  1.0985 + 0.0004 = 1.0989
size                   10000 * 0.01 / 0.0020 = 50000
1R                     50000 * 0.0020 = 100.00
gross                  50000 * (1.1000 - 1.0985) = 75.00
spread                 50000 * 0.0004 = 20.00
net                    75.00 - 20.00 = 55.00
R                      55.00 / 100.00 = 0.55
check                  50000 * (1.1000 - 1.0989) = 55.00
```
