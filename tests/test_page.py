"""The page in a real browser, on the real server with invented prices and a stand-in for the model.

Both tools share one chart. It stays as the person left it while everything around it changes."""
import re, shutil, threading, time
from datetime import datetime, timezone
from functools import partial

import numpy as np
import pytest
import torch

import server
from terminal import signals
from terminal.api import Api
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


def random_walks(model, tokenizer, history, x_ts, y_ts, samples, max_context, **settings):
    """In the place of Kronos: other paths for other prices, and always the same for the same ones."""
    last, paths = history["close"].iloc[-1], np.zeros((samples, len(y_ts), 6))
    paths[:, :, 3] = last * (1 + np.random.default_rng(int(last * 1e5)).normal(0, 4e-4, paths.shape[:2]).cumsum(axis=1))
    return paths


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    """The real server with the example strategies and a research log of its own."""
    root = tmp_path_factory.mktemp("project")
    shutil.copytree(server.ROOT / "strategies", root / "strategies")
    shutil.copy(server.ROOT / "instruments.yaml", root)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(server, "kronos", (torch.nn.Linear(2, 1), torch.nn.Linear(1, 1)))
        patch.setattr(server, "api", Api(server.kronos, server.LOCK, root))
        patch.setattr(server, "predict_paths", random_walks)
        patch.setattr(signals, "predict_paths", random_walks)
        patch.setattr(server.Handler, "log_message", lambda *args: None)
        httpd = server.Server(0)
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
    assert chrome.errors() == []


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
    """Presses Run and waits for the result of the tool in front."""
    page.js("$('#status').textContent = ''")
    page.click("#run")
    page.until("view === 'workspace' && /Forecast ready|Backtest finished/.test($('#status').textContent)")
    settled(page)


def backtest(page, strategy="ema_cross_kronos_both"):
    """Runs a strategy on the loaded prices and returns its result as the server keeps it."""
    page.js("go('backtester/inputs')")
    page.until("$('#stored-as').textContent.includes('EURUSD M30')")
    choose(page, strategy)
    run(page)
    assert page.js("$('#title').textContent") == f"EURUSD M30, {strategy}"
    return server.api.run(None, server.api.runs(None)[0]["id"])


def choose(page, strategy):
    page.js(f"$('#strategy').value = '{strategy}.yaml'; $('#strategy').onchange()")


def pick(page, n):
    """Clicks the trade in row `n` of the list and waits for what Kronos said about it."""
    page.js(f"$$('#trades tbody tr')[{n}].click()")
    page.until("$('#trade').textContent.includes('Kronos expected')")
    return where(page)


def judge_kronos(page):
    """Presses "Test Kronos" and returns the answer as the server keeps it."""
    page.until("$('[data-test]')")
    page.click("[data-test]")
    page.until("$('#record .ranks')")
    newest = server.api.setup(None)["datasets"][0]["id"]
    return server.api.record({"step": "1800"}, newest)["run"]


def reload(page):
    """The new page, not the old one that is still there for a moment."""
    page.js("window.old = true; location.reload()")
    page.until("!window.old && document.readyState === 'complete'")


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


