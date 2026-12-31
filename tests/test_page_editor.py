"""The form of a strategy in a real browser: it shows a text and changes only the lines that a person changes."""
import json

import numpy as np
import pytest

import server
from terminal import blocks
from terminal.strategy import load_yaml
from tests.browser import CHROME
from tests.test_page import (  # noqa: F401 (fixtures)
    SMALL, accept, choose, chrome, invent, prices, settled, site, visitor, where)
from tests.test_page_data import SAVED

pytestmark = [pytest.mark.browser, pytest.mark.skipif(not CHROME, reason="needs Google Chrome")]

TEXT = "$('#yaml').value"
# Written by hand: notes, odd spaces, a list on two lines, brackets inside each other, a line nobody knows.
BY_HAND = '''# My idea, do not lose this note.
name: by hand   # and not this one
entry_long: "ema( 20 )>close and (rsi(14) < 30 or not inside_bar) and hour >= 8"   # why
exit_long: "close crosses_below sma(n)"

stop: atr(14) * 1.5     # plain
target_r: 2
# about the timeframe
timeframe: 60
params:   # ranges
    n: [10,
        30, 10]
manage:
  exit_hours: [21, 23]  # evening
  trail: "atr(14) * 3"
'''


@pytest.fixture
def form(visitor, site):  # noqa: F811
    """The form with nothing but a strategy."""
    visitor.open(site + "#/backtester")
    accept(visitor)
    visitor.until("$('#symbol').options.length > 1")
    choose(visitor, "ema_cross_kronos")
    return visitor


def write(page, text):
    """Puts a text into the strategy as if it was typed, and shows the form again."""
    page.click("[data-mode=text]")
    page.js(f"{TEXT} = {json.dumps(text)}; $('#yaml').oninput(); $('[data-mode=form]').click()")


def enter(page, selector, value):
    page.js(f"""(e => {{ e.value = {json.dumps(value)}; e.dispatchEvent(new Event('change', {{bubbles: true}}));
        }})($({json.dumps('#form ' + selector)}))""")


def key(page, name, modifiers=0, text=None):
    code = {"Tab": 9, "Enter": 13, "Escape": 27, "ArrowDown": 40, "z": 90}[name]
    given = dict(key=name, windowsVirtualKeyCode=code, modifiers=modifiers, **({"text": text} if text else {}))
    page.ask("Input.dispatchKeyEvent", type="keyDown", **given)
    page.ask("Input.dispatchKeyEvent", type="keyUp", key=name, windowsVirtualKeyCode=code, modifiers=modifiers)


def generated(count):
    """Strategies as the generator writes them, from every built-in template."""
    out = []
    for i in range(count):
        template = blocks.checked(blocks.TEMPLATES[i % len(blocks.TEMPLATES)]["template"])
        out.append(blocks.candidate(np.random.default_rng(i), template))
    return out


# Gives every field of the form another value and then its own again. Returns [the text after every such pair, texts between].
THERE_AND_BACK = """(() => {
  const set = (e, value) => { e.value = value; e.dispatchEvent(new Event('change', {bubbles: true})); };
  const before = $('#yaml').value, wrong = [], between = [];
  const count = $$('#form :is(input, select):not([type=search], #aim, [data-choice])').length;
  for (let i = 0; i < count; i++) {
    const field = () => $$('#form :is(input, select):not([type=search], #aim, [data-choice])')[i], e = field(), own = e.value;
    if (e.nodeName !== 'SELECT' && e.id !== 'its-name' && (isNaN(own) || !own)) continue;     /* a parameter, or no range */
    if (e.id === 'risk' && !before.includes('risk_per_trade')) continue;       /* that would be a new line */
    const other = e.nodeName === 'SELECT' ? [...e.options].find(o => o.value !== own).value : e.id === 'its-name' ? own + 'x'
      : String(+(+own + 1).toPrecision(9));
    set(e, other);
    if ($('#yaml').value === before) wrong.push(`nothing changed: ${own} to ${other}`);
    between.push($('#yaml').value);
    set(field(), own);
    if ($('#yaml').value !== before) { wrong.push($('#yaml').value); break; }
  }
  return [wrong, between, $$('#form .own, #form .raw').length];
})()"""


