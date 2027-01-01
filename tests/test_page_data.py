"""The views Data and Settings in a real browser, on a server with invented prices and a research log of its own."""
import shutil, threading

import pytest
import torch

import server
from terminal.api import Api
from tests.browser import CHROME, Chrome
from tests.test_page import SMALL, accept, invent, random_walks, reload

pytestmark = [pytest.mark.browser, pytest.mark.skipif(not CHROME, reason="needs Google Chrome")]

# The text of a file the page saves, instead of a download.
SAVED = """const click = HTMLAnchorElement.prototype.click;
HTMLAnchorElement.prototype.click = function () {
  if (!this.download) return click.call(this);
  window.saved = null;
  fetch(this.href).then(r => r.text()).then(text => { window.saved = [this.download, text]; });
};"""
ROWS = "$$('[data-view=data] [data-file]').length"
TITLE = "$('#h-file')?.textContent"


@pytest.fixture(scope="module")
def prices(tmp_path_factory):
    return invent(tmp_path_factory.mktemp("prices") / "EURUSD_M30_invented.csv", 800, 30)


@pytest.fixture
def site(tmp_path):
    shutil.copytree(server.ROOT / "strategies", tmp_path / "strategies")
    shutil.copy(server.ROOT / "tests" / "instruments.yaml", tmp_path)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(server, "kronos", (torch.nn.Linear(2, 1), torch.nn.Linear(1, 1)))
        patch.setattr(server, "api", Api(server.kronos, server.LOCK, tmp_path))
        patch.setattr(server, "predict_paths", random_walks)
        patch.setattr(server.Handler, "log_message", lambda *args: None)
        httpd = server.Server(0)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{httpd.server_port}/forecast.html"
        httpd.shutdown()
        httpd.server_close()


@pytest.fixture(scope="module")
def chrome():
    browser = Chrome()
    browser.before(SAVED)
    yield browser
    browser.close()


@pytest.fixture
def page(chrome, site):
    """A first visit, with the terms accepted."""
    chrome.calm()
    chrome.resize(1280, 900)
    chrome.open(site)
    chrome.js("sessionStorage.clear(); localStorage.clear()")
    chrome.open("about:blank")
    chrome.open(site)
    accept(chrome)
    chrome.errors()
    return chrome


def load(page, prices):
    page.js("go('backtester/inputs')")
    page.until("$('#symbol').options.length > 1")
    page.upload("#file", prices)
    page.until("$('#stored-as').textContent.includes('EURUSD M30')")


def data(page):
    page.js("go('data')")
    page.until(TITLE)


def cut(page, **fields):
    page.js(f"""for (const [name, value] of Object.entries({fields})) $('#cut-' + name).value = value;
        $('#cut').requestSubmit()""")


def save(page):
    page.js("window.saved = null")
    page.click("[data-csv]")
    page.until("window.saved")
    return page.js("window.saved")


def test_nothing_stored_says_where_to_load(page):
    page.js("go('data')")
    page.until("$('[data-view=data] a[href=\"#/backtester/inputs\"]')")
    assert page.errors() == []


def test_a_price_file_is_looked_at_saved_cut_used_and_taken_off(page, prices):
    load(page, prices)
    data(page)
    assert page.js(ROWS) == 1
    text = page.js("$('[data-view=data] .body').innerText")
    assert all(word in text for word in ("EURUSD M30", "in use", "Series", "Spread", "pips", "Data check"))

    name, csv = save(page)
    lines = csv.splitlines()
    assert name.startswith("EURUSD_M30_") and lines[0] == "time,open,high,low,close,volume" and len(lines) == 801
    assert lines[1].split(",")[0] == " ".join(prices.read_text().splitlines()[-1].split(",")[:2])
    page.js("$('#csv-step').value = '3600'")
    assert 390 < len(save(page)[1].splitlines()) < 420

    cut(page, bars="0")
    assert page.js("$('#cut-said').textContent").startswith("Write the number")
    assert page.errors() == []
    cut(page, bars="100000")
    page.until("$('#cut-said').textContent.startsWith('That is the whole')")
    page.errors()                                                        # the refusal is logged as a failed request
    cut(page, bars="300", step="3600")
    page.until(f"{ROWS} === 2 && {TITLE} === 'EURUSD H1'")
    assert "300" in page.js("$('[data-view=data] tr.on').textContent")

    page.click("[data-use]")
    page.until("$('#file-said')?.textContent.includes('All tools')")
    assert page.js("$('[data-view=data] tr.on small')?.textContent") == "in use"
    assert page.js("draft.file.step") == 60
    assert page.errors() == []

    page.click("[data-remove]")
    page.click("[data-keep]")
    page.until("$('[data-remove]')")
    assert page.js(ROWS) == 2
    page.click("[data-remove]")
    page.click("[data-yes]")
    page.until(f"{ROWS} === 1")
    assert page.js("draft.file") is None and page.errors() == []


def test_a_price_file_a_run_needs_stays_and_says_why(page, prices):
    load(page, prices)
    key = server.api.setup(None)["datasets"][0]["id"]
    server.api.store.save_run("study", {"dataset": key}, {}, {})
    data(page)
    page.click("[data-remove]")
    page.click("[data-yes]")
    page.until("$('#file-said')?.textContent.includes('so it stays')")
    assert page.js(ROWS) == 1
    assert all("409" in e for e in page.errors())


def test_settings_stay_after_a_reload(page):
    page.js("go('settings')")
    page.click("[data-dark=true]")
    page.js("""for (const [id, value] of [['set-size', '1.2'], ['set-equity', '25,000'], ['set-leverage', '10'],
        ['set-kind', 'volatility']]) { $('#' + id).value = value;
            $('#' + id).dispatchEvent(new Event('change', {bubbles: true})); }""")
    assert page.js("$('#equity').value") == "25,000"                     # at once
    look = "[document.documentElement.classList.contains('dark'), document.documentElement.style.getPropertyValue('--size')]"
    start = "[$('#equity').value, $('#max_leverage').value, $('#kind').value, $('#steady').hidden]"
    assert page.js(look) == [True, "1.2"]
    reload(page)
    page.until("$('#symbol').options.length > 1")
    assert page.js(look) == [True, "1.2"]
    assert page.js(start) == ["25,000", "10", "volatility", False]
    page.click("[data-reset]")
    assert page.js(look) == [False, "1"]
    assert page.js(start) == ["10000", "30", "risk", True]
    assert page.errors() == []


@pytest.mark.parametrize("rubbish", ["'{not json'", "'null'", """'{"size": "huge", "equity": 5, "kind": 7}'"""])
def test_rubbish_in_storage_does_not_stop_the_page(page, rubbish):
    page.js(f"localStorage.setItem('fx_settings', {rubbish})")
    reload(page)
    page.until("$('#symbol').options.length > 1")
    page.js("go('settings')")
    assert page.js("[$('#set-size').value, $('#equity').value]") == ["1", "10000"]
    assert page.errors() == []


def test_both_views_on_a_phone(page, prices):
    load(page, prices)
    page.resize(375, 800, phone=True)
    for view, ready in (("data", TITLE), ("settings", "$('#set-size')")):
        page.js(f"go('{view}')")
        page.until(ready)
        assert page.js("document.documentElement.scrollWidth") <= 375
        assert page.js(SMALL) == []
    assert page.errors() == []
