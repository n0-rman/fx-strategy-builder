"""The tabs of the results that start jobs of their own, and what Performance and Trades got in addition."""
import json
import time

import pytest

import server
from terminal.strategy import load_yaml
from tests.browser import CHROME
from tests.test_page import (  # noqa: F401 (fixtures)
    SMALL, accept, chrome, choose, invent, reload, run, settled, site, visitor)
from tests.test_page_data import SAVED

pytestmark = [pytest.mark.browser, pytest.mark.skipif(not CHROME, reason="needs Google Chrome")]

RULES = '''# Crosses of an average.
name: crossings
entry_long: "close crosses_above sma(length)"
entry_short: "close crosses_below sma(length)"
stop: "atr(14) * 1.5"
target_r: 1

params:
  length: [5, 25, 5]     # bars

defaults:
  length: 10  # the usual one
'''


@pytest.fixture
def results(visitor, site, tmp_path):  # noqa: F811
    """A finished backtest with a parameter, and the run as the server keeps it."""
    visitor.open(site + "#/backtester")
    accept(visitor)
    visitor.until("$('#symbol').options.length > 1")
    visitor.js(SAVED)
    visitor.upload("#file", invent(tmp_path / "EURUSD_H1_invented.csv", 6600, 60, trend=.5))
    visitor.until("$('#stored-as').textContent.includes('EURUSD H1')")
    choose(visitor, "ema_cross_kronos")
    visitor.js(f"$('#yaml').value = {json.dumps(RULES)}; $('#yaml').oninput()")
    run(visitor)
    return visitor, server.api.run(None, server.api.runs(None)[0]["id"])


def tab(page, name):
    page.click(f"#t-{name}")
    page.until(f"$('#t-{name}').ariaSelected === 'true' && !$('#panel').textContent.startsWith('Looking')")


WIDEST = """(() => {
    let most = 0, where = null;
    for (const canvas of $$('#chart canvas')) {
        const {width, height} = canvas, place = canvas.getBoundingClientRect(), scale = place.width / width;
        if (place.width < $('#chart').clientWidth / 2) continue;
        const dots = new Uint32Array(canvas.getContext('2d').getImageData(0, 0, width, height).data.buffer);
        for (let y = 0; y < height; y++) for (let x = 0, n = 0; x < width; x++) {
            n = [0xffd65915, 0xff1f1fd1].includes(dots[y * width + x]) ? n + 1 : 0;
            if (n * scale > most) [most, where] = [n * scale, [place.x + (x - n / 2) * scale, place.y + y * scale]];
        }
    }
    return [most, ...where];
})()"""                                              # the widest blue or red line and its middle: the head of an arrow


def test_an_arrow_keeps_its_size_at_every_zoom_and_opens_its_trade(results):
    page, _ = results
    tab(page, "trades")
    page.js("$$('#trades tbody tr')[5].click()")     # brings its arrow into the picture
    page.until("$('#trade [data-go]')")
    page.click("#trade [data-go='0']")
    page.js("$('#chart').scrollIntoView({block: 'center'})")
    time.sleep(.5)                                   # the picture glides there
    wide, x, y = page.js(WIDEST)
    assert 12 <= wide <= 17
    for turn in (-300, 300):
        for _ in range(12):
            page.ask("Input.dispatchMouseEvent", type="mouseWheel", x=x, y=y, deltaX=0, deltaY=turn)
        settled(page)
        found, x, y = page.js(WIDEST)
        assert abs(found - wide) <= 1, turn
    for kind in ("mouseMoved", "mousePressed", "mouseReleased"):
        page.ask("Input.dispatchMouseEvent", type=kind, x=x, y=y, button="left", clickCount=1)
    page.until("/^Trade \\d+/.test($('#trade').textContent.trim())")


def begin(page, kind):
    """Starts the job of a tab and returns its result as the server keeps it."""
    page.click(f"#panel [data-begin={kind}]")
    page.until("$('#panel progress')")
    page.until("!$('#panel progress') && $('#panel table')", 90)
    return server.api.latest({"kind": kind}, server.api.runs(None)[0]["id"])["run"]


