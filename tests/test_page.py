"""The page in a real browser, on the real server with invented prices and a stand-in for the model.

Both tools share one chart. It stays as the person left it while everything around it changes."""
import json, os, re, shutil, threading, time
from datetime import datetime, timedelta, timezone
from functools import partial

import numpy as np
import pytest
import torch

import server
from terminal import signals, validate
from terminal.api import Api
from terminal.metrics import of_trades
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
# What is too low for a finger, which needs 44 px. A box to tick is as large as the label around it.
SMALL = """[...$$('button, select, textarea, input:not(label input), label:has(input), summary, #tools a, #trades tbody tr')]
    .filter(e => e.checkVisibility() && e.getBoundingClientRect().height < 43.5)
    .map(e => e.id || e.textContent.trim().slice(0, 30))"""


def weekend(day):
    return day.weekday() == 5 or (day.weekday() == 4 and day.hour >= 22) or (day.weekday() == 6 and day.hour < 22)


def invent(path, bars, minutes, trend=0):
    """A file of invented prices in the layout of the provider's export: newest first, no header, spread in points. With `trend`
    that share of a move comes again in the next bar."""
    rng, times = np.random.default_rng(5), []
    t = int(datetime(2026, 12, 18, 22, tzinfo=timezone.utc).timestamp()) - minutes * 60             # the last bar of a week
    while len(times) < bars:
        day = datetime.fromtimestamp(t, timezone.utc)
        if not weekend(day):
            times.append(day)
        t -= minutes * 60
    n = len(times)
    moves = rng.normal(0, 6e-4, n)
    for i in range(1, n):
        moves[i] += trend * moves[i - 1]
    close = 1.08 * np.exp(moves.cumsum())
    opens = np.r_[1.08, close[:-1]]
    high, low = np.maximum(opens, close) + rng.exponential(3e-4, n), np.minimum(opens, close) - rng.exponential(3e-4, n)
    columns = zip(times[::-1], opens, high, low, close, rng.integers(400, 6000, n), rng.integers(2, 14, n))
    rows = [f"{day:%Y-%m-%d,%H:%M},{o:.5f},{h:.5f},{lo:.5f},{c:.5f},{v},{s}" for day, o, h, lo, c, v, s in columns]
    path.write_text("\n".join(rows[::-1]) + "\n")
    return path


@pytest.fixture(scope="module")
def prices(tmp_path_factory):
    return invent(tmp_path_factory.mktemp("prices") / "EURUSD_M30_invented.csv", 6000, 30)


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
    shutil.copy(server.ROOT / "tests" / "instruments.yaml", root)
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
    page.js(f"""$('#strategy').value = [...$('#strategy').options].find(o => o.value.startsWith('{strategy}.')).value;
        $('#strategy').onchange()""")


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


def test_the_forecast_leaves_out_a_bar_that_was_still_forming(visitor, site, tmp_path, monkeypatch):
    unfinished, asked, forecast = invent(tmp_path / "EURUSD_unfinished.csv", 6000, 30), [], server.forecast
    monkeypatch.setattr(server, "forecast", lambda body: asked.append(body["candles"][-1]["time"]) or forecast(body))
    begins = int(datetime(2026, 12, 18, 21, 30, tzinfo=timezone.utc).timestamp())
    for saved, last in ((begins + 600, begins - 1800), (begins + 1800, begins)):
        os.utime(unfinished, (saved, saved))
        visitor.open("about:blank")
        visitor.open(site)
        if visitor.js("view === 'terms'"):
            accept(visitor)
        visitor.upload("#file", unfinished)
        visitor.until("$('#msg').textContent.startsWith('Ready')")
        run(visitor)
        assert asked[-1] == last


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