def test_nothing_but_the_person_moves_the_chart(page):
    """Three forecasts, a backtest, four changes of the tool, the inputs and back, five trades. The canvas stays the same one and
    its candles are set a single time."""
    first = where(page)
    assert (first["charts"], first["set"], first["same"]) == (1, 1, True)
    for days in (2, 3, 1):
        page.click(f"#horizon [data-days='{days}']")
        page.until(f"$('#note').textContent.includes('{days}-day') && $('#status').textContent === 'Forecast ready.'")
        assert {**where(page), "y": 0} == {**first, "y": 0}              # a wider forecast may need more height, nothing else
    assert where(page) == first

    trades = backtest(page)["trades"]
    assert where(page) == first                                          # to the pixel: only what lies over the candles is new
    for name in ("forecaster", "backtester") * 2:
        tab(page, name)
        assert where(page) == first
    page.click("#edit"); settled(page)
    assert page.js("seen.canvas.width") > 0                              # hidden, not emptied: it is there again at once
    page.click("#back")
    assert where(page) == first

    page.click("#t-trades")
    fixed = "charts", "set", "same", "box"
    for n in (len(trades) - 1, 0, len(trades) // 2, 1, len(trades) - 2):  # the picture goes to each trade, the candles stay
        now, t = pick(page, n), trades[n]
        assert [now[k] for k in fixed] == [first[k] for k in fixed]
        begin, end = page.js(f"[{t['signal']}, {t['exit_time']}].map(t => seen.bars.findLastIndex(b => b.time <= t))")
        assert now["from"] <= begin < end <= now["to"]
    page.click("#edit"); settled(page)
    page.click("#back")
    for name in ("forecaster", "backtester") * 2:
        tab(page, name)
    assert where(page) == now


def test_changed_inputs_leave_the_chart_alone(page):
    first = where(page)
    page.click("#edit")
    page.js("$('#days').value = '5'")
    tab(page, "backtester")
    page.js("$('#spread').value = '1.4'; $('#spread').oninput()")
    choose(page, "ema_cross_kronos")
    tab(page, "forecaster")
    page.click("#back")
    assert where(page) == first
    assert page.js("!$('#old-forecast').hidden")                         # the page says that the forecast belongs to other inputs


def test_an_older_run_on_the_same_prices_changes_only_what_is_marked(page):
    first = where(page)
    backtest(page)
    backtest(page, "ema_cross_kronos")
    page.click("#t-runs")
    page.js("$$('#log [data-open]')[1].click()")
    page.until("$('#title').textContent === 'EURUSD M30, ema_cross_kronos_both'")
    assert where(page) == first


def test_after_a_reload_the_run_and_its_prices_are_there_again(page, prices):
    backtest(page)
    reload(page)
    page.until("seen.set && $('#title').textContent === 'EURUSD M30, ema_cross_kronos_both'")
    first = where(page)
    assert (first["charts"], first["set"]) == (1, 1)
    page.click("#edit")
    page.upload("#file", prices)                                         # the same file once more is not another one
    backtest(page)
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
    over = ["[data-l=mean]", "[data-l=band]", "[data-l=paths]", "[data-i=sma]", "[data-i=ema]", "[data-i=bb]"]
    switched_twice(page, over)
    backtest(page)
    page.click("#t-trades")
    pick(page, 5)
    switched_twice(page, [*over, "[data-l=trades]"])


def switched_twice(page, boxes):
    first = where(page)
    for box in boxes:
        for _ in range(2):
            page.click(box)
            assert {**where(page), "y": 0} == {**first, "y": 0}, box
    assert where(page) == first


def test_pointing_at_a_candle_moves_nothing(page):
    first = where(page)
    x, y, width, height = page.js(BOX)
    page.ask("Input.dispatchMouseEvent", type="mouseMoved", x=x + width / 2, y=y + height / 2)
    page.until("$('#ohlc').textContent")
    assert where(page) == first


def test_the_track_record_of_kronos(page, monkeypatch):
    """Offered below the chart, worked out in the background, and there again whenever these prices are."""
    first, said = where(page), lambda: page.js("$('#said').textContent")
    assert "Measured on EURUSD with 618 forecasts" in said()
    page.until("!$('#record').hidden && $('[data-test]')")
    with monkeypatch.context() as patch:
        patch.setattr(signals, "predict_paths", lambda *given, **more: (time.sleep(.05), random_walks(*given, **more))[1])
        page.click("[data-test]")
        page.until("/Asking Kronos: [1-9]/.test($('#record').textContent)")
        assert page.js("$('#record h2').textContent") == "How good is Kronos on these prices?" and where(page) == first
        tab(page, "backtester")
        page.until("/^[1-9]\\d?%$/.test($('#tools a[href*=forecaster] small').textContent)")
        page.click("#run")                                               # one job at a time, and the page says which one it is
        assert "test of Kronos is still going" in page.js("$('#refused').textContent")
        tab(page, "forecaster")
        page.click("#record [data-cancel]")
        page.until("/Cancelled/.test($('#record').textContent)")
        assert page.js("$('#tools small').textContent") == "" and "618" in said()
    record = judge_kronos(page)                                          # 4,800 bars are not locked, 480 come before the first
    assert record["forecasts"] == 89 and f"{record['verdict']['word']}. 89 forecasts" in page.js("$('#record').textContent")
    assert "Measured on these prices with 89 forecasts" in said()
    assert all(r["text"] in said() for r in record["verdict"]["reasons"])
    share = page.js("[...$$('#record .data')[0].rows].slice(1, -1).map(r => r.cells[2].textContent)")
    assert share == [f"{s['inside'] * 100:.0f}%" for s in record["horizons"]]
    assert page.js("$$('.ranks figure').length") == len(record["horizons"]) and where(page) == first
    tab(page, "backtester")
    assert page.js("$('#results').hidden || !$('#panel').textContent.includes('Kronos on')")
    tab(page, "forecaster")
    reload(page)
    page.until("seen.set && $('#record .ranks')")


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
        page.until("!$('#record').hidden")
        if page.js("$('[data-test]')"):
            judge_kronos(page)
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


def test_tables_beside_each_other_have_room(page):
    """On a phone a table may be pushed sideways in its box. From a tablet on, no group of tables is so narrow that one is cut."""
    page.until("!$('#record').hidden")
    if page.js("$('[data-test]')"):
        judge_kronos(page)
    backtest(page)
    cut = """[...$$('.sets .scroll')].filter(b => b.offsetParent && b.scrollWidth > b.clientWidth + 1)
        .map(b => b.textContent.trim().slice(0, 30))"""
    try:
        for width in (768, 1024, 1200, 1280, 1440, 1799, 1920, 2560):
            page.resize(width, 900, phone=width < 1000)
            for name in ("Robustness", "Breakdown"):
                page.js(f"$$('.tabs button').find(b => b.textContent === '{name}').click()"); settled(page)
                assert page.js("$$('.sets .scroll').some(b => b.offsetParent)") and page.js(cut) == [], (width, name)
            tab(page, "forecaster")
            assert page.js(cut) == [], (width, "Kronos")
            tab(page, "backtester")
    finally:
        page.resize(1280, 900)


def test_the_printed_report_is_one_page(page, monkeypatch):
    """A4 in a type that can still be read, even when a run has more of everything than a report shows. Afterwards the page is as
    it was."""
    title, keep = page.js("document.title"), server.api.store.run

    def printed():
        """(pages, size of the type in px)"""
        sheet = page.pdf()
        assert page.js("[document.title, $('#report').innerHTML]") == [title, ""]
        size = page.js("document.documentElement.style.getPropertyValue('--print')")
        return len(re.findall(rb"/Type\s*/Page\b", sheet)), float(size.removesuffix("px"))

    def crowded(key):
        run = keep(key)
        if run["kind"] == "accuracy":
            return run
        result, spec, dates = run["result"], run["spec"], [run["result"]["data"][end] for end in ("first", "last")]
        window = {"train": dates, "test": dates, "params": result["strategy"]["defaults"], "note": "", "trades": 100,
                  "total_r": -12.3, "expectancy_r": -0.123}
        much = {"windows": {**result["windows"], "list": [window] * 20}, "warnings": result["warnings"] * 3}
        text = {**spec["strategy"], "text": spec["strategy"]["text"] * 3}
        return {**run, "result": {**result, **much}, "spec": {**spec, "strategy": text}}

    sheets = []
    for strategy in ("ema_cross_kronos", "ema_cross_kronos_both"):
        backtest(page, strategy)
        sheets.append(printed())
    monkeypatch.setattr(server.api.store, "run", crowded)
    reload(page)
    page.until("$('#title').textContent.includes('both') && $('#verdict').textContent")
    sheets.append(printed())
    assert [pages for pages, _ in sheets] == [1, 1, 1] and min(size for _, size in sheets) >= 7.5, sheets
