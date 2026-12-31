/* COLLECTION: every strategy that was kept, what it did on the older and the newer prices, and what can be done with it. */
import {api, change, download, fall, html, inR, lbl, num, scrollBoxes, share, signed, table, whole} from './common.js';
import {withName} from './editor.js';
import {given, own, problem, refuse, reuse, using} from './inputs.js';

/* The figures of the lab: what each is called, how it is written, and its unit where a person types it. */
export const STATS = {
  trades: ['Trades', whole], win_rate: ['Win rate', share, '%'], expectancy_r: ['Average per trade', inR, 'R'],
  profit_factor: ['Profit factor', num], total_r: ['Sum of all trades', inR, 'R'], money: ['Profit in money', signed],
  growth: ['Growth of the account', change, '%'], max_drawdown: ['Deepest drawdown', fall, '%'], sharpe: ['Sharpe ratio', num],
  per_year: ['Trades a year', whole], smooth: ['Smoothness, 1 is a straight line', num]};
const SOURCES = {found: 'Found', tuned: 'Tuned', yours: 'Yours', imported: 'Imported'};
export const pair = e => `${e.symbol} ${lbl(e.step / 60)}`;
const strategies = n => `${whole(n)} ${n === 1 ? 'strategy' : 'strategies'}`;
const shown = (part, name, short) => [html`${short}<small>${part === 'train' ? 'older' : 'newer'}</small>`,
  e => name === 'max_drawdown' ? -e[part][name] : e[part][name], STATS[name][1]];
const COLUMNS = [                                    /* heading, what it is sorted by, how that is written */
  ['Name', e => e.name.toLowerCase()], ['Prices', pair], ['Source', e => SOURCES[e.source]],
  ...['train', 'check'].flatMap(part =>
    [shown(part, 'trades', 'Trades'), shown(part, 'expectancy_r', 'Average'), shown(part, 'max_drawdown', 'Drawdown')]),
  ['Weight', e => e.weight, v => v == null ? '' : num(v)]];
const MOST = 100;                                    /* strategies the server imports at once */

const body = $('[data-view=collection] .body');
let list = [], open = null, opened = null;
            /* all entries, the one looked into with its text, and the id of the next one */
let sort = null, filters = {}, some = null;          /* {by: column, down}, {pair, source}, the ids somebody wants to see alone */
let asked = 0, seen = '';                            /* how often the entries were asked for, and what is on the page */
let picked = new Set(), asking = '';                 /* the ids that are ticked; what is about to be removed: "one" or "many" */

/* ---------- for the other tools ---------- */
function narrow(ids, wanted) { [some, filters] = [ids && new Set(ids), wanted]; picked.clear();
  }      /* nothing out of sight stays ticked */
export function only(ids) { narrow(ids, {}); opened = null; go('collection'); }
export function look(id) { narrow(null, {}); opened = id; go('collection'); }
export async function weigh(id, text) {              /* null takes it out of the portfolio */
  const weight = text === null ? null : num_(text);
  if (text !== null && !(weight >= .01 && weight <= 10)) throw new Error('Write a weight from 0.01 to 10, for example 1.');
  await api('collection', {action: 'weigh', id, weight});
}

/* ---------- the page ---------- */
function rows() {
  const left = list.filter(e => (!some || some.has(e.id)) && (!filters.pair || pair(e) === filters.pair)
    && (!filters.source || e.source === filters.source));
  if (!sort) return left;
  const value = COLUMNS[sort.by][1], side = sort.down ? -1 : 1;
  return left.sort((a, b) => {                       /* what is not known stays at the end */
    const [x, y] = [value(a), value(b)];
    return (x == null) - (y == null) || (x < y ? -side : x > y ? side : 0);
  });
}
const choice = (name, label, values, called = v => v) => html`<label>${label}<select data-filter="${name}">
  <option value="">All</option>${values.map(v => html`<option value="${v}" ${filters[name] === v &&
  'selected'}>${called(v)}</option>`)}
  </select></label>`;
const question = (what, yes) => html`<p class="bad">${what} There is no way back.</p>
  <button class="btn" data-yes>${yes}</button><button class="btn ghost" data-keep>Keep</button>`;
const everything = html`<button class="link" data-everything>Show the whole collection</button>`;
const tick = (checked, label, value) =>
  html`<label class="tick"><input type="checkbox" value="${value}" aria-label="${label}" ${checked && 'checked'}></label>`;