def test_the_range_and_what_was_done_to_it(page, monkeypatch):
    """The range lies around the last price. Below it stands what Kronos itself had said, and how much wider the range is now."""
    said, number = lambda: page.js("$('#said').textContent"), r"(\d\.\d{5})"
    low, high = map(float, re.findall(number, page.js("$('#said h2').textContent")))
    middle, own_low, own_high, times = (float(re.search(words, said())[1]) for words in (
        f"middle is {number}", f"itself said {number}", rf"itself said \S+ to {number}", r"range is (\S+) times"))
    assert middle == page.js("+seen.bars.at(-1).close.toFixed(5)") and low < middle < high
    assert times == pytest.approx((high - low) / (own_high - own_low), abs=.06)
    before, forecast = where(page), server.forecast                     # and now a server started before the range was corrected
    monkeypatch.setattr(server, "forecast", lambda body: {k: v for k, v in forecast(body).items() if k != "own"})
    page.click("#horizon [data-days='2']")
    page.until("$('#note').textContent.includes('2-day')")
    assert "Stop the server and start it again" in said() and "8 of 10" not in said() and "EURUSD" not in said()
    assert {**where(page), "y": 0} == {**before, "y": 0}


def test_the_track_record_of_kronos(page, monkeypatch):
    """Offered below the chart, worked out in the background, and there again whenever these prices are."""
    first, said = where(page), lambda: page.js("$('#said').textContent")
    assert "Measured on EURUSD with 1,607 forecasts" in said()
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
        assert page.js("$('#tools small').textContent") == "" and "1,607" in said()
    record = judge_kronos(page)                                          # 4,800 bars are not locked, 480 come before the first
    assert record["forecasts"] == 88 and f"{record['verdict']['word']}. 88 forecasts" in page.js("$('#record').textContent")
    assert "Measured on these prices with 88 forecasts" in said()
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
        assert visitor.js("document.title") == "Terms of Use, Altanbagana"
        accept(visitor)
        assert visitor.js("location.hash") == opened
        visitor.js("sessionStorage.clear()")


def test_back_and_forward_keep_the_tool_and_its_view(page):
    tab(page, "backtester")
    assert page.js("[$('#tools [aria-current]').textContent, document.title]") == ["Backtester", "Backtester, Altanbagana"]
    page.js("history.back()"); page.until("location.hash === '#/forecaster/workspace'")
    page.js("history.forward()"); page.until("location.hash === '#/backtester/inputs'")
    tab(page, "forecaster")
    assert page.js("location.hash") == "#/forecaster/workspace"          # each tool opens where it was left
    assert page.js("document.title") == "Forecaster, Altanbagana"


def test_a_phone_tells_the_strategies_apart(page):
    """Both names begin with the same 16 letters, so a title that is cut off could be either."""
    backtest(page)
    try:
        page.resize(360, 780, phone=True); settled(page)
        assert page.js("$('#title').textContent") == "EURUSD M30, ema_cross_kronos_both"
        assert page.js("(e => e.scrollWidth <= e.clientWidth)($('#title'))")
        for name in page.js("$$('.tabs button').map(b => b.id)"):
            page.click(f"#{name}"); settled(page)
            assert page.js(SMALL) == [], name
    finally:
        page.resize(1280, 900)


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
            assert width >= 1000 or page.js(SMALL) == [], address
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
    keep = server.api.store.run

    def printed():
        """(pages, size of the type in px)"""
        title = page.js("document.title")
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


# ---------- the results of a run ----------

RULE = '''name: crossings
entry_long: "close crosses_above sma(10)"
entry_short: "close crosses_below sma(10)"
stop: "atr(14) * 1.5"
target_r: 1
'''


