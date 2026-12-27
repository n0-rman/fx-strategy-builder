# Architecture

One local Python server, one web page, no build step. The browser holds inputs and draws results; Python does the maths.

    forecast.html, terminal.css, js/     INPUT and WORKSPACE views
    server.py                            static files, /api/forecast, everything else under /api/ goes to terminal/api.py
    fast_kronos.py                       Kronos sampling
    terminal/
      data.py         bars, clock detection, quality checks, resampling, trading days, sessions, regimes
      store.py        one SQLite file (runs/terminal.db): forecasts, datasets, runs, holdouts, paper sessions
      signals.py      Kronos forecasts as signals: past bars only, fixed seeds, cached
      expression.py   safe expression language and indicators
      strategy.py     Strategy base class, YAML strategies, instruments, validation
      engine.py       Signals, Costs, Sizing; fills, gaps, funding, position size, trades
      metrics.py      trade and equity statistics, Deflated Sharpe Ratio
      validate.py     windows, sensitivity, walk-forward, Monte Carlo, baselines, cost stress, holdout, verdict
      research.py     Kronos accuracy, breakdowns, features, comparison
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
5. Nothing here can place a real order.
6. One warm-up for every parameter set of a run: no signals until the slowest indicator of the whole grid has settled.
7. Each walk-forward window is its own simulation: it starts flat and closes what is open at its last bar, so no later price can reach a score.
8. Kronos is skipped only where the rest of the rule already decides; a cross needs bar `i` and bar `i - 1`.
9. A strategy that uses Kronos is judged only on trades signalled from 1 July 2024 on, after the model's training data ends.
10. The heatmap uses only bars before the first unseen window. The holdout is in no other figure.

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
    save_run(kind, spec, summary, result, daily=None) -> id;  run(id);  runs()
    attempts(symbol, first, last)                    daily unseen returns of earlier studies on overlapping dates
    holdout(symbol), lock_holdout(symbol, first, last), open_holdout(symbol, run)
    save_paper(session), paper(id), papers()         for paper trading, which is not built yet

`spec` repeats a run exactly: dataset id, strategy text, params, costs, sizing, Kronos settings, seeds, code version, model fingerprint, versions.

### Kronos (`signals.py`)

    Kronos(bars, settings, cache, model, lock, on_progress=None)
    KronosSettings(history=100, samples=20, seed=0, temperature=1.0, top_p=0.9);  settings.check(h), seconds(h)
    kronos.ret(h, where), prob_up(h, where), width(h, where)    one number per bar, NaN where `where` is false
    kronos.paths(i, h) -> (samples, h);  kronos.key(i, h);  kronos.hits, kronos.misses
    fingerprint(model)

`model` is `(model, tokenizer)` and `lock` the one the live forecaster holds. `cache` is anything with `get` and `put`.
`on_progress(done, total)` counts the new forecasts of one call and may raise to stop.

### Strategies (`strategy.py`)

    Strategy.signals(bars, params, kronos) -> Signals (engine.py)

| field | type | meaning at bar `i` |
|---|---|---|
| long, short | bool | enter at the next open |
| exit_long, exit_short | bool | leave at the next open |
| stop | float64 | distance in price from the entry fill; NaN means no trade |
| target | float64 | distance in price from the entry fill; NaN means none |

    name, text, defaults {name: value}, params {name: [values]}, risk, timeframe (seconds or None), uses_kronos, kronos (KronosSettings)
    grid()                      every allowed parameter set, as a list of dicts
    warmup()                    bars before the first signal, for the whole grid
    horizons()                  how far ahead Kronos is asked
    wanted(bars, params)        {h: bool array}: the bars where Kronos will be asked, without asking it
    parts(bars, params, kronos) [{"rule", "fired", "parts": [{"text", "true"}]}], how often each part was true
    without_kronos()            the same strategy without its Kronos conditions, or None

    load_yaml(text, name), load_folder(path) -> [{"file", "strategy" or "error"}], load_instruments(path), check_lookahead(...)

`StrategyError(ValueError)` carries `problems = [{"where", "line", "message"}]`, all of them at once where possible.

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
| reason | stop, gap (past the stop at an open), target, signal, end |
| capped, both | size cut by the leverage limit; stop and target touched in the same bar, counted as stop |

### Statistics (`metrics.py`, `validate.py`, `research.py`)

    metrics.figures(trades, days, equity, gross=False) -> dict     the keys under "figures" below
    metrics.daily(bars, start, equity) -> (days, values)           account at the end of each trading day, Monday to Friday
    metrics.deflated_sharpe(returns, others) -> dict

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
     "why": {"sharpe": "Needs 250 days."},       reasons for figures that are null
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
     "warnings": ["..."]
    }

### Test of Kronos

Kind `accuracy`. Up to 1,000 forecasts on one price file, none overlapping the next. It belongs to the price file, the model and the settings
in its spec, is not in the list of runs and does not count as an attempt.

    {
     "id", "created", "kind": "accuracy", "spec": {"dataset", "step", "kronos", "horizons", "model", ...}, "data": {...},
     "forecasts", "first", "last", "samples",
     "should",                                   share of prices an honest range holds; below 0.8 because it is made of few paths
     "luck": {"direction", "correlation", "inside"},      how far luck alone goes from 0.5, 0 and `should` in 95 of 100 tests
     "horizons": [{"h", "direction", "correlation",
                   "error", "whole",             of the middle and of the whole range (CRPS), against no change and the usual moves before
                   "inside", "ranks": [samples + 1 counts],
                   "chances": [{"from", "to", "forecasts", "rose"}]}],
     "verdict": {"word": "Better than chance" | "No better than chance", "text", "reasons": [{"ok", "text"}]}
    }

### HTTP

Every reply is JSON; an error is `{"error", "field"?, "choices"?, "problems"?, "quality"?}` with status 400, 404, 409, 415 or 500.

| route | body or reply |
|---|---|
| POST /api/forecast | unchanged |
| GET /api/setup | `{strategies: [{file, name, text, error?, params, defaults, uses_kronos}], instruments: {name: costs}, datasets: [...], job}` |
| POST /api/datasets | `{name, symbol, clock?, spread_unit?, written?, columns}` -> dataset without its bars |
| GET /api/datasets/ID/bars?step=S | `{time, open, high, low, close, volume}` |
| POST /api/check | `{strategy: {file} or {text}, dataset?}` -> `{name, params, defaults, uses_kronos, horizons, forecasts, seconds}` |
| GET /api/datasets/ID/accuracy?step=S | `{run}`: the last test of Kronos on this file with the model and settings in use, or null |
| POST /api/jobs | `{kind: "study", dataset, strategy: {file} or {text}, costs, sizing, kronos, equity}`, `{kind: "holdout", run}` or `{kind: "accuracy", dataset, step?}` -> `{id}`; 409 while one runs |
| GET /api/jobs/ID | `{id, kind, state: "running" / "done" / "failed" / "cancelled", stage, done, total, seconds_left, error, problems, run}` |
| POST /api/jobs/ID/cancel | the same; the job stops at its next step |
| GET /api/runs | `[{id, created, kind, name, symbol, step, verdict, trades, expectancy_r, growth, max_drawdown}]` |
| GET /api/runs/ID | the run result, or the test of Kronos |
| GET /api/runs/ID/forecast/N | `{signal, times, low, mid, high, paths}`: what Kronos said at the signal of trade N, from the store |
| POST /api/compare | `{runs: [id]}` -> `{runs, day, curves, correlation}`: accounts on shared days, correlation of daily returns |
