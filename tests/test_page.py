"""The page in a real browser, on the real server with invented prices and a stand-in for the model.

Both tools share one chart. It stays as the person left it while everything around it changes."""
import threading
from datetime import datetime, timezone
from functools import partial
from http.server import ThreadingHTTPServer

import numpy as np
import pytest

import server
from tests.browser import CHROME, Chrome

pytestmark = [pytest.mark.browser, pytest.mark.skipif(not CHROME, reason="needs Google Chrome")]

# Counts how often a chart is made and how often its candles are set, and keeps hold of both.
WATCH = """
window.seen = {charts: 0, set: 0};
let library;
Object.defineProperty(window, 'LightweightCharts', {get: () => library, set: made => {
  library = {...made, createChart: (...how) => {
    const chart = made.createChart(...how), add = chart.addCandlestickSeries.bind(chart);
    chart.addCandlestickSeries = options => {
      const candles = add(options), set = candles.setData.bind(candles);
      candles.setData = data => { seen.set++; seen.bars = data; set(data); };
      return seen.candles = candles;
    };
    seen.charts++;
    return seen.chart = chart;
  }};
}});
window.where = () => {
  const time = seen.chart.timeScale(), {from, to} = time.getVisibleLogicalRange(), last = seen.bars.length - 1;
  const canvas = document.querySelector('#chart canvas'), box = document.querySelector('#chart').getBoundingClientRect();
  seen.canvas ??= canvas;
  return {charts: seen.charts, set: seen.set, same: seen.canvas === canvas, from: +from.toFixed(3), to: +to.toFixed(3),
    x: Math.round(time.logicalToCoordinate(last)), y: Math.round(seen.candles.priceToCoordinate(seen.bars[last].close)),
    box: [box.x, box.y + scrollY, box.width, box.height].map(Math.round)};
};
"""


BOX = "(r => [r.x, r.y, r.width, r.height])($('#chart').getBoundingClientRect())"


@pytest.fixture(scope="module")
def prices(tmp_path_factory):
    """Invented half-hour prices in the layout of the provider's export: newest first, no header, spread in points."""
    rng, t, times = np.random.default_rng(5), int(datetime(2026, 12, 18, 21, 30, tzinfo=timezone.utc).timestamp()), []
    while len(times) < 6000:
        day = datetime.fromtimestamp(t, timezone.utc)
        if not (day.weekday() == 5 or (day.weekday() == 4 and day.hour >= 22) or (day.weekday() == 6 and day.hour < 22)):
            times.append(day)
        t -= 1800
    n = len(times)
    close = 1.08 * np.exp(rng.normal(0, 6e-4, n).cumsum())
    opens = np.r_[1.08, close[:-1]]
    high, low = np.maximum(opens, close) + rng.exponential(3e-4, n), np.minimum(opens, close) - rng.exponential(3e-4, n)
    columns = zip(times[::-1], opens, high, low, close, rng.integers(400, 6000, n), rng.integers(2, 14, n))
    rows = [f"{day:%Y-%m-%d,%H:%M},{o:.5f},{h:.5f},{lo:.5f},{c:.5f},{v},{s}" for day, o, h, lo, c, v, s in columns]
    path = tmp_path_factory.mktemp("prices") / "EURUSD_M30_invented.csv"
    path.write_text("\n".join(rows[::-1]) + "\n")
    return path


def random_walks(model, tokenizer, history, x_ts, y_ts, samples, max_context):
    paths = np.zeros((samples, len(y_ts), 6))
    paths[:, :, 3] = history["close"].iloc[-1] * (1 + np.random.default_rng(1).normal(0, 4e-4, paths.shape[:2]).cumsum(axis=1))
    return paths


@pytest.fixture(scope="module")
def site():
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(server, "kronos", (None, None))
        patch.setattr(server, "predict_paths", random_walks)
        patch.setattr(server.Handler, "log_message", lambda *args: None)
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), partial(server.Handler, directory=str(server.ROOT)))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{httpd.server_port}/forecast.html"
        httpd.shutdown()
        httpd.server_close()


