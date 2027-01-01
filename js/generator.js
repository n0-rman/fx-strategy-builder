/* GENERATOR: looks for strategies. A search puts candidates together from building blocks; a workflow sends them, or what is
   collected, through stages that each let some of them pass. The form is drawn from `wish`: a control names its place in it
   with data-at. */
import {api, html, lbl, period, remember, remembered, scrollBoxes, table, whole} from './common.js';
import {STATS, only} from './collection.js';
import {amount, current, files, given, problem, using} from './inputs.js';
import {cancel, finish, job} from './jobs.js';

const WAYS = {
  search: ['Search', 'Puts strategies together from building blocks at random and keeps those that meet your limits.'],
  workflow: ['Workflow', 'Sends strategies through stages, one after the other. Each stage lets some of them pass.']};
const STAGES = {                                     /* what a stage is called and does, and how a new one begins */
  validate: ['Limits', 'Lets through what meets these limits.',
    {limits: [{part: 'check', name: 'total_r', end: 'least', value: 0}]}],
  tune: ['Optimizer', 'Gives each the settings that did best on the older prices. One that loses with all of them is out.', {}],
  walk: ['Test windows', 'Trades window after window, each with settings chosen before it.', {least: 0}],
  noise: ['Stress', 'Trades slightly changed versions of the market.',
    {changes: {prices: true, spread: true, params: true}, times: 50, least: .8}],
  markets: ['Markets', 'Trades the same settings on other price files.', {datasets: [], least: .5}]};
const CHANGES = {
  prices: 'Every move a little larger or smaller', spread: 'A spread up to twice as wide', slippage: 'More slippage',
  params: 'Settings up to 10% away', start: 'A later start', skip_entries: 'One entry in ten missed',
  skip_exits: 'One exit signal in ten missed', close_early: 'One trade in ten closed early'};
const PARTS = {train: 'older prices', check: 'newer prices'}, ENDS = {least: 'at least', most: 'at most'};
const FIGURES = Object.fromEntries(Object.entries(STATS).map(([name, [label, , unit]]) =>
  [name, unit ? `${label}, ${unit}` : label]));
const MEANS = {                                      /* the sign of a figure and what it says */
  trades: ['M4 8h15M15 4l4 4-4 4M20 16H5M9 12l-4 4 4 4',
    'How many trades it made. With only a few, a good result may be luck.'],
  win_rate: ['M12 3a9 9 0 1 0 0 18a9 9 0 1 0 0-18M8 12l3 3 5-6',
    'How many of 100 trades made money. Says nothing about how much.'],
  expectancy_r: ['M5 20v-5M10 20V8M15 20v-7M20 20V5M2 11h20',
    'What one trade brings on average. 1 R is the amount risked on it.'],
  profit_factor: ['M5 20V4h5v16M14 20v-7h5v7M2 20h20',
    'All wins divided by all losses. Above 1 it made money, below 1 it lost.'],
  total_r: ['M18 8V5H6l7 7-7 7h12v-3', 'All wins and losses added up. 1 R is the amount risked on a trade.'],
  money: ['M3 6h18v12H3zM12 9a3 3 0 1 0 0 6a3 3 0 1 0 0-6', 'What was earned or lost, in the money of the account.'],
  growth: ['M3 18l6-6 4 4 8-10M15 6h6v6', 'How much larger the account was at the end than at the start.'],
  max_drawdown: ['M3 6l6 6 4-4 8 10M15 18h6v-6', 'The largest fall of the account from a high point. Smaller is safer.'],
  sharpe: ['M2 12h20M3 12c3-10 6-10 9 0s6 10 9 0', 'Profit compared with the ups and downs on the way. Higher is steadier.'],
  per_year: ['M4 6h16v14H4zM4 10h16M8 3v5M16 3v5', 'How often it trades in a year.'],
  smooth: ['M4 4v16h16M7 17L19 6', 'How evenly the account grew: near 1 is steady, near 0 is jumpy.']};
const READ = {number: num_, whole: amount, share: text => num_(text) / 100, text: text => text};

const body = $('[data-view=generator] .body');
body.innerHTML = html`<div class="grid cols"><form class="pane stack" id="g-form" novalidate></form>
  <section class="pane" id="g-out" aria-label="Result"><p class="mut">What a search or a workflow finds appears
  here.</p></section></div>`;
