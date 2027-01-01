"""The Generator, the Collection and the Portfolio in a real browser, on invented prices with a small trend."""
import json

import pytest

import server
from terminal import blocks
from tests import test_page_data
from tests.browser import CHROME
from tests.test_page import SMALL, invent, reload
from tests.test_page_data import load

pytestmark = [pytest.mark.browser, pytest.mark.skipif(not CHROME, reason="needs Google Chrome")]
chrome, site, page = test_page_data.chrome, test_page_data.site, test_page_data.page          # its fixtures

RULES = """name: {name}
entry_long: "close crosses_above ema({n})"
entry_short: "close crosses_below ema({n})"
stop: "atr(14) * 2"
target_r: 2
"""
EVIL = "<img src=x onerror=\"window.hit = 1\"> & 'quotes'"
OUT, HEAD = "$('#g-out').textContent", "$('#g-out .word')?.textContent"
NAMES = "$$('.kept [data-open]').map(b => b.textContent)"


@pytest.fixture(scope="module")
def prices(tmp_path_factory):
    return invent(tmp_path_factory.mktemp("prices") / "EURUSD_M30_invented.csv", 6000, 30, trend=0.2)


@pytest.fixture
def ready(page, prices):
    load(page, prices)
    return page


@pytest.fixture
def stocked(ready):
    """Three strategies in the collection."""
    keep(("First", 10), ("Second", 11), ("Third", 60))
    show(ready, "collection", f"{NAMES}.length === 3")
    return ready


def keep(*wanted):
    dataset = server.api.setup(None)["datasets"][0]["id"]
    server.api.collect({"action": "import", "dataset": dataset,
                        "entries": [{"name": name, "text": RULES.format(name="x", n=n)} for name, n in wanted]})


def show(page, view, ready):
    page.js(f"go('{view}')")
    page.until(ready)


def write(page, selector, value):
    """Types into a field and leaves it."""
    page.js(f"""(field => {{ field.value = {json.dumps(str(value))};
        for (const name of ['input', 'change']) field.dispatchEvent(new Event(name, {{bubbles: true}}));
        }})($({json.dumps(selector)}))""")


def field(page, path, value):
    write(page, f'[id="g-{path}"]', value)


def generator(page):
    show(page, "generator", "$('#g-go') && $('#g-uses').textContent.includes('EURUSD')")


def short(page, tries=60):
    """A search that is over quickly and lets most candidates through."""
    field(page, "search.tries", tries)
    field(page, "search.limits.0.value", 30)
    field(page, "search.limits.1.value", 0.5)
    field(page, "search.limits.2.value", 90)


def press(page, key, code=0):
    for kind in ("rawKeyDown", "char", "keyUp") if key == "Enter" else ("rawKeyDown", "keyUp"):
        page.ask("Input.dispatchKeyEvent", type=kind, key=key, code=key, windowsVirtualKeyCode=code,
                 **({"text": "\r"} if kind == "char" else {}))


def add_file(page, path, content):
    path.write_text(content)
    page.upload("#c-file", path)


# ---------- the generator ----------

