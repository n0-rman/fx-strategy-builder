# The lab: plan and contract

The tool grows from "test one strategy" to "build, search, harden and combine strategies". The functions are those a strategy builder such as
sbp.forexsb.com offers; code, wording, look and prices are our own. Everything here follows the rules in `architecture.md`. This file says what is
new. When it is built, the lasting parts move there and this file goes.

## What stays fixed
- A signal is decided at the close of a bar and filled at the next open. This also holds for everything new: a stop is moved, a trade is added or
  closed by time only on what a finished bar showed.
- The locked prices stay locked. Nothing in the lab reads them. What the lab has shown counts as shown (`summary.until`).
- Searching is trying. Every candidate counts against the result: the Deflated Sharpe Ratio of a study includes the candidates that searches tried on
  overlapping dates of the same pair.
- A strategy file without `manage:` gives bit for bit the same trades as before.
- Nothing can place an order, and nothing writes a program that could.
- No new dependency. The look is the one of `terminal.css`: white, black, hairlines, JetBrains Mono, tables before pictures, no colour.

## Language (`expression.py`)
Functions take one or more whole numbers, each a number or a parameter: `macd(12, 26)`, `stochastic(14, 3)`.

| group | words |
|---|---|
| Averages | `ema(n)` `sma(n)` `wma(n)` `smma(n)` |
| Trend | `adx(n)` `plus_di(n)` `minus_di(n)` `macd(fast, slow)` `macd_signal(fast, slow, n)` `trix(n)` `alligator_jaw` `alligator_teeth` `alligator_lips` |
| Momentum | `rsi(n)` `stochastic(n, slow)` `stochastic_signal(n, slow, d)` `cci(n)` `williams(n)` `demarker(n)` `momentum(n)` (price difference) `change(n)` `rvi(n)` `rvi_signal(n)` `awesome` `accelerator` `bulls(n)` `bears(n)` |
| Volatility | `atr(n)` `stdev(n)` |
| Volume | `mfi(n)` `force(n)` `obv(n)` `accumulation(n)` (both: sum over the last n bars) `facilitation` `average_volume(n)` |
| Levels | `highest(n)` `lowest(n)` `fractal_high` `fractal_low` (known two bars after the top) `prev_open` `prev_high` `prev_low` `prev_close` |
| Shapes (conditions) | `inside_bar` `pin_bar_up` `pin_bar_down` `narrow_range(n)` |

Bands (Bollinger, Keltner, envelopes) and differences of two lengths need no word of their own: `sma(20) + 2 * stdev(20)`, `rsi(7) - rsi(21)`.

`expression.catalog()` -> `[{"word", "group", "says", "args": [{"name", "default", "low", "high"}], "kind": "number" | "condition", "scale": "price" |
"distance" | "percent" | "other", "typical"}]`: every word the editor offers, prices, clock and Kronos included. `says` is one short sentence.

## Managing a trade (`manage.py`, key `manage` in a strategy)
```yaml
manage:
  trail: "atr(14) * 2"       # the stop follows the best close at this distance; it never moves back
  break_even: 1              # once a close is this many R ahead, the stop goes to the entry
  max_bars: 48               # leave at the next open after so many bars
  exit_hours: [21, 23]       # leave at the first open in these hours, on the file's clock; the end is not included
  exit_friday: 20            # leave at the first open on Friday from this hour on
  max_spread: 2              # in pips: no entry when the spread at the open is wider
  wait_after_exit: 4         # bars without an entry after an exit
  wait_after_entry: 4        # bars between two entries
  once_per: day              # day or week: at most one entry in each
  opposite: ignore           # what a signal for the other side does to an open trade: ignore, close, reverse, reduce (closes the oldest)
  add: signal                # more trades beside the open one, on the same side: signal, or loss (the close went add_step against the last entry)
  add_step: "atr(14)"        # price distance, needed for add: loss
  max_trades: 3              # open at the same time; more than 1 needs add
  after_loss: 2              # the risk of the next trade is multiplied by this after each loss in a row (martingale)
  after_loss_most: 4         # but never by more than this
```
Weekdays and hours of entries need no key: `weekday < 5 and hour >= 8`. A side is left out by leaving out its entry rule. Numbers may be parameters.
Each added trade is a trade of its own with its own stop, target and size. `Signals` gets a field `plan` (None without `manage`), and `simulate` hands
over to `manage.simulate` when there is one, so no caller changes. `manage.KEYS` -> `[{"key", "says", "kind", "default", "choices"?, "low"?, "high"?}]`.

