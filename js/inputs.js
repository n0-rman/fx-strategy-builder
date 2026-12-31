/* INPUT of both tools: the price file on the server, the strategy, costs and size. The page script reads the file and keeps it in `draft`. */
import {OFFLINE, about, api, bars, count, day, html, lbl, num, remember, remembered, when, whole} from './common.js';

const FIELDS = ['spread', 'slippage', 'commission', 'funding_long', 'funding_short', 'equity', 'vol_target', 'max_leverage'];
const edits = {};                                    /* changed strategy texts by file, so that choosing another one loses nothing */
const stored = new Map();                            /* price files by their id on the server; the same id is always the same object */
let setup = {strategies: [], instruments: {}, datasets: []};
let data = null;                                     /* what the server says about the price file: id, symbol, step, clock, quality */
let named = '', clock = null, sending = null, stop = new AbortController();
let asks = 0;                                        /* how often a strategy was checked; only the last answer counts */

/* ---------- messages next to the field they belong to ---------- */
function fault(name, text) {
  const field = document.getElementById(name).closest('.field');
  clear(name);
  field.insertAdjacentHTML('beforeend', html`<p class="why bad" id="${name}-why" role="alert">${text}</p>`);
  Object.assign(document.getElementById(name), {ariaInvalid: 'true'}).setAttribute('aria-describedby', name + '-why');
  document.getElementById(name).focus();
}
function clear(name) {
  document.getElementById(name + '-why')?.remove();
  document.getElementById(name).removeAttribute('aria-invalid');
}
export function refuse(e) {                          /* an error reply, shown where it can be fixed */
  $('#refused').textContent = '';
  if (e.problems?.length || ['strategy', 'risk'].includes(e.field)) return problems(e);
  if (e.field === 'data') return note(e.message, true);
  if (e.field && document.getElementById(e.field)) return fault(e.field, e.message);
  $('#refused').textContent = e.message;
}

/* ---------- price file ---------- */
function note(text, bad) { Object.assign($('#msg'), {textContent: text, className: bad ? 'bad' : ''}); }

function guessSymbol(name) {
  const letters = name.toUpperCase().replace(/[^A-Z]/g, '');
  return Object.keys(setup.instruments).find(s => letters.includes(s)) || '';
}
function chooseSymbol(symbol) {                      /* costs belong to the instrument; they are only refilled when it changes */
  const costs = setup.instruments[symbol];
  if (costs && symbol !== $('#symbol').dataset.costs) fill(costs);
  $('#symbol').value = symbol;
  $('#symbol').dataset.costs = symbol;
}
function fill(values) {
  for (const name of FIELDS) if (values[name] !== undefined) { $('#' + name).value = values[name]; clear(name); }
  $('#file_spread').checked = !!values.file_spread;
}