@pytest.fixture
def pounds(visitor, site, tmp_path):
    """A finished backtest that earns, on 13 months of hourly pounds: enough to keep dates back, and not those of the euro."""
    costs = server.api.root / "instruments.yaml"
    text = costs.read_text()
    if "GBPUSD" not in text:
        costs.write_text(text + text[text.index("EURUSD:"):].replace("EURUSD", "GBPUSD"))
    visitor.open(site + "#/backtester")
    accept(visitor)
    visitor.upload("#file", invent(tmp_path / "GBPUSD_H1_invented.csv", 6600, 60, trend=.5))
    visitor.until("$('#stored-as').textContent.includes('GBPUSD H1')")
    choose(visitor, "ema_cross_kronos")
    visitor.js(f"$('#yaml').value = {json.dumps(RULE)}; $('#yaml').oninput()")
    run(visitor)
    yield visitor, server.api.run(None, server.api.runs(None)[0]["id"])
    costs.write_text(text)


def cells(page, table):
    """The rows of a table, each a list of texts. What stands small below a value is in brackets."""
    return page.js(f"""[...$('{table}').rows].map(r => [...r.cells].map(c => [...c.childNodes].map(n =>
        n.nodeName === 'SMALL' ? ` (${{n.textContent.replace('\\xa0', ' ')}})` : n.textContent).join('').trim()))""")


def test_a_selection_of_trades_is_judged_like_all_of_them(pounds):
    page, run = pounds
    page.click("#t-trades")
    r = np.array([t["r"] for t in run["trades"]])
    longs = np.array([t["r"] for t in run["trades"] if t["side"] == 1])
    assert len(longs) >= 60 and len(r) > len(longs)

    def shown(f):
        signed = lambda v: f"{abs(v):.2f}".join(("\u2212" if round(v, 2) < 0 else "+" if round(v, 2) > 0 else "", ""))
        some = lambda name, form: "\u2013" if f[name] is None else form(f[name])
        inR = lambda v: signed(v) + " R"
        return [str(f["trades"]), some("win_rate", lambda v: f"{v:.1%}"), some("avg_win_r", inR), some("avg_loss_r", inR),
                some("expectancy_r", inR), some("expectancy_low", lambda v: f"{signed(v)} (to {inR(f['expectancy_high'])})"),
                some("profit_factor", lambda v: f"{v:.2f}"), inR(f["total_r"])]

    def figures(r):
        found = of_trades(r)
        return shown({name: None if isinstance(value, str) else value for name, value in found.items()})

    _, everything = cells(page, "#picked table")
    assert everything == ["All trades", *shown(run["figures"]["net"])] == ["All trades", *figures(r)]
    page.js("$('[data-filter=side]').value = '1'; $('[data-filter=side]').dispatchEvent(new Event('change', {bubbles: true}))")
    assert cells(page, "#picked table")[1:] == [everything, ["Selection", *figures(longs)]]


def test_the_last_test_is_opened_once_and_says_what_it_leaves_out(pounds):
    page, run = pounds
    part = lambda name: page.js(f"[...$$('#panel h3')].find(h => h.textContent === '{name}').parentElement.innerText")
    page.click("#t-robustness")
    assert "This strategy has no settings to vary." in part("Neighbouring settings")
    page.click("[data-unlock=ask]")
    assert page.js("document.activeElement.textContent") == "Keep it locked"
    page.click("[data-unlock=yes]")
    page.until("$('#verdict').textContent.includes('Holdout')")
    page.click("#t-robustness")
    assert all(validate.ELSEWHERE in part(name) for name in ("Neighbouring settings", "Bad luck", "Simple alternatives"))
    assert validate.OPENED in part("Holdout") and "is the chance that" in part("Deflated Sharpe ratio")
    page.click("#panel [data-open]")
    page.until(f"sessionStorage.getItem('fx_run') === '{run['id']}' && !$('#verdict').textContent.includes('Holdout')")
    page.click("#t-robustness")
    assert validate.TRIED in part("Holdout") and not page.js("$('[data-unlock]') || $('#panel [data-open]')")

