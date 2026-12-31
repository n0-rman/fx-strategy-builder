# Architecture

One local Python server, one web page, no build step. The browser holds inputs and draws results; Python does the maths.

    forecast.html, terminal.css, js/     the page: one view per tool, see "The page"
    server.py                            static files, /api/forecast, everything else under /api/ goes to terminal/api.py
    fast_kronos.py                       Kronos sampling
    terminal/
      data.py         bars, clock detection, quality checks, resampling, trading days, sessions, regimes
      store.py        one SQLite file (runs/terminal.db): forecasts, datasets, runs, holdouts, collection, paper sessions
      signals.py      Kronos forecasts as signals: past bars only, fixed seeds, cached
      expression.py   safe expression language and indicators
      strategy.py     Strategy base class, YAML strategies, instruments, validation
      engine.py       Signals, Costs, Sizing; fills, gaps, funding, position size, trades
      manage.py       the key `manage` of a strategy: stops that move, exits by time, several trades at once
      metrics.py      trade and equity statistics, Deflated Sharpe Ratio
      validate.py     windows, sensitivity, walk-forward, Monte Carlo, baselines, cost stress, holdout, verdict
      research.py     Kronos accuracy, breakdowns, features, comparison
      blocks.py       building blocks, templates and workflows of the generator
      lab.py          search, optimizer, stress, other markets, workflow, portfolio
      paper.py        paper trading: a finished backtest goes on with its settings frozen, on prices made after Start
      api.py          routes and the background job
    strategies/       YAML and Python strategies
    instruments.yaml  pip size, spread, commission, slippage, funding per instrument
    tests/            pytest; `-m "not model"` skips the tests that load Kronos

`runs/` is the research log and is never cleared by the program: deleting it would reopen the holdout and reset the count of attempts.
Git ignores it, together with `data/` and `cache/`. Nothing under `terminal/` imports `server`; the model and its lock are passed in.

## Rules every module keeps

1. A value for bar `i` may use bars `0..i` only. Orders decided at the close of `i` fill at the open of `i + 1`.
2. Undefined is NaN in arrays and null in JSON, never infinity. Undefined never means "yes".
3. Same inputs, same outputs: every random draw has a seed that is stored with the run.
4. Messages say what is wrong, where, and how to fix it. Bad input raises ValueError; the API turns it into a 400.
5. Nothing here can place a real order. Paper trading only works out what would have happened.
6. One warm-up for every parameter set of a run: no signals until the slowest indicator of the whole grid has settled.
7. Each walk-forward window is its own simulation: it starts flat and closes what is open at its last bar, so no later price can reach a score.
8. Kronos is skipped only where the rest of the rule already decides; a cross needs bar `i` and bar `i - 1`.
9. A strategy that uses Kronos is judged only on trades signalled from 1 July 2024 on, after the model's training data ends.
10. The heatmap uses only bars before the first unseen window. The holdout is in no other figure.
11. The lab never reads the locked prices, and what it has shown counts as shown (`summary.until`). Every candidate and every setting it
    tries counts as a try in the Deflated Sharpe Ratio of later studies on overlapping dates of the same pair.
12. Trades that were open together win and lose together, so error margins, scores and Monte Carlo count them as one.
13. A strategy without `manage` trades exactly as if that key did not exist.
14. What paper trading has recorded stays as it is, whatever a later price file or a changed program says about it.

## Contracts

### Bars (`data.py`)

Frozen dataclass of equal-length numpy arrays, oldest first.

| field | type | meaning |
|---|---|---|
| time | int64 | bar open in seconds, on the file's own clock; this is what the chart shows, Kronos reads, and `hour` and `weekday` mean |
| utc | int64 | bar open in true UTC, for trading days, sessions and overnight funding |
| open, high, low, close | float64 | bid prices |
| volume | float64 | as in the file |
| spread | float64 | spread of the bar in price units, NaN when the file has none |
| step | int | seconds per bar |
| symbol | str | for example EURUSD |

    len(bars), bars.cut(end), bars.part(start, end)
    future_times(times, steps, step_s)   next bar times; trading hours are read from the last four weeks only
    resample(bars, step)                 longer bars: volume added up, spread averaged, an unfinished last bar dropped
    trading_days(utc)                    day number per bar; a trading day runs from 17:00 to 17:00 New York
    sessions(utc)                        index into SESSIONS = ("Rollover", "Asia", "London", "Overlap", "New York")
    regimes(bars)                        {"volatility": 0..2, "trend": 0..1, -1 while unknown}; past bars only

