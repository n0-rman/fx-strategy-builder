/* WORKSPACE of both tools. The Forecaster asks for the live forecast and says what it says. The Backtester starts a run, follows it, and shows its
   results in tabs and its trades on the chart. There is one chart for both: paint() gives it the prices and the overlays of the tool in front. */
import './data.js';
import './generator.js';
import './collection.js';
import './portfolio.js';
import './settings.js';
import {api, download, html, lbl, remember, remembered, scrollBoxes, span} from './common.js';
import {bring, overlay, put} from './chart.js';
import {withDefaults} from './editor.js';
import {adopt, files, known, prices, problem, ready, refuse, stamp, start} from './inputs.js';
import {cancel, finish, job} from './jobs.js';
import * as show from './results.js';

const MAX_CONTEXT = 1024;                            /* bars sent to the forecast server, at most */
/* In the order of the questions: what did it do, was it luck, could it be better, how does it go on. */
const TABS = {performance: 'Performance', trades: 'Trades', breakdown: 'Breakdown', robustness: 'Robustness', noise: 'Stress', markets: 'Markets', tune: 'Optimizer', paper: 'Paper trading', runs: 'Runs'};
const LAB = ['noise', 'markets', 'tune'];            /* tabs with a job of their own, named like the kind of the job */
const shows = {};                                    /* the price file each tool shows; a tool that has none yet shows the other one's */
const head = {forecaster: {title: 'No forecast yet', status: ''}, backtester: {title: 'No backtest yet', status: ''}};
let live = null, asked = 0, waiting = false;         /* the forecast on screen; how often one was asked for, and whether one is on its way */
let record = null;                                   /* how good Kronos was on the prices of the forecast, if that was tested */
let run = null, log = [];                            /* the run on screen, the list of all runs */
let inputs = null;                                   /* the inputs the run belongs to; null when the page holds others */
let tab = 'performance', wanted = {}, rows = null;   /* the open tab, the trade filters and the trades they leave */
let chosen = null;                                   /* the trade shown with its levels */
let attempt = null, found = {};                      /* the job of a tab: {kind, run, box}; the last result of each for the run on screen: {last, trouble} */
let preview = null;                                  /* the indicators of a strategy, and the price file they belong to */
let papers = [], turn = Promise.resolve(), heard = 0;     /* what trades on paper or did, the last question about it, and when it was answered */

const calm = matchMedia('(prefers-reduced-motion: reduce)');
function say(who, text, title) {
  head[who].status = text;
  if (title) head[who].title = title;
  if (who === tool) [$('#status').textContent, $('#title').textContent] = [head[who].status, head[who].title];
}

const running = () => job?.who === 'backtester' && !attempt;       /* a backtest is going, and stands where its results will be */

/* ---------- what the tool in front shows ---------- */
function paint(animate) {
  if (!head[tool]) return;                           /* a tool without a chart is in front */
  const file = shows[tool] || shows.forecaster || shows.backtester;
  say(tool, head[tool].status);
  $('#out').hidden = !file;
  $('.ws').classList.toggle('has', !!file);
  $('#print').hidden = !run;
  $('#back').hidden = !file && !run && !job;
  stale();
  if (tool === 'forecaster') said(file);
  const lines = file && preview?.file === file ? preview : null;
  $('#drawn').hidden = !lines;
  $('#drawn').innerHTML = lines ? show.lines(lines, file.dec) : '';
  if (!file || view !== 'workspace') return;
  if (!put(file)) return say(tool, 'The chart did not load. Reload the page.');
  const past = tool === 'backtester' && chosen?.said;            /* what Kronos said at the chosen trade; otherwise the live forecast keeps its place */
  if (tool === 'forecaster') overlay({forecast: live}, animate);
  else overlay({trades: rows, chosen, forecast: past || (file === shows.forecaster ? live : null), quiet: !past, lines});
}
const said = file => { $('#said').innerHTML = live ? show.forecast(live, file.dec, record) : waiting ? '' : html`<p>${hint(file)}</p>`; };
const hint = file => !file ? 'Press "Edit inputs", load prices and run the forecast. It then appears here and in the chart.'
  : file.step > FSTEP ? `It needs bars of ${span(FSTEP)} or finer. These prices have bars of ${span(file.step)}.`
    : 'Choose how far ahead to look. The forecast then appears here and in the chart.';