function overview() {
  const left = rows(), n = picked.size, pairs = [...new Set(list.map(pair))].sort();
  const sources = Object.keys(SOURCES).filter(s => list.some(e => e.source === s));
  const [first, ...others] = COLUMNS.map(([text], i) => html`<button class="link" data-sort="${i}">${text}</button>`);
  const row = e => Object.assign([
    html`<button class="link" data-open="${e.id}" aria-pressed="${e.id === open?.id}">${e.name}</button>`,
    tick(picked.has(e.id), 'Tick ' + e.name, e.id),
    ...COLUMNS.slice(1).map(([, value, write = v => v]) => write(value(e)))], {cls: e.id === open?.id ? 'on' : ''});
  const caption = `${strategies(left.length)}. Older prices are those a search chooses by. A heading sorts the list.`;
  return html`<div class="pane stack">
    ${some && html`<p>Only what the Generator kept. ${everything}</p>`}
    <div class="filters">${choice('pair', 'Prices', pairs)}${choice('source', 'Source', sources, s => SOURCES[s])}</div>
    ${left.length ? table(caption, [first, tick(left.every(e => picked.has(e.id)), 'Tick all'), ...others], left.map(row),
      {left: [1, 2, 3], cls: 'tall kept'}) : html`<p>Nothing here fits. ${everything}</p>`}
    <div class="row">${asking === 'many' ? question(`Remove ${n} ticked?`, 'Remove them') : html`
      <button class="btn ghost" data-export ${!n && 'disabled'}>Export ticked</button>
      <button class="btn ghost" data-remove="many" ${!n && 'disabled'}>Remove ticked</button>
      <p class="small mut" id="c-count">${n ? `${n} ticked` : 'Tick one or more first.'}</p>`}</div>
    <p id="c-many" role="status"></p></div>`;
}
function one(e) {
  const inside = e.weight !== null;
  const figures = Object.entries(STATS).map(([name, [label, write]]) => [label, write(e.train[name]), write(e.check[name])]);
  return html`<section class="pane stack" aria-labelledby="c-one"><h2 id="c-one" tabindex="-1">${e.name}</h2>
    <p class="small mut">${pair(e)}. ${SOURCES[e.source]}, ${e.created}.</p>
    <div class="row">${asking === 'one' ? question(`Remove this strategy${inside ? ', also from the portfolio' : ''}?`,
    'Remove it') : html`
      <button class="btn" data-use>Open in the Backtester</button><button class="btn ghost"
      data-remove="one">Remove</button>`}</div>
    <p id="c-said" role="status"></p>
    <div class="two">
      <form class="stack" id="c-rename">
        <div class="field"><label for="c-name">Name</label>
          <input class="n l" id="c-name" maxlength="80" autocomplete="off" value="${e.name}"></div>
        <div class="row"><button class="btn ghost">Rename</button></div></form>
      <form class="stack" id="c-weigh">
        <div class="field"><label for="c-weight">Weight in the portfolio</label>
          <input class="n" id="c-weight" inputmode="decimal" autocomplete="off" value="${e.weight ?? 1}"></div>
        <div class="row"><button class="btn ghost">${inside ? 'Change the weight' : 'Add to the portfolio'}</button>
          ${inside && html`<button class="btn ghost" type="button" data-out>Take it out</button>`}</div></form>
    </div>
    <div class="sets">
      <div>${table(html`<b>What it did</b>The newer prices begin on ${e.since}.`, ['', 'Older', 'Newer'], figures,
        {note: 'A strategy that was chosen by the older prices always looks good there. Look at the newer ones.'})}</div>
      <div class="stack"><h3>Its text</h3>
        <textarea readonly rows="16" spellcheck="false" aria-label="Text of the strategy">${e.text}</textarea></div>
    </div></section>`;
}
const bringing = () => html`<section class="pane stack" aria-labelledby="c-in"><h2 id="c-in">Import</h2>
  <p class="small mut">A file that was exported here, or any JSON list of {"name", "text"}.
    Each strategy is tried on the prices in use, then it is added.</p>
  <div id="c-uses">${using()}</div>
  <label class="drop sm">Choose a file<input type="file" id="c-file" class="vh" accept=".json,application/json"></label>
  <p id="c-brought" role="status"></p></section>`;
const NOTHING = html`<div class="pane stack"><p>The collection is empty.</p>
  <p>The <a href="#/generator">Generator</a> puts here what it finds. The <a href="#/backtester/inputs">inputs of the
  Backtester</a>
    have a button that saves a strategy here. Or import a file below.</p></div>`;

const state = (list, open) => JSON.stringify([list, open, filters, some && [...some]]);
function draw(focus) {
  seen = state(list, open);
  const {scrollTop, scrollLeft} = $('.kept') || {};
  body.innerHTML = html`<div class="grid">${list.length ? overview() : NOTHING}${open && one(open)}${bringing()}</div>`;
  if (sort) $(`.kept [data-sort="${sort.by}"]`)?.closest('th').setAttribute('aria-sort', sort.down ? 'descending' : 'ascending');
  if (scrollTop !== undefined && $('.kept')) Object.assign($('.kept'), {scrollTop, scrollLeft});
  scrollBoxes();
  if (focus) $(focus)?.focus({preventScroll: focus !== '#c-one'});
}
async function load(focus) {
  const mine = ++asked;
  if (!body.children.length) body.innerHTML = html`<p class="mut" role="status">Reading the collection ...</p>`;
  try {
    const found = await api('collection'), next = found.some(e => e.id === opened) ? await api('collection/' + opened) : null;
    if (mine !== asked) return;
    if (!focus && state(found, next) === seen) return;         /* a question or a half written name stays */
    [list, open, opened, asking] = [found, next, next?.id, ''];
    picked = new Set(list.map(e => e.id).filter(id => picked.has(id)));
    if (some && !list.some(e => some.has(e.id))) some = null;
    draw(focus);
  } catch (e) {
    if (mine !== asked) return;
    seen = '';
    body.innerHTML = html`<p class="bad" role="alert">${e.message}</p>
      <p><button class="link" data-again>Try again</button></p>`;
  }
}