async function store() {
  stop.abort();
  stop = new AbortController();
  data = sending = null;
  $('#stored').value = '';
  $('#stored-as').innerHTML = '';
  $('#own').hidden = !draft.columns?.spread;
  if (S.file !== named) {
    [named, clock] = [S.file, null];
    chooseSymbol(guessSymbol(named));
    $('#file_spread').checked = true;
  }
  $('#which').hidden = !draft.file || !Object.keys(setup.instruments).length;
  if ($('#which').hidden) return;
  clear('symbol');
  if (!$('#symbol').value) {
    $('#symbol').closest('.field').insertAdjacentHTML('beforeend', html`<p class="why" id="symbol-why" data-for="backtester">Choose it to run a backtest: it sets the pip size and the usual costs. Not in the list? Add it to instruments.yaml.</p>`);
    return;
  }
  $('#stored-as').innerHTML = html`<p class="small mut">Checking the data ...</p>`;
  const asked = {name: S.file, written: S.saved, symbol: $('#symbol').value, clock, spread_unit: $('#spread_unit').value || null, columns: draft.columns};
  sending = api('datasets', asked, stop.signal).then(reply => {
    keep(reply);
    dispatchEvent(new Event('stored'));              /* paper trading goes on with newer prices */
  }, e => {
    if (e.name === 'AbortError') return;
    if (e.choices) ask(e);
    else $('#stored-as').innerHTML = html`<p class="bad" role="alert">${e.message}</p>${quality(e.quality, true)}`;
  });
}
function keep(reply) {
  data = reply;
  draft.file.title = `${reply.symbol} ${lbl(reply.step / 60)}`;
  stored.set(reply.id, draft.file);
  remember('fx_data', reply.id);
  setup.datasets = [reply, ...setup.datasets.filter(d => d.id !== reply.id)];
  listStored();
  $('#stored-as').innerHTML = html`<p class="small">${reply.symbol} ${lbl(reply.step / 60)}, ${day(reply.first)} to ${day(reply.last)}, clock ${reply.clock}.</p>${quality(reply.quality)}`;
  check();
}
function ask(e) {                                    /* the one thing the server could not find out by itself */
  $('#stored-as').innerHTML = html`<div class="notice" role="group" aria-labelledby="question"><p id="question" class="bad">${e.message}</p>
    <div class="answers">${e.choices.map(c => html`<button class="btn ghost" data-answer="${c}">${c}</button>`)}</div></div>${quality(e.quality)}`;
  $('#stored-as').dataset.field = e.field;
}
export function quality(list, open) {
  if (!list?.length) return '';
  const word = {reject: 'Problem', warn: 'Warning', note: 'Note'}, warnings = list.filter(q => q.severity !== 'note').length;
  return html`<details class="small" ${open && 'open'}><summary>Data check: ${count(warnings, 'warning')}, ${count(list.length - warnings, 'note')}</summary>
    <ul class="checks">${list.map(q => html`<li class="${q.severity === 'note' ? '' : 'no'}"><b>${word[q.severity]}</b><span>${q.message}${q.examples?.length ? html` <span class="mut">For example ${q.examples.slice(0, 3).map(when).join(', ')}.</span>` : ''}</span></li>`)}</ul></details>`;
}
function listStored() {
  $('#before').hidden = !setup.datasets.length;
  $('#stored').innerHTML = html`<option value="">Choose</option>${setup.datasets.map(d => html`<option value="${d.id}">${d.symbol} ${lbl(d.step / 60)}, ${day(d.first)} to ${day(d.last)}</option>`)}`;
  $('#stored').value = data?.id || '';
}
export const current = () => data?.id;
export function listed(list) {                       /* the price files the server has now; the one in use may have been removed */
  setup.datasets = list;
  if (data && !list.some(d => d.id === data.id)) {
    data = draft.file = draft.columns = null;
    $('#stored-as').innerHTML = '';
    $('#fileinfo').hidden = true;
    note('That price file was removed. Load another one.');
  }
  listStored();
}
/* What the server knows about a price file on the page, once it has checked it; undefined if it could not. */
export const known = async file => { await sending; return setup.datasets.find(d => stored.get(d.id) === file); };
export async function prices(id, step) {             /* a price file by its id; asked for once */
  if (!stored.has(id)) {
    const c = await bars(id, step), places = c.slice(-200).map(x => (String(x.close).split('.')[1] || '').length);
    stored.set(id, once({c, step: step / 60, dec: Math.min(6, Math.max(2, ...places))}));
  }
  return stored.get(id);
}
export async function reuse(id) {                    /* a price file the server already has, without uploading it again */
  const known = setup.datasets.find(d => d.id === id);
  if (!known) return note('That price file is not stored any more. Load it again.', true);
  stop.abort();
  note('Loading ' + known.name + ' ...');
  const file = await prices(id, known.step);
  S.file = known.name;
  Object.assign(draft, {file, columns: null});
  $('#map').hidden = $('#which').hidden = true;
  $('#fileinfo').hidden = false;
  $('#fileinfo').textContent = known.name;
  $('#own').hidden = false;
  named = known.name;
  chooseSymbol(known.symbol);
  keep(known);
  note('Ready: ' + whole(file.c.length) + ' candles, ' + file.step + ' min bars.');
}

/* ---------- strategy ---------- */
const chosen = () => setup.strategies.find(s => s.file === $('#strategy').value);
const asked = s => s.file.endsWith('.py') ? {file: s.file} : {text: $('#yaml').value};

