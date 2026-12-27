
import pandas as pd
import csv
from datetime import datetime

input_file = "data/EURUSD_historical_data-3.csv"
output_file = "data/EURUSD_M30.csv"

print("Reading CSV...", flush=True)

with open(input_file, "r", encoding="utf-8-sig") as f:
    lines = f.readlines()

# Remove introductory title
rows = list(csv.reader(lines[1:]))

# Remove trailing empty columns
rows = [row[:7] for row in rows if len(row) >= 7]

# Remove header
rows = rows[1:]

print("Parsing dates...", flush=True)

data = []

for row in rows:
    try:
        timestamp = datetime.strptime(
            row[0].strip(),
            "%m/%d/%Y %H:%M"
        )

        data.append({
            "timestamps": timestamp.strftime("%Y-%m-%d %H:%M:%S"),
            "open": float(row[1]),
            "high": float(row[2]),
            "low": float(row[3]),
            "close": float(row[4]),
            "volume": 0
        })

    except (ValueError, IndexError):
        continue

print("Creating DataFrame...", flush=True)

df = pd.DataFrame(data)

df = df.sort_values("timestamps").reset_index(drop=True)

print("Saving CSV...", flush=True)

df.to_csv(output_file, index=False)

print("\nSUCCESS!")
print("Total candles:", len(df))
print("First candle:", df["timestamps"].iloc[0])
print("Last candle:", df["timestamps"].iloc[-1])
print(df.head())