/* ---------- what can be done ---------- */
function say(where, text, bad) { if ($(where)) Object.assign($(where), {textContent: text, className: bad ? 'bad' : ''}); }
/* Does something, shows the list as it is now, and says how it went, also where only a part was done. */
async function act(work, where, done, focus) {
  let trouble = '';
  try { await work(); } catch (e) { trouble = [e.message, ...(e.problems || []).map(problem)].join(' '); }
  dispatchEvent(new CustomEvent('collection', {detail: 'collection'}));
  await load(focus);
  say(where, trouble || done, trouble);
}
const remove = ids => act(() => api('collection', {action: 'remove', ids}), '#c-many', 'Removed.', '[data-view=collection] h1');

async function save() {
  const out = [];
  try {
    for (const {id} of list.filter(e => picked.has(e.id))) {
      const {name, text} = await api('collection/' + id);
      out.push({name, text});
    }
  } catch (e) { return say('#c-many', e.message, true); }
  download('strategies.json', JSON.stringify(out, null, 2), 'application/json');
  say('#c-many', `${strategies(out.length)} exported.`);
}
async function bring(file) {
  const refused = text => say('#c-brought', text, true), filled = value => typeof value === 'string' && value.trim();
  let found;
  try { found = JSON.parse(await file.text());
    } catch { return refused('This file is not JSON. Choose one that was exported here.'); }
  if (!Array.isArray(found) || !found.length || !found.every(x => filled(x?.name) && filled(x.text)))
    return refused('This file is not a list of strategies that each have a name and a text.');
  const entries = found.map(({name, text}) => ({name, text}));
  say('#c-brought', 'Trying them on the prices ...');
  await act(async () => {
    const terms = await given();
    for (let i = 0; i < entries.length; i += MOST)
      await api('collection', {action: 'import', ...terms, entries: entries.slice(i, i + MOST)});
  }, '#c-brought', 'Imported. What was already here is there once.', '#c-file');
}

body.onclick = async e => {
  const button = e.target.closest('button'), d = button?.dataset || {};
  if (d.again !== undefined) load();
  if (d.everything !== undefined) { narrow(null, {}); draw('[data-filter=pair]'); }
  if (d.sort) { const by = +d.sort; sort = {by, down: sort?.by === by ? !sort.down : by > 2}; draw(`.kept [data-sort="${by}"]`); }
  if (d.open) { opened = d.open; load('#c-one'); }
  if (d.remove) { asking = d.remove; draw('[data-view=collection] [data-keep]'); }
  if (d.keep !== undefined) { const was = asking; asking = ''; draw(`[data-remove=${was}]`); }
  if (d.yes !== undefined) remove(asking === 'one' ? [open.id] : [...picked]);
  if (d.export !== undefined) save();
  if (d.out !== undefined) act(() => weigh(open.id, null), '#c-said', 'It is no longer in the portfolio.', '#c-weight');
  if (d.use !== undefined) {
    const {text, name, dataset} = open;
    own(withName(text, name), name);
    reuse(dataset).catch(refuse);
    go('backtester/inputs');
  }
};
body.onchange = e => {
  const {value, checked, dataset} = e.target;
  if (dataset.filter) { narrow(some, {...filters, [dataset.filter]: value}); return draw(`[data-filter=${dataset.filter}]`); }
  if (e.target.id === 'c-file') { const [file] = e.target.files; e.target.value = ''; return file && bring(file); }
  if (e.target.type !== 'checkbox') return;
  for (const id of value ? [value] : rows().map(e => e.id)) if (checked) picked.add(id); else picked.delete(id);
  asking = '';
  draw(`.kept input[value="${value}"]`);
};
body.onsubmit = e => {
  e.preventDefault();
  const {id} = open;
  if (e.target.id === 'c-rename')
    act(() => api('collection', {action: 'rename', id, name: $('#c-name').value}), '#c-said', 'Renamed.', '#c-name');
  else act(() => weigh(id, $('#c-weight').value), '#c-said', 'It is in the portfolio with this weight.', '#c-weight');
};

const show = () => { if (view === 'collection') load(); };
addEventListener('view', show);
addEventListener('collection', e => { if (e.detail !== 'collection') show(); });
addEventListener('using', () => { if ($('#c-uses')) $('#c-uses').innerHTML = using(); });
show();