const form = $('#g-form'), out = $('#g-out');
let setup = null, wish = null, busy = false;
          /* what is built in, what the form holds, and whether a start is on its way */

/* ---------- between the form and the server ---------- */
const at = path => path.split('.').filter(Boolean).reduce((o, key) => o[key], wish);
function put(path, value) { const keys = path.split('.'), last = keys.pop(); at(keys.join('.'))[last] = value; }
const tidy = v => +(v * 100).toFixed(4), percent = name => STATS[name][2] === '%';
const limitsOf = criteria => Object.entries(criteria).flatMap(([part, wanted]) => Object.entries(wanted).flatMap(([name, ends]) =>
  Object.entries(ends).map(([end, value]) => ({part, name, end, value: percent(name) ? tidy(value) : value}))));
function criteriaOf(limits) {                        /* of two limits for the same thing the stricter one counts */
  const criteria = {train: {}, check: {}};
  for (const {part, name, end, value} of limits) {
    const ends = criteria[part][name] ??= {}, x = percent(name) ? value / 100 : value;
    ends[end] = ends[end] === undefined ? x : Math[end === 'least' ? 'max' : 'min'](ends[end], x);
  }
  return criteria;
}
function use(template) {                             /* its lines about an open trade become text in fields */
  const {manage, ...rest} = structuredClone(template);
  const lines = setup.manage.map(({key}) => [key, [manage[key] ?? ''].flat().join(', ')]);
  Object.assign(wish.search, {template: rest, manage: Object.fromEntries(lines)});
}
function design(name) {
  const {search, stages, input, keep, rank} = structuredClone(setup.designs.find(d => d.name === name));
  const editable = ({criteria, ...s}) => criteria ? {...s, limits: limitsOf(criteria)} : s;
  Object.assign(wish, {design: name, input, keep, rank, stages: stages.map(editable)});
  if (!search) return;
  const {template, criteria, ...rest} = search;
  wish.search = {...rest, limits: limitsOf(criteria)};
  wish.start = setup.templates.find(t => JSON.stringify(t.template) === JSON.stringify(template))?.name;
  use(template);
}
function written(key, text) {                        /* a line about an open trade as the server wants it */
  const {kind} = setup.manage.find(k => k.key === key);
  if (kind === 'hours') return text.split(/\D+/).filter(Boolean).map(Number);
  return kind === 'number' ? num_(text) : kind === 'whole' ? amount(text) : text.trim();
}
function hunt({template, manage, limits, ...rest}) {
  const lines = Object.entries(manage).filter(([, text]) => text.trim()).map(([key, text]) => [key, written(key, text)]);
  return {...rest, criteria: criteriaOf(limits), template: {...template, manage: Object.fromEntries(lines)}};
}
function asked() {
  const {way, input, keep, rank, search} = wish;
  if (way === 'search') return hunt(search);
  const stages = wish.stages.map(({limits, ...s}) => limits ? {...s, criteria: criteriaOf(limits)} : s);
  return {input, keep, rank, stages, ...input === 'search' && {search: hunt(search)}};
}

/* ---------- the form ---------- */
const input = (path, kind, more) => html`<input class="n ${kind === 'text' ? 'l' : ''}" id="g-${path}" data-at="${path}"
  data-kind="${kind}" value="${kind === 'share' ? tidy(at(path)) : at(path)}" autocomplete="off" ${more}>`;
const field = (path, label, kind) => html`<div class="field"><label for="g-${path}">${label}</label>${input(path, kind)}</div>`;
const options = (choices, value) => Object.entries(choices).map(([key, text]) =>
  html`<option value="${key}" ${key === String(value) && 'selected'}>${text}</option>`);
const pick = (path, label, choices) => html`<div class="field"><label for="g-${path}">${label}</label>
  <select id="g-${path}" data-at="${path}" data-kind="text">${options(choices, at(path))}</select></div>`;
const named = list => Object.fromEntries(list.map(x => [x.name, x.name]));
const box = (attributes, on, text, small) => html`<label class="chk"><input type="checkbox" ${attributes} ${on && 'checked'}>
  <span>${text}${small && html`<small>${small}</small>`}</span></label>`;