def test_a_search_from_a_template_to_the_collection(ready):
    page = ready
    generator(page)
    assert page.js("$$('#g-form details').some(d => d.open)") is False
    field(page, "start", "Trend")
    assert page.js("[$('[id=\"g-search.template.stops.high\"]').value, $('[id=\"g-search.manage.trail\"]').value]") == [
        "4", "atr(14) * 4"]
    page.click("[data-none=entry]")
    page.js("for (const name of ['Averages cross', 'MACD crosses signal']) $(`[data-block=entry][value='${name}']`).click()")
    field(page, "search.template.sides", "long")
    field(page, "search.manage.max_bars", "48")
    field(page, "search.manage.exit_hours", "21, 23")
    short(page)
    page.click("#g-go")
    page.until("$('#g-go').disabled && $('#g-out progress')")
    assert page.js("document.activeElement.textContent") == "Searching"
    page.until(f"/ kept$/.test({HEAD})")
    run = server.api.run(None, page.js("sessionStorage.getItem('fx_lab')"))
    asked = run["spec"]["template"]
    assert asked["entry"] == ["Averages cross", "MACD crosses signal"] and asked["sides"] == "long"
    assert asked["manage"] == {"trail": "atr(14) * 4", "max_bars": 48, "exit_hours": [21, 23]}
    assert run["spec"]["criteria"]["train"] == {"trades": {"least": 30}, "profit_factor": {"least": 0.5},
                                                "max_drawdown": {"most": 0.9}}
    assert run["luck"] in page.js(OUT) and "Why the others are out" in page.js(OUT) and "proven" not in page.js(OUT)
    assert not page.js("$('#g-go').disabled")

    page.click("[data-kept]")
    page.until(f"{NAMES}.length === {len(run['kept'])}")
    assert "Only what the Generator kept" in page.js("$('[data-view=collection] .body').textContent")
    reload(page)
    generator(page)
    page.until(f"/ kept$/.test({HEAD})")                                  # the last result is there again
    assert page.errors() == []


def test_every_limit_has_a_sign_and_says_what_it_means(ready):
    generator(ready)
    seen = ready.js("""(() => { const name = $('[data-at="search.limits.0.name"]'), row = name.closest('.limit');
        return [...name.options].map(o => { name.value = o.value; name.dispatchEvent(new Event('input', {bubbles: true}));
            return [row.querySelector('path').getAttribute('d'), row.querySelector('p').textContent]; }); })()""")
    assert len(seen) == 11 and all(sign and says for sign, says in seen)
    assert len({sign for sign, _ in seen}) == len({says for _, says in seen}) == 11


def test_a_cancelled_search_shows_what_it_kept(ready):
    page = ready
    generator(page)
    short(page, 1_000_000)
    field(page, "search.minutes", 200)
    page.click("#g-go")
    page.until("$('#g-out progress')?.value > 60")
    page.js("go('data')")
    assert "%" in page.js("$('#tools a[href=\"#/generator\"] small').textContent")
    reload(page)                                                         # it goes on, and the page finds it again
    generator(page)
    page.until("$('#g-out progress')?.value > 60")
    assert page.js("$('#verdict progress')") is None
    page.click("#g-out [data-cancel]")
    page.until(f"/ kept$/.test({HEAD})")
    assert "Cancelled." in page.js(OUT) and server.api.collection(None)
    assert page.errors() == []


def test_what_is_wrong_is_said_where_it_can_be_corrected(page, prices):
    show(page, "generator", "$('#g-go')")
    assert "No price file is in use" in page.js("$('#g-uses').textContent")
    page.click("#g-go")
    page.until("$('#g-said').textContent.includes('Choose a price file')")
    load(page, prices)
    generator(page)
    field(page, "search.seed", "abc")
    page.click("#g-go")
    assert page.js("[document.activeElement.id, document.activeElement.closest('details').open]") == ["g-search.seed", True]
    field(page, "search.seed", "1")
    page.click("[data-none=entry]")
    page.click("#g-go")
    page.until("$('#g-said').textContent.includes('at least one entry block')")
    assert all("400" in e for e in page.errors())