function stale() {
  const other = run && inputs === null;
  $('#old-forecast').hidden = !live || live.made === stamp('forecaster');
  $('#old-run').hidden = !other && (inputs === null || inputs === stamp('backtester'));
  $('#old-run').innerHTML = other ? 'The inputs page does not hold the settings of this run. <button class="link" data-adopt>Use the inputs of this run</button>'
    : 'The inputs have changed since this run. <button class="link" data-run>Run again</button>';
}
const state = (word, text, more) => html`<h2 class="word">${word}</h2><p>${text}</p>${more}`;
const NOTHING = html`<p>Press "Edit inputs", choose a strategy and run the backtest. Its trades then appear in the chart, its results here.</p>`;
const verdict = content => { $('#verdict').innerHTML = html`<div class="stack">${content}</div>`; };

/* ---------- Forecaster ---------- */
/* POST /api/forecast  {interval_minutes, steps, candles: [{time (unix s), open, high, low, close, volume}, ...]}
   returns             {times: [unix s], low: [], mid: [], high: [], paths: [[]], own: [low, mid, high]}   (10th, 50th and 90th percentile of the
                       simulated closes, widened and around the last price; `own` is what Kronos itself said about the end) */
async function forecast() {
  const file = shows.forecaster, {step, title} = file, mine = ++asked, made = stamp('forecaster'), need = Math.ceil(MAX_CONTEXT * Math.max(FSTEP, step) / Math.max(1, step));
  horizon();
  recall();
  if (step > FSTEP) return;
  waiting = true;
  say('forecaster', 'Working out the forecast ...', title);
  try {
    const ended = (await known(file))?.last ?? Infinity, c = file.c.filter(x => x.time <= ended);      /* without a bar that was still forming when the file was saved */
    if (mine !== asked) return;
    const f = await api('forecast', {interval_minutes: FSTEP, steps: $('#days').value * 1440 / FSTEP, candles: c.slice(-need)});
    if (mine !== asked) return;
    [live, waiting] = [{...f, step: FSTEP, from: {time: c.at(-1).time, value: c.at(-1).close}, made}, false];
    say('forecaster', 'Forecast ready.');
    if (tool === 'forecaster') paint(true);
  } catch (e) {
    if (mine !== asked) return;
    waiting = false;
    say('forecaster', (live ? 'No new forecast: ' : 'No forecast: ') + e.message);
    if (!live) paint();
  }
}
function horizon() {
  $('#horizon').innerHTML = html`${[...$('#days').options].map(o => html`<button data-days="${o.value}" aria-pressed="${o.selected}">${o.text}</button>`)}`;
}

/* The track record: Kronos asked at many moments of the past, on the prices of the forecast. The server remembers it. */
const UNREADY = 'These prices cannot be tested yet. "Edit inputs" says what is missing.';
async function recall() {
  const file = shows.forecaster, data = await known(file);
  const reply = data && file.step <= FSTEP && await api(`datasets/${data.id}/accuracy?step=${FSTEP * 60}`).catch(() => null);
  if (file !== shows.forecaster) return;
  record = reply?.run;
  witness(!data && UNREADY);
  if (tool === 'forecaster') said(file);
}
function witness(trouble) {
  if (job?.who === 'forecaster') return;
  $('#record').hidden = !(shows.forecaster?.step <= FSTEP);
  $('#record').innerHTML = show.record(record, trouble);
  scrollBoxes();
}
async function test() {
  const data = await known(shows.forecaster);
  if (!data) return witness(UNREADY);
  try { await testing((await api('jobs', {kind: 'accuracy', dataset: data.id, step: FSTEP * 60})).id); } catch (e) { witness(e.message); }
}
async function testing(id) {
  $('#record').hidden = false;
  const {state, error} = await finish(id, 'forecaster', $('#record'), show.question);
  if (state === 'done' && shows.forecaster) return recall();
  witness(state === 'cancelled' ? 'Cancelled. The forecasts it had finished are kept, so a new test starts further on.' : error);
}