### Dataset (`data.py`)

    load(columns, name, symbol, clock=None, spread_unit=None, written=None) -> Dataset(id, name, symbol, clock, bars, quality)

`columns` holds equal-length lists `time, open, high, low, close, volume` and optionally `spread`; `time` is in seconds as printed in the file.
`clock` is None (detect), `UTC`, `UTC+1`, a zone such as `Europe/Berlin`, or `New York +7h`. `spread_unit` is `points`, `pips` or `price`.
`written` is when the file was saved, in true UTC seconds, None for now: a bar that was not over by then is left out.
`quality` is a list of `{check, severity, count, message, examples}`; severity is `reject`, `warn` or `note`, examples are bar times.
`id` is the start of the SHA-256 of symbol, step and the cleaned arrays. A file that cannot be used, or a clock that is not clear, raises
`DataError(ValueError)` with `field`, `choices` and `quality`, so the page can ask exactly one question.

### Store (`store.py`)

`Store(path)`; safe to use from several threads.

    get(key), put(key, closes)                       float32 (samples, h); shape and type survive
    save_dataset(dataset), dataset(id), datasets()
    save_run(kind, spec, summary, result, daily=None) -> id;  run(id);  runs(*kinds)
    attempts(symbol, first, last)                    daily unseen returns of earlier studies on overlapping dates
    tried(symbol, first, last)                       how many candidates and settings the lab tried on them
    needs(id), remove_dataset(id)                    a price file stays while a run or an entry of the collection was made from it
    add_entry(...), entries(), entry(id), change_entry(id, name, weight), remove_entry(id)      the collection
    holdout(symbol), lock_holdout(symbol, first, last), open_holdout(symbol, run)
    save_paper(session), paper(id), papers()         paper trading; a session has the id of its run

`spec` repeats a run exactly: dataset id, timeframe, strategy text, costs, sizing, account, Kronos settings, seed, code version, model fingerprint, versions.
Only prices locked since then are missing in the repeat.

The locked prices are the newest fifth of the time a strategy can be judged on, at most six months, for good. The first backtest that keeps
prices back locks them for its pair, whatever the strategy or the timeframe. What an earlier run or a test of Kronos has shown is left out; if
less than a quarter would remain, the prices are locked as `seen` and prove nothing.

### Kronos (`signals.py`)

    Kronos(bars, settings, cache, model, lock, on_progress=None)
    KronosSettings(history=100, samples=20, seed=0, temperature=1.0, top_p=0.9);  settings.check(h), seconds(h)
    kronos.ret(h, where), prob_up(h, where), width(h, where)    one number per bar, NaN where `where` is false
    kronos.paths(i, h) -> (samples, h);  kronos.key(i, h);  kronos.hits, kronos.misses
    honest(closes, last, h)                                     the same closes around the last price, widened
    fingerprint(model)

`model` is `(model, tokenizer)` and `lock` the one the live forecaster holds. `cache` is anything with `get` and `put`.
`on_progress(done, total)` counts the new forecasts of one call and may raise to stop. Bars before `kronos.first` are never asked about.

**The range.** Kronos pulls every path to the average of the bars it read. Its middle is worse than the last price, and its range stops growing
after about a day. So the live forecast and the test of Kronos show `honest` closes: the middle on the last price, and every path
`sqrt(2.3 + 0.15 h)` times as far from it as Kronos put it, `h` bars ahead. The range is what lies between the 10th and the 90th percentile,
counted so that an honest one holds 8 of 10 prices however few the paths are (`method="weibull"`). The two numbers were chosen on 2,041
forecasts of EURUSD half-hour bars from January 2022 to June 2024, prices that Kronos may know from its training, and checked once on later
ones, July 2024 to June 2026, at all hours of the day:

| bars ahead | forecasts | prices in the range of Kronos | prices in the widened range | times as wide |
|---|---|---|---|---|
| 1 | 1,607 | 64% | 80% | 1.6 |
| 6 | 1,607 | 60% | 80% | 1.8 |
| 12 | 1,607 | 54% | 80% | 2.0 |
| 24 | 626 | 48% | 80% | 2.4 |
| 48 | 626 | 40% | 80% | 3.1 |
| 96 | 126 | 23% | 79% | 4.1 |
| 144 | 126 | 25% | 78% | 4.9 |
| 240 | 126 | 17% | 75% | 6.2 |

As a whole the range is as good as one made of the usual moves of the ten days before, not better. Up to six hours ahead it is too narrow for
forecasts made from 8 to 12 UTC (about 70%) and too wide for those from 20 to 24 UTC (about 90%). Other pairs, other bars and other models
were not measured; the test of Kronos on the page does it for a price file. Signals, the features of a run and the forecast behind a trade are
Kronos's own numbers: a rule compares them with limits of its own, so wider ones would only move the limits.

### Strategies (`strategy.py`)

    Strategy.signals(bars, params, kronos) -> Signals (engine.py)

A Python file in `strategies/` holds one class that extends `Strategy` and writes `decide(bars, params, kronos)`, which returns the `Signals`.
`signals` calls it and checks the answer.

| field | type | meaning at bar `i` |
|---|---|---|
| long, short | bool | enter at the next open |
| exit_long, exit_short | bool | leave at the next open |
| stop | float64 | distance in price from the entry fill; NaN means no trade |
| target | float64 | distance in price from the entry fill; NaN means none |
| plan | manage.Plan | how open trades are managed; None if they are left alone |

    name, text, defaults {name: value}, params {name: [values]}, risk, timeframe (seconds or None), uses_kronos, kronos (KronosSettings)
    path                        of a Python file, None for the text language, which cannot look ahead
    grid()                      every allowed parameter set, as a list of dicts
    warmup()                    bars before the first signal, for the whole grid
    horizons()                  how far ahead Kronos is asked
    wanted(bars, params)        {h: bool array}: the bars where Kronos will be asked, without asking it
    parts(bars, params, kronos) [{"rule", "fired", "parts": [{"text", "true"}]}], how often each part was true
    without_kronos()            the same strategy without its Kronos conditions, or None

    load_yaml(text, name), load_folder(path) -> [{"file", "strategy" or "error"}], load_instruments(path), check_lookahead(...)

`StrategyError(ValueError)` carries `problems = [{"where", "line", "message"}]`, all of them at once where possible.

### Language (`expression.py`)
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

### Managing a trade (`manage.py`)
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

The rules in detail, with trades worked out by hand, are 16 to 27 in `tests/oracle.md`.

### Engine (`engine.py`)

    Costs(pip, spread, slippage, commission, lot, funding_long, funding_short, file_spread=False, spread_factor=1.0)
    costs.times(2), costs.check(price)
    Sizing(kind="risk", risk=0.01, vol_target=0.10, max_leverage=30.0)

Spread and slippage are in pips; with `file_spread` each bar uses its own spread and `spread` only fills holes. Commission is money per lot and
side. Funding is what you pay in percent per year, negative if you earn. `kind` is `risk` (a fixed share of the account is lost at the stop) or
`volatility`. `costs.check(price)` refuses a pip that does not fit the price, such as EURUSD settings on a yen pair.

    simulate(bars, signals, costs, sizing, equity=10_000.0, start=0, end=None) -> Result

`Result(trades, equity, gross_equity, skipped, start)`: one equity value per bar of `start..end`, valued at the price a close would get;
`skipped` counts refused signals by reason. The rules, with hand-calculated examples, are in `tests/oracle.md`.

| Trade field | meaning |
|---|---|
| side | 1 long, -1 short |
| signal, entry_bar, exit_bar | bar indexes |
| entry, exit, stop, target | fill prices with spread and slippage; trigger levels |
| units, risk, balance | size in base currency; money lost if the stop fills exactly; account before the trade |
| gross, spread, slippage, commission, funding, net | money; `gross - spread - slippage - commission - funding == net` |
| r | net / risk |
| mae, mfe | worst and best open result in R |
| reason | stop, gap (past the stop at an open), target, signal, end; with a plan also moved (a stop that had moved), time, opposite; on paper also hand: closed because the person pressed Stop |
| capped, both | size cut by the leverage limit; stop and target touched in the same bar, counted as stop |