def test_the_form_gives_back_the_text_it_was_given(form):
    """All strategies of the folder and 200 generated ones: each number and comparison is changed and changed back. In between
    exactly one line differs."""
    files = [f.read_text() for f in sorted((server.ROOT / "strategies").glob("*.yaml"))]
    changed = []
    form.js("window.real = fetch; window.fetch = async () => new Response('{}')")     # the server is asked in the next test
    for text in [*files, *generated(200)]:
        write(form, text)
        assert form.js(TEXT) == text
        wrong, between, _ = form.js(THERE_AND_BACK)
        assert wrong == [], text
        for other in between:
            pairs = list(zip(text.split("\n"), other.split("\n"), strict=True))
            assert sum(a != b for a, b in pairs) == 1, other
        changed.append((text, between))
    form.js("window.fetch = window.real")
    assert sum(len(between) for _, between in changed) > 2000


def test_what_was_changed_in_the_form_can_run(form):
    """One change in each of 200 strategies: another stop. The server takes all of them."""
    texts = generated(200)
    for text in texts:
        write(form, text)
        enter(form, "[data-key=stop] input[data-slot='0']", "21")
        after = form.js(TEXT)
        assert "atr(21)" in after
        status, reply = server.api.handle("POST", "/api/check", {"strategy": {"text": after}})
        assert status == 200, (after, reply)


def test_what_the_form_cannot_show_stays_as_it_was_written(form):
    write(form, BY_HAND)
    assert form.js("$$('#form .own').map(e => e.value)") == ["(rsi(14) < 30 or not inside_bar)", "close crosses_below sma(n)"]
    assert form.js("$$('#form .raw textarea').map(e => e.value)") == ["timeframe: 60", "    n: [10,\n        30, 10]"]
    enter(form, "[data-key=entry_long] [data-i='0'] input", "50")
    enter(form, "[data-key=stop] [data-slot=by]", "2.25")
    enter(form, "[data-key='manage exit_hours'] input", "20")
    before, after = BY_HAND.split("\n"), form.js(TEXT).split("\n")
    assert [(a, b) for a, b in zip(before, after, strict=True) if a != b] == [
        ('entry_long: "ema( 20 )>close and (rsi(14) < 30 or not inside_bar) and hour >= 8"   # why',
         'entry_long: "ema(50) > close and (rsi(14) < 30 or not inside_bar) and hour >= 8"   # why'),
        ("stop: atr(14) * 1.5     # plain", "stop: atr(14) * 2.25    # plain"),
        ("  exit_hours: [21, 23]  # evening", "  exit_hours: [20, 23]  # evening")]
    for _ in range(3):
        form.click("#back-step")
    assert form.js(TEXT) == BY_HAND
    form.click("#next-step")
    assert "ema(50)" in form.js(TEXT)


def test_a_strategy_is_put_together_from_nothing(form):
    form.click("#fresh")
    form.until("$('#strategy').selectedOptions[0].text === 'New strategy' && !$('#problems').textContent")
    assert load_yaml(form.js(TEXT)).defaults == {}
    form.click("[data-key=entry_long] [data-slot='0'] + [data-do=vary]")                   # a number becomes a range
    assert load_yaml(form.js(TEXT)).params == {"highest_bars": [12, 16, 20, 24, 28]}
    form.click("[data-key=entry_long] > div:last-child [data-do=add]")
    form.js("$('#find-word').value = 'rsi'; $('#find-word').dispatchEvent(new Event('input', {bubbles: true}))")
    assert "Relative strength index" in form.js("$('.menu').textContent") and "Wilder" in form.js("$('.menu').textContent")
    form.click("[data-word=rsi]")
    form.click("[data-key=entry_long] [data-join=or]")
    form.click("[data-mirror=long]")
    form.click("[data-line=max_bars]")
    enter(form, "#aim", "target")
    enter(form, "#risk", "0.5")
    text = form.js(TEXT)
    assert text == '''name: New strategy
entry_long: "close > highest(highest_bars) or rsi(14) < 30"
entry_short: "close < lowest(highest_bars) or rsi(14) > 70"
stop: "atr(14) * 1.5"
target: "atr(14) * 3"
risk_per_trade: 0.005

manage:
  max_bars: 48

params:
  highest_bars: [12, 28, 4]

defaults:
  highest_bars: 20
'''
    load_yaml(text)
    form.click("#form .param [data-do=fix]")
    assert "highest(20)" in form.js(TEXT) and "lowest(20)" in form.js(TEXT) and "params" not in form.js(TEXT)
    form.click("[data-key='manage max_bars'] [data-do=cut]")
    form.click("[data-key=entry_short] [data-i='1'] [data-do=drop]")
    assert "manage" not in form.js(TEXT) and 'entry_short: "close < lowest(20)"' in form.js(TEXT)
    load_yaml(form.js(TEXT))