/* ---------- a job that was started in another window or before a reload ---------- */
async function resume(id) {
  const {kind} = id ? await api('jobs/' + id).catch(() => ({})) : {};
  if (!kind || job) return;
  if (kind === 'accuracy') return testing(id);
  if (LAB.includes(kind)) { await openRun(remembered('fx_run'), true, kind); return run && pursue(kind, id); }
  if (kind !== 'study' && kind !== 'holdout') return dispatchEvent(new CustomEvent('job', {detail: {id, kind}}));      /* of a tool with a view of its own */
  say('backtester', '', 'Run in progress');
  follow(id);
}

/* ---------- runs ---------- */
let busy = false;
async function launch() {
  const mine = tool;
  if (busy) return;
  if (mine === 'backtester' && job) return refuse({message: job.who === mine ? 'A run is still going. Go back to the workspace to wait for it or to cancel it.'
    : `${job.who === 'generator' ? 'The Generator is still at work. Wait for it' : 'The test of Kronos is still going. Wait for it in the Forecaster'}, or cancel it there.`});
  busy = $('#run').ariaBusy = true;
  try {
    const wish = await ready();
    if (!wish) return;
    const id = wish.body && (await api('jobs', wish.body)).id;       /* refused inputs are shown before the page changes */
    if (mine === 'forecaster' && shows.forecaster !== draft.file) { live = record = null; $('#record').hidden = job?.who !== mine; }
    shows[mine] = draft.file;
    if (id) { say(mine, '', wish.title); inputs = stamp(mine); follow(id); }
    if (!id) forecast();
    go(mine + '/workspace');
  } catch (e) {
    refuse(e);
    if (e.status === 409) resume((await api('setup').catch(() => ({}))).job);
  } finally { busy = $('#run').ariaBusy = false; }
}
async function follow(id) {
  [run, rows, chosen, wanted, found] = [null, null, null, {}, {}];
  say('backtester', 'Backtest running ...');
  const over = finish(id, 'backtester', $('#verdict'), html`<h2 class="word">Backtest running</h2>`);
  results();
  caption();
  paint();
  const reply = await over;
  if (reply.state === 'done') return openRun(reply.run);
  say('backtester', '');
  if (reply.state === 'cancelled') verdict(state('Cancelled', 'Nothing was added to the runs. The forecasts Kronos had finished are kept, so a new run starts further on.'));
  else verdict(state('The run stopped', reply.error, reply.problems && html`<ul class="checks">${reply.problems.map(p => html`<li class="no"><b>fix</b><span>${problem(p)}</span></li>`)}</ul>`));
  results();
}
async function openRun(id, old, on = 'performance') {
  let next, file;
  try { next = await api('runs/' + id); } catch (e) {
    if (!run) { verdict(state('This run cannot be shown', e.message)); results(); }
    return say('backtester', run ? e.message : '');
  }
  file = await prices(next.spec.dataset, next.data.step).catch(e => { say('backtester', 'The prices of this run cannot be shown. ' + e.message); return null; });
  [run, chosen, wanted, found, tab] = [next, null, {}, {}, on];
  shows.backtester = file;
  if (file) file.title ??= `${run.data.symbol} ${lbl(file.step)}`;
  rows = shows.backtester && run.trades;             /* without its prices there is nothing to draw the trades on */
  if (old) inputs = null;
  remember('fx_run', id);
  log = await api('runs').catch(() => log);
  say('backtester', old ? head.backtester.status : 'Backtest finished.', show.title(run));
  verdict(show.verdict(run));
  results();
  caption();
  paint();
}