### Statistics (`metrics.py`, `validate.py`, `research.py`)

    metrics.figures(trades, days, equity, gross=False) -> dict     the keys under "figures" below
    metrics.daily(bars, start, equity) -> (days, values)           account at the end of each trading day, Monday to Friday
    metrics.deflated_sharpe(returns, others, searched=0) -> dict
    metrics.spells(trades), score(trades)                          which trades were open together; the average R in standard errors

    validate.study(bars, strategy, costs, sizing, kronos, store, equity, progress, seed) -> dict      the run result below
    validate.open_holdout(bars, strategy, costs, sizing, kronos, store, equity, study, progress) -> dict
    validate.judged(bars, store) -> (first, last)                  the bars on which Kronos may be judged: newer than its training, not locked
    progress(stage, done, total)                                   may raise Cancelled

    research.accuracy(bars, kronos, horizons, first, last, progress) -> dict      the test of Kronos below
    research.breakdowns(trades, seed=0), features(bars, trades, kronos) -> list
    research.compare(runs) -> dict

`chance` in a breakdown or a feature is how often luck alone gives a difference or a correlation this large. Many questions are asked at
once, so the limit is 5% divided by their number.

### Run result

What `GET /api/runs/ID` returns for a backtest. Times are seconds on the chart's clock, days are `YYYY-MM-DD`, shares are fractions, `null` is undefined.

    {
     "id", "created", "kind": "study" | "holdout", "spec": {...},
     "data": {"id", "name", "symbol", "step", "clock", "first", "last", "bars", "quality": [...]},
     "strategy": {"name", "text", "uses_kronos", "defaults": {}, "params": {name: [values]}, "used": {} | null},
     "basis": "unseen" | "all",                  figures describe unseen windows, or the whole file when it is too short for that
     "windows": {"first_unseen", "months", "note",
                 "list": [{"train": [t, t], "test": [t, t], "params": {} | null, "note", "trades", "total_r", "expectancy_r"}]},
     "funnel": [{"rule", "fired", "parts": [{"text", "true"}]}],
     "figures": {"net": {...}, "gross": {...}},  each: trades, wins, losses, win_rate, avg_win_r, avg_loss_r, expectancy_r, expectancy_low,
                                                 expectancy_high, profit_factor, total_r, money, growth, max_drawdown, drawdown_days, recovered,
                                                 losing_streak, streak_low, streak_high, sharpe, sharpe_margin, sortino, calmar, years, per_year
     "why": {"sharpe": "Needs 250 days."},       reasons for figures and parts that are null
     "costs": {"spread", "slippage", "commission", "funding", "total", "in_r"},
     "counts": {"skipped": {reason: n}, "capped", "both", "in_market"},
     "curve": {"day": [], "net": [], "gross": [], "drawdown": []},
     "trades": [{"n", "side", "signal", "entry_time", "exit_time", "entry", "exit", "stop", "target", "units", "risk", "gross", "spread",
                 "slippage", "commission", "funding", "net", "r", "mae", "mfe", "reason", "capped", "both", "bars", "session", "weekday",
                 "volatility", "trend", "forecast": key | null, "horizon": h | null}],
     "heatmap": {"x": {"name", "values"}, "y": {"name", "values"}, "others": {}, "first", "last", "cells": [[{"trades", "score", "expectancy_r"}]],
                 "best": [row, column] | null, "state": "supported" | "isolated" | "unclear", "note"} | null,
     "monte_carlo": {"trades", "runs", "seed", "drawdown": {"50", "75", "90", "95", "99"}, "reshuffled": {same keys},
                     "ruin": {"loss", "trades", "measured", "no_edge"}, "year_drawdown_r": {"95", "99"}, "note"} | null,
     "baselines": {"random": {"runs", "better_than", "expectancy_r", "low", "high"} | null,
                   "without_kronos": {"trades", "expectancy_r", "total_r_year", "kept", "better_than"} | null,
                   "buy_hold": {"growth", "sharpe", "max_drawdown"}},
     "stress": {"factor": 2, "expectancy_r", "total_r", "growth", "trades", "edge_over_costs"},
     "deflated": {"value", "attempts", "effective", "luck_sharpe", "note"} | null,
     "holdout": {"state": "locked" | "opened" | "seen" | "none", "first", "last", "note", "run": id | null},
     "breakdowns": [{"name", "chance", "note", "rows": [{"label", "trades", "win_rate", "expectancy_r", "total_r"}]}],
     "features": [{"name", "correlation", "chance", "low", "middle", "high"}],
     "verdict": {"word": "Lost money" | "Not proven" | "Passes these tests", "text", "reasons": [{"ok": true | false | null, "text"}]},
     "more": {"stats": [{"name", "kind", "all", "long", "short"}], "months": {"years": [{"year", "months": [12 growths or null], "total"}]},
              "by": {"hold", "exit_hour", "reason": rows as in a breakdown}, "scatter": [[mae, mfe, r]]},      older runs lack it
     "warnings": ["..."]
    }