const part = (path, key, label, choices) =>
  html`<select data-at="${path}.${key}" data-kind="text" aria-label="${label}">${options(choices, at(path)[key])}</select>`;
const limit = (path, i) => html`<div class="limit" role="group" aria-label="Limit ${i + 1}">
  <svg viewBox="0 0 24 24" aria-hidden="true"><path d="${MEANS[at(path).name][0]}"/></svg>
  ${part(path, 'name', 'Figure', FIGURES)}
  <p class="small mut">${MEANS[at(path).name][1]}</p>
  ${part(path, 'end', 'At least or at most', ENDS)}${input(path + '.value', 'number', html`aria-label="Limit"`)}
  ${part(path, 'part', 'Prices', PARTS)}
  <button type="button" class="link" data-cut="${path}" aria-label="Remove limit ${i + 1}">Remove</button></div>`;
const limits = path => html`<div data-limits="${path}">${at(path).map((_, i) => limit(`${path}.${i}`, i))}
  <button type="button" class="link" data-limit="${path}">Add a limit</button></div>`;

function blocks(role, key) {
  const list = setup.blocks.filter(b => b.role === role), chosen = wish.search.template[key];
  const every = (what, text) => html`<button type="button" class="link" data-${what}="${key}">${text}</button>`;
  return html`<p class="row">${every('all', 'Tick all')}${every('none', 'Tick none')}</p>
    ${[...new Set(list.map(b => b.group))].map(group => html`<fieldset>
      <legend>${group[0].toUpperCase() + group.slice(1)}</legend>
      ${list.filter(b => b.group === group).map(b =>
        box(html`data-block="${key}" value="${b.name}"`, chosen.includes(b.name), b.name, b.says))}</fieldset>`)}`;
}
function managing({key, says, kind, default: usual, choices}) {
  const path = 'search.manage.' + key, example = kind !== 'choice' && ` For example ${[usual].flat().join(', ')}.`;
  const offered = choices && {'': 'not used', ...Object.fromEntries(choices.map(c => [c, c]))};
  return html`<div class="field">
    <label for="g-${path}"><span>${key.replaceAll('_', ' ')}<small>${says}${example}</small></span></label>
    ${choices ? html`<select id="g-${path}" data-at="${path}" data-kind="text">${options(offered, at(path))}</select>`
      : input(path, 'text', html`placeholder="not used"`)}</div>`;
}
const searching = () => html`<div>${pick('start', 'Template', named(setup.templates))}</div>
  <p class="small mut">${setup.templates.find(t => t.name === wish.start)?.says}</p>
  <div>${field('search.minutes', 'Minutes, at most', 'number')}${field('search.keep', 'Keep, at most', 'whole')}</div>
  <div><h3>Limits</h3>
    <p class="small mut">A limit on the newer prices uses them up: they then cannot confirm
    anything.</p>${limits('search.limits')}</div>
  <div><h3>Building blocks</h3>
    <details><summary>Entries</summary>${blocks('entry', 'entry')}</details>
    <details><summary>Filters</summary>
      ${pick('search.template.max_filters', 'Filters in one strategy, at most', {0: 0, 1: 1, 2: 2, 3: 3})}
      ${blocks('filter', 'filters')}</details>
    <details><summary>Stop, target and sides</summary>
      ${pick('search.template.sides', 'Sides', {both: 'Long and short', long: 'Long only', short: 'Short only'})}
      ${field('search.template.stops.low', 'Stop from, times ATR', 'number')}
      ${field('search.template.stops.high', 'Stop to, times ATR', 'number')}
      ${field('search.template.targets.low', 'Target from, times the stop', 'number')}
      ${field('search.template.targets.high', 'Target to, times the stop', 'number')}</details>
    <details><summary>While a trade is open</summary>${setup.manage.map(managing)}</details>
    <details><summary>Tries and seed</summary>
      ${field('search.tries', 'Candidates, at most', 'whole')}${field('search.seed', 'Seed', 'whole')}
      <p class="small mut">The same seed tries the same candidates in the same order.</p></details></div>`;