@pytest.mark.parametrize("rule, turned", [
    ("ema(20) crosses_above ema(50) and adx(14) > 25", "ema(20) crosses_below ema(50) and adx(14) > 25"),
    ("close > sma(20) + 0.002 and hour >= 8", "close < sma(20) - 0.002 and hour >= 8"),
    ("plus_di(14) > minus_di(14)", "minus_di(14) > plus_di(14)"), ("macd(12, 26) > 0.001", "macd(12, 26) < -0.001"),
    ("williams(14) < -80 and pin_bar_up", "williams(14) > -20 and pin_bar_down"), ("demarker(14) < 0.3", "demarker(14) > 0.7"),
    ("kronos_return(12) > level", "kronos_return(12) < -level"), ("rsi(14) < level", "rsi(14) > 100 - level"),
    ("bulls(13) > 0", "bears(13) < 0"), ("high > highest(20)", "low < lowest(20)"),
    ("close > 1.08", None), ("(close > open or hour == 8) and adx(14) > 20", None)])
def test_the_other_side_is_the_mirror_image(form, rule, turned):
    """There and back again. What has no simple mirror image is left alone and said."""
    params = "params:\n  level: 0.002\n" if "level" in rule else ""
    text = f'entry_long: "{rule}"\nstop: "atr(14)"\ntarget_r: 2\n{params}'
    write(form, text)
    form.click("[data-mirror=long]")
    if not turned:
        assert form.js(TEXT) == text and "around" in form.js("$('#form .why').textContent")
        return
    assert f'entry_short: "{turned}"' in form.js(TEXT)
    form.click("[data-mirror=short]")
    assert f'entry_long: "{rule}"' in form.js(TEXT)


def test_a_problem_stands_at_the_row_it_belongs_to(form):
    write(form, 'entry_long: "close > sma(20) and ema(10) > ema(50)"\nstop: "atr(14)"\ntarget_r: 2\n')
    enter(form, "[data-key=entry_long] [data-i='0'] [data-slot='0']", "0")
    form.until("$('[data-key=entry_long] [data-i=\"0\"] .why')?.textContent.includes('whole numbers')")
    assert form.js("$$('#form .why').length") == 1 and form.js("$('#problems li') !== null")
    form.click("#problems button")
    assert form.js("document.activeElement.closest('[data-key]').dataset.key") == "entry_long"
    enter(form, "[data-key=entry_long] [data-i='0'] [data-slot='0']", "two")               # not even a number: not written at all
    assert "sma(0)" in form.js(TEXT) and "neither a number" in form.js("$('#form').textContent")
    enter(form, "[data-key=entry_long] [data-i='0'] [data-slot='0']", "30")
    form.until("!$('#form .why') && !$('#problems li')")
    write(form, "name: x\nstop: [1\n")
    form.until("$('#problems li')")
    assert form.js("$('#form .raw textarea').value") == "stop: [1"
    form.errors()                                                        # refused checks are logged as failed requests


def test_with_the_keyboard_alone(form):
    form.click("#fresh")
    form.js("$('#form [data-key=entry_long] .word').focus()")
    key(form, "Enter", text="\r")
    assert form.js("document.activeElement.id") == "find-word"
    form.ask("Input.insertText", text="demark")
    key(form, "ArrowDown")
    assert form.js("document.activeElement.dataset.word") == "demarker"
    key(form, "Enter", text="\r")
    assert 'entry_long: "demarker(14) < 0.3"' in form.js(TEXT)
    assert form.js("document.activeElement.textContent") == "demarker"
    key(form, "Tab")
    form.ask("Input.insertText", text="21")
    key(form, "Tab")                                                     # leaves the field, and the next one keeps the focus
    assert "demarker(21)" in form.js(TEXT) and form.js("document.activeElement.dataset.do") == "vary"
    for shift, expected in ((0, "demarker(14)"), (0, "highest(20)"), (8, "demarker(14)")):
        key(form, "z", modifiers=2 | shift)
        assert expected in form.js(TEXT)
    form.js("$('#form [data-key=entry_long] .word').focus()")
    key(form, "Enter", text="\r"); key(form, "Escape")
    assert not form.js("$('#find-word')") and form.js("document.activeElement.textContent") == "demarker"