def rows(page, name):
    return page.js(f"""[...$$('#panel table').find(t => t.caption.textContent.startsWith({json.dumps(name)})).tBodies[0].rows]
        .map(r => [...r.cells].map(c => c.innerText.replaceAll('\u2212', '-')))""")


def test_the_optimizer_and_what_its_button_writes(results):
    page, made = results
    tab(page, "tune")
    assert page.js("$('#panel').textContent").startswith("Is there a better setting?") and not page.js("$('#panel table')")
    found = begin(page, "tune")
    shown = rows(page, "The best settings")
    assert len(shown) == 1 + len(found["top"]) and "as it was" in shown[0][0]
    assert [row[1:3] for row in shown[1:]] == [[str(t[part]["trades"]) for part in ("train", "check")] for t in found["top"]]
    assert page.js("$('#results').hidden") is False and found["note"] in page.js("$('#panel').textContent")
    n, best = next((i, t["params"]["length"]) for i, t in enumerate(found["top"]) if t["params"]["length"] != 10)
    page.click(f"#panel [data-use='{n}']")
    page.until("view === 'inputs' && $('#stored-as').textContent.includes('EURUSD H1')")
    text = page.js("$('#yaml').value")
    assert load_yaml(text).defaults == {"length": best}
    changed = [(a, b) for a, b in zip(RULES.split("\n"), text.split("\n"), strict=True) if a != b]
    assert len(changed) == 1 and "# the usual one" in changed[0][1]
    page.click("#back")
    assert "The inputs have changed since this run" in page.js("$('#old-run').textContent")
    assert made["strategy"]["defaults"] == {"length": 10}


def test_stress_shows_a_band_and_is_there_again_after_a_reload(results):
    page, _ = results
    tab(page, "noise")
    page.js("$$('[name=change]').forEach(b => { b.checked = ['spread', 'skip_entries'].includes(b.value); });")
    page.js("$('#times').value = '5'")
    page.click("[data-begin]")
    page.until("$('#panel .bad')")
    assert "from 20 to 500" in page.js("$('#panel .bad').textContent")
    page.errors()                                                        # the refusal is logged as a failed request
    page.js("$$('[name=change]').forEach(b => { b.checked = b.value === 'spread'; }); $('#times').value = '20'")
    found = begin(page, "noise")
    assert [name for name, on in found["changes"].items() if on] == ["spread"] and found["times"] == 20
    assert page.js("$('#panel .word').textContent") == found["verdict"]["word"]
    trades = next(row for row in rows(page, "How far") if row[0] == "Trades")
    assert trades[1:] == [str(int(x + .5)) for x in (found["original"]["trades"], *found["spread"]["trades"])]
    assert page.js("$('#panel .band').getAttribute('d')").endswith("Z")
    page.js("$('#panel .plot').focus()")
    page.ask("Input.dispatchKeyEvent", type="keyDown", key="Home", windowsVirtualKeyCode=36)
    assert found["bands"]["day"][0] in page.js("$('#panel .now').textContent")
    reload(page)
    page.until("$('#title').textContent.includes('crossings') && $('#t-noise')")
    tab(page, "noise")
    page.until("$('#panel .word')")
    assert page.js("[...$$('[name=change]:checked')].map(b => b.value)") == ["spread"]


def test_a_job_can_be_cancelled_and_other_tabs_stay_open_meanwhile(results):
    page, _ = results
    tab(page, "noise")
    page.js("$('#times').value = '500'")
    page.click("[data-begin]")
    page.until("$('#panel progress')")
    page.click("#t-trades")
    assert page.js("$('#trades') !== null && !$('#results').hidden")
    page.click("#t-noise")
    page.click("#panel [data-cancel]")
    page.until("$('#panel').textContent.includes('Cancelled. Nothing was kept.')")
    assert page.js("$('#panel [data-begin]').disabled") is False