## The lab (`lab.py`)
Every job is a run in the store with a kind of its own, so it can be looked at again. The list of backtests shows only studies and holdouts.

`trial(bars, strategy, params, costs, sizing, equity, start, end)` -> stats of one set of settings on one stretch:
`{"trades", "win_rate", "expectancy_r", "profit_factor", "total_r", "money", "growth", "max_drawdown", "sharpe", "per_year", "smooth"}`; `smooth` is R² of
the account against a straight line. Two stretches before the locked prices: `train`, the older 70%, and `check`, the rest.

| job (`POST /api/jobs`) | body besides `kind` | result |
|---|---|---|
| `tune` optimizer | as `study` | `{"stretches", "original": row, "top": [row], "tried", "note"}`, row: `{"params", "train": stats, "check": stats}`; at most 20, best `train` first |
| `noise` Monte Carlo of the market | `run` (a study), `changes: {prices, spread, slippage, params, start, skip_entries, skip_exits, close_early}` (each true or false), `times` 20..500 | `{"original": stats, "changes", "times", "bands": {"day": [], "low": [], "mid": [], "high": [], "original": []}, "spread": {stat: [p5, p50, p95]}, "profitable": share, "verdict": {"word", "text"}}` |
| `markets` | `run`, `datasets: [id]` | `{"rows": [{"dataset": about, "stats", "curve": {"day", "net"}, "error"?}], "verdict"}` |
| `search` generator | `dataset`, `costs`, `sizing`, `equity`, `template`, `criteria`, `minutes` 0.2..240, `tries` max, `keep` 1..100, `seed` | `{"tried", "passed", "kept": [collection id], "refused": {reason: n}, "stretches", "luck": text}` |
| `workflow` | `dataset`, `costs`, `sizing`, `equity`, `input: "search" or "collection"`, `search?: {...}`, `stages: [{"kind": "validate" or "tune" or "walk" or "noise" or "markets", ...options}]`, `keep`, `rank` | `{"stages": [{"kind", "in", "out", "note"}], "kept": [ids]}` |

`criteria`: `{"train": {stat: {"least"?, "most"?}}, "check": {...}}`. `template`: `{"entry": [block names], "filters": [...], "max_filters": 0..3, "stops":
{"low", "high"}, "targets": {"low", "high"}, "sides": "both" | "long" | "short", "manage": {key: value}}`. Blocks are pairs of rules, long and its mirror
image, written in the language, with ranges for their numbers: `lab.BLOCKS` -> `[{"name", "group", "says", "role": "entry" | "filter"}]`. A candidate
is a YAML text and goes through `load_yaml`, so whatever is found can be read, changed and tested like any other strategy. Equal ones and ones that trade
nearly the same days (correlation above 0.95) are kept once.

Collection, one table in the store: `{"id", "created", "name", "symbol", "step", "dataset", "text", "source": "found" | "yours" | "imported" | "tuned",
"train", "check", "weight": number | null, "days", "returns"}`; the same text for the same pair and timeframe is stored once. `weight` not null: it is in the portfolio.