/* ---------- results in tabs ---------- */
function results() {
  const names = Object.keys(TABS).filter(name => run || name === 'runs');
  $('#results').hidden = running() || !run && !log.length;
  if (!names.includes(tab)) tab = names[0];
  $('#results').innerHTML = html`<div class="tabs" role="tablist" aria-label="Results">${names.map(name =>
    html`<button role="tab" id="t-${name}" aria-controls="panel" data-tab="${name}">${TABS[name]}</button>`)}</div><div id="panel" role="tabpanel" class="stack"></div>`;
  open(tab);
}
function open(name) {
  tab = name;
  $$('.tabs button').forEach(b => {
    const on = b.dataset.tab === name;
    b.ariaSelected = on;
    b.tabIndex = on ? 0 : -1;
    if (on) b.parentElement.scrollLeft = b.offsetLeft - (b.parentElement.clientWidth - b.offsetWidth) / 2;     /* on a phone the strip is wider than the screen */
  });
  $('#panel').setAttribute('aria-labelledby', 't-' + name);
  if (LAB.includes(name)) return lab(name);
  $('#panel').innerHTML = {performance: show.performance, trades: show.trades, robustness: show.robustness, breakdown: () => show.breakdown(run, log), paper: () => show.paper(run, papers), runs: () => show.runs(log, run?.id)}[name](run);
  const drawn = name === 'paper' ? papers.find(s => s.run === run.id) : run;
  if ($('#panel .plot')) show.follow($('#panel .plot'), drawn.curve.day, show.saysAccount(drawn));
  if (name === 'trades' && run.trades.length) {
    $$('[data-filter]').forEach(s => { s.value = wanted[s.dataset.filter] || ''; });
    list();
  }
  scrollBoxes();
}
function list() {                                    /* the trades that pass the filters, and their figures */
  const left = show.filtered(run, wanted);
  $('#hunch').hidden = left.length === run.trades.length;
  $('#picked').innerHTML = show.picked(run, left);
  $('#list').innerHTML = show.list(run, left);
  mark();
  scrollBoxes();
}
/* A tab with a job of its own: how far the job is, or what it said last time and the way to start it. */
async function lab(kind) {
  const mine = run, panel = $('#panel');
  if (attempt?.kind === kind && attempt.run === run.id) return panel.replaceChildren(attempt.box);
  if (!found[kind]) {
    panel.innerHTML = '<p class="mut">Looking for the last result ...</p>';
    const reply = run.kind === 'study' ? await api(`runs/${run.id}/latest?kind=${kind}`).then(r => ({last: r.run}), e => ({trouble: e.message})) : {};
    if (mine !== run) return;
    found[kind] ??= reply;
    if (tab !== kind) return;
  }
  const {last, trouble} = found[kind];
  $('#panel').innerHTML = show[kind](run, last, trouble, files());
  if (kind === 'noise' && last) show.follow($('#panel .plot'), last.bands.day, show.saysBand(last));
  scrollBoxes();
}
async function begin(kind, body) {
  const mine = run;
  $('#panel [data-begin]').disabled = true;
  try { await pursue(kind, (await api('jobs', {kind, ...body})).id); } catch (e) {
    if (mine !== run) return;
    found[kind] = {...found[kind], trouble: e.message};
    if (tab === kind) lab(kind);
  }
}
async function pursue(kind, id) {
  const mine = run, box = document.createElement('div');
  attempt = {kind, run: run.id, box};
  const over = finish(id, 'backtester', box, html`<h3>${show.WORKING[kind]}</h3>`);
  if (tab === kind) lab(kind);
  const {state, error} = await over;
  attempt = null;
  if (mine !== run) return;
  if (state === 'done') delete found[kind]; else found[kind] = {...found[kind], trouble: state === 'cancelled' ? 'Cancelled. Nothing was kept.' : error};
  if (tab === kind) await lab(kind);
}
const ticked = name => $$(`#panel [name=${name}]:checked`).map(b => b.value);
const wishes = {                                     /* what each job is asked for, besides its kind */
  tune: () => (({dataset, strategy, costs, sizing, kronos, equity}) => ({dataset, strategy, costs, sizing, kronos, equity}))(run.spec),
  noise: () => ({run: run.id, changes: Object.fromEntries(ticked('change').map(name => [name, true])), times: +$('#times').value}),
  markets: () => ({run: run.id, datasets: ticked('market')}),
};

