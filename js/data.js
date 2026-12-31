/* DATA: the price files the server keeps, what is in each, and copies and parts of them. */
import {NONE, api, bars, change, count, day, html, lbl, num, scrollBoxes, span, table, when, whole} from './common.js';
import {current, listed, quality, reuse} from './inputs.js';

const body = $('[data-view=data] .body');
const SIZES = [900, 1800, 3600, 14400, 86400];       /* bar sizes on offer beside the file's own, in seconds */
let files = [], chosen = null, asked = 0;            /* the price files, the id of the one looked at, and how often it was drawn */

const written = (value, unit) => value == null ? NONE : typeof value !== 'number' ? value
  : unit === 'time' ? when(value) : unit === 'seconds' ? span(value / 60) : unit === 'hours' ? count(+value.toFixed(1), 'hour')
    : unit === 'share' ? change(value) : unit === 'pips' ? num(value, 1) + ' pips' : unit === 'price' ? value.toLocaleString('en-US', {maximumFractionDigits: 5}) : whole(value);
const warnings = d => d.quality.filter(q => q.severity !== 'note').length;
const name = d => `${d.symbol} ${lbl(d.step / 60)}`;

async function draw(focus) {
  const mine = ++asked;
  if (!body.children.length) body.innerHTML = html`<p class="mut" role="status">Reading the price files ...</p>`;
  let facts;
  try {
    const found = (await api('setup')).datasets;
    if (mine !== asked) return;
    listed(files = found);
    if (!files.some(d => d.id === chosen)) chosen = (files.find(d => d.id === current()) || files[0])?.id;
    facts = chosen && await api(`datasets/${chosen}/statistics`);
  } catch (e) {
    if (mine === asked) body.innerHTML = html`<p class="bad" role="alert">${e.message}</p><p><button class="link" data-again>Try again</button></p>`;
    return;
  }
  if (mine !== asked) return;
  if (!files.length) {
    body.innerHTML = html`<p>No price file is stored yet. <a href="#/backtester/inputs">Load one in the inputs of the Backtester</a>.</p>`;
    return;
  }
  const d = files.find(f => f.id === chosen), sizes = [d.step, ...SIZES.filter(s => s > d.step)];
  const options = sizes.map(s => html`<option value="${s}">${lbl(s / 60)}</option>`);
  const list = table('Price files. Choose one to look into it.', ['Prices', 'From', 'To', 'Bars', 'Clock', 'Warnings'], files.map(f => Object.assign([
    html`<button class="link" data-file="${f.id}" aria-pressed="${f.id === chosen}">${name(f)}</button>${f.id === current() && html`<small>in use</small>`}`,
    day(f.first), day(f.last), whole(f.bars), f.clock, whole(warnings(f))], {cls: f.id === chosen ? 'on' : ''})), {left: [4]});
  body.innerHTML = html`<div class="grid">
    <div class="pane">${list}</div>
    <section class="pane stack" aria-labelledby="h-file">
      <h2 id="h-file">${name(d)}</h2><p class="small mut">${d.name}</p>
      <div class="row" id="acts"><button class="btn" data-use>Use it</button><button class="btn ghost" data-remove>Remove</button></div>
      <p id="said" role="status"></p>
      ${quality(d.quality)}
      <div class="sets">${facts.groups.filter(g => g.name !== 'quality').map(g =>
        html`<div>${table(html`<b>${g.name[0].toUpperCase() + g.name.slice(1)}</b>`, [], g.rows.map(([label, value, unit]) => [label, written(value, unit)]))}</div>`)}</div>
    </section>
    <div class="grid cols">
      <section class="pane stack" aria-labelledby="h-copy"><h2 id="h-copy">A copy</h2>
        <div class="field"><label for="csv-step">Bar size</label><select id="csv-step">${options}</select></div>
        <button class="btn ghost" data-csv>Save as CSV</button>
      </section>
      <form class="pane stack" id="cut" aria-labelledby="h-part"><h2 id="h-part">Cut a part</h2>
        <p class="mut small">A new price file of its own. An empty field cuts nothing off.</p>
        <div>
          <div class="field"><label for="cut-first">First day</label><input class="n" type="date" id="cut-first" min="${day(d.first)}" max="${day(d.last)}"></div>
          <div class="field"><label for="cut-last">Last day</label><input class="n" type="date" id="cut-last" min="${day(d.first)}" max="${day(d.last)}"></div>
          <div class="field"><label for="cut-bars">At most bars</label><input class="n" id="cut-bars" inputmode="numeric" autocomplete="off"></div>
          <div class="field"><label for="cut-step">Bar size</label><select id="cut-step">${options}</select></div>
        </div>
        <button class="btn ghost">Cut a part</button>
        <p id="cut-said" role="alert"></p>
      </form>
    </div>
  </div>`;
  scrollBoxes();
  if (focus) $(`[data-file="${chosen}"]`).focus({preventScroll: true});
}

const say = (where, text) => Object.assign($(where), {textContent: text, className: 'bad'});

async function save(d, step) {
  const rows = (await bars(d.id, step)).map(b => [when(b.time), b.open, b.high, b.low, b.close, b.volume].join(','));
  const url = URL.createObjectURL(new Blob([['time,open,high,low,close,volume', ...rows, ''].join('\n')], {type: 'text/csv'}));
  Object.assign(document.createElement('a'), {href: url, download: `${d.symbol}_${lbl(step / 60)}_${day(d.first)}_${day(d.last)}.csv`}).click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

body.onclick = async e => {
  const button = e.target.closest('button'), has = key => button.dataset[key] !== undefined, d = files.find(f => f.id === chosen);
  if (!button) return;
  if (has('again')) return draw();
  if (has('file')) { chosen = button.dataset.file; return draw(true); }
  if (has('remove')) {
    $('#acts').innerHTML = html`<p class="bad">Remove this price file? There is no way back.</p><button class="btn" data-yes>Remove it</button><button class="btn ghost" data-keep>Keep it</button>`;
    return $('[data-keep]').focus();
  }
  if (has('keep')) return draw().then(() => $('[data-remove]').focus());
  try {
    if (has('use')) {
      await reuse(d.id);
      await draw();
      Object.assign($('#said'), {textContent: 'All tools now use these prices.', className: ''});
    }
    if (has('csv')) await save(d, +$('#csv-step').value);
    if (has('yes')) {
      listed(await api(`datasets/${d.id}/remove`, {}));
      await draw();
      $('[data-view=data] h1').focus();
    }
  } catch (error) {
    if (has('yes')) await draw();                    /* back to the buttons, with the reason below them */
    say('#said', error.message);
  }
};

body.onsubmit = async e => {
  e.preventDefault();
  const from = $('#cut-first').valueAsNumber / 1000, to = $('#cut-last').valueAsNumber / 1000, most = $('#cut-bars').value.trim();
  if (most && !/^[1-9]\d*$/.test(most)) return say('#cut-said', 'Write the number of bars as a whole number, for example 5000.');
  const button = $('#cut button');
  button.disabled = true;
  try {
    const made = await api(`datasets/${chosen}/part`, {step: +$('#cut-step').value, ...Number.isFinite(from) && {first: from},
      ...Number.isFinite(to) && {last: to + 86399}, ...most && {bars: +most}});
    chosen = made.id;
    await draw(true);
  } catch (error) {
    button.disabled = false;
    say('#cut-said', error.message);
  }
};

const show = () => { if (view === 'data') draw(); };
addEventListener('view', show);
addEventListener('stored', show);
show();