def test_a_workflow_is_put_together_and_run(ready):
    page = ready
    generator(page)
    page.click("[data-way=workflow]")
    field(page, "design", "Thorough")
    stages = "$$('.stages h3').map(h => h.textContent)"
    assert page.js(stages) == ["1. Limits", "2. Test windows", "3. Stress"]
    page.js("$('[data-down=\"stages.0\"]').focus()")
    press(page, "Enter", 13)                                             # with the keyboard, and the focus goes along
    assert page.js(stages) == ["1. Test windows", "2. Limits", "3. Stress"]
    assert page.js("document.activeElement.dataset.down") == "stages.1"
    page.click('[data-cut="stages.2"]')
    page.click("[data-add=markets]")
    assert page.js("$('.stages').textContent").count("No other price file is stored") == 1
    page.click("#g-go")
    assert "Tick at least one" in page.js("$('#g-said').textContent")
    page.click('[data-cut="stages.2"]')
    page.click("[data-add=noise]")
    field(page, "stages.2.times", 20)
    field(page, "stages.2.least", 10)
    page.click('[id="g-form"] [data-at="stages.2.changes.start"]')
    short(page, 40)
    field(page, "keep", 3)
    field(page, "stages.0.least", -5)
    page.click("#g-go")
    page.until(f"/kept$/.test({HEAD})")
    run = server.api.run(None, page.js("sessionStorage.getItem('fx_lab')"))
    assert [s["kind"] for s in run["spec"]["stages"]] == ["walk", "validate", "noise"]
    assert run["spec"]["stages"][1]["criteria"] == blocks.EARNS | {"train": {}}
    assert run["spec"]["stages"][2]["least"] == 0.1 and run["spec"]["stages"][2]["changes"]["start"]
    assert page.js("$$('#g-out tbody th').map(h => h.textContent)") == ["Search", "Test windows", "Limits", "Stress"]
    assert run["stages"][0]["note"] in page.js("$('#g-out .notice').textContent")
    assert page.errors() == []


# ---------- the collection ----------

def test_an_empty_collection_says_how_to_fill_it(page):
    show(page, "collection", "$('#c-file')")
    text = page.js("$('[data-view=collection] .body').textContent")
    assert "The collection is empty" in text and "Generator" in text and "import" in text
    show(page, "portfolio", "$('[data-view=portfolio] .body').textContent.includes('The portfolio is empty')")
    assert page.errors() == []


def test_the_list_is_sorted_and_filtered(stocked):
    page = stocked
    page.click('.kept [data-sort="0"]')
    assert page.js(NAMES) == ["First", "Second", "Third"]
    page.click('.kept [data-sort="0"]')
    assert page.js(NAMES) == ["Third", "Second", "First"]
    assert page.js("$('.kept [aria-sort]').ariaSort") == "descending"
    page.click('.kept [data-sort="3"]')
    trades = [e["train"]["trades"] for e in server.api.collection(None)]
    assert page.js("$$('.kept tbody tr').map(r => +r.cells[4].textContent)") == sorted(trades, reverse=True)
    assert page.js("[...$('[data-filter=source]').options].map(o => o.value)") == ["", "imported"]
    write(page, "[data-filter=pair]", "EURUSD M30")
    assert len(page.js(NAMES)) == 3 and page.js("document.activeElement.dataset.filter") == "pair"
    page.click(".kept thead input")
    write(page, "[data-filter=pair]", "")                                # what may be out of sight must not be removed
    assert page.js("[$('#c-count').textContent, $('[data-remove=many]').disabled]") == ["Tick one or more first.", True]
    assert page.errors() == []


def test_one_is_opened_renamed_weighed_used_and_removed(stocked):
    page = stocked
    said = "$('#c-said').textContent"
    page.js("$$('.kept [data-open]').find(b => b.textContent === 'Second').click()")
    page.until("$('#c-one')?.textContent === 'Second'")
    assert "ema(11)" in page.js("$('[aria-labelledby=c-one] textarea').value")
    write(page, "#c-name", "Better name")
    page.js("$('#c-rename').requestSubmit()")
    page.until("$('#c-one').textContent === 'Better name'")
    page.until(f"{said} === 'Renamed.'")
    write(page, "#c-weight", "a lot")
    page.js("$('#c-weigh').requestSubmit()")
    page.until(f"{said}.includes('from 0.01 to 10')")
    write(page, "#c-weight", "0.5")
    page.js("$('#c-weigh').requestSubmit()")
    page.until(f"{said}.startsWith('It is in the portfolio')")
    assert [e["weight"] for e in server.api.collection(None) if e["name"] == "Better name"] == [0.5]
    page.click("[data-view=collection] [data-out]")
    page.until(f"{said}.startsWith('It is no longer')")

    page.click("[data-use]")
    page.until("view === 'inputs' && tool === 'backtester' && $('#msg').textContent.startsWith('Ready')")
    assert page.js("$('#strategy').selectedOptions[0].textContent") == "Better name"
    assert "ema(11)" in page.js("$('#yaml').value")

    show(page, "collection", "$('#c-one')")
    page.click("[data-remove=one]")
    assert page.js("document.activeElement.dataset.keep") == ""           # nothing is lost by pressing Enter
    page.click("[data-view=collection] [data-keep]")
    page.click("[data-remove=one]")
    page.click("[data-view=collection] [data-yes]")
    page.until(f"{NAMES}.length === 2")
    assert not page.js("$('#c-one')") and page.errors() == []