async function compare() {
  const ids = $$('#log input:checked').map(b => b.value);
  try {
    const reply = await api('compare', {runs: ids});
    $('#compared').innerHTML = show.comparison(reply, log);
    show.follow($('#compared .plot'), reply.day, show.saysCompared(reply));
    scrollBoxes();
    $('#compared .plot').focus();
  } catch (e) { $('#compared').innerHTML = html`<p class="bad" role="alert">${e.message}</p>`; }
}

/* ---------- paper trading: what goes on, and the button that stops it, in sight on every view ---------- */
/* One question at a time, so that an older answer never takes the place of a newer one. */
const ask = body => turn = turn.catch(() => null).then(() => api('paper', body)).then(reply => { [papers, heard] = [reply, Date.now()]; });
function strip(note) {
  const on = papers.filter(s => s.state !== 'stopped'), [text, button] = $('#paper').children;
  $('#paper').hidden = !on.length && !note;
  $('#paper').classList.toggle('loud', on.some(s => ['limit', 'error', 'alert'].includes(s.state)));
  text.innerHTML = note ? html`${note}` : on.length ? show.strip(on) : '';
  button.textContent = on.every(show.idle) ? 'OK' : on.length > 1 ? 'Stop all' : 'Stop';
  if (run && tab === 'paper') open(tab);
}
async function press(action, id) {
  const going = !papers.every(show.idle);
  try {
    await ask({action, run: id});
    strip(going && papers.every(show.idle) ? 'Stopped. Nothing trades on paper any more.' : '');
  } catch (e) { strip(e.message); }
}
const watch = () => ask().then(() => strip(), () => null);
async function openSession(id) {
  if (tool !== 'backtester' || view !== 'workspace') go('backtester/workspace');
  if (running()) return;                             /* a run is going, and the workspace shows how far it is */
  if (run?.id === id) open('paper'); else await openRun(id, true, 'paper');
  $('#results').scrollIntoView();
  $('#panel .word')?.focus({preventScroll: true});
}

/* ---------- one trade: its levels, and what Kronos said at the moment of the decision ---------- */
async function choose(n) {
  if (!rows) return say('backtester', 'The prices of this run cannot be shown, so its trades cannot either.');
  const trade = run.trades.find(t => t.n === n), mine = run, {c} = shows.backtester, step = run.spec.step;
  const close = end => c.findLast(b => b.time < end)?.close;                                      /* of the last bar that was over at that moment */
  chosen = trade;
  caption();
  mark();
  paint();
  bring();
  $('#out').scrollIntoView({block: 'nearest', behavior: calm.matches ? 'auto' : 'smooth'});
  if (!trade.forecast || trade.said) return;
  const f = await api(`runs/${run.id}/forecast/${n}`).catch(() => null), end = f?.times.at(-1) + step;
  if (run !== mine) return;
  Object.assign(trade, f ? {said: {...f, step: step / 60, from: {time: f.signal, value: close(f.signal + step)}}, then: end <= c.at(-1).time + shows.backtester.step * 60 ? close(end) : null} : {forecast: null, lost: true});
  if (chosen !== trade) return;
  caption();
  paint();
}
function caption() {
  $('#trade').innerHTML = !run?.trades.length || !rows ? '' : chosen ? show.trade(run, chosen) : show.hint(run);
}
function step(by) {                                  /* to the next trade of the list, or back from the trade to all of them */
  if (by) return choose(rows.at((rows.indexOf(chosen) + by) % rows.length).n).then(() => $(`#trade [data-go="${by}"]`)?.focus({preventScroll: true}));
  const {n} = chosen;
  chosen = null;
  caption();
  mark(n);
  paint();
  $(`#trades [data-trade="${n}"]`)?.focus({preventScroll: true});
}
function mark(n = chosen?.n) {                       /* one row is the tab stop: the chosen one, else the first */
  const all = $$('#trades tbody tr'), stop = all.find(r => +r.dataset.trade === n) || all[0];
  all.forEach(r => { r.tabIndex = r === stop ? 0 : -1; r.ariaCurrent = chosen && +r.dataset.trade === chosen.n ? 'true' : null; });
}