const share = path => field(path + '.least', 'At least so many make money, %', 'share');
const SETTINGS = {                                   /* the fields of a stage, by its kind */
  validate: path => limits(path + '.limits'),
  tune: () => '',
  walk: path => field(path + '.least', 'More than this average per trade, R', 'number'),
  noise: (path, s) => html`${Object.entries(CHANGES).map(([key, text]) =>
    box(html`data-at="${path}.changes.${key}"`, s.changes[key], text))}
    ${field(path + '.times', 'Versions of the market', 'whole')}${share(path)}`,
  markets: (path, s) => {
    const others = files().filter(d => d.id !== current());
    return html`${others.map(d => box(html`data-file="${path}" value="${d.id}"`, s.datasets.includes(d.id),
      `${d.symbol} ${lbl(d.step / 60)}`, period(d.first, d.last)))}
      ${!others.length && html`<p>No other price file is stored.
        <a href="#/backtester/inputs">Load one in the inputs of the Backtester</a>.</p>`}${share(path)}`;
  }};
function stage(s, i) {
  const path = `stages.${i}`, [name, says] = STAGES[s.kind], last = wish.stages.length - 1;
  const act = (what, label, off) => html`<button type="button" class="link" data-${what}="${path}"
    aria-label="${label}, stage ${i + 1}" ${off && 'disabled'}>${label}</button>`;
  return html`<li><div class="row"><h3>${i + 1}. ${name}</h3>
    <span class="row small end">${act('up', 'Up', !i)}${act('down', 'Down', i === last)}${act('cut', 'Remove',
    !last)}</span></div>
    <p class="small mut">${says}</p>${SETTINGS[s.kind](path, s)}</li>`;
}
const working = () => html`<div>${pick('design', 'Begin with', named(setup.designs))}</div>
  <p class="small mut">${setup.designs.find(d => d.name === wish.design).says}</p>
  <div>${pick('input', 'What goes in', {search: 'A new search', collection: 'The collection, this pair and bar size'})}</div>`;
const stages = () => html`<h2>Stages</h2><ol class="stages">${wish.stages.map(stage)}</ol>
  <div class="seg small" role="group" aria-label="Add a stage"><span>Add</span>
    ${Object.entries(STAGES).map(([kind, [name]]) => html`<button type="button" data-add="${kind}">${name}</button>`)}</div>
  <div>${field('keep', 'Keep at the end, at most', 'whole')}${pick('rank', 'The best by, on the older prices', FIGURES)}</div>`;

function fill() {                                    /* the whole form; details that were open are closed again */
  form.innerHTML = html`<div class="seg" role="group" aria-label="Search or workflow">
      ${Object.entries(WAYS).map(([way, [name]]) => html`<button type="button" data-way="${way}">${name}</button>`)}</div>
    <p id="g-way"></p><div id="g-uses">${using()}</div>
    <div id="g-part-design" class="stack">${working()}</div>
    <div id="g-part-search" class="stack">${searching()}</div>
    <div id="g-part-stages" class="stack">${stages()}</div>
    <div id="g-said" class="bad" role="alert"></div><div class="row"><button class="btn" id="g-go"></button></div>`;
  arrange();
}
function arrange() {                                 /* what belongs to the chosen way, and whether it can start */
  const flow = wish.way === 'workflow';
  $$('#g-form [data-way]').forEach(b => { b.ariaPressed = b.dataset.way === wish.way; });
  $('#g-way').textContent = WAYS[wish.way][1];
  $('#g-part-design').hidden = $('#g-part-stages').hidden = !flow;
  $('#g-part-search').hidden = flow && wish.input !== 'search';
  $('#g-go').textContent = flow ? 'Start the workflow' : 'Start the search';
  $('#g-go').disabled = busy || job?.who === 'generator';
}
function redraw(...focus) { $('#g-part-stages').innerHTML = stages(); focus.map($).find(Boolean)?.focus(); }
async function draw() {
  if (!setup) {
    form.innerHTML = '<p class="mut" role="status">Reading the building blocks ...</p>';
    try {
      const found = await api('setup');
      if (setup) return;
      setup = found;
    } catch (e) {
      form.innerHTML = html`<p class="bad" role="alert">${e.message}</p>
        <p><button type="button" class="link" data-again>Try again</button></p>`;
      return;
    }
    wish = {way: 'search'};
    design(setup.designs.find(d => d.search).name);
    fill();
    if (remembered('fx_lab') && !job) look(remembered('fx_lab'));
  } else { $('#g-uses').innerHTML = using(); redraw(); arrange(); }
}