@pytest.fixture
def later(page, prices, tmp_path, monkeypatch):
    """Lets time pass: a minute after `bars` more prices are over, the person loads the new file. With `moved` all its prices are
    a little higher. The clock begins a minute after the end of the backtest. Afterwards nothing trades any more."""
    rows, clock = prices.read_text().splitlines()[::-1], [0]
    end = datetime.strptime(rows[-1][:16], "%Y-%m-%d,%H:%M").replace(tzinfo=timezone.utc)
    monkeypatch.setattr(server.api, "now", lambda: clock[0])

    def go_on(bars, moved=0):
        day, price, rng, new = end, float(rows[-1].split(",")[5]), np.random.default_rng(8), []
        while len(new) < bars:
            day += timedelta(minutes=30)
            if not weekend(day):
                last, price = price, price * np.exp(rng.normal(0, 6e-4))
                high, low = max(last, price) + 2e-4, min(last, price) - 2e-4
                new.append(f"{day:%Y-%m-%d,%H:%M},{last:.5f},{high:.5f},{low:.5f},{price:.5f},900,8")
        clock[0] = day.timestamp() + 1860
        if bars:
            cells = [row.split(",") for row in reversed(rows + new)]
            lines = [",".join([*c[:2], *(f"{float(x) + moved:.5f}" for x in c[2:6]), *c[6:]]) for c in cells]
            file = tmp_path / f"EURUSD_{bars}.csv"
            file.write_text("\n".join(lines) + "\n")
            os.utime(file, (clock[0], clock[0]))                 # bars after the file was saved would be left out
            page.js("go('backtester/inputs'); window.kept = false; addEventListener('stored', () => { kept = true; })")
            page.upload("#file", file)
            page.until("kept")
    go_on(0)
    yield go_on
    server.api.press({"action": "stop"})


def sessions():
    return server.api.papers(None)


def line(page):
    """What the line that stays in sight says, with its button."""
    return page.js(r"$('#paper').checkVisibility() ? $('#paper').innerText.replace(/\s+/g, ' ').trim() : ''")


def says(page, text):
    page.until(f"$('#paper').innerText.replace(/\\s+/g, ' ').includes({json.dumps(text)})")


def word(page):
    return page.js("$('#panel .word').textContent")


def table(page, name):
    """The rows of the table with this heading, as text."""
    rows = page.js(f"""[...$$('#panel table').find(t => t.caption.textContent.startsWith('{name}')).tBodies[0].rows]
        .map(r => [...r.cells].map(c => c.innerText))""")
    return [[cell.replace("\u2212", "-") for cell in row] for row in rows]


def tight(run, alert, stop):
    """The backtest as if it had only known small falls."""
    run["monte_carlo"]["year_drawdown_r"] = {"95": alert, "99": stop}
    server.api.store._ask("UPDATE runs SET result = ? WHERE id = ?", json.dumps(run), run["id"])