function choose() {
  const s = chosen(), python = s?.file.endsWith('.py'), changed = s && edits[s.file] !== undefined && edits[s.file] !== s.text;
  $('#yaml').hidden = !s || s.text === undefined;
  if (s) $('#yaml').value = edits[s.file] ?? s.text ?? '';
  $('#yaml').readOnly = !!python;
  $('#about').innerHTML = !s ? 'There are no strategies. Put a YAML or Python file into the folder "strategies", then reload this page.'
    : python ? html`Runs from strategies/${s.file}. Change the file, then reload this page.`
      : changed ? html`Changed here only. The file in strategies/ stays as it is. <button class="link" id="undo">Undo my changes</button>`
        : 'You can change the text. The file in strategies/ stays as it is.';
  check();
}
async function check() {                             /* true when the strategy can run; says what is wrong, or how long it takes */
  const s = chosen(), mine = ++asks;
  $('#problems').innerHTML = $('#plan').textContent = '';
  if (!s) return false;
  if (s.text === undefined) { problems(new Error(s.error)); return false; }
  try {
    const reply = await api('check', {strategy: asked(s), dataset: data?.id});
    if (mine === asks) $('#plan').textContent = reply.forecasts ? `Asks Kronos up to ${whole(reply.forecasts)} times: ${about(reply.seconds)} the first time, seconds after that.` : '';
    return true;
  } catch (e) {
    if (mine === asks) problems(e);
    return false;
  }
}
function problems(e) {
  const list = e.problems?.length ? e.problems : [{message: e.message}];
  $('#problems').innerHTML = html`<ul class="checks">${list.map(p => html`<li class="no"><b>fix</b><span>${p.line ? html`<button class="link" data-line="${p.line}">${problem(p)}</button>` : problem(p)}</span></li>`)}</ul>`;
}
export const problem = p => [p.line && 'line ' + p.line, p.where].filter(Boolean).join(', ') + (p.line || p.where ? ': ' : '') + p.message;
function selectLine(n) {
  const text = $('#yaml'), from = text.value.split('\n').slice(0, n - 1).join('\n').length + (n > 1);
  text.focus();
  text.setSelectionRange(from, from + (text.value.split('\n')[n - 1] || '').length);
}

/* ---------- everything together ---------- */
const amount = text => num_(/^\s*0/.test(text) ? text : text.replace(/[.,\s](?=\d{3}(\D|$))/g, ''));      /* 10,000 and 10.000 are ten thousand */
const value = name => (['equity', 'commission'].includes(name) ? amount : num_)($('#' + name).value);

/* The inputs of a tool as text: the workspace compares it with what a forecast or a run was made with. */
export const stamp = tool => JSON.stringify([loaded.indexOf(draft.file), ...tool === 'forecaster' ? [$('#days').value]
  : [$('#strategy').value, $('#yaml').value, data?.id, $('#file_spread').checked, $('#kind').value, ...FIELDS.map(value)]]);

/* What the tool in front is to run, or null after pointing at the first thing that is missing. */
export async function ready() {
  const s = chosen();
  FIELDS.forEach(clear);
  $('#refused').textContent = '';
  if (!draft.file) {
    if (!$('#msg').textContent) note('Load a price file first.', true);
    return $(S.rows.length ? '#maps select' : '#file').focus();
  }
  if (tool === 'forecaster') {
    if (draft.file.step > FSTEP) return note('Your data has ' + draft.file.step + '-minute bars. The forecast needs ' + FSTEP + '-minute or finer data.', true);
    draft.file.title ??= ($('#symbol').value || S.file) + ' ' + lbl(draft.file.step);
    return {};
  }
  if (!s) return $('#strategy').focus();
  if (!$('#which').hidden && !$('#symbol').value) return fault('symbol', 'Choose the instrument. It sets the pip size and the usual costs.');
  await sending;
  if (!data) return ($('#stored-as button') || $('#symbol')).focus();
  const mine = data;
  for (const name of FIELDS) if (!Number.isFinite(value(name))) return fault(name, 'Write a number, for example ' + ($('#' + name).defaultValue || num(setup.instruments[data.symbol]?.[name] ?? 1, 1)) + '.');
  if (!await check()) return ($('#problems button') || $('#yaml:not([hidden])') || $('#strategy')).focus();
  if (mine !== data) return ready();                 /* another price file came in while the strategy was checked */
  const take = names => Object.fromEntries(names.map(name => [name, value(name)]));
  return {
    title: draft.file.title + ', ' + s.name,
    body: {
      kind: 'study', dataset: data.id, strategy: asked(s), equity: value('equity'),
      costs: {...setup.instruments[data.symbol], ...take(FIELDS.slice(0, 5)), file_spread: !$('#own').hidden && $('#file_spread').checked},
      sizing: {kind: $('#kind').value, max_leverage: value('max_leverage'), ...$('#kind').value === 'volatility' && {vol_target: value('vol_target') / 100}},
    },
  };
}