/* ---------- report ---------- */
const PAGE = 271 * 96 / 25.4;                        /* px: A4 without its margins, and 2 mm to spare */
let name = '';
addEventListener('beforeprint', () => {              /* the largest type with which everything fits on the page */
  if (!run || tool !== 'backtester') return;
  const root = document.documentElement, sheet = $('#report');
  sheet.innerHTML = show.report(run);
  sheet.className = 'measure';
  let size = 11;
  do root.style.fontSize = (size -= .25) + 'px'; while (sheet.offsetHeight > PAGE && size > 5);
  root.style.fontSize = '';
  root.style.setProperty('--print', size + 'px');
  sheet.className = '';
  [name, document.title] = [document.title, show.title(run) + ' ' + run.id];
});
addEventListener('afterprint', () => { if (name) [$('#report').innerHTML, document.title, name] = ['', name, '']; });

/* ---------- controls ---------- */
addEventListener('view', () => { paint(); scrollBoxes(); });
addEventListener('trade', e => choose(e.detail));
addEventListener('lines', ({detail}) => {            /* the indicators of the strategy in the form, over the prices of the inputs */
  preview = {...detail, all: detail.lines, lines: detail.lines.filter(l => l.scale === 'price'), file: draft.file};
  if (shows.backtester !== draft.file) {             /* a run on other prices leaves the screen and stays in the list of runs */
    shows.backtester = draft.file;
    if (run) { [run, rows, chosen, inputs] = [null, null, null, null]; verdict(NOTHING); results(); caption(); }
  }
  if (!run && !running()) say('backtester', '', detail.title);
  go('backtester/workspace');
});
$('#run').onclick = launch;
$('#edit').onclick = () => go(tool + '/inputs');
$('#back').onclick = () => go(tool + '/workspace');
$('#print').onclick = () => print();
$('#horizon').onclick = e => {                       /* another horizon for the prices on the chart */
  if (!e.target.dataset.days) return;
  $('#days').value = e.target.dataset.days;
  shows.forecaster ??= shows.backtester;
  if (shows.forecaster) forecast().then(() => $(`#horizon [data-days="${$('#days').value}"]`).focus({preventScroll: true})); else horizon();
};
$('[data-view=workspace]').addEventListener('click', e => {
  const on = name => e.target.closest(`[data-${name}]`), hit = name => on(name)?.dataset[name];
  if (on('run')) launch();
  if (on('begin')) begin(hit('begin'), wishes[hit('begin')]());
  if (on('use')) adopt(run, withDefaults(run.spec.strategy.text, found.tune.last.top[hit('use')].params)).then(() => { inputs = ''; go('backtester/inputs'); }, e => say('backtester', e.message));
  if (on('csv')) download(show.title(run).replace(/\W+/g, '_') + '_trades.csv', show.csv(show.filtered(run, wanted)), 'text/csv');
  if (on('erase')) { preview = null; paint(); $('#title').focus({preventScroll: true}); }
  if (on('adopt')) adopt(run).then(() => { inputs = stamp('backtester'); go('backtester/inputs'); }, e => say('backtester', e.message));
  if (on('cancel')) cancel(on('cancel'), e => say('backtester', e.message));
  if (on('test')) test();
  if (on('tab')) open(hit('tab'));
  if (on('open')) openRun(hit('open'), true).then(() => { scrollTo(0, 0); $('#title').focus(); });
  if (on('session')) openSession(hit('session'));
  if (on('paper')) { on('paper').disabled = true; press(hit('paper'), run.id).then(() => $('#panel .word')?.focus({preventScroll: true})); }
  if (on('trade')) choose(+hit('trade'));
  if (on('go')) step(+hit('go'));
  if (e.target.id === 'compare') compare();
  if (hit('unlock') === 'ask') {
    $('#unlock').innerHTML = html`<p class="bad">Open the holdout now? There is no way back.</p><div class="row"><button class="btn" data-unlock="yes">Open it</button><button class="btn ghost" data-unlock="no">Keep it locked</button></div>`;
    $('#unlock [data-unlock=no]').focus();
  }
  if (hit('unlock') === 'no') { open('robustness'); $('[data-unlock]').focus(); }
  if (hit('unlock') === 'yes') api('jobs', {kind: 'holdout', run: run.id}).then(reply => follow(reply.id), e => { $('#unlock').innerHTML = html`<p class="bad" role="alert">${e.message}</p>`; });
});
$('#paper').onclick = async e => {
  const button = e.target.closest('button'), id = button?.dataset.session;
  if (id) openSession(id);
  if (!button || id) return;
  if (papers.some(s => s.state !== 'stopped')) { button.textContent = 'Stopping ...'; await press('stop'); } else strip();
  if ($('#paper').hidden) $(`[data-view=${view}] h1`).focus({preventScroll: true});
};
addEventListener('stored', watch);
document.addEventListener('visibilitychange', () => { if (!document.hidden && Date.now() - heard > 3_600_000) watch(); });      /* by now the last price is older */
new ResizeObserver(() => document.documentElement.style.setProperty('--strip', $('#paper').offsetHeight + 'px')).observe($('#paper'));      /* "Run" stays above it */
$('[data-view=workspace]').addEventListener('change', e => {
  if (e.target.dataset.filter) { wanted[e.target.dataset.filter] = e.target.value; list(); rows = shows.backtester && show.filtered(run, wanted); caption(); paint(); }
  if (e.target.closest('#log')) { const n = $$('#log input:checked').length; $('#compare').disabled = n < 2 || n > show.STROKES.length; }
});
$('[data-view=workspace]').addEventListener('keydown', e => {
  const row = e.target.closest('#trades tbody tr'), stop = row || e.target.closest('[role=tab]');
  if (e.key === 'Escape' && chosen) return step(0);
  if (row && e.key === 'Enter') return choose(+row.dataset.trade);
  if (!stop) return;
  const [less, more] = row ? ['ArrowUp', 'ArrowDown'] : ['ArrowLeft', 'ArrowRight'];
  const to = {[less]: stop.previousElementSibling, [more]: stop.nextElementSibling, Home: stop.parentElement.firstElementChild, End: stop.parentElement.lastElementChild}[e.key];
  if (!to) return;
  e.preventDefault();
  if (row) { row.tabIndex = -1; to.tabIndex = 0; } else open(to.dataset.tab);
  to.focus();
});
$('[data-view=inputs]').addEventListener('keydown', e => { if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) launch(); });
$('#keys').textContent = /Mac|iP/.test(navigator.platform) ? '⌘ Enter' : 'Ctrl Enter';

verdict(NOTHING);
horizon();
paint();
const setup = await start();
log = await api('runs').catch(() => []);
results();
watch();
if (draft.file && !shows.forecaster) { shows.forecaster = draft.file; say('forecaster', '', draft.file.title); paint(); recall(); }     /* the page was reloaded */
if (setup?.job) resume(setup.job);
else if (log.some(r => r.id === remembered('fx_run'))) openRun(remembered('fx_run'), true);