def test_paper_trading_from_start_to_stop(page, later):
    """Started in its tab, carried on by a newer price file, stopped in the line that is in sight everywhere. The chart has no
    part in it, and a reload forgets nothing."""
    run, first = backtest(page, "bollinger_fade"), where(page)
    page.click("#t-paper")
    limits = [f"{run['monte_carlo']['year_drawdown_r'][level]:.2f} R" for level in ("95", "99")]
    assert word(page) == "Not started" and page.js("$$('#panel dd').map(d => d.textContent)") == limits and line(page) == ""
    page.click("#panel [data-paper=start]")
    says(page, "Paper: bollinger_fade Waiting for prices Stop")
    assert word(page) == "Waiting for prices" and page.js("document.activeElement.textContent") == "Waiting for prices"
    assert where(page) == first

    later(748)
    says(page, "Running, fall now")
    page.click("#back")
    assert where(page) == first
    session, = [s for s in sessions() if s["state"] != "stopped"]
    trades, still = session["trades"], session["open"]
    assert len(trades) > 30 and line(page) == f"Paper: bollinger_fade Running, fall now {session['fall']:.2f} R Stop"
    figures = {row[0]: row[1:] for row in table(page, "Paper and backtest")}
    assert figures["Trades"] == [str(len(trades)), str(len(run["trades"]))]
    assert figures["Sum of all trades"][0] == f"{sum(t['r'] for t in trades):+.2f} R"
    listed = table(page, "Trades on paper")
    assert [row[1] for row in listed] == [f"{t['r']:+.2f}" for t in still + trades[::-1]]
    assert [row[3] == "Open" for row in listed] == [True] + [False] * len(trades)
    last = f"{datetime.fromtimestamp(session['last'], timezone.utc):%Y-%m-%d %H:%M}"
    assert [row[1] for row in table(page, "What happened")] == [
        f"EURUSD_748.csv brought 748 bars, up to {last}.", "You started it."]
    assert page.js("$('#panel .now span').textContent") == session["curve"]["day"][-1]
    gauge = page.js("[$('.gauge i').style.width, $('.gauge b').style.left].map(parseFloat)")
    full = session["limits"]["99"] / 100
    assert gauge == pytest.approx([session["fall"] / full, session["limits"]["95"] / full], abs=.01)

    tab(page, "forecaster")
    page.click("#paper .btn")
    says(page, "Stopped. Nothing trades on paper any more. OK")
    assert {s["state"] for s in sessions()} == {"stopped"}
    page.js("$('#paper .btn').focus(); $('#paper .btn').click()")
    assert line(page) == "" and page.js("document.activeElement === $('[data-view=workspace] h1')")
    tab(page, "backtester")
    assert word(page) == "Stopped" and where(page) == first
    later(760)
    page.click("#back")
    assert [row[3] for row in table(page, "Trades on paper")[:2]] == ["Stopped by you", listed[1][3]]
    page.click("#panel [data-paper=start]")
    says(page, "Waiting for prices Stop")
    page.click("#t-runs")
    reload(page)
    says(page, "Paper: bollinger_fade Waiting for prices Stop")
    page.until("$('#title').textContent.includes('bollinger_fade')")
    for address in ("forecaster/inputs", "backtester/inputs"):
        page.js(f"go('{address}')")
        page.click("#paper .link")
        page.until("location.hash === '#/backtester/workspace' && $('#panel .word')?.textContent === 'Waiting for prices'")
        assert page.js("document.activeElement === $('#panel .word') && scrollY > 200")


def test_the_stop_button_is_in_sight_everywhere(page, later):
    """On every view, wherever the page is scrolled to, over everything else and large enough for a finger. Run stays above it.
    Only the terms come before it, as before everything else."""
    backtest(page, "bollinger_fade")
    page.click("#t-paper")
    page.click("#panel [data-paper=start]")
    says(page, "Waiting")
    later(760)
    says(page, "Running")
    seen = """(({x, y, width, height}) => width >= 43.5 && height >= 43.5 && [[x + 1, y + 1], [x + width - 1, y + height - 1]]
        .every(corner => document.elementFromPoint(...corner) === $('#paper .btn')))($('#paper .btn').getBoundingClientRect())"""
    above = "$('.runbar').getBoundingClientRect().bottom <= $('#paper').getBoundingClientRect().top + 1"
    wide = "document.documentElement.scrollWidth - document.documentElement.clientWidth"
    cut = "$$('.sets .scroll').filter(b => b.offsetParent && b.scrollWidth > b.clientWidth + 1).length"
    try:
        for width, height in ((360, 780), (768, 1024), (1280, 900), (1920, 1080)):
            page.resize(width, height, phone=width < 1000)
            for address in ("forecaster/inputs", "backtester/inputs", "forecaster/workspace", "backtester/workspace"):
                page.js(f"go('{address}')"); settled(page)
                for down in (0, 400, 100_000):
                    page.js(f"scrollTo(0, {down})")
                    assert page.js(seen), (width, address, down)
                    assert "inputs" not in address or page.js(above), (width, address, down)
                assert page.js(wide) == 0, (width, address)
            assert word(page) == "Running" and (width < 768 or page.js(cut) == 0), width
        page.js("sessionStorage.clear()")
        reload(page)
        page.until("view === 'terms' && !$('#paper').hidden")
        assert line(page) == ""
        accept(page)
        assert line(page).startswith("Paper: bollinger_fade Running")
    finally:
        page.resize(1280, 900)