/* ---------- a job and what came out ---------- */
const reasons = e => html`<p>${e.error || e.message}</p>${e.problems?.length > 0 && html`<ul class="checks">
  ${e.problems.map(p => html`<li class="no"><b>fix</b><span>${problem(p)}</span></li>`)}</ul>`}`;
function ended(word, text) { out.innerHTML = html`<div class="stack"><h2 class="word" tabindex="-1">${word}</h2>${text}</div>`; }
async function follow(id, kind, focus) {
  const heading = html`<h2 class="word" tabindex="-1">${kind === 'search' ? 'Searching' : 'Workflow running'}</h2>
    <div class="small mut">You can go on in the other tools. If you cancel, what it has found by then is kept.</div>`;
  const over = finish(id, 'generator', out, heading);
  if (setup) arrange();
  if (focus) out.querySelector('h2').focus();
  const reply = await over, here = out.contains(document.activeElement);
  if (setup) arrange();
  if (reply.run) {
    remember('fx_lab', reply.run);
    if (await look(reply.run, reply.state === 'cancelled')) dispatchEvent(new Event('collection'));
  } else if (reply.state === 'cancelled') ended('Cancelled', html`<p>Nothing was kept.</p>`);
  else ended('It stopped', reasons(reply));
  if (here) out.querySelector('h2').focus();
}
function searched(run) {
  const refused = Object.entries(run.refused).sort((a, b) => b[1] - a[1]).map(([why, times]) => [why, whole(times)]);
  return html`${table(html`<b>What happened to the candidates</b>`, [],
      [['Tried', whole(run.tried)], ['Met the limits', whole(run.passed)], ['Kept', whole(run.kept.length)]])}
    ${refused.length > 0 && table(html`<b>Why the others are out</b>The first reason of each.`, ['Reason', 'Candidates'],
    refused)}
    ${table(html`<b>The prices it used</b>`, [],
      [['Older', period(...run.stretches.train)], ['Newer', period(...run.stretches.check)]])}`;
}
function passed(run) {
  const rows = run.stages.map(s => s.kind === 'search' ? ['Search', whole(s.in), whole(s.out), 'What luck gives stands above.']
    : [STAGES[s.kind][0], whole(s.in), whole(s.out), s.note]);
  return html`${table(html`<b>Stage by stage</b>How many went in and came out.`, ['Stage', 'In', 'Out', 'Why'], rows,
      {left: [3], cls: 'reasons'})}
    ${run.tried > 0 && html`<p class="small">${whole(run.tried)} candidates and settings were tried.</p>`}`;
}
async function look(id, stopped) {                   /* shows a result and says how many it kept */
  let run;
  try { run = await api('runs/' + id); } catch (e) { return ended('This result cannot be shown', reasons(e)); }
  if (job?.who === 'generator') return;
  const n = run.kept.length, flow = run.kind === 'workflow', luck = flow ? run.stages.find(s => s.kind === 'search')?.note :
    run.luck;
  ended(n ? `${whole(n)} kept` : 'Nothing kept', html`
    ${stopped && html`<p><b>Cancelled.</b> This is what it had found by then.</p>`}
    ${luck && html`<p class="notice">${luck}</p>`}
    ${n > 0 && html`<p>${flow && 'What passed was chosen with these prices, so it is not proven. '}Open one in the Backtester to
    test it.</p>
      <div class="row"><button class="btn" data-kept>Show them in the collection</button></div>`}
    ${flow ? passed(run) : searched(run)}
    <p class="small mut">${run.data.symbol} ${lbl(run.spec.step / 60)}, ${WAYS[run.kind][0].toLowerCase()} of ${run.created}.
      Every try counts against later backtests on these dates.</p>`);
  out.querySelector('[data-kept]')?.addEventListener('click', () => only(run.kept));
  scrollBoxes();
  return n;
}