### The lab (`lab.py`, `blocks.py`)

Every job is a run with a kind of its own; the list of backtests shows only studies and holdouts. `lab.Market` holds the prices the lab may see:
`train` is their older 70%, `check` the rest. `stats` are the figures `lab.STATS`, null where too little stands behind them. Nothing is
chosen by `check` unless the criteria ask for it, and then the reply says that `check` confirms nothing. Kronos only remembers here: the lab
never starts new forecasts, and `noise` refuses other prices or settings for a strategy that uses it.

| job | body besides `kind` | result |
|---|---|---|
| tune | as `study` | `{stretches, original: row, top: [row], tried, note}`, row: `{params, train: stats, check: stats}` |
| noise | `run`, `changes: {name: bool}` of `lab.CHANGES`, `times` 20 to 500, `seed` | `{original, changes, times, profitable, bands: {day, low, mid, high, original}, spread: {figure: [p5, p50, p95]}, verdict}` |
| markets | `run`, `datasets: [id]` | `{rows: [{dataset, stats, curve: {day, net}, error?}], verdict}` |
| search | `dataset, costs, sizing, equity, template, criteria, minutes, tries, keep, seed` | `{tried, passed, refused: {reason: n}, stretches, luck, kept: [id]}` |
| workflow | `dataset, costs, sizing, equity, input: "search" or "collection", search?, stages, keep, rank` | `{stages: [{kind, in, out, note}], tried, kept: [id]}` |

`criteria`: `{"train": {figure: {"least"?, "most"?}}, "check": {...}}`. `template`: `{entry: [block], filters: [block], max_filters, stops: {low, high},
targets: {low, high}, sides, manage}`. A stage is `validate` (`criteria`), `tune`, `walk` (`least` R), `noise` (`changes, times, least`) or
`markets` (`datasets, least`). A block is a pair of rules, one for each side. A candidate is the YAML text of a strategy, so whatever is
found can be read, changed and tested like any other. Of those that trade nearly the same days only the best is kept. A search or a workflow
that is cancelled, also by the end of the server, keeps what it found and has a `run`.

An entry of the collection is `{id, created, name, symbol, step, dataset, source, train, check, since, weight}`, one with its text also `text`.
`since` is the first day that did not choose it. `weight` null means that it is not in the portfolio. Weights are not scaled: two entries at
1 risk twice as much as one.

### Test of Kronos

Kind `accuracy`. Up to 1,000 forecasts on one price file, none overlapping the next, starting at all hours of the day. It belongs to the price
file, the model and the settings in its spec, is not in the list of runs and does not count as an attempt.

    {
     "id", "created", "kind": "accuracy", "spec": {"dataset", "step", "kronos", "horizons", "wider", "model", ...}, "data": {...},
     "forecasts", "first", "last", "samples",
     "should",                                   0.8, the share of prices an honest range holds
     "luck": {"direction", "correlation", "inside"},      how far luck alone goes from 0.5, 0 and `should` in 95 of 100 tests
     "horizons": [{"h", "direction", "correlation",
                   "error", "whole",             of its middle and of the whole range (CRPS), against no change and the usual moves before
                   "inside", "ranks": [samples + 1 counts],      these two and "whole" of the `honest` range, the others as Kronos said it
                   "chances": [{"from", "to", "forecasts", "rose"}]}],
     "verdict": {"word": "Better than chance" | "No better than chance", "text", "reasons": [{"ok", "text"}]}
    }

### Paper trading (`paper.py`)