def test_an_alert_stands_out_and_the_automatic_stop_waits_for_the_person(page, later):
    run = backtest(page, "bollinger_fade")
    tight(run, 8.0, 10.0)
    page.click("#t-paper")
    page.click("#panel [data-paper=start]")
    says(page, "Waiting")
    black = "getComputedStyle($('#paper')).backgroundColor === 'rgb(0, 0, 0)'"
    assert not page.js(black)
    later(700)
    says(page, "Alert, fall now 8.29 R Stop")
    assert page.js(black)
    later(800)
    says(page, "Stopped by itself, fall now 10.34 R OK")
    assert page.js(black)
    page.click("#back")
    assert word(page) == "Stopped by itself"
    assert any(row[1].startswith("It stopped by itself: it had fallen") for row in table(page, "What happened"))
    page.click("#paper .btn")
    page.until("$('#paper').hidden")
    assert word(page) == "Stopped" and page.js("$('#panel [data-paper]').textContent") == "Start again"


def test_a_price_file_that_does_not_fit_is_pointed_out(page, later):
    backtest(page, "bollinger_fade")
    page.click("#t-paper")
    page.click("#panel [data-paper=start]")
    says(page, "Waiting")
    later(300, moved=0.0005)
    says(page, "Paper: bollinger_fade Last price file not used")
    page.click("#back")
    assert "EURUSD_300.csv was not used" in page.js("$('#panel .notice').textContent") and word(page) == "Waiting for prices"
    later(310)
    says(page, "Running")
    page.click("#back")
    assert not page.js("$('#panel .notice')")


def test_several_strategies_on_paper(page, later, monkeypatch):
    """The line counts them and stops all of them; each one leads to the others. Whoever comes back after more than an hour sees
    what another window has done meanwhile, and how old the last price is by now."""
    runs = [backtest(page, strategy) for strategy in ("ema_cross_kronos_both", "bollinger_fade")]
    page.click("#t-paper")
    page.click("#panel [data-paper=start]")
    says(page, "Paper: bollinger_fade")
    assert "about 1 minute old" in page.js("$('#panel').textContent")
    server.api.press({"action": "start", "run": runs[0]["id"]})
    page.js("document.dispatchEvent(new Event('visibilitychange'))")
    settled(page)
    assert line(page) == "Paper: bollinger_fade Waiting for prices Stop"
    now = server.api.now()
    monkeypatch.setattr(server.api, "now", lambda: now + 9 * 86_400)
    page.js("(now => { Date.now = () => now() + 4e6; })(Date.now.bind(Date))")
    page.js("document.dispatchEvent(new Event('visibilitychange'))")
    says(page, "Paper: 2 strategies 2 waiting for prices Stop all")
    assert "about 9 days old" in page.js("$('#panel').textContent")
    others = page.js("$$('#panel [data-session]').map(b => b.dataset.session)")
    assert others[0] == runs[0]["id"] and runs[1]["id"] not in others
    page.click(f"#panel [data-session='{runs[0]['id']}']")
    page.until("$('#title').textContent.includes('ema_cross') && $('#panel .word')?.textContent === 'Waiting for prices'")
    page.click("#panel [data-paper=stop]")
    says(page, "Paper: bollinger_fade Waiting for prices Stop")
    assert word(page) == "Stopped" and {s["name"]: s["state"] for s in sessions()[:2]} == {
        "bollinger_fade": "waiting", "ema_cross_kronos_both": "stopped"}
    page.click("#panel [data-paper=start]")
    says(page, "Paper: 2 strategies")
    page.click("#paper .btn")
    says(page, "Stopped. Nothing trades on paper any more. OK")
    assert {s["state"] for s in sessions()} == {"stopped"}