/* ---------- controls ---------- */
function wrong(el, text) {
  const inside = el.closest('details');
  if (inside) inside.open = true;
  el.ariaInvalid = 'true';
  $('#g-said').textContent = text;
  el.focus();
}
form.onsubmit = async e => {
  e.preventDefault();
  if (busy) return;
  $('#g-said').textContent = '';
  const shown = selector => [...form.querySelectorAll(selector)].filter(el => !el.closest('[hidden]'));
  const strange = el => el.value.trim() && Number.isNaN(written(el.dataset.at.slice('search.manage.'.length), el.value));
  const odd = shown('input[data-kind]:not([data-kind=text])').find(el => !Number.isFinite(READ[el.dataset.kind](el.value)))
    || shown('input[data-at^="search.manage."]').find(strange);
  if (odd) return wrong(odd, 'Write a number in the marked field.');
  if (wish.way === 'workflow' && wish.stages.some(s => s.datasets?.length === 0)) {
    $('#g-said').textContent = 'Tick at least one price file in the stage Markets, or remove the stage.';
    return;
  }
  busy = true;
  arrange();
  try {
    const {id} = await api('jobs', {...await given(), ...asked(), kind: wish.way});
    follow(id, wish.way, true);
  } catch (error) { $('#g-said').innerHTML = reasons(error); } finally { busy = false; arrange(); }
};
form.oninput = ({target: el}) => {
  const {at: path, kind, block, file} = el.dataset;
  el.removeAttribute('aria-invalid');
  if (block) wish.search.template[block] = $$(`#g-form [data-block=${block}]:checked`).map(b => b.value);
  if (file) at(file).datasets = $$(`#g-form [data-file="${file}"]:checked`).map(b => b.value);
  if (!path) return;
  put(path, el.type === 'checkbox' ? el.checked : path.endsWith('max_filters') ? +el.value : READ[kind](el.value));
  if (el.matches('.limit [data-at$=".name"]')) {
    const row = el.closest('.limit'), [sign, says] = MEANS[el.value];
    row.querySelector('path').setAttribute('d', sign);
    row.querySelector('p').textContent = says;
  }
  if (path === 'start') {
    use(setup.templates.find(t => t.name === el.value).template);
    $('#g-part-search').innerHTML = searching();
  }
  if (path === 'design') { design(el.value); fill(); }
  if (path === 'start' || path === 'design') $(`#g-${path}`).focus();
  if (path === 'input') arrange();
};
form.onclick = ({target}) => {
  const d = target.closest('button')?.dataset || {}, list = wish?.stages;
  if (d.again !== undefined) draw();
  if (d.way) { wish.way = d.way; arrange(); }
  for (const [key, on] of [[d.all, true], [d.none, false]]) if (key) {
    $$(`#g-form [data-block=${key}]`).forEach(b => { b.checked = on; });
    wish.search.template[key] = on ? $$(`#g-form [data-block=${key}]`).map(b => b.value) : [];
  }
  const again = path => { $(`[data-limits="${path}"]`).outerHTML = limits(path); };
  if (d.limit) {
    at(d.limit).push({part: 'train', name: 'profit_factor', end: 'least', value: 1.1});
    again(d.limit);
    $$(`[data-limits="${d.limit}"] .limit [data-at$=".name"]`).at(-1).focus();
  }
  if (d.add) { list.push({kind: d.add, ...structuredClone(STAGES[d.add][2])}); redraw(`#g-form [data-add=${d.add}]`); }
  if (d.cut) {
    const [, path, i] = /^(.*)\.(\d+)$/.exec(d.cut);
    at(path).splice(i, 1);
    if (path === 'stages') redraw('#g-form [data-add]'); else { again(path); $(`[data-limit="${path}"]`).focus(); }
  }
  const from = +(d.up || d.down)?.split('.')[1], to = from + (d.up ? -1 : 1);
  if (d.up || d.down) {
    [list[from], list[to]] = [list[to], list[from]];
    redraw(...(d.up ? ['up', 'down'] : ['down', 'up']).map(way => `#g-form [data-${way}="stages.${to}"]:enabled`));
  }
};
out.onclick = e => {
  const button = e.target.closest('[data-cancel]');
  if (button) cancel(button, error => { button.textContent = error.message; });
};

const show = () => { if (view === 'generator') draw(); };
addEventListener('view', show);
addEventListener('stored', show);
addEventListener('using', show);
addEventListener('job', ({detail: {id, kind}}) => { if (WAYS[kind]) follow(id, kind); });
show();