def test_several_are_exported_removed_and_imported_again(stocked, tmp_path):
    page = stocked
    page.click(".kept thead input")
    assert page.js("$('#c-count').textContent") == "3 ticked"
    page.js("window.saved = null")
    page.click("[data-export]")
    page.until("window.saved")
    name, text = page.js("window.saved")
    assert name == "strategies.json" and {tuple(sorted(one)) for one in json.loads(text)} == {("name", "text")}
    page.click("[data-remove=many]")
    page.click("[data-view=collection] [data-yes]")
    page.until("$('[data-view=collection] .body').textContent.includes('The collection is empty')")
    add_file(page, tmp_path / "back.json", text)
    page.until("$('#c-brought').textContent.startsWith('Imported')")
    assert sorted(page.js(NAMES)) == ["First", "Second", "Third"] and page.errors() == []


def test_a_file_from_somebody_else_is_text_and_nothing_more(ready, tmp_path):
    page = ready
    show(page, "collection", "$('#c-uses').textContent.includes('EURUSD')")
    said = "$('#c-brought').textContent"
    for content, answer in (("{not json", "not JSON"), ('{"a": 1}', "not a list"), ('[{"name": "x"}]', "not a list"),
                            ("[null]", "not a list"), (json.dumps([{"name": "Bad", "text": "entry_long: \"<b>\""}]), "Bad")):
        page.js(f"{said.replace('.textContent', '')}.textContent = ''")
        add_file(page, tmp_path / "odd.json", content)
        page.until(f"{said}.includes({json.dumps(answer)})")
    assert server.api.collection(None) == []
    page.errors()                                                        # the refusal is logged as a failed request
    add_file(page, tmp_path / "evil.json", json.dumps([{"name": EVIL, "text": f"# {EVIL}\n" + RULES.format(name="x", n=10)}]))
    page.until(f"{NAMES}.length === 1")
    assert page.js(NAMES) == [EVIL]
    page.click(".kept [data-open]")
    page.until("$('#c-one')")
    assert page.js("[$('#c-one').textContent, $('#c-name').value]") == [EVIL, EVIL]
    assert EVIL in page.js("$('[aria-labelledby=c-one] textarea').value")
    page.js("$('#c-weigh').requestSubmit()")
    page.until("$('#c-said').textContent.startsWith('It is in')")
    show(page, "portfolio", "$('[data-look]')")
    assert EVIL in page.js("$('[data-look]').textContent")
    assert page.js("window.hit") is None and page.js("$$('main img').length") == 0 and page.errors() == []


# ---------- the portfolio ----------

def weigh(*weights):
    for entry, weight in zip(server.api.collection(None), weights):
        server.api.collect({"action": "weigh", "id": entry["id"], "weight": weight})