def test_the_most_urgent_strategy_comes_first(page, later):
    """One that cannot go on stands before one that waits, and the line leads to it."""
    runs = [backtest(page, strategy) for strategy in ("ema_cross_kronos_both", "bollinger_fade")]
    for run in runs:
        server.api.press({"action": "start", "run": run["id"]})
    server.api.store.save_paper({**server.api.store.paper(runs[0]["id"]), "error": "Its strategy file has changed."})
    reload(page)
    says(page, "Paper: 2 strategies 1 cannot go on, 1 waiting for prices Stop all")
    assert page.js("$('#paper').matches('.loud')")
    page.click("#paper .link")
    page.until("$('#panel .word')?.textContent === 'Cannot go on'")
    assert "Its strategy file has changed." in page.js("$('#panel').textContent")


def test_an_older_answer_does_not_undo_a_stop(page, later, monkeypatch):
    backtest(page, "bollinger_fade")
    page.click("#t-paper")
    page.click("#panel [data-paper=start]")
    says(page, "Waiting")
    handle, slow = server.api.handle, threading.Event()

    def late(method, path, given):
        reply = handle(method, path, given)
        if (method, path) == ("GET", "/api/paper"):
            slow.set()
            time.sleep(.4)
        return reply
    monkeypatch.setattr(server.api, "handle", late)
    page.js("dispatchEvent(new Event('stored'))")                        # as after a price file: the page asks how things stand
    assert slow.wait(10)
    page.click("#paper .btn")
    says(page, "Stopped. Nothing trades on paper any more. OK")
    time.sleep(.5)
    assert line(page) == "Stopped. Nothing trades on paper any more. OK"


def test_a_drawdown_that_never_was_zero_stays_in_its_box(page):
    """A short account can be under its highest point on every day."""
    path = page.js("""import('./js/results.js').then(({plot}) => String(plot('Account', ['2026-12-21', '2026-12-22'],
        [{cls: 'low', format: v => v, lines: [{values: [-.5, -.6], stroke: 'fill'}]}], () => '')))""")
    drawn = [float(x) for x in re.findall(r"[-\d.]+", re.search(r'class="fill" d="([^"]+)"', path)[1])]
    assert min(drawn) == 0 and max(drawn) == 100


def test_what_the_server_refuses_is_said_and_can_be_tried_again(page, later, monkeypatch):
    run = backtest(page, "bollinger_fade")
    page.click("#t-paper")
    with monkeypatch.context() as patch:
        patch.setattr(server.api, "now", lambda: run["data"]["last"] - 86_400)
        page.click("#panel [data-paper=start]")
        says(page, "Check the clock of this computer. OK")
    assert [error for error in page.errors() if "400" not in error] == []
    page.click("#paper .btn")
    assert line(page) == "" and word(page) == "Not started" and not page.js("$('#panel [data-paper]').disabled")
    page.click("#panel [data-paper=start]")
    says(page, "Waiting")


def test_the_locked_prices_lead_back_to_their_backtest(page, later):
    run = backtest(page, "bollinger_fade")
    result = {**run, "holdout": {"state": "seen", "first": run["data"]["first"], "last": run["data"]["last"], "note": ""}}
    held = server.api.store.save_run("holdout", {**run["spec"], "study": run["id"]}, {}, result)
    page.js(f"sessionStorage.setItem('fx_run', '{held}')")
    reload(page)
    page.until("$('#verdict').textContent.includes('Holdout')")
    page.click("#t-paper")
    assert word(page) == "Not from here" and not page.js("$('#panel [data-paper]')")
    page.click("#panel [data-session]")
    page.until("$('#panel .word')?.textContent === 'Not started'")