@pytest.fixture(scope="module")
def chrome():
    browser = Chrome()
    browser.before(WATCH)
    browser.resize(1280, 900)
    yield browser
    browser.close()


@pytest.fixture
def visitor(chrome, site):
    """Somebody who opens the page for the first time."""
    chrome.calm()
    chrome.open(site)
    chrome.js("sessionStorage.clear()")
    chrome.open("about:blank")
    yield chrome
    assert [error for error in chrome.errors() if "/api/" not in error] == []


@pytest.fixture
def page(visitor, site, prices):
    """The Forecaster with a price file loaded and its first forecast on the chart."""
    visitor.open(site)
    accept(visitor)
    visitor.upload("#file", prices)
    visitor.until("$('#msg').textContent.startsWith('Ready')")
    run(visitor)
    return visitor


def accept(page):
    page.click("#agree"); page.click("#accept")
    page.until("view !== 'terms'")


def settled(page):
    """The chart library draws one frame after it was asked to."""
    page.js("new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(done, 30))))")


def run(page):
    page.click("#run")
    page.until("view === 'workspace' && $('#status').textContent === 'Forecast ready.'")
    settled(page)


def tab(page, name):
    page.click(f"#tools a[href='#/{name}']")
    settled(page)


def where(page):
    settled(page)
    return page.js("where()")


def scroll(page, bars):
    """The person pushes the chart to the right by hand, about `bars` candles far."""
    x, y, _, height = page.js(BOX)
    wide = page.js("seen.chart.timeScale().logicalToCoordinate(1) - seen.chart.timeScale().logicalToCoordinate(0)")
    mouse = partial(page.ask, "Input.dispatchMouseEvent", y=y + height / 2, button="left")
    mouse(type="mousePressed", x=x + 100, clickCount=1)
    for part in range(1, 11):
        mouse(type="mouseMoved", x=x + 100 + wide * bars * part / 10, buttons=1)
    mouse(type="mouseReleased", x=x + 100 + wide * bars, clickCount=1)
    settled(page)


def test_new_forecasts_and_the_other_tool_do_not_move_the_chart(page):
    first = where(page)
    assert (first["charts"], first["set"], first["same"]) == (1, 1, True)
    for days in (2, 3, 1):
        page.click(f"#horizon [data-days='{days}']")
        page.until(f"$('#note').textContent.includes('{days}-day') && $('#status').textContent === 'Forecast ready.'")
        assert {**where(page), "y": 0} == {**first, "y": 0}              # a wider forecast may need more height, nothing else
    assert where(page) == first

    page.click("#edit"); settled(page)
    page.click("#back")
    assert where(page) == first
    for _ in range(2):
        tab(page, "backtester")
        page.js("go('backtester/workspace')")
        assert where(page) == first                                      # to the pixel: the forecast is gone, its room is not
        tab(page, "forecaster")
        assert where(page) == first


def test_a_place_the_person_chose_survives_the_next_forecast(page):
    before = where(page)
    scroll(page, 40)
    mine = where(page)
    assert mine["from"] < before["from"] - 20
    page.click("#horizon [data-days='5']")
    page.until("$('#note').textContent.includes('5-day')")
    now = where(page)
    assert (now["from"], now["to"], now["set"]) == (mine["from"], mine["to"], 1)
    assert page.js("!$('#find').hidden && $('#find').textContent") == "Show forecast"
    page.click("#find")
    assert where(page)["to"] > before["to"] and page.js("$('#find').hidden")