def test_new_ones_are_kept_saved_and_opened(form, tmp_path):
    form.js(SAVED + "window.saved = null")
    form.click("#fresh")
    enter(form, "#its-name", "My idea")
    form.until("$('#strategy').selectedOptions[0].text === 'My idea'")
    form.click("#save")
    form.until("window.saved")
    name, text = form.js("window.saved")
    assert name == "New strategy.yaml" and text == form.js(TEXT)
    form.js("window.old = true; location.reload()")
    form.until("!window.old && document.readyState === 'complete' && $('#strategy').options.length > 3")
    assert "New strategy" in form.js("[...$('#strategy').options].map(o => o.value)")
    (tmp_path / "opened.yaml").write_text(BY_HAND)
    form.upload("#yaml-file", tmp_path / "opened.yaml")
    form.until(f"{TEXT}.startsWith('# My idea')")
    assert form.js(TEXT) == BY_HAND


def test_python_shows_its_text_only(form):
    choose(form, "bollinger_fade")
    assert form.js("[$('#form').hidden, $('#how').hidden, $('#collect').hidden, $('#yaml').hidden]") == [True, True, True, False]


def test_the_indicators_lie_over_the_candles_and_the_strategy_goes_into_the_collection(form, prices):  # noqa: F811
    form.js("$('#file_spread').checked")
    form.upload("#file", prices)
    form.until("$('#stored-as').textContent.includes('EURUSD M30')")
    write(form, 'entry_long: "close > highest(n) and rsi(14) > 50"\nstop: "atr(14)"\ntarget_r: 2\nparams:\n  n: [10, 30, 10]\n')
    form.click("#lines")
    form.until("view === 'workspace' && !$('#drawn').hidden")
    first = where(form)
    said = form.js("$('#drawn').innerText")
    assert "highest(20)" in said and "rsi(14)" in said and "atr(14)" in said
    form.click("[data-erase]")
    assert form.js("$('#drawn').hidden") and where(form) == first                          # the candles never moved

    key_ = server.api.setup(None)["datasets"][0]["id"]
    status, reply = server.api.handle("POST", f"/api/datasets/{key_}/lines", {"strategy": {"text": form.js(TEXT)}})
    highs = np.array(server.api.bars({}, key_)["high"])
    top = next(line for line in reply["lines"] if line["text"] == "highest(20)")
    assert status == 200 and top["scale"] == "price" and len(reply["time"]) == len(top["values"]) == len(highs)
    assert top["values"][:20] == [None] * 20 and top["values"][500] == pytest.approx(highs[480:500].max())
    status, reply = server.api.handle("POST", f"/api/datasets/{key_}/lines", {"strategy": {"file": "bollinger_fade.py"}})
    assert status == 400 and reply["field"] == "strategy"

    form.click("#edit")
    form.click("#collect")
    form.until("$('#saved').textContent.startsWith('Saved')")
    assert server.api.collection(None)[0]["source"] == "yours"


def test_the_form_on_a_phone_and_in_the_dark(form):
    write(form, BY_HAND)
    try:
        form.js("document.documentElement.classList.add('dark')")
        form.resize(375, 800, phone=True)
        settled(form)
        for opened in (None, "[data-key=entry_long] .word", "[data-key=stop] .word", "#more summary"):
            if opened:
                form.click(f"#form {opened}")
            settled(form)
            assert form.js("document.documentElement.scrollWidth") <= 375, opened
            assert form.js(SMALL) == [], opened
        colours = "(s => [s.color, s.backgroundColor])(getComputedStyle($('#form input')))"
        assert form.js(colours) == ["rgb(242, 242, 242)", "rgb(28, 28, 28)"]
    finally:
        form.resize(1280, 900)
        form.js("document.documentElement.classList.remove('dark')")
