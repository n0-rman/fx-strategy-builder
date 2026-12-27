# Architecture

One local Python server, one web page, no build step. The browser holds inputs and draws results; Python does the maths.

    forecast.html, terminal.css, js/     INPUT and WORKSPACE views
    server.py                            static files, /api/forecast (unchanged), routes from terminal/api.py
    fast_kronos.py                       Kronos sampling (unchanged)
    terminal/
      data.py         bars, clock detection, quality checks, sessions, regimes
      store.py        one SQLite file (cache/terminal.db): forecasts, runs, holdouts, paper state
      signals.py      Kronos forecasts as signals: past bars only, fixed seeds, cached
      expression.py   safe expression language and indicators
      strategy.py     Strategy base class, YAML strategies, instrument costs, validation
      engine.py       fills, costs, gaps, funding, sizing
      metrics.py      trade and equity statistics, Deflated Sharpe Ratio
      validate.py     sensitivity, walk-forward, Monte Carlo, baselines, cost stress, holdout, verdict
      research.py     calibration, breakdowns, MAE/MFE, filters, features, comparison
      paper.py        paper trading, decay alerts, kill switch (no code path to a broker)
      report.py       one-page report
      api.py          routes and background jobs
    strategies/       YAML and Python strategies
    instruments.yaml  pip size, spread, commission, slippage, funding per instrument
    tests/            pytest; `-m "not model"` skips the tests that load Kronos

## Rules every module keeps

1. A value for bar `i` may use bars `0..i` only. Orders decided at the close of `i` fill at the open of `i + 1`.
2. Undefined is NaN in arrays and None in JSON. Undefined never means "yes".
3. Same inputs, same outputs: every random draw has a seed that is stored with the run.
4. Messages say what is wrong, where, and how to fix it. Bad input raises ValueError; the API turns it into a 400.
5. Nothing here can place a real order.
6. One warm-up for every parameter set of a run: no signals until the slowest indicator of the whole grid has settled.
7. Each walk-forward window is its own simulation: it starts flat and closes what is open at its last bar, so no later price can reach a score.
8. Kronos is skipped only where the rest of the rule already decides; a cross needs bar `i` and bar `i - 1`.
9. A strategy that uses Kronos is judged only on trades signalled from July 2024 on, after the model's training data ends.

## Contracts

### Bars (`data.py`)

Frozen dataclass of equal-length numpy arrays, oldest first.

| field | type | meaning |
|---|---|---|
| time | int64 | bar open in seconds, on the file's own clock; this is what the chart shows and Kronos reads |
| utc | int64 | bar open in true UTC, for sessions and overnight funding |
| open, high, low, close | float64 | prices, bid side |
| volume | float64 | as in the file |
| spread | float64 | spread of the bar in price units, NaN when the file has none |
| step | int | seconds per bar |
| symbol | str | for example EURUSD |

`len(bars)`, `bars.cut(end)` (the first `end` bars), `bars.part(start, end)`.

### Dataset

`{id, name, symbol, step, clock, bars, first, last, has_spread, quality: [{check, severity, count, message, examples}]}`.
`id` is the SHA-256 of the cleaned arrays. Severity is `reject`, `warn` or `note`. Stored as `cache/datasets/<id>.npz`.

### Signals (`strategy.py`)

`Strategy.signals(bars, params, kronos) -> Signals`, arrays as long as `bars`:

| field | type | meaning at bar `i` |
|---|---|---|
| long, short | bool | enter at the next open |
| exit_long, exit_short | bool | leave at the next open |
| stop | float64 | distance in price from the entry fill; NaN or not above 0 means no trade |
| target | float64 | distance in price from the entry fill; NaN means none |

A strategy also has `name`, `text` (its source), `params {name: [values]}`, `defaults {name: value}`, `risk`, `timeframe`, `uses_kronos`,
`kronos` (history, samples, seed) and `without_kronos()`, which returns the same strategy with its Kronos conditions removed, or None.

### Kronos (`signals.py`)

`Kronos(bars, settings, store, model)` with `ret(h, where)`, `prob_up(h, where)`, `width(h, where)`. `where` is a bool array: only those bars are
forecast, the rest is NaN. `paths(i, h)` returns the simulated closes behind a bar, `(samples, h)`, and `key(i, h)` its cache key.
The model reads `settings.history` bars ending at `i`; `history + h` may not exceed 512. The key hashes exactly what the model is given
(prices, volume, past and future timestamps, settings) plus both weight files, device, torch and sampler version. The model and its lock are
passed in; seeding happens inside the lock and the random state is put back. The cache is anything with `get(key)` and `put(key, closes)`.

### Costs and sizing

`Costs(pip, spread, slippage, commission, lot, funding_long, funding_short)`: spread and slippage in pips (`spread=None` uses the file's own),
commission in account currency per lot and side, funding in percent per year. `costs.times(2)` is the stress version.
`Sizing(kind, risk, vol_target, max_leverage)` with kind `risk` (fixed fraction of equity at the stop) or `volatility`.

### Trade (`engine.py`)

`simulate(bars, signals, costs, sizing, equity, start, end) -> Result(trades, equity, gross_equity, skipped, capped)`; the equity arrays have one
value per bar, marked to market at the close.

| field | meaning |
|---|---|
| side | 1 long, -1 short |
| signal, entry_bar, exit_bar | bar indexes |
| entry, exit | fill prices including spread and slippage |
| units, risk | size in base currency; money lost if the stop fills exactly |
| gross, spread, slippage, commission, funding, net | money; `gross - spread - slippage - commission - funding == net` |
| r | net / risk |
| mae, mfe | worst and best open result in R |
| reason | stop, target, signal, gap, end |

### Run (`store.py`)

`{id, created, kind, dataset, strategy {name, text}, params, costs, sizing, settings, seeds, code, model, trials, result}`: enough to repeat a run
exactly. `trials` counts every parameter set ever tried on that dataset family and feeds the Deflated Sharpe Ratio.

### HTTP

| route | body or reply |
|---|---|
| POST /api/forecast | unchanged |
| POST /api/datasets | `{name, symbol, clock?, timeframe?, columns: {time, open, high, low, close, volume, spread?}}` -> Dataset |
| GET /api/setup | strategies, instruments, defaults |
| POST /api/check | `{strategy}` -> `{ok, errors: [{where, message}], summary}` |
| POST /api/jobs | `{kind, dataset, ...}` -> `{id}` |
| GET /api/jobs/ID | `{state, stage, done, total, seconds_left, error, run}` |
| POST /api/jobs/ID/cancel | |
| GET /api/runs, /api/runs/ID | history, full result |
| GET /api/runs/ID/trades/N | the trade, its bars and the forecast as it was then |
| GET /api/runs/ID/report | printable page |
| /api/paper | state; start, stop, new bars, kill |