/* Fills the page with the inputs of an earlier run. */
export async function adopt(run) {
  const {spec} = run, s = ['file', 'name'].map(key => setup.strategies.find(x => x[key] === spec.strategy[key])).find(Boolean) || setup.strategies.find(x => !x.file.endsWith('.py'));
  if (s && !s.file.endsWith('.py')) edits[s.file] = spec.strategy.text;
  $('#strategy').value = s?.file || '';
  choose();
  await reuse(spec.dataset);
  fill({...spec.costs, equity: spec.equity, max_leverage: spec.sizing.max_leverage, vol_target: +(spec.sizing.vol_target * 100).toFixed(4)});
  $('#kind').value = spec.sizing.kind;
  $('#steady').hidden = spec.sizing.kind !== 'volatility';
}

/* What the Settings keep in this browser. Storage may be switched off or hold anything. */
export function kept() {
  try { return Object(JSON.parse(localStorage.getItem('fx_settings'))); } catch { return {}; }
}
export function defaults({equity, max_leverage, kind}) {
  for (const [name, text] of Object.entries({equity, max_leverage})) if (typeof text === 'string' && amount(text) > 0) { $('#' + name).value = text; clear(name); }
  if (kind !== 'risk' && kind !== 'volatility') return;
  $('#kind').value = kind;
  $('#steady').hidden = kind !== 'volatility';
}

export async function start() {
  try { setup = await api('setup'); $('#offline').hidden = true; } catch (e) {
    $('#offline').hidden = false;
    $('#offline').dataset.for = e.offline ? '' : 'backtester';
    $('#offline').innerHTML = html`${e.offline ? OFFLINE : 'The backtester is not available: ' + e.message} <button class="link" id="again">Try again</button>`;
    $('#again').onclick = start;
    choose();
    $('#about').textContent = '';                    /* nobody knows yet whether there are strategies */
    return;
  }
  const before = $('#strategy').value || setup.strategies.find(s => !s.error)?.file || '';
  $('#strategy').innerHTML = html`${setup.strategies.map(s => html`<option value="${s.file}">${s.name || s.file}${s.error ? ' (has an error)' : s.file.endsWith('.py') ? ' (Python)' : ''}</option>`)}`;
  $('#strategy').value = before;
  $('#symbol').innerHTML = html`<option value="">Choose</option>${Object.keys(setup.instruments).map(s => html`<option>${s}</option>`)}`;
  fill(Object.values(setup.instruments)[0] || {});
  defaults(kept());
  listStored();
  choose();
  if (draft.file) store();
  else if (setup.datasets.some(d => d.id === remembered('fx_data'))) await reuse(remembered('fx_data')).catch(refuse);     /* after a reload */
  return setup;
}

addEventListener('bars', store);
$('#symbol').onchange = e => { chooseSymbol(e.target.value); store(); };
$('#stored').onchange = e => e.target.value && reuse(e.target.value).catch(refuse);
$('#stored-as').onclick = e => {
  const answer = e.target.dataset.answer;
  if (!answer) return;
  if ($('#stored-as').dataset.field === 'clock') clock = answer; else $('#spread_unit').value = answer;
  store();
};
$('#strategy').onchange = choose;
$('#yaml').oninput = () => {
  edits[chosen().file] = $('#yaml').value;
  clearTimeout(choose.later);
  choose.later = setTimeout(check, 500);
};
$('#yaml').onchange = choose;
$('#about').onclick = e => { if (e.target.id === 'undo') { delete edits[chosen().file]; choose(); $('#yaml').focus(); } };
$('#problems').onclick = e => e.target.dataset.line && selectLine(+e.target.dataset.line);
$('#kind').onchange = e => { $('#steady').hidden = e.target.value !== 'volatility'; };
FIELDS.forEach(name => { $('#' + name).oninput = () => clear(name); });
