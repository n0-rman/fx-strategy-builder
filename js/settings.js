/* SETTINGS: how the page looks and what a new backtest starts with. Kept in this browser; each takes effect at once. */
import {html} from './common.js';
import {defaults, kept} from './inputs.js';

const body = $('[data-view=settings] .body');
const SIZES = [0.85, 0.9, 1, 1.1, 1.2, 1.3];
const NAMES = {'set-equity': 'equity', 'set-leverage': 'max_leverage', 'set-kind': 'kind'};       /* fields here, and in the inputs */
const first = () => ({equity: $('#equity').defaultValue, max_leverage: $('#max_leverage').defaultValue, kind: 'risk'});
let settings = kept();

function look() {
  const root = document.documentElement;
  root.classList.toggle('dark', settings.dark === true);
  root.style.setProperty('--size', SIZES.includes(settings.size) ? settings.size : 1);
}

function keep(next) {
  settings = next;
  look();
  try { localStorage.setItem('fx_settings', JSON.stringify(settings)); $('#unkept').hidden = true; } catch { $('#unkept').hidden = false; }
}

function draw() {
  const start = first(), {equity, max_leverage, kind} = settings;
  body.innerHTML = html`<p class="mut small">These settings stay in this browser.</p>
    <p class="notice" id="unkept" role="alert" hidden>This browser does not keep them. They last until the page is closed.</p>
    <div class="grid cols">
      <section class="pane stack" aria-labelledby="h-page"><h2 id="h-page">Page</h2>
        <div class="field"><span id="l-dark">Light or dark</span><span class="seg" role="group" aria-labelledby="l-dark">${[['Light', false], ['Dark', true]].map(([text, dark]) =>
          html`<button data-dark="${dark}" aria-pressed="${(settings.dark === true) === dark}">${text}</button>`)}</span></div>
        <div class="field"><label for="set-size">Type size</label><select id="set-size">${SIZES.map(s => html`<option value="${s}">${Math.round(s * 100)}%</option>`)}</select></div>
      </section>
      <section class="pane stack" aria-labelledby="h-new"><h2 id="h-new">Backtests start with</h2>
        <div>
          <div class="field"><label for="set-equity">Account at the start</label><input class="n" id="set-equity" inputmode="decimal" autocomplete="off"></div>
          <div class="field"><label for="set-leverage">Largest leverage</label><input class="n" id="set-leverage" inputmode="decimal" autocomplete="off"></div>
          <div class="field"><label for="set-kind">Size each trade by</label><select id="set-kind"><option value="risk">Risk</option><option value="volatility">Volatility</option></select></div>
        </div>
        <p id="set-said" class="bad" role="alert"></p>
      </section>
    </div>
    <p><button class="btn ghost" data-reset>Back to the defaults</button></p>`;
  $('#set-size').value = SIZES.includes(settings.size) ? settings.size : 1;
  $('#set-equity').value = equity ?? start.equity;
  $('#set-leverage').value = max_leverage ?? start.max_leverage;
  $('#set-kind').value = kind === 'volatility' ? kind : 'risk';
}

body.onclick = e => {
  const button = e.target.closest('button');
  if (!button) return;
  if (button.dataset.dark) {
    keep({...settings, dark: button.dataset.dark === 'true'});
    $$('[data-dark]').forEach(b => { b.ariaPressed = b === button; });
  }
  if (button.dataset.reset !== undefined) {
    keep({});
    defaults(first());
    draw();
    $('[data-reset]').focus();
  }
};
body.onchange = e => {
  const {id, value} = e.target;
  if (id === 'set-size') return keep({...settings, size: +value});
  const name = NAMES[id], text = value.trim();
  const fine = name === 'kind' || Number(text.replace(/[.,\s](?=\d{3}(\D|$))/g, '').replace(',', '.')) > 0;
  e.target.ariaInvalid = fine ? null : 'true';
  $('#set-said').textContent = fine ? '' : 'Write a number above zero. It was not kept.';
  if (!fine) return;
  keep({...settings, [name]: text});
  defaults({[name]: text});
};

body.classList.add('stack');
draw();
look();