| route | |
|---|---|
| GET /api/collection | every entry without its text, days and returns, the newest first |
| GET /api/collection/ID | one, with its text |
| POST /api/collection | `{"action": "add", "dataset", "strategy", "costs", "sizing", "equity", "source"?}`, `{"action": "remove", "ids"}`, `{"action": "rename", "id", "name"}`, `{"action": "weigh", "id", "weight"}`, `{"action": "import", "dataset", "entries": [{"name", "text"}], ...costs}` -> the list |
| GET /api/portfolio | `{"entries", "stats", "curve": {"day", "net", "drawdown", "parts": {id: []}}, "correlation": [[]], "alike": [[id, id, c]], "months"}` of the weighted entries on the days they share |
| GET /api/runs/ID/latest?kind=noise | the last `noise`, `markets` or `tune` made for this study, or `{"run": null}` |
| GET /api/setup | also `language` (catalog), `manage` (KEYS), `blocks`, `templates` (built in: Simple, Careful, Trend, Reversal), `designs` (built-in workflows) |

## Looking closer (`metrics.py`, `data.py`)
A run result gets `"more"`: `{"stats": [{"name", "all", "long", "short"}], "months": {"years": [{"year", "months": [12 growth or null], "total"}]}, "by": {"hold", "exit_hour",
"reason"}, "scatter": [[mae, mfe, r]]}`; old runs lack it and the page copes.

| route | |
|---|---|
| GET /api/datasets/ID/statistics | `{"groups": [{"name", "rows": [[label, value, unit?]]}]}`: series, ranges, spread, gaps, quality |
| POST /api/datasets/ID/part | `{"first"?, "last"?, "bars"?, "step"?}` -> a new dataset cut from this one (data horizon) |
| POST /api/datasets/ID/remove | 409 while a run, a paper session or an entry of the collection needs it |

## The page
Six tools in the line at the top: Forecaster, Backtester, Generator, Collection, Portfolio, Data. The Backtester keeps inputs and workspace; its strategy
can be written as text or put together in a form that writes the same text. Its results get the tabs Optimizer, Stress and Markets, Performance grows.
Generator holds search and workflow. Settings (type size, defaults for account and costs, dark) sit behind one button in that line.

## Left out, and why
Accounts and log-in (the tool runs on one computer), a price feed and other people's data (their licence), the chat assistant and its keys, compiled or
source Expert Advisors for MetaTrader (they place real orders; this tool never does).

## How the page is put together
- `forecast.html` holds the frame: one `<section data-view="NAME">` per tool with its `h1` and an empty `<div class="body">`. A tool's module writes into its own
  body and touches no other. Single tools listen to the event `view` and draw when `tool` is theirs. The modules use the globals of the page script
  (`$`, `$$`, `go`, `tool`, `view`, `draft`, `once`) and the helpers of `js/common.js` (`api`, `html`, `table`, `num`, `share`, `inR`, `when`, `scrollBoxes` ...).
- `js/jobs.js`: `finish(id, who, box, heading)` shows and follows a job, `job` is the one that runs, `cancel(button, trouble)`.
- `js/inputs.js` holds what a run needs (price file, costs, size). A tool that starts a job takes it from there and says in one line what it will use,
  with a link to change it.
- Events between tools: `collection` (something was added or removed), `stored` (a price file came in), `job` with `{id, kind}` (one that was found running after a reload).
- Look: `.pane` in a `.grid` with hairlines, `h2` and `h3`, `table()` for every list, `.field` for a labelled control, `.seg` for a choice of few,
  `.btn` for the one main action and `.btn.ghost` for others, `.link` in text, `.word` for a verdict, `.checks` for reasons, `.notice` for a warning,
  `plot()` and `follow()` in results.js for curves. Colours only through the variables of `terminal.css`, sizes only through `--t*` and `--s*`. No icons, no
  cards, no rounded corners, no colour, no pop-ups: a question is asked where the button was. Every state is written: empty, working, failed, done.
- Works with the keyboard alone, at 375 px width without sideways scrolling of the page, controls 44 px high for fingers, dark and light.
- Words: short sentences, plain English, no long dash. A number without meaning is not shown. What is only luck is called luck.
