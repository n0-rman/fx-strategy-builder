# Project: FX research terminal

Forecasts and backtests for currency prices. It runs on your own computer and is part of my portfolio site.

The first two tools share one candlestick chart:

- **Forecaster.** The [Kronos](https://github.com/shiyu-coder/Kronos) model reads the last 100 half-hour bars and simulates 20 ways the price could go on, one to five days ahead. The chart shows their middle and the range that holds 8 of 10.
- **Backtester.** Tests a trading rule on past prices with real costs, and then tries to show that a good result was luck. Buys are blue arrows, sells are red ones.

The others build on them:

- **Generator.** Puts strategies together from building blocks, tries them on older prices and says how much of the best result luck explains. A workflow sends strategies through several tests, one after the other.
- **Collection.** Keeps strategies, compares them, and imports and exports them.
- **Portfolio.** Shows what several strategies would have done together and which ones are too alike.
- **Data.** Statistics of a price file, cutting and export.
- **Settings.** Dark page, size of the type and starting values.

It is not financial advice, and nothing in it can place an order.

## What I measured

Kronos has no measurable skill on the EURUSD prices I tested: 618 half-hour forecasts from July 2024 to December 2026, all after the
model's training data ends.

- It got the direction right 47 to 53% of the time. A coin does just as well.
- After one day the price was inside the "8 of 10" range 31% of the time. It should have been about 73%.

The page says so next to every forecast. The point of this project is the testing, not the forecast.

## Start

You need Python (tested with 3.13). The project uses the base Kronos model which is about 400 MB in size and is downloaded from Hugging Face on the first start. It is fast on a Mac with a recent Apple Silicon chip or on an NVIDIA card, and slow without either. I used it on a Macbook Air with an M5 chip - 16 GB Memory.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python server.py
```

Then open <http://localhost:8000/forecast.html>. The server answers only the computer it runs on.

Price data is not included. So I suggest using https://sbp.forexsb.com/#data-export. The page takes CSV files with date, time, open, high, low, close and volume, and a spread column if there is one. It finds the columns by itself and shows the last bar, so you can compare it with your chart. The Forecaster needs bars of 30 minutes or finer; the Backtester takes anything from 1 minute to 1 day.

## Use

1. **Load prices** on the Inputs page. Both tools use the same file.
2. **Forecaster:** choose how far ahead and press *Run forecast*.
3. **Backtester:** choose a strategy, check the costs and press *Run backtest*. The first run that asks Kronos can take several minutes.
   Forecasts are kept, so the next run takes seconds.
4. **Click a trade** to see it in the chart, together with what Kronos had said at that moment.
5. **Test the result further** in its tabs: *Stress* changes the market a little, *Markets* tries other price files, *Optimizer* compares
   settings, *Paper trading* goes on with new prices and never places an order.
6. **Generator:** choose a template and limits, and press *Start the search*. What it keeps goes to the Collection.

The tabs at the top switch between the tools. The chart and everything you typed stay as they were.

## Write a strategy

A strategy can be built in a form on the Inputs page, or written as text, there or as a file in `strategies/`. The text has the following format:

```yaml
name: my_first_strategy
entry_long: "ema(fast) crosses_above ema(slow) and rsi(14) < 70"
exit_long: "close < ema(slow)"
stop: "atr(14) * 1.5"        # distance from the entry; it sets the size of the trade
target_r: 2                  # the target is twice as far away as the stop
risk_per_trade: 0.01         # 1% of the account is lost at the stop

params:                      # [from, to, step]: every combination is tried
  fast: [10, 30, 5]
  slow: [40, 80, 10]
```

| Words | |
|---|---|
| Prices | `open` `high` `low` `close` `volume` |
| Indicators | `ema(n)` `sma(n)` `rsi(n)` `atr(n)` `stdev(n)` `highest(n)` `lowest(n)` `change(n)` and about 30 more, such as `macd` `adx` `stochastic` `cci` |
| Candles | `inside_bar` `pin_bar_up` `pin_bar_down` `narrow_range(n)` |
| Time | `hour` `weekday` |
| Kronos, `n` bars ahead | `kronos_return(n)` `kronos_prob_up(n)` `kronos_width(n)` |
| Conditions | `and` `or` `not` `crosses_above` `crosses_below` `<` `<=` `>` `>=` |

An optional part `manage:` says what happens while a trade is open, for example a trailing stop. The form lists every word and setting.

The text is only read, never run as a program. A strategy can also be a Python class. Those are loaded from `strategies/` alone, never
from the page, and are first checked for looking into the future. `bollinger_fade.py` is an example.

## Costs

`instruments.yaml` holds the costs of eleven markets at [Capital.com](https://capital.com/en-int/ways-to-trade/pricing), collected on 1 January 2027: no commission, the spread shown on the page of
each market, and overnight costs worked out from its fee of 1.5% a year and the interest rates of the two currencies. Slippage is an
estimate. If your price file has a spread column, that spread is used instead. Costs change, and other brokers have other ones, so check
them before you trust a result.

## How a result is judged

- A signal at the close of a bar is filled at the open of the next one, with spread, slippage, commission and overnight costs. If a bar
  touches both the stop and the target, it counts as the stop.
- The settings for each window of dates are chosen on the dates before it, so every trade in the result is on dates they had not seen.
- The newest part of the file, at most six months, is locked. You can open it once, at the very end.
- The result is compared with random entries, with the strategy without Kronos, with buy and hold, and with doubled costs.
- Every run is counted. The more versions you try, the better the best one has to be. The tries of the Generator count too.

The verdict is one of three: *Lost money*, *Not proven* or *Passes these tests*. Most ideas do not pass, and that is normal.

## Good to know

- A backtest describes the past. Real fills can be worse than the ones worked out here.
- Strategies that use Kronos are only judged on prices from July 2024 on, because the model may have seen older ones.
- `runs/terminal.db` holds your price files, runs and locked dates. Deleting it also deletes the count of what you have tried.

## Folders

| | |
|---|---|
| `forecast.html` `terminal.css` `js/` | the page |
| `server.py` | the local server |
| `fast_kronos.py` | faster sampling for Kronos, with the same results |
| `terminal/` | price files, strategies, trading engine, statistics |
| `strategies/` `instruments.yaml` | your rules and your costs |
| `tests/` | about 2,100 tests |
| `docs/architecture.md` | how the parts fit together |

## Tests

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -m "not model"
.venv/bin/ruff check .
```

The tests of the page need Google Chrome. Leave out `-m "not model"` to test the real model as well.

## Licences of others

- [Kronos](https://github.com/shiyu-coder/Kronos), MIT
- [TradingView Lightweight Charts](https://github.com/tradingview/lightweight-charts), Apache 2.0
- https://sbp.forexsb.com/#data-export Developed by Forex Software Ltd. Copyright © 2026 - All rights reserved.
- JetBrains Mono and the other fonts, SIL Open Font License 1.1
