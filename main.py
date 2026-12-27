"""Forecast data/EURUSD_M30.csv from the command line and save the CSVs and a standalone chart in data/."""
import numpy as np
import pandas as pd

from chart import build_chart
from fast_kronos import load_kronos, predict_paths

LOOKBACK = 512
PRED_LEN = 48          # 48 x 30-minute candles = 1 full day
N_SAMPLES = 20         # number of forecast paths (the "range")

print("Loading Kronos ...", flush=True)
model, tokenizer = load_kronos("NeoQuasar/Kronos-small", "NeoQuasar/Kronos-Tokenizer-base")

df = pd.read_csv("data/EURUSD_M30.csv")
df["timestamps"] = pd.to_datetime(df["timestamps"])
df = df.sort_values("timestamps").reset_index(drop=True)
if len(df) < LOOKBACK:
    raise ValueError(f"Need at least {LOOKBACK} candles!")

hist = df.iloc[-LOOKBACK:]
y_ts = pd.Series(
    pd.date_range(start=df["timestamps"].iloc[-1] + pd.Timedelta(minutes=30),
                  periods=PRED_LEN, freq="30min"),
    name="timestamps",
)

print(f"Sampling {N_SAMPLES} paths...", flush=True)
samples = predict_paths(model, tokenizer, hist, hist["timestamps"], y_ts, samples=N_SAMPLES)
ohlc = samples[:, :, :4]  # (N_SAMPLES, PRED_LEN, open/high/low/close)

# Median forecast candle per step, with high/low kept consistent
med = np.median(ohlc, axis=0)
fc = pd.DataFrame(med, columns=["open", "high", "low", "close"])
fc["high"] = fc[["open", "high", "close"]].max(axis=1)
fc["low"] = fc[["open", "low", "close"]].min(axis=1)
fc.insert(0, "timestamps", y_ts.values)

fc.to_csv("data/EURUSD_forecast.csv", index=False)
paths_df = pd.DataFrame(ohlc[:, :, 3].T, index=y_ts.values,
                        columns=[f"path_{i}" for i in range(N_SAMPLES)])
paths_df.to_csv("data/EURUSD_paths.csv")
print("Saved data/EURUSD_forecast.csv and data/EURUSD_paths.csv")

build_chart(
    history=df.iloc[-300:],        # last ~300 candles of real data
    forecast=fc,
    paths=ohlc[:, :, 3],
    timestamps=y_ts.values,
    out="data/EURUSD_forecast.html",
)