def test_other_markets(results, tmp_path):
    page, made = results
    for name, trend in (("GBPUSD", .4), ("USDCHF", 0)):
        page.js("go('backtester/inputs')")
        page.upload("#file", invent(tmp_path / f"{name}_H1.csv", 4000, 60, trend=trend))
        page.until(f"$('#stored-as').textContent.includes('{name} H1')")
    page.click("#back")
    tab(page, "markets")
    assert made["data"]["id"] not in page.js("$$('[name=market]').map(b => b.value)")
    page.js("""$$('#panel .ticks label').forEach(l => { l.firstChild.checked = /GBPUSD|USDCHF/.test(l.textContent); })""")
    found = begin(page, "markets")
    assert [row[1] for row in rows(page, "Side by side")] == [str(r["stats"]["trades"]) for r in found["rows"]]
    assert page.js("$$('.curves figure').length") == len(found["rows"]) == 2
    assert page.js("$('#panel .word').textContent") == found["verdict"]["word"]


def test_performance_looks_closer_and_old_runs_say_how(results):
    page, made = results
    more = made["more"]
    stats = {row[0]: row[1:] for row in rows(page, "Long and short")}
    assert stats["Trades"] == [str(more["stats"][0][side]) for side in ("all", "long", "short")]
    months = rows(page, "Month by month")
    assert [m[0] for m in months] == [str(y["year"]) for y in more["months"]["years"]] and len(months[0]) == 14
    assert [row[1] for row in rows(page, "By how it ended")] == [str(b["trades"]) for b in more["by"]["reason"]]
    assert page.js("$('.dots path:not(.rule)').getAttribute('d').match(/M/g).length") == len(more["scatter"])
    old = {name: value for name, value in made.items() if name != "more"}
    server.api.store._ask("UPDATE runs SET result = ? WHERE id = ?", json.dumps(old), made["id"])
    reload(page)
    page.until("$('#title').textContent.includes('crossings') && $('#panel')")
    assert "Run it again to see them." in page.js("$('#panel').textContent")


def test_trades_as_csv(results):
    page, made = results
    page.click("#t-trades")
    page.js("window.saved = null; $('[data-filter=side]').value = '1'")
    page.js("$('[data-filter=side]').dispatchEvent(new Event('change', {bubbles: true}))")
    page.click("#panel [data-csv]")
    page.until("window.saved")
    name, text = page.js("window.saved")
    head, *lines = [line.split(",") for line in text.splitlines()]
    longs = [t for t in made["trades"] if t["side"] == 1]
    assert name == "EURUSD_H1_crossings_trades.csv" and len(lines) == len(longs)
    assert {line[head.index("side")] for line in lines} == {"long"}
    assert [float(line[head.index("r")]) for line in lines] == [t["r"] for t in longs]


def test_nine_tabs_with_the_keyboard_on_a_phone_and_in_the_dark(results):
    page, _ = results
    tabs = page.js("$$('.tabs button').map(b => b.textContent)")
    assert tabs == ["Performance", "Trades", "Breakdown", "Robustness", "Stress", "Markets", "Optimizer", "Paper trading", "Runs"]
    try:
        page.js("document.documentElement.classList.add('dark')")
        page.resize(375, 800, phone=True)
        page.js("$('#t-performance').focus()")
        for i, name in enumerate(tabs):
            if i:
                page.ask("Input.dispatchKeyEvent", type="keyDown", key="ArrowRight", windowsVirtualKeyCode=39)
            page.until("!$('#panel').textContent.startsWith('Looking')")
            settled(page)
            assert page.js("document.activeElement.textContent") == name
            seen = page.js("(r => r.left >= 0 && r.right <= innerWidth)(document.activeElement.getBoundingClientRect())")
            assert seen and page.js("document.documentElement.scrollWidth") <= 375, name
            assert page.js(SMALL) == [], name
    finally:
        page.resize(1280, 900)
        page.js("document.documentElement.classList.remove('dark')")