A session goes on with a finished backtest: its strategy, its frozen settings `strategy.used`, its costs, sizing and account. It has the id of
that run, and only bars that opened after Start was pressed count. It needs a run of kind `study` with a Monte Carlo, so 30 trades or more.

    start(session, now), stop(session, now)          a new period begins; the last one ends
    take(session, bars, new, name, now)              the session with what a price file adds, or with the reason why it was refused
    known(session, bars)                             the bars of the backtest and those that came in since
    replay(session, bars, strategy, kronos, costs, sizing, equity, used, limits) -> dict      the result below
    history(session)                                 what happened, the oldest first
    kept(before, after)                              whether every recorded trade is still there and came out the same

`now` is passed in, in true UTC seconds. Only what cannot be worked out again is stored, with the last result:

    {"id", "periods": [{"from", "to": t | null}], "result": {...}, "error": text | null,
     "files": [{"at", "name", "differ", "bars": {...}} | {"at", "name", "refused": text}]}

- Every price file of the same pair and timeframe carries a session on. Each time it is traded again from its start by the code of the
  backtest (`validate.trade_through`, `rows`, `curve`, `metrics.figures`), so nothing can drift away from the record.
- With a strategy that uses Kronos the reply to a price file waits for the forecasts of the new bars, about 0.2 s each.
- A bar counts when it is over. It is stored with the moment it came in, and no later file changes it.
- A file must share 50 bars with the known ones. If more than 5 of them and more than 1% are missing or different, it is
  refused. If fewer are, the page says so and the session keeps what it had seen.
- The fall is counted in R after every closed trade, from the highest point since the last Start. Beyond the 95th percentile of
  `monte_carlo.year_drawdown_r` it is an alert. Beyond the 99th nothing more is opened until the person presses Start, and the fall begins
  at zero again.
- After Stop what is open is closed at the first bar that opens after the press.
- A trade that is still open is in the account, at the last price, and in no figure.
- If the strategy file or Kronos has changed, or a recorded trade would come out otherwise, the session says that it cannot go on.
- The alert is slow. An edge of about 0.15 R a trade that goes to zero is noticed within a year in 18, 30 or 42% of the cases, at 40, 100 or
  200 trades a year. The page says so.

While a session is not stopped, a line at the bottom of every view shows its state and a Stop button. `GET /api/paper` gives all of them:

    [{"run", "name", "symbol", "step", "limits": {"95", "99"},
      "state": "waiting" | "running" | "alert" | "limit" | "stopped" | "error", "error": text | null,
      "fall", "last", "ended", "age",            in R; the last known bar on the chart's clock, its end in UTC, and the seconds since then
      "figures", "why", "curve", "trades",       as in a run result; without a bar after Start null, {}, null and []
      "open": [trades], "events": [{"at", "kind": "alert" | "limit", "fall"}],
      "log": [{"at", "kind": "start" | "stop" | "prices" | "refused" | "alert" | "limit", "name"?, "differ"?, "bars"?, "last"?, "text"?, "fall"?}]}]

### HTTP

Every reply is JSON; an error is `{"error", "field"?, "choices"?, "problems"?, "quality"?}` with status 400, 404, 409, 415 or 500. Under another host name than this
computer the server answers with a plain 403.

