"""TradingView-style interactive chart using TradingView's open-source Lightweight Charts.
Writes a standalone HTML file that opens in any browser on your Mac (no Plotly)."""
import json
import pandas as pd

LWC_URL = "https://unpkg.com/lightweight-charts@4.2.0/dist/lightweight-charts.standalone.production.js"


def _t(ts):
    return int(pd.Timestamp(ts).timestamp())


def build_chart(history, forecast, paths, timestamps, out="data/EURUSD_forecast.html"):
    """history: DataFrame(timestamps, open, high, low, close)
    forecast: DataFrame(timestamps, open, high, low, close) = median forecast
    paths: array (n_samples, pred_len) of forecast close prices, one row per sampled path
    timestamps: forecast timestamps (length pred_len)"""
    hist = [{"time": _t(r.timestamps), "open": float(r.open), "high": float(r.high),
             "low": float(r.low), "close": float(r.close)} for r in history.itertuples()]
    fc = [{"time": _t(r.timestamps), "open": float(r.open), "high": float(r.high),
           "low": float(r.low), "close": float(r.close)} for r in forecast.itertuples()]

    # Start each path at the last real close so the fan connects to history
    anchor_t = _t(history["timestamps"].iloc[-1])
    anchor_v = float(history["close"].iloc[-1])
    ts = [_t(t) for t in timestamps]
    path_series = []
    for p in paths:
        pts = [{"time": anchor_t, "value": anchor_v}]
        pts += [{"time": t, "value": float(v)} for t, v in zip(ts, p)]
        path_series.append(pts)

    html = TEMPLATE.replace("__LWC__", LWC_URL)
    html = html.replace("__HIST__", json.dumps(hist))
    html = html.replace("__FC__", json.dumps(fc))
    html = html.replace("__PATHS__", json.dumps(path_series))
    html = html.replace("__NPATHS__", str(len(path_series)))
    with open(out, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"Chart saved to {out} (open it in your browser)")


TEMPLATE = """<!doctype html>
<html><head><meta charset="utf-8"><title>EUR/USD Kronos Forecast</title>
<style>
  html,body{margin:0;height:100%;background:#131722;color:#d1d4dc;font-family:-apple-system,BlinkMacSystemFont,sans-serif}
  #bar{height:40px;display:flex;align-items:center;padding:0 16px;font-size:13px;border-bottom:1px solid #2a2e39}
  #chart{height:calc(100% - 40px)}
  .blue{color:#2962ff}.orange{color:#ff9800}
</style>
<script src="__LWC__"></script>
</head><body>
<div id="bar">EUR/USD M30 &middot; Kronos forecast &middot; 1 day ahead &middot;
  <span class="blue">&nbsp;blue = median forecast</span>&nbsp;&middot;&nbsp;lines = __NPATHS__ sampled paths</div>
<div id="chart"></div>
<script>
const hist = __HIST__;
const fc = __FC__;
const paths = __PATHS__;

const chart = LightweightCharts.createChart(document.getElementById('chart'), {
  layout: { background: { color: '#131722' }, textColor: '#d1d4dc' },
  grid: { vertLines: { color: '#1e222d' }, horzLines: { color: '#1e222d' } },
  timeScale: { timeVisible: true, secondsVisible: false, borderColor: '#2a2e39' },
  rightPriceScale: { borderColor: '#2a2e39' },
  crosshair: { mode: 0 },
  width: document.getElementById('chart').clientWidth,
  height: document.getElementById('chart').clientHeight,
});

const histSeries = chart.addCandlestickSeries({
  upColor: '#26a69a', downColor: '#ef5350', borderVisible: false,
  wickUpColor: '#26a69a', wickDownColor: '#ef5350'
});
histSeries.setData(hist);

const fcSeries = chart.addCandlestickSeries({
  upColor: 'rgba(41,98,255,0.6)', downColor: 'rgba(255,152,0,0.6)', borderVisible: false,
  wickUpColor: '#2962ff', wickDownColor: '#ff9800'
});
fcSeries.setData(fc);

paths.forEach(p => {
  const s = chart.addLineSeries({
    color: 'rgba(120,160,255,0.18)', lineWidth: 1,
    priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false
  });
  s.setData(p);
});

chart.timeScale().fitContent();
window.addEventListener('resize', () => {
  const el = document.getElementById('chart');
  chart.resize(el.clientWidth, el.clientHeight);
});
</script>
</body></html>
"""