def test_the_portfolio_adds_up_its_strategies(stocked):
    page = stocked
    weigh(1, 1, 0.5)
    show(page, "portfolio", "$('[data-view=portfolio] .plot')")
    told, text = server.api.handle("GET", "/api/portfolio", {})[1], page.js("$('[data-view=portfolio] .body').textContent")
    assert told["note"] in text and f"Since{told['since']}" in text and "two at weight 1 risk twice as much" in text
    growth = page.js("$$('[data-view=portfolio] tr').find(r => r.cells[0].textContent === 'Growth of the account').innerText")
    for part in ("stats", "check"):
        assert f"{abs(told[part]['growth']) * 100:.1f}%" in growth
    assert told["alike"] and page.js("$$('.alike li').length") == len(told["alike"])       # ema(10) and ema(11)
    assert page.js("$('[data-view=portfolio] .now').textContent").endswith("did not choose them")
    page.js("$('[data-view=portfolio] .plot').focus()")
    press(page, "Home", 36)
    page.until("$('[data-view=portfolio] .now').textContent.endsWith('These prices chose the strategies')")

    write(page, "[data-weight]", "2")
    page.until("$('[data-weight]').value === '2' && document.activeElement.dataset.weight")
    assert server.api.collection(None)[0]["weight"] == 2
    write(page, "[data-weight]", "-1")
    page.until("$('#p-said').textContent.includes('from 0.01 to 10')")
    assert server.api.collection(None)[0]["weight"] == 2
    for left in (2, 1):
        page.click("[data-view=portfolio] [data-out]")
        page.until(f"$$('[data-weight]').length === {left}")
    assert "only one strategy" in page.js("$('[data-view=portfolio] .body').textContent")
    page.click("[data-view=portfolio] [data-out]")
    page.until("$('[data-view=portfolio] .body').textContent.includes('The portfolio is empty')")
    assert page.errors() == []


def test_strategies_without_common_days_and_a_server_that_fails(stocked, monkeypatch):
    page = stocked
    weigh(1, 1)
    entry = server.api.store.entry
    monkeypatch.setattr(server.api.store, "entry", lambda key: (one := entry(key)) and {
        **one, "days": one["days"] + (100_000 if one["name"] == "Third" else 0)})
    show(page, "portfolio", "$$('[data-weight]').length === 2")
    assert "0 days in common" in page.js("$('[data-view=portfolio] .notice').textContent")
    assert not page.js("$('[data-view=portfolio] .plot')") and page.errors() == []
    monkeypatch.setattr(server.api.store, "entries", lambda: 1 / 0)
    page.js("window.fetch = () => Promise.reject(new Error('gone')); go('data'); go('portfolio')")
    page.until("$('[data-view=portfolio] [data-again]')")
    assert "does not answer" in page.js("$('[data-view=portfolio] .body').textContent")


# ---------- all three ----------

@pytest.mark.parametrize("dark", [False, True])
def test_a_phone_shows_all_three(stocked, dark):
    page = stocked
    weigh(1, 1, 1)
    page.js(f"document.documentElement.classList.toggle('dark', {str(dark).lower()})")
    page.resize(375, 800, phone=True)
    wide = "document.documentElement.scrollWidth"
    page.js("go('generator')")
    page.until("$('#g-go')")
    page.click("[data-way=workflow]")
    page.js('''$$('#g-form details').forEach(d => { d.open = true; });
        for (const kind of $$('[data-add]').map(b => b.dataset.add)) $(`[data-add=${kind}]`).click()''')
    assert page.js(wide) <= 375 and page.js(SMALL) == []
    page.js("go('collection')")
    page.until(f"{NAMES}.length === 3")
    page.click(".kept [data-open]")
    page.until("$('#c-one')")
    assert page.js(wide) <= 375 and page.js(SMALL) == []
    show(page, "portfolio", "$('[data-view=portfolio] .plot')")
    assert page.js(wide) <= 375 and page.js(SMALL) == []
    paper, ink = page.js("(s => [s.backgroundColor, s.color])(getComputedStyle($('[data-view=portfolio] .pane')))")
    assert (sum(map(int, paper[4:-1].split(","))) < sum(map(int, ink[4:-1].split(",")))) == dark
    page.js("document.documentElement.classList.remove('dark')")
    assert page.errors() == []
