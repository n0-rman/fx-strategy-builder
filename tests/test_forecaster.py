"""Safety net for the forecaster that existed before the research terminal: same inputs, same answers, same errors."""
import json, threading, urllib.error, urllib.request
from functools import partial
from http.server import ThreadingHTTPServer

import numpy as np
import pytest

import server

HALF_HOUR = 1800
MONDAY = 1_767_571_200                 # 2026-01-05 00:00 UTC


def candles(n, step=HALF_HOUR, start=MONDAY, weekends=False):
    rng, price, out, t = np.random.default_rng(1), 1.1, [], start
    while len(out) < n:
        if weekends or (t // 86400 + 3) % 7 < 5:
            close = price + rng.normal(0, 4e-4)
            out.append(dict(time=t, open=price, high=max(price, close) + 1e-4, low=min(price, close) - 1e-4,
                            close=close, volume=100))
            price = close
        t += step
    return out


@pytest.fixture
def fake_model(monkeypatch):
    """Paths that rise by 1, 2, 3 ... steps, different per path, so percentiles are easy to check by hand."""
    seen = {}

    def predict(model, tokenizer, history, x_ts, y_ts, samples, max_context):
        seen.update(history=history, x_ts=x_ts, y_ts=y_ts, samples=samples, max_context=max_context)
        paths = np.zeros((samples, len(y_ts), 6))
        paths[:, :, 3] = 1.1 + np.arange(samples)[:, None] * 1e-3 + np.arange(len(y_ts)) * 1e-4
        return paths

    monkeypatch.setattr(server, "kronos", (None, None))
    monkeypatch.setattr(server, "predict_paths", predict)
    return seen


def test_forecast_shape_and_percentiles(fake_model):
    """Kronos says 1.1 to 1.119 after one step and 0.0047 more after 48. The range lies around the last price and is wider."""
    bars = candles(500)
    out = server.forecast(dict(interval_minutes=30, steps=48, candles=bars))
    assert set(out) == {"times", "low", "mid", "high", "own", "samples", "paths"}
    assert len(out["times"]) == len(out["low"]) == len(out["mid"]) == len(out["high"]) == 48
    assert out["samples"] == len(out["paths"]) == server.SAMPLES == 20
    last = bars[-1]["close"]
    assert out["mid"] == pytest.approx([last] * 48, abs=1e-6)
    for step, wider in ((0, 2.45 ** 0.5), (47, 9.5 ** 0.5)):             # 2.3 + 0.15 after one bar, 2.3 + 48 * 0.15 after a day
        assert out["low"][step] == pytest.approx(last - 0.0084 * wider, abs=2e-6)
        assert out["high"][step] == pytest.approx(last + 0.0084 * wider, abs=2e-6)
        assert [path[step] for path in out["paths"]] == pytest.approx(last + (np.arange(20) - 9.5) * 1e-3 * wider, abs=2e-6)
    assert out["own"] == pytest.approx([1.1047 + 0.0011, 1.1047 + 0.0095, 1.1047 + 0.0179], abs=1e-6)


def test_model_only_sees_the_latest_history(fake_model):
    bars = candles(500)
    out = server.forecast(dict(interval_minutes=30, steps=48, candles=bars))
    assert len(fake_model["history"]) == server.LOOKBACK
    assert fake_model["history"]["time"].iloc[-1] == bars[-1]["time"]
    assert out["times"][0] > bars[-1]["time"]
    assert fake_model["max_context"] == server.MAX_CONTEXT


@pytest.mark.parametrize("steps", [1, 4, 48])
def test_weekends_are_skipped(steps):
    times = [c["time"] for c in candles(480)]           # two full trading weeks, ending on a Friday night
    future = server.future_times(times, steps, HALF_HOUR)
    assert future == [MONDAY + 14 * 86400 + i * HALF_HOUR for i in range(steps)]


def test_finer_data_is_grouped_and_the_unfinished_bar_dropped():
    minutes = candles(65, step=60)                      # two whole half hours and five minutes of a third
    df = server.prepare(minutes, HALF_HOUR)
    assert df["time"].tolist() == [MONDAY, MONDAY + HALF_HOUR]
    first = minutes[:30]
    assert df["open"][0] == first[0]["open"] and df["close"][0] == first[-1]["close"]
    assert df["high"][0] == max(c["high"] for c in first) and df["low"][0] == min(c["low"] for c in first)
    assert df["volume"][0] == 3000


@pytest.mark.parametrize("change, message", [
    (dict(candles=[]), "Each candle needs"),
    (dict(candles=candles(2)), "Not enough candles"),
    (dict(candles=candles(40)), "Need at least 64 bars"),
    (dict(steps=0), "steps must be between"),
    (dict(steps=481), "steps must be between"),
    (dict(interval_minutes=0), "interval_minutes must be at least 1"),
    (dict(steps=None), "must be whole numbers"), (dict(interval_minutes=[30]), "must be whole numbers"),
    (dict(steps=float("inf")), "must be whole numbers"),
    (dict(candles=candles(200, step=3600)), "60-minute bars"),
    (dict(candles=[dict(time=1, open=1)]), "Each candle needs"),
])
def test_mistakes_get_a_clear_message(fake_model, change, message):
    with pytest.raises(ValueError, match=message):
        server.forecast({**dict(interval_minutes=30, steps=48, candles=candles(200)), **change})


@pytest.fixture
def site(fake_model):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), partial(server.Handler, directory=str(server.ROOT)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()
    httpd.server_close()


def post(url, body):
    request = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)


def test_forecast_over_http(site):
    status, out = post(site + "/api/forecast", dict(interval_minutes=30, steps=48, candles=candles(500)))
    assert status == 200 and len(out["times"]) == 48
    status, out = post(site + "/api/forecast", dict(interval_minutes=30, steps=48, candles=candles(2)))
    assert status == 400 and "Not enough candles" in out["error"]


@pytest.mark.parametrize("page", ["/", "/forecast.html", "/legal.html", "/me.webp"])
def test_pages_are_served(site, page):
    with urllib.request.urlopen(site + page) as r:
        assert r.status == 200 and r.headers["Cache-Control"] == "no-cache"


@pytest.mark.model
def test_real_model_is_repeatable_and_ordered():
    import torch
    model = server.load_kronos(server.MODEL_ID, server.TOKENIZER_ID, server.DEVICE)
    runs = []
    for _ in range(2):
        torch.manual_seed(7)
        server.kronos = model
        runs.append(server.forecast(dict(interval_minutes=30, steps=48, candles=candles(500))))
    server.kronos = None
    assert runs[0] == runs[1]
    low, mid, high = (np.array(runs[0][k]) for k in ("low", "mid", "high"))
    assert (low <= mid).all() and (mid <= high).all()
    assert abs(mid[0] / candles(500)[-1]["close"] - 1) < 0.01