def test_another_timeframe_shows_the_same_dates(page):
    scroll(page, 300)
    dates = """(({from, to}) => [from, to].map(i => seen.bars[Math.max(0, Math.min(seen.bars.length - 1, Math.round(i)))].time))(
        seen.chart.timeScale().getVisibleLogicalRange())"""
    before = page.js(dates)
    for minutes in (240, 60, 1440, 30):
        page.click(f"[data-tf='{minutes}']"); settled(page)
        assert page.js("$('#tfs [aria-pressed=true]').dataset.tf") == str(minutes)
        near = 3 * 86_400 if minutes == 1440 else max(minutes, 60) * 60       # one candle, and between two days may lie a weekend
        assert all(abs(was - now) <= near for was, now in zip(before, page.js(dates)))
    assert where(page)["set"] == 5 and where(page)["same"]


def test_what_lies_over_the_candles_comes_and_goes_without_them(page):
    first = where(page)
    for box in ("[data-l=mean]", "[data-l=band]", "[data-l=paths]", "[data-i=sma]", "[data-i=ema]", "[data-i=bb]"):
        for _ in range(2):
            page.click(box)
            assert {**where(page), "y": 0} == {**first, "y": 0}
    assert where(page) == first


def test_pointing_at_a_candle_moves_nothing(page):
    first = where(page)
    x, y, width, height = page.js(BOX)
    page.ask("Input.dispatchMouseEvent", type="mouseMoved", x=x + width / 2, y=y + height / 2)
    page.until("$('#ohlc').textContent")
    assert where(page) == first


def test_a_forecast_is_drawn_from_left_to_right_in_place(page):
    first = where(page)
    page.calm(False)
    page.click("#horizon [data-days='2']")
    page.until("$('#note').textContent.includes('2-day')")
    for _ in range(5):
        assert {**where(page), "y": 0} == {**first, "y": 0}
    tab(page, "backtester"); tab(page, "forecaster")                     # leaving in the middle of it does no harm
    assert {**where(page), "y": 0} == {**first, "y": 0}


def test_every_address_waits_for_the_terms_and_is_opened_after_them(visitor, site):
    for asked, opened in (("", "#/forecaster/inputs"), ("#/backtester/workspace", "#/backtester/workspace"),
                          ("#/backtester", "#/backtester/inputs"), ("#/nonsense", "#/forecaster/inputs"),
                          ("#/input", "#/forecaster/inputs"), ("#/workspace", "#/forecaster/workspace")):        # older addresses
        visitor.open("about:blank"); visitor.open(site + asked)
        assert visitor.js("location.hash") == "#/terms" and visitor.js("$('#tools').hidden")
        accept(visitor)
        assert visitor.js("location.hash") == opened
        visitor.js("sessionStorage.clear()")


def test_back_and_forward_keep_the_tool_and_its_view(page):
    tab(page, "backtester")
    assert page.js("$('#tools [aria-current]').textContent") == "Backtester"
    page.js("history.back()"); page.until("location.hash === '#/forecaster/workspace'")
    page.js("history.forward()"); page.until("location.hash === '#/backtester/inputs'")
    tab(page, "forecaster")
    assert page.js("location.hash") == "#/forecaster/workspace"          # each tool opens where it was left


@pytest.mark.parametrize("width, height", [(360, 780), (768, 1024), (1280, 900), (1920, 1080), (2560, 1440)])
def test_nothing_is_wider_than_the_screen_and_the_chart_has_one_place(page, width, height):
    page.resize(width, height, phone=width < 1000)
    try:
        boxes = []
        for address in ("forecaster/inputs", "backtester/inputs", "forecaster/workspace", "backtester/workspace"):
            page.js(f"go('{address}')"); settled(page)
            assert page.js("document.documentElement.scrollWidth - document.documentElement.clientWidth") == 0, address
            small = """[...document.querySelectorAll('button, select, #tools a')].filter(e => e.offsetParent)
                .filter(e => e.getBoundingClientRect().height < 43.5).map(e => e.textContent.trim().slice(0, 20))"""
            assert width >= 1000 or page.js(small) == [], address        # a finger needs 44 px
            boxes += [where(page)["box"]] if "workspace" in address else []
        assert boxes[0] == boxes[1]
    finally:
        page.resize(1280, 900)