| route | body or reply |
|---|---|
| POST /api/forecast | `{interval_minutes, steps, candles}` -> `{times, low, mid, high, paths, samples, own}`: the `honest` range; `own` is `[low, mid, high]` at the end as Kronos itself put them |
| GET /api/setup | `{strategies: [{file, name, text, error?, params, defaults, uses_kronos}], instruments: {name: costs}, datasets: [...], job, language, manage, blocks, templates, designs}` |
| POST /api/datasets | `{name, symbol, clock?, spread_unit?, written?, columns}` -> dataset without its bars; before that it carries on the paper sessions of this pair and timeframe |
| GET /api/datasets/ID/bars?step=S | `{time, open, high, low, close, volume}` |
| GET /api/datasets/ID/statistics | `{groups: [{name, rows: [[label, value, unit?]]}]}` |
| POST /api/datasets/ID/part | `{first?, last?, bars?, step?}` -> a new dataset cut from this one |
| POST /api/datasets/ID/remove | the datasets that are left; 409 while something was made from it |
| POST /api/datasets/ID/lines | `{strategy: {text}, step?}` -> `{time, step, lines: [{text, values, scale}]}`: the indicators in its rules |
| POST /api/check | `{strategy: {file} or {text}, dataset?}` -> `{name, params, defaults, uses_kronos, horizons, forecasts, seconds}` |
| GET /api/datasets/ID/accuracy?step=S | `{run}`: the last test of Kronos on this file with the model and settings in use, or null |
| POST /api/jobs | `{kind: "study", dataset, strategy: {file} or {text}, costs, sizing, kronos, equity}`, `{kind: "holdout", run}` or `{kind: "accuracy", dataset, step?}`, or a job of the lab -> `{id}`; 409 while one runs |
| GET /api/jobs/ID | `{id, kind, state: "running" / "done" / "failed" / "cancelled", stage, done, total, seconds_left, error, problems, run}` |
| POST /api/jobs/ID/cancel | the same; the job stops at its next step |
| GET /api/runs | `[{id, created, kind, name, symbol, step, verdict, until, trades, expectancy_r, growth, max_drawdown}]`; `until`: end of the last bar it used, in UTC |
| GET /api/runs/ID | the run result, or the test of Kronos; `holdout` is `seen` as soon as another run of the pair has opened the locked prices |
| GET /api/runs/ID/forecast/N | `{signal, times, low, mid, high, paths}`: what Kronos said at the signal of trade N, from the store |
| GET /api/runs/ID/latest?kind=K | `{run}`: the last `noise`, `markets` or `tune` made for this backtest, or null |
| GET /api/collection, GET /api/collection/ID | the entries, the newest first; one with its text |
| POST /api/collection | `{action: "add" / "import" / "rename" / "weigh" / "remove", ...}` -> the entries |
| GET /api/portfolio | `{entries, stats, check, since, curve: {day, net, drawdown, parts}, correlation, alike, months, note}` |
| POST /api/compare | `{runs: [id]}` -> `{runs, day, curves, correlation}`: accounts on shared days, correlation of daily returns |
| GET /api/paper | every paper session, the newest first |
| POST /api/paper | `{action: "start", run}` or `{action: "stop", run?}` -> the same list; without a run it stops all; 409 if it runs already, or if the strategy file or Kronos has changed since the run |

## The page
- `forecast.html` holds the frame: one `<section data-view="NAME">` per tool with its `h1` and an empty `<div class="body">`. A tool's module writes into its own
  body and touches no other. Single tools listen to the event `view` and draw when `tool` is theirs. The modules use the globals of the page script
  (`$`, `$$`, `go`, `tool`, `view`, `draft`, `once`) and the helpers of `js/common.js` (`api`, `html`, `table`, `num`, `share`, `inR`, `when`, `scrollBoxes` ...).
- `js/jobs.js`: `finish(id, who, box, heading)` shows and follows a job, `job` is the one that runs, `cancel(button, trouble)`.
- `js/inputs.js` holds what a run needs (price file, costs, size). A tool that starts a job takes it from there and says in one line what it will use,
  with a link to change it.
- Events between tools: `collection` (something was added or removed), `stored` (a price file came in), `using` (it is the one in use), `lines` (indicators for
  the chart), `job` with `{id, kind}` (one that was found running after a reload).
- Look: `.pane` in a `.grid` with hairlines, `h2` and `h3`, `table()` for every list, `.field` for a labelled control, `.seg` for a choice of few,
  `.btn` for the one main action and `.btn.ghost` for others, `.link` in text, `.word` for a verdict, `.checks` for reasons, `.notice` for a warning,
  `plot()` and `follow()` in results.js for curves. Colours only through the variables of `terminal.css`, sizes only through `--t*` and `--s*`. No icons, no
  cards, no rounded corners, no colour, no pop-ups: a question is asked where the button was. Every state is written: empty, working, failed, done.
- Works with the keyboard alone, at 375 px width without sideways scrolling of the page, controls 44 px high for fingers, dark and light.
- Words: short sentences, plain English, no long dash. A number without meaning is not shown. What is only luck is called luck.
- `js/editor.js`: the text is the strategy. The form reads it and changes single lines; what it cannot show stays a line of text.

## Left out, and why

No log-in (it runs on one computer), no price feed or prices of others (their licence), no chat assistant, and no export of Expert Advisors for
MetaTrader: those place real orders, and this tool never does.
