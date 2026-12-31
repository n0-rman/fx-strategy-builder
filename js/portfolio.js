/* PORTFOLIO: the strategies of the collection that have a weight, and what they did together. */
import {NONE, api, count, fall, html, num, scrollBoxes, signed, table, whole} from './common.js';
import {STATS, look, pair, weigh} from './collection.js';
import {follow, monthly, plot} from './results.js';

const body = $('[data-view=portfolio] .body');
const START = 10_000;                                /* the account the server begins with */
const FIGURES = [...['growth', 'max_drawdown', 'sharpe', 'smooth'].map(name => [name, ...STATS[name]]),
  ['sortino', 'Sortino ratio', num], ['years', 'Years', v => num(v, 1)], ['days', 'Trading days', whole]];
let asked = 0;

const weights = entries => table(html`<b>What is in it</b>1 is the risk a strategy was tested with.
  Weights are not scaled: two at weight 1 risk twice as much as one.`, ['Strategy', 'Weight', ''], entries.map((e, i) => [
  html`<button class="link" data-look="${e.id}">${i + 1}. ${e.name}</button><small>${pair(e)}</small>`,
  html`<input class="n" data-weight="${e.id}" inputmode="decimal" autocomplete="off" value="${e.weight}"
    aria-label="Weight of ${e.name}">`,
  html`<button class="link" data-out="${e.id}" aria-label="Take out ${e.name}">Take out</button>`]), {cls: 'weights'});

function together({entries, correlation, alike}) {
  if (entries.length < 2) return html`<p>There is only one strategy, so there is nothing to compare.
    A second one that earns on other days would make the account steadier.</p>`;
  const names = entries.map((e, i) => `${i + 1}. ${e.name}`), called = id => names[entries.findIndex(e => e.id === id)];
  const rows = correlation.map((row, i) => [names[i], ...row.map((v, k) => i === k ? '' : signed(v))]);
  return html`${table(html`<b>Do they win and lose together?</b>Correlation of the daily results.
      Near +1.00 is the same bet twice, near 0 spreads the risk.`, ['', ...entries.map((_, i) => i + 1)], rows)}
    ${alike.length ? html`<h3>Too alike</h3>
      <ul class="checks alike">${alike.map(([a, b, c]) => html`<li><b>${signed(c)}</b><span>${called(b)} and
      ${called(a)}</span></li>`)}</ul>
      <p class="small mut">They fall on the same days. Take one out, or give both less weight.</p>`
      : html`<p>No two of them are too alike.</p>`}`;
}
function account({check, since, curve}, says) {
  const newer = check?.days ?? curve.day.filter(d => d >= since).length;
  return html`<h2>Account</h2>
    <p class="small mut">By day, from ${whole(START)}. Below it the drawdown: how far the account is under its highest point so
    far.
      The last ${count(newer, 'day')} did not choose the strategies.</p>
    ${plot('Account of the portfolio by day', curve.day, [
      {cls: 'high', format: whole, lines: [{values: curve.net, stroke: ''}]},
      {cls: 'low', format: v => num(v, 0) + '%', lines: [{values: curve.drawdown.map(v => -Math.abs(v) * 100), stroke: 'fill'}]},
    ], says)}`;
}

async function draw(focus, trouble) {
  const mine = ++asked;
  if (!body.children.length) body.innerHTML = html`<p class="mut" role="status">Adding up the portfolio ...</p>`;
  let p;
  try { p = await api('portfolio'); } catch (e) {
    if (mine === asked) body.innerHTML = html`<p class="bad" role="alert">${e.message}</p>
      <p><button class="link" data-again>Try again</button></p>`;
    return;
  }
  if (mine !== asked) return;
  if (!p.entries.length) {
    body.innerHTML = html`<div class="stack"><p>The portfolio is empty.</p>
      <p>Open a strategy in the <a href="#/collection">Collection</a> and add it with a weight.
        This page then shows what they did together.</p></div>`;
    return;
  }
  const {stats, check, since, curve, months} = p;
  const says = i => html`<span>Account ${whole(curve.net[i])}</span><span>Drawdown ${fall(curve.drawdown[i])}</span>
    <span>These prices ${curve.day[i] < since ? 'chose the strategies' : 'did not choose them'}</span>`;
  const figures = stats && FIGURES.map(([name, label, write]) => [label, write(stats[name]), check ? write(check[name]) : NONE]);
  body.innerHTML = html`<div class="grid"><div class="grid cols">
      <section class="pane stack" aria-label="Strategies and weights">${weights(p.entries)}
        <p id="p-said" class="bad" role="alert">${trouble}</p></section>
      <section class="pane stack" aria-label="Figures"><p class="notice">${p.note}</p>
        ${stats && table(html`<b>What they did together</b>`,
          ['', 'All days', html`Since<small><time>${since}</time></small>`], figures,
          {note: !check && `There are too few days since ${since} to say anything.`})}</section></div>
    ${stats && html`<section class="pane stack" aria-label="Account">${account(p, says)}</section>
      <section class="pane" aria-label="Months">${monthly(months)}</section>
      <section class="pane stack" aria-label="Together">${together(p)}</section>`}</div>`;
  if (stats) follow(body.querySelector('.plot'), curve.day, says);
  scrollBoxes();
  if (focus) (body.querySelector(focus) || $('[data-view=portfolio] h1')).focus({preventScroll: true});
}
async function change(id, text) {
  let trouble = '';
  try { await weigh(id, text); } catch (e) { trouble = e.message; }
  await draw(`[data-weight="${id}"]`, trouble);
}

body.onclick = e => {
  const d = e.target.closest('button')?.dataset || {};
  if (d.again !== undefined) draw();
  if (d.look) look(d.look);
  if (d.out) change(d.out, null);
};
body.onchange = e => change(e.target.dataset.weight, e.target.value);

const show = () => { if (view === 'portfolio') draw(); };
addEventListener('view', show);
addEventListener('collection', show);
show();
