/* Results as HTML: the live forecast, a finished run with its tabs and curves, one trade, paper trading, the printed page. Nothing here asks the server or
   changes anything. */
import {NONE, about, change, count, day, fall, html, inR, lbl, num, period, share, signed, span, table, when, whole} from './common.js';

const mean = list => list.reduce((a, b) => a + b, 0) / list.length;
const middle = list => list.length ? [...list].sort((a, b) => a - b)[list.length >> 1] : null;
export const title = run => `${run.data.symbol} ${lbl(run.spec.step / 60)}, ${run.strategy.name}`;

/* ---------- the live forecast ---------- */
/* What is said about every other price file was measured on 27 December 2026, on half-hour bars and with 100 bars of history. */
const EURUSD = [{ok: false, text: 'The direction was right 48% to 53% of the time. A coin does as well.'},
  {ok: true, text: 'The price was inside the range 80% of the time after one day and 75% after five. It should be 80%.'}];
const OLD = 'The server still runs the old program, and its range is far too narrow. Stop the server and start it again.';
const weekday = t => new Date(t * 1000).toUTCString().slice(0, 3) + when(t).slice(10);
export function forecast(f, dec, record) {
  const end = f.times.length - 1, a_day = 1440 / f.step, days = f.times.length / a_day, own = f.own, price = v => v.toFixed(dec);
  const steps = days > 1 ? Array.from({length: days}, (_, i) => (i + 1) * a_day) : [1, 2, 3, 4].map(q => q * a_day / 4);
  return html`<h2 class="word">${price(f.low[end])} to ${price(f.high[end])}</h2>
    ${!own ? html`<p>${OLD}</p>` : html`<p>In 8 of 10 cases the price should be in this range after ${span(days * 1440)}. The middle is ${price(f.mid[end])}, the price at the end of the last full half hour.</p>
    <p class="mut small">Kronos itself said ${price(own[0])} to ${price(own[2])}, middle ${price(own[1])}. On EURUSD its ranges were far too narrow and its direction was no better than a coin. So this range is ${num((f.high[end] - f.low[end]) / (own[2] - own[0]), 1)} times as wide and lies around the last price.</p>
    <div><h3>How far to trust it</h3><p class="mut small">${record ? `Measured on these prices with ${whole(record.forecasts)} forecasts in the past.`
      : 'Measured on EURUSD with 1,607 forecasts, 126 of them over five days, from July 2024, when the training of the model had ended, to June 2026.'}</p></div>
    ${reasons(record ? record.verdict.reasons : EURUSD)}`}
    ${table('On the way there, on the clock of your file', ['', 'Low', 'High'], steps.map(n => [weekday(f.times[n - 1] + f.step * 60), price(f.low[n - 1]), price(f.high[n - 1])]), {cls: 'slim'})}`;
}

/* How good Kronos is on one price file: the offer to test it, or the answer, its figures and a picture of where the prices ended. */
export const question = html`<h2>How good is Kronos on these prices?</h2>`;
export function record(r, trouble) {
  if (!r) return html`<div class="stack">${question}<p>This asks it for up to 1,000 forecasts in the past, one after the other, and compares each with what the price really did. It takes a few minutes. You can go on working meanwhile.</p>
    ${trouble && html`<p class="bad" role="alert">${trouble}</p>`}<button class="btn ghost" data-test>Test Kronos</button></div>`;
  const {luck, samples, forecasts: n, horizons: all} = r, after = all.map(s => span(s.h * r.spec.step / 60));
  const even = n / (samples + 1), top = Math.max(3 * even, ...all.flatMap(s => s.ranks)), outside = s => (s.ranks[0] + s.ranks[samples]) / n;
  const guess = Object.assign(['Honest guess', `50% ± ${share(luck.direction, 0)}`, `${share(r.should, 0)} ± ${share(luck.inside, 0)}`, '1.00', '1.00', `0 ± ${num(luck.correlation)}`], {cls: 'ref'});
  return html`<div class="stack">${question}<p><b>${r.verdict.word}.</b> ${r.verdict.text} From ${period(r.first, r.last)}.</p></div>
    <div class="sets"><div>${table(html`<b>By distance</b>The last row is an honest guess: no change, within a range as wide as the usual moves.`,
      ['', 'Direction right', 'Price in the range', 'Error of its middle', 'Error of the range', 'Correlation'],
      [...all.map((s, i) => [after[i], share(s.direction, 0), share(s.inside, 0), num(s.error), num(s.whole), signed(s.correlation)]), guess],
      {cls: 'heads', note: 'The range is the one of the forecast above, widened and around the last price. The direction, the middle and the correlation are what Kronos itself said. Errors are compared with those of the guess: above 1.00 is worse. Correlation: did more come where it expected more? 1 is always, 0 is luck.'})}</div>
    <div>${table(html`<b>By the chance it gave a rise</b>How often the price then rose, and below it the number of forecasts.`, ['It said', ...after],
      all[0].chances.map((c, k) => [`${num(c.from * 100, 0)} to ${share(c.to, 0)}`, ...all.map(({chances: {[k]: x}}) => html`<span class="${x.forecasts < 30 && 'mut'}">${share(x.rose, 0)}</span><small>${whole(x.forecasts)}</small>`)]),
      {cls: 'heads', note: 'If it knew something, the numbers would grow from top to bottom. Grey: fewer than 30 forecasts, too few to say anything.'})}</div></div>
    <div><h3>Where the price ended among the ${samples} simulated ones</h3>
      <p class="mut small">The first bar counts prices below all of them, the last bar prices above all. With honest ranges every bar would reach the dashed line and ${share(2 / (samples + 1), 0)} would end outside. High ends mean that the range is too narrow, low ends that it is too wide.</p>
      <div class="ranks">${all.map((s, i) => html`<figure><svg viewBox="0 0 ${samples + 1} 1" preserveAspectRatio="none" aria-hidden="true"><path d="${s.ranks.map((k, x) => `M${x + .1} 1V${+(1 - k / top).toFixed(4)}h.8V1`).join('')}"/><path class="even" d="M0 ${+(1 - even / top).toFixed(4)}H${samples + 1}"/></svg>
        <figcaption>${after[i]}<small>${share(outside(s), 0)} outside</small></figcaption></figure>`)}</div></div>`;
}

/* ---------- verdict ---------- */
const FIGURES = [                                    /* label, value, key of the reason when there is no value */
  ['Trades', f => whole(f.trades)],
  ['Win rate', f => share(f.win_rate), 'win_rate'],
  ['Average win', f => inR(f.avg_win_r), 'avg_win_r'],
  ['Average loss', f => inR(f.avg_loss_r), 'avg_loss_r'],
  ['Average per trade', f => inR(f.expectancy_r), 'expectancy_r'],
  ['95% range of that average', f => f.expectancy_low == null ? NONE : html`${signed(f.expectancy_low)}<small>to ${inR(f.expectancy_high).replace(' ', '\xa0')}</small>`],
  ['Profit factor', f => num(f.profit_factor), 'profit_factor'],
  ['Sum of all trades', f => inR(f.total_r)],
  ['Profit in money', f => signed(f.money)],
  ['Growth of the account', f => change(f.growth)],
  ['Deepest drawdown', f => fall(f.max_drawdown), 'max_drawdown'],
  ['Longest drawdown', f => f.drawdown_days == null ? NONE : html`${count(f.drawdown_days, 'day')}${f.recovered === false && html`<small>not over</small>`}`],
  ['Longest losing streak', f => f.losing_streak == null ? NONE : html`${f.losing_streak}${f.streak_low != null && html`<small>normal: ${f.streak_low} to ${f.streak_high}</small>`}`],
  ['Sharpe ratio', f => f.sharpe == null ? NONE : html`${num(f.sharpe)}${f.sharpe_margin != null && html`<small>± ${num(f.sharpe_margin)}</small>`}`, 'sharpe'],
  ['Sortino ratio', f => num(f.sortino), 'sortino'],
  ['Calmar ratio', f => num(f.calmar), 'calmar'],
  ['Trades a year', f => whole(f.per_year)],
  ['Years', f => num(f.years, 1)],
];
const basis = run => run.basis === 'unseen' ? 'on dates the settings were not chosen on' : 'on all dates, because the file is too short to keep some unseen';

function figures(run, rows, caption) {
  const {net, gross} = run.figures;
  return table(caption, ['', 'Net', 'Gross'], rows.map(([label, show, key]) =>
    [key && net[key] == null && run.why?.[key] ? html`${label}<small>${run.why[key]}</small>` : label, show(net), show(gross)]));
}
const pickFigures = (...labels) => FIGURES.filter(([label]) => labels.includes(label));

const reasons = (list, notes = []) => html`<ul class="checks">${list.map(r => html`<li class="${r.ok === false ? 'no' : ''}"><b>${r.ok ? 'pass' : r.ok === false ? 'fail' : 'n/a'}</b><span>${r.text}</span></li>`)}${
  notes.map(w => html`<li><b>note</b><span>${w}</span></li>`)}</ul>`;

const skipped = run => Object.entries(run.counts.skipped).map(([reason, times]) => [`Signal not traded: ${reason}`, whole(times)]);
const funnel = run => html`${run.funnel.map(f => table(`${f.rule}: how often each part was true`, ['Part', 'Bars'], [...f.parts.map(p => [p.text, whole(p.true)]), ['All parts together', whole(f.fired)]]))}${
  skipped(run).length > 0 && table('Signals that did not become trades', ['', 'Times'], skipped(run))}`;

export function verdict(run) {
  const {trades} = run.figures.net;
  if (!trades) return html`<div class="two"><div class="stack"><h2 class="word">No trades</h2><p>${run.verdict.text}</p>${reasons([], run.warnings)}</div><div class="stack">${funnel(run)}</div></div>`;
  return html`<div class="two"><div class="stack"><h2 class="word">${run.verdict.word}</h2>
    ${run.kind === 'holdout' && html`<p class="bad">Holdout: ${period(run.holdout.first, run.holdout.last)}, seen once.</p>`}
    <p>${run.verdict.text}</p>${reasons(run.verdict.reasons, run.warnings)}</div>
    <div class="stack">${figures(run, pickFigures('Average per trade', 'Profit factor', 'Growth of the account', 'Deepest drawdown', 'Sharpe ratio'), `${count(trades, 'trade')} ${basis(run)}. Net is after costs.`)}${trades < 100 && funnel(run)}</div></div>`;
}

/* ---------- curves ---------- */
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
export const monthly = ({years}) => table(html`<b>Month by month</b>Growth of the account in %.`, ['', ...MONTHS, 'Year'], years.map(y => [y.year, ...y.months.map(v => v == null ? '' : signed(v * 100, 1)), html`<b>${y.total == null ? NONE : signed(y.total * 100, 1)}</b>`]), {cls: 'heads'});
export const STROKES = ['', 'dash', 'thin', 'dot', 'thin dash', 'thin dot'];                       /* lines are told apart by weight and dashes, not by colour */
export const key = stroke => html`<svg class="key" viewBox="0 0 24 6" aria-hidden="true"><path class="${stroke}" d="M0 3H24"/></svg>`;

function ticks(low, high) {                          /* round numbers from below the lowest to above the highest value */
  const rough = (high - low || Math.abs(high) || 1) / 4, power = 10 ** Math.floor(Math.log10(rough)), step = [1, 2, 5, 10].find(m => m * power >= rough) * power;
  const from = Math.floor(low / step), to = Math.max(from + 1, Math.ceil(high / step));
  return Array.from({length: to - from + 1}, (_, i) => +((from + i) * step).toPrecision(12));
}
function dayMarks(days) {                            /* first days of a month, quarter or year: whatever gives at most six labels */
  const firsts = days.map((d, i) => i && d.slice(0, 7) !== days[i - 1].slice(0, 7) ? i : 0).filter(Boolean), month = i => days[i].slice(5, 7) - 1;
  const every = [1, 3, 6, 12].find(m => firsts.filter(i => month(i) % m === 0).length <= 6) || 12;
  return firsts.filter(i => month(i) % every === 0).map(i => [i, month(i) ? MONTHS[month(i)] : days[i].slice(0, 4)]);
}
/* Curves over days, one box and one scale per kind of value. `under` closes a line to a band with the values below it. The lines stretch with their box, the labels are ordinary text beside it. */
export function plot(label, days, boxes, say) {
  const last = days.length - 1 || 1, x = i => +(i / last * 100).toFixed(2);
  return html`<div class="plot" role="slider" tabindex="0" aria-label="${label}" aria-valuemin="0" aria-valuemax="${last}"><p class="now"><span>${days.at(-1)}</span>${say(days.length - 1)}</p>${boxes.map(({cls, lines, format}) => {
    const all = lines.flatMap(l => l.stroke === 'fill' ? [0, ...l.values] : [...l.values, ...l.under || []]), marks = ticks(Math.min(...all), Math.max(...all)), top = marks.at(-1), y = v => +((top - v) / (top - marks[0]) * 100).toFixed(2);
    return html`<div class="pic ${cls}"><svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true"><path class="rule" d="${marks.map(m => `M0 ${y(m)}H100`).join('')}"/>${lines.map(l =>
      html`<path class="${l.stroke}" d="M${l.values.map((v, i) => x(i) + ' ' + y(v)).join('L')}${l.stroke === 'fill' ? `L100 ${y(0)}L0 ${y(0)}Z` : l.under ? `L${l.under.map((v, i) => x(i) + ' ' + y(v)).reverse().join('L')}Z` : ''}"/>`)}</svg>${marks.map(m => html`<span style="top:${y(m)}%">${format(m)}</span>`)}</div>`;
  })}<div class="days">${dayMarks(days).map(([i, text]) => html`<span style="left:${x(i)}%">${text}</span>`)}</div><i class="hair" hidden></i></div>`;
}
/* Reads the curves out at the pointer or, with the arrow keys, day by day. */
export function follow(plot, days, say) {
  const last = days.length - 1, hair = plot.querySelector('.hair'), now = plot.querySelector('.now');
  let at = last;
  const show = (i, pointing = true) => {
    at = Math.min(last, Math.max(0, i));
    hair.hidden = !pointing;
    hair.style.left = `calc((100% - 7ch) * ${at / last})`;
    now.innerHTML = html`<span>${days[at]}</span>${say(at)}`;
    plot.ariaValueNow = at;
    plot.ariaValueText = now.textContent;
  };
  plot.onpointermove = plot.onpointerdown = e => { const box = plot.querySelector('.pic').getBoundingClientRect(); show(Math.round((e.clientX - box.left) / box.width * last)); };
  plot.onpointerleave = plot.onblur = () => show(last, false);
  plot.onkeydown = e => {
    const to = {ArrowLeft: at - 1, ArrowRight: at + 1, PageUp: at - 20, PageDown: at + 20, Home: 0, End: last}[e.key];
    if (to !== undefined) { e.preventDefault(); show(to); }
  };
  show(last, false);
}
const account = run => plot('Account by day', run.curve.day, [
  {cls: 'high', format: whole, lines: [{values: run.curve.gross, stroke: 'thin'}, {values: run.curve.net, stroke: ''}]},
  {cls: 'low', format: v => num(v, 0) + '%', lines: [{values: run.curve.drawdown.map(v => -Math.abs(v) * 100), stroke: 'fill'}]}], saysAccount(run));

/* ---------- one trade, under the chart ---------- */
const places = run => Math.max(1, Math.round(1 - Math.log10(run.spec.costs.pip)));       /* decimals of a price: a tenth of a pip */
export const hint = run => html`<p class="small mut">${count(run.trades.length, 'trade')} are marked in the chart. Choose one there, or in the list under Trades, to see what the rule saw at that moment.</p>`;
const cell = (label, value) => html`<div><dt>${label}</dt><dd>${value}</dd></div>`;
export function trade(run, t) {
  const price = v => v.toFixed(places(run)), f = t.said, end = f && f.times.length - 1;
  const where = f && (t.then > f.high[end] ? 'above' : t.then < f.low[end] ? 'below' : 'inside');
  return html`<div class="row"><h3>Trade ${t.n}</h3><p>${t.side > 0 ? 'Long' : 'Short'}, ${EXITS[t.reason] || t.reason}, ${inR(t.r)}</p>
      <span class="seg end"><button data-go="-1">Previous</button><button data-go="1">Next</button><button data-go="0">Close</button></span></div>
    <dl class="cells">${cell('Signal', when(t.signal))}${cell('Entry', price(t.entry))}${cell('Stop', price(t.stop))}${t.target != null && cell('Target', price(t.target))}${cell('Exit', price(t.exit))}</dl>
    <p class="small">${f ? html`At the signal Kronos expected ${price(f.low[end])} to ${price(f.high[end])} after ${span(f.times.length * f.step)}, middle ${price(f.mid[end])}.${t.then != null && ` It was ${price(t.then)}, ${where} the range.`} This is its own range, as the rule saw it. It is too narrow, so the Forecaster widens it.`
      : t.forecast ? 'Looking up the forecast of that moment ...' : t.lost ? 'The forecast of that moment is not stored any more.' : 'The rule did not ask Kronos.'}</p>`;
}

/* ---------- tabs ---------- */
const costs = ({costs: c}, caption) => table(caption, ['', 'Money'], [...['spread', 'slippage', 'commission', 'funding', 'total'].map(k => [k[0].toUpperCase() + k.slice(1), signed(-c[k])]), ['Per trade', c.in_r == null ? NONE : inR(-c.in_r)]]);

export function performance(run) {
  const n = run.counts;
  if (!run.trades.length) return html`<p>There are no trades, so there is nothing to measure. The verdict shows how often each part of the rule was true.</p>`;
  return html`<p class="small mut">The account by day, open trades included. Below it the drawdown: how far the account is under its highest point so far.</p>${account(run)}
    <div class="sets">
      <div>${figures(run, FIGURES, html`<b>All figures</b>${count(run.trades.length, 'trade')} ${basis(run)}. Net is after costs. 1 R is the money at risk in a trade.`)}</div>
      <div class="stack">${costs(run, html`<b>What the costs took</b>`)}
      ${table(html`<b>Worth knowing</b>`, ['', ''], [['Time with an open trade', share(n.in_market, 0)], ['Trades made smaller by the leverage limit', whole(n.capped)], [html`Stop and target in the same bar<small>Counted as stop: nobody knows which came first.</small>`, whole(n.both)],
        ...skipped(run)])}</div>
      ${run.more ? closer(run.more) : html`<p class="mut">This run was made before months, sides, exits and the way of each trade were kept. Run it again to see them.</p>`}</div>`;
}
const SHOWN = {count: whole, share, money: signed, ratio: num, bars: v => v == null ? NONE : count(+v.toFixed(1), 'bar'), days: v => v == null ? NONE : count(v, 'day')};
const few = (row, n) => Object.assign(row, {cls: n < 30 ? 'few' : ''});
const group = b => few([b.label, whole(b.trades), share(b.win_rate, 0), inR(b.expectancy_r), inR(b.total_r)], b.trades), GROUP = ['', 'Trades', 'Won', 'Average', 'Sum'];
function closer({stats, months, by, scatter}) {
  const called = b => ({...b, label: EXITS[b.label] || b.label});
  return html`<div>${table(html`<b>Long and short</b>After costs. Rows with one number are about the whole account.`, ['', 'All', 'Long', 'Short'], stats.map(({name, kind, all, long, short}) =>
      [name, SHOWN[kind](all), ...all != null && long == null && short == null ? ['', ''] : [SHOWN[kind](long), SHOWN[kind](short)]]))}</div>
    <div class="stack">${table(html`<b>By how long it was open</b>`, GROUP, by.hold.map(group))}${table(html`<b>By how it ended</b>`, GROUP, by.reason.map(called).map(group), {note: 'Grey rows have fewer than 30 trades: too few to say anything.'})}</div>
    <div class="wide">${monthly(months)}</div>
    <div>${table(html`<b>By the hour it was closed</b>In UTC.`, GROUP, by.exit_hour.map(group), {cls: 'tall'})}</div>
    <div class="stack"><h3>The way of each trade</h3><p class="small mut">Each dot is a trade: how far it was behind or ahead at its worst and best moment, and where it ended, in R.</p>
      ${dots('Worst moment', 'Result', scatter.map(([worst, , r]) => [worst, r]))}${dots('Best moment', 'Result', scatter.map(([, best, r]) => [best, r]))}
      <p class="small mut">Dots at the far right of the second picture that ended low were far ahead first. Another exit might have kept more.</p></div>`;
}
function dots(across, up, points) {                  /* a small drawing of pairs of numbers */
  const [xs, ys] = [0, 1].map(k => ticks(Math.min(0, ...points.map(p => p[k])), Math.max(0, ...points.map(p => p[k]))));
  const on = (marks, v) => +((v - marks[0]) / (marks.at(-1) - marks[0]) * 100).toFixed(2);
  return html`<figure class="dots"><figcaption>${across} across, ${up.toLowerCase()} upwards</figcaption><div class="pic"><svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true"><path class="rule" d="${ys.map(m => `M0 ${100 - on(ys, m)}H100`).join('')}M${on(xs, 0)} 0V100"/><path d="${
    points.map(([a, b]) => `M${on(xs, a)} ${+(100 - on(ys, b)).toFixed(2)}h0`).join('')}"/></svg>${ys.map(m => html`<span style="top:${100 - on(ys, m)}%">${num(m, m % 1 ? 1 : 0)}</span>`)}</div><div class="days">${xs.map(m => html`<span style="left:${on(xs, m)}%">${num(m, m % 1 ? 1 : 0)}</span>`)}</div></figure>`;
}

const FILTERS = [['side', 'Side', v => v > 0 ? 'Long' : 'Short'], ['session', 'Session'], ['weekday', 'Weekday'], ['volatility', 'Volatility'], ['reason', 'Exit', v => EXITS[v] || v]];
const EXITS = {stop: 'Stop', gap: 'Gap past the stop', target: 'Target', signal: 'Exit rule', moved: 'Moved stop', time: 'Time', opposite: 'Signal for the other side', end: 'End of the data', hand: 'Stopped by you'};
const ORDER = ['Rollover', 'Asia', 'London', 'Overlap', 'New York', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Low', 'Normal', 'High'];

export function trades(run) {
  if (!run.trades.length) return html`<p>No trades to list.</p>`;
  const options = key => [...new Set(run.trades.map(t => t[key]))].sort((a, b) => ORDER.indexOf(a) - ORDER.indexOf(b));
  return html`<div class="filters">${FILTERS.map(([key, label, name = v => v]) => html`<label>${label}<select data-filter="${key}"><option value="">All</option>${options(key).map(v => html`<option value="${v}">${name(v)}</option>`)}</select></label>`)}</div>
    <p class="notice" id="hunch" role="status" hidden>A filter found by looking at these trades is a new idea, not a result. Write it into the strategy and test it on dates you have not looked at.</p>
    <div id="picked"></div><div id="list"></div><button class="btn ghost" data-csv>Save as CSV</button>`;
}
const COLUMNS = ['n', 'side', 'signal', 'entry_time', 'exit_time', 'entry', 'exit', 'stop', 'target', 'units', 'risk', 'gross', 'spread', 'slippage', 'commission', 'funding', 'net', 'r', 'mae', 'mfe', 'reason', 'bars'];
export const csv = list => [COLUMNS, ...list.map(t => COLUMNS.map(name => name === 'side' ? (t.side > 0 ? 'long' : 'short') : /time|signal/.test(name) ? when(t[name]) : t[name] ?? ''))].map(row => row.join(',') + '\n').join('');
export const filtered = (run, wanted) => run.trades.filter(t => Object.entries(wanted).every(([key, v]) => !v || String(t[key]) === v));

function summary(list) {                             /* the figures of a selection, by the rules of `of_trades` in terminal/metrics.py */
  const r = list.map(t => t.r), won = r.filter(x => x > 0), lost = r.filter(x => x < 0), sum = list => list.reduce((a, b) => a + b, 0);
  const found = {trades: r.length, total_r: sum(r)};
  if (r.length < 30 || won.length < 10 || lost.length < 10) return found;
  const average = mean(r), rough = 1.96 * Math.sqrt(sum(r.map(x => (x - average) ** 2)) / (r.length - 1) / r.length);
  return {...found, win_rate: won.length / r.length, avg_win_r: mean(won), avg_loss_r: mean(lost), expectancy_r: average,
    expectancy_low: average - rough, expectancy_high: average + rough, profit_factor: sum(won) / -sum(lost)};
}
export function picked(run, list) {
  const shown = pickFigures('Trades', 'Win rate', 'Average win', 'Average loss', 'Average per trade', '95% range of that average', 'Profit factor', 'Sum of all trades');
  const sets = [['All trades', run.figures.net], ...list.length < run.trades.length ? [['Selection', summary(list)]] : []];
  return table('Net figures', ['', ...shown.map(([label]) => label)], sets.map(([label, f]) => [label, ...shown.map(([, show]) => show(f))]),
    {note: sets.at(-1)[1].expectancy_r == null && 'The win rate and averages need 30 trades with at least 10 winners and 10 losers.'});
}
export function list(run, rows) {
  const at = places(run);
  return html`<div class="scroll tall"><table class="data" role="grid" id="trades"><caption><span>${count(rows.length, 'trade')}. Choose one to see it in the chart (keys: up, down, Enter, Esc).</span></caption>
    <thead><tr><th scope="col">Entry</th><th scope="col">Net R</th><th scope="col" class="l">Side</th><th scope="col" class="l">Exit</th><th scope="col">Net money</th><th scope="col">Gross R</th><th scope="col">In</th><th scope="col">Out</th><th scope="col">Bars</th><th scope="col">Worst R</th><th scope="col">Best R</th></tr></thead>
    <tbody>${rows.map((t, i) => html`<tr tabindex="${i ? -1 : 0}" data-trade="${t.n}"><th scope="row">${when(t.entry_time)}</th><td>${signed(t.r)}</td><td class="l">${t.side > 0 ? 'Long' : 'Short'}</td><td class="l">${EXITS[t.reason] || t.reason}</td><td>${signed(t.net)}</td><td>${signed(t.gross / t.risk)}</td><td>${num(t.entry, at)}</td><td>${num(t.exit, at)}</td><td>${t.bars}</td><td>${signed(t.mae)}</td><td>${signed(t.mfe)}</td></tr>`)}</tbody></table></div>`;
}

const settings = (params, names) => params ? names.map(name => params[name]).join(', ') : NONE;
function windows(run) {
  const w = run.windows, names = Object.keys(run.strategy.params);
  return !w.list.length ? html`<p>${w.note}</p>` : table(names.length ? `Settings (${names.join(', ')}) were chosen on the bars before each window` : 'The file, cut into windows', ['Window', names.length ? 'Settings' : '', 'Trades', 'Average', 'Sum'],
    w.list.map(x => [html`${period(...x.test)}${x.note && html`<small>${x.note}</small>`}`, names.length ? settings(x.params, names) : '', whole(x.trades), inR(x.expectancy_r), inR(x.total_r)]), {note: w.note});
}
const missing = (run, name) => html`<p class="mut">${run.why[name] || 'This was not worked out.'}</p>`;
function heatmap(run) {
  const h = run.heatmap;
  if (!h) return missing(run, 'heatmap');
  const best = Math.max(...h.cells.flat().map(c => c.expectancy_r ?? 0)), greys = [8, 15, 23, 36], rows = h.y?.values ?? [''], others = Object.entries(h.others || {});
  const shade = v => v > 0 ? `color-mix(in srgb, var(--fg) ${greys[Math.min(3, Math.floor(v / best * 4))]}%, var(--bg))` : 'none';
  return html`<div class="scroll"><table class="data heat"><caption><span>Average R per trade, and below it the number of trades. The stronger the shade the better, without one it earned nothing${h.best && ', the outlined cell is the best'}. Bars from ${period(h.first, h.last)} only${others.length > 0 && html`, with ${others.map(([k, v]) => `${k} = ${v}`).join(', ')}`}.</span></caption>
    <thead><tr><th></th><th scope="colgroup" class="l" colspan="${h.x.values.length}">${h.x.name}</th></tr><tr><th scope="col">${h.y?.name}</th>${h.x.values.map(v => html`<th scope="col">${v}</th>`)}</tr></thead><tbody>${h.cells.map((row, i) => html`<tr><th scope="row">${rows[i]}</th>${row.map((c, j) =>
    html`<td style="background:${shade(c.expectancy_r)}" class="${h.best?.[0] === i && h.best[1] === j ? 'best' : ''}">${signed(c.expectancy_r)}<small>${whole(c.trades)}</small></td>`)}</tr>`)}</tbody></table></div><p class="${h.state === 'isolated' ? 'bad' : ''}">${h.note}</p>`;
}
function monteCarlo(run) {
  const m = run.monte_carlo, r = m?.ruin;
  if (!m) return missing(run, 'monte_carlo');
  return html`${table(`Deepest drawdown in ${whole(m.runs)} runs made from these ${whole(m.trades)} trades`, ['Share of runs that stay above', 'Random draw', 'New order'], Object.keys(m.drawdown).map(q => [q + '%', fall(m.drawdown[q]), fall(m.reshuffled[q])]))}
    ${table(`Chance of falling ${share(r.loss, 0)} below the start within ${whole(r.trades)} trades`, ['', 'Chance'], [['If the measured average is real', share(r.measured)], ['If the strategy has no edge', share(r.no_edge)]], {note: m.note})}`;
}
function alternatives(run) {
  const {figures: {net}, stress: s, why, baselines: {random, without_kronos: plain, buy_hold: hold}} = run;
  const label = (text, name) => why[name] ? html`${text}<small>${why[name]}</small>` : text;
  const says = [
    s.edge_over_costs == null ? why.edge_over_costs : `Before costs the strategy earns ${num(s.edge_over_costs, 1)} times what the costs take. It needs more than 1.`,
    random && `It did better than ${share(random.better_than)} of ${whole(random.runs)} runs with random entries. 95% is the bar.`,
    plain && `Kronos let ${whole(plain.kept)} of ${count(plain.trades, 'trade')} through. ${plain.better_than == null ? 'That says too little to compare it with random picks.' : `They did better than ${share(plain.better_than)} of random picks.`}`];
  return html`${table('The same dates, traded differently', ['', 'Trades', 'Average', 'Growth', 'Drawdown'], [
    ['This strategy', whole(net.trades), inR(net.expectancy_r), change(net.growth), fall(net.max_drawdown)],
    [`At ${s.factor === 2 ? 'twice' : s.factor + ' times'} the costs`, whole(s.trades), inR(s.expectancy_r), change(s.growth), ''],
    [label('Random entries', 'random'), random && whole(net.trades), inR(random?.expectancy_r), '', ''],
    ...run.strategy.uses_kronos ? [[label('Without Kronos', 'without_kronos'), whole(plain?.trades), inR(plain?.expectancy_r), '', '']] : [],
    ['Buy and hold', '', '', change(hold.growth), fall(hold.max_drawdown)]])}${says.filter(Boolean).map(text => html`<p>${text}</p>`)}`;
}
const deflated = (run, d = run.deflated) => d ? html`<p class="word">${share(d.value, 0)}</p><p>is the chance that this Sharpe ratio is better than luck, after ${count(d.attempts, 'attempt')} on these dates. 95% is the bar. ${d.note}</p>` : missing(run, 'deflated');

function holdout(run) {
  const h = run.holdout;
  if (h.state === 'none') return html`<p class="mut">${h.note || 'The file is too short to keep dates back.'}</p>`;
  return html`<p>${period(h.first, h.last)}. ${h.note}</p>${h.state === 'locked' ? html`<div id="unlock" class="stack"><p class="bad">This works once. After you have seen these dates they cannot prove anything again, not for this strategy and not for the next one.</p>
      <button class="btn ghost" data-unlock="ask">Unlock the holdout</button></div>`
    : h.run && h.run !== run.id && html`<button class="btn ghost" data-open="${h.run}">Open its result</button>`}`;
}
const part = (heading, about, content) => html`<section class="stack"><h3>${heading}</h3>${about && html`<p class="small">${about}</p>`}${content}</section>`;
export function robustness(run) {
  return html`<div class="sets">
    ${part('Windows', 'A setting that only fits the past fails on the next months. So each window is traded with settings chosen before it.', windows(run))}
    ${part('Neighbouring settings', 'A real effect also works with slightly different settings. A single dark cell is luck.', heatmap(run))}
    ${part('Bad luck', 'The same trades could have come in a worse order. This shows how deep the account may fall.', monteCarlo(run))}
    ${part('Simple alternatives', 'A strategy has to beat what costs no thought.', alternatives(run))}
    ${part('Deflated Sharpe ratio', 'The more versions you try, the better the best one looks by chance.', deflated(run))}
    ${part('Holdout', '', holdout(run))}</div>`;
}

export function breakdown(run, log) {
  if (!run.trades.length) return html`<p>No trades to break down.</p>`;
  const won = run.trades.filter(t => t.r > 0), lost = run.trades.filter(t => t.r < 0);
  const assets = [run, ...log.filter(r => r.kind === 'study' && r.name === run.strategy.name && r.symbol !== run.data.symbol)].filter((r, i, all) => i === all.findIndex(x => (x.symbol || x.data.symbol) === (r.symbol || r.data.symbol)));
  return html`<p class="small mut">Grey rows have fewer than 30 trades: too few to say anything. Differences between rows are normal even when nothing is behind them.</p><div class="sets">
    ${run.breakdowns.map(b => html`<div>${table(html`<b>${b.name}</b>`, GROUP, b.rows.map(group), {note: b.note})}</div>`)}
    <div>${table(html`<b>How far trades moved before they closed</b>Median, in R`, ['', 'Against you', 'For you'], [['Winners', inR(middle(won.map(t => t.mae))), inR(middle(won.map(t => t.mfe)))], ['Losers', inR(middle(lost.map(t => t.mae))), inR(middle(lost.map(t => t.mfe)))]], {note: 'Losers that were far ahead first may need another exit. Winners that never went against you may allow a closer stop.'})}</div>
    ${run.features.length > 0 && html`<div>${table(html`<b>Did anything known at the entry go with better trades?</b>Average R in the lowest, middle and highest third`, ['', 'Low', 'Middle', 'High', 'Correlation', 'By chance'], run.features.map(f => [f.name, signed(f.low), signed(f.middle), signed(f.high), signed(f.correlation), share(f.chance, 0)]), {note: `"By chance" is how often luck alone gives a correlation this strong. With ${run.features.length} questions asked at once, only below ${share(.05 / run.features.length)} is worth a new test. Distances, moves and RSI count in the direction of the trade.`})}</div>`}
    <div>${table(html`<b>The same strategy on other pairs</b>Latest run of each`, ['', 'Trades', 'Average', 'Growth'], assets.map(r => r.data ? [r.data.symbol, whole(r.figures.net.trades), inR(r.figures.net.expectancy_r), change(r.figures.net.growth)] : [r.symbol, whole(r.trades), inR(r.expectancy_r), change(r.growth)]),
      {note: assets.length < 2 && 'Run it on the prices of another pair to compare.'})}</div></div>`;
}

/* ---------- tabs with a job of their own: `r` is the last result, if there is one ---------- */
export const WORKING = {noise: 'Trading other versions of the market', markets: 'Trading the other markets', tune: 'Trying every setting'};
const LIKE = ['Trades', 'Win rate', 'Average per trade', 'Profit factor', 'Sum of all trades', 'Growth of the account', 'Deepest drawdown', 'Sharpe ratio'];
const notHere = run => html`<p>This is the look at the locked prices. This test starts from the backtest it belongs to.</p><button class="btn ghost" data-open="${run.spec.study}">Open that backtest</button>`;
const start = (kind, r, trouble) => html`${trouble && html`<p class="bad" role="alert">${trouble}</p>`}<button class="btn ${r ? 'ghost' : ''}" data-begin="${kind}">${r ? 'Start again' : 'Start'}</button>`;
const answer = v => html`<div class="stack"><h3 class="word" tabindex="-1">${v.word}</h3><p>${v.text}</p></div>`;

const CHANGES = {prices: 'Every move of the price is a little larger or smaller', spread: 'The spread is up to twice as wide', slippage: 'Every fill is up to half a spread worse', params: 'The settings are up to 10% away',
  start: 'It starts later, by up to a fifth of the time', skip_entries: 'One entry in ten is missed', skip_exits: 'One exit signal in ten is missed', close_early: 'About one trade in ten is closed early'};
export function noise(run, r, trouble) {
  if (run.kind === 'holdout') return notHere(run);
  const slow = name => run.strategy.uses_kronos && ['prices', 'params'].includes(name), on = name => !slow(name) && (r ? r.changes[name] : ['prices', 'spread', 'params', 'skip_entries'].includes(name));
  const spread = r && [0, 1, 2].map(k => Object.fromEntries(Object.entries(r.spread).map(([name, v]) => [name, v[k]])));
  return html`<div class="sets"><section class="stack">${r && answer(r.verdict)}<p class="${r ? 'small mut' : ''}">Would it still earn if small things had gone differently? This trades it many times on prices, costs and orders that are changed a little at random.</p>
      <fieldset class="ticks"><legend>What changes</legend>${Object.entries(CHANGES).map(([name, text]) => html`<label><input type="checkbox" name="change" value="${name}" ${on(name) && 'checked'} ${slow(name) && 'disabled'}>${text}</label>`)}</fieldset>
      ${run.strategy.uses_kronos && html`<p class="small mut">Two are closed: with other prices or settings Kronos would have to make thousands of new forecasts.</p>`}
      <div class="field"><label for="times">How many versions, 20 to 500</label><input class="n" id="times" inputmode="numeric" autocomplete="off" value="${r?.times ?? 100}"></div>${start('noise', r, trouble)}</section>
    ${r && html`<div>${table(html`<b>How far the figures spread</b>All prices that are not locked, after costs.`, ['', 'Original', 'Low', 'Middle', 'High'], pickFigures(...LIKE).map(([label, show]) => [label, show(r.original), ...spread.map(show)]), {note: 'In 90 of 100 versions a figure lies between low and high. Each row is counted by itself.'})}</div>
    <div class="wide stack"><p class="small mut">The account by day. 90 of 100 versions lie in the grey band.</p>${plot('Accounts of all versions by day', r.bands.day, [{cls: 'high', format: whole, lines: [{values: r.bands.high, under: r.bands.low, stroke: 'band'}, {values: r.bands.mid, stroke: 'dash'}, {values: r.bands.original, stroke: ''}]}], saysBand(r))}</div>`}</div>`;
}
export const saysBand = ({bands: b}) => i => html`<span>${key('')}Original ${whole(b.original[i])}</span><span>${key('dash')}Middle ${whole(b.mid[i])}</span><span>Band ${whole(b.low[i])} to ${whole(b.high[i])}</span>`;

const market = d => `${d.symbol} ${lbl(d.step / 60)}`;
export function markets(run, r, trouble, files) {
  if (run.kind === 'holdout') return notHere(run);
  const others = files.filter(d => d.id !== run.data.id), before = r?.rows.map(row => row.dataset.id);
  return html`<div class="sets"><section class="stack">${r && answer(r.verdict)}<p class="${r ? 'small mut' : ''}">Does the idea work anywhere else? This trades the same settings on other price files, each with the usual costs of its instrument. An effect that is real often shows on more than one.</p>
      ${others.length ? html`<fieldset class="ticks"><legend>Price files</legend>${others.map((d, i) => html`<label><input type="checkbox" name="market" value="${d.id}" ${(before ? before.includes(d.id) : i < 20) && 'checked'}><span>${market(d)}, ${period(d.first, d.last)}</span></label>`)}</fieldset>${start('markets', r, trouble)}`
        : html`<p>There is no other price file yet. <a href="#/backtester/inputs">Load one in the inputs</a>, then come back.</p>`}</section>
    ${r && html`<div>${table(html`<b>Side by side</b>After costs, on prices that are not locked.`, ['Market', 'Trades', 'Average', 'Sum', 'Growth', 'Drawdown'], r.rows.map(({dataset, stats: s, error}) => [error ? html`${market(dataset)}<small>${error}</small>` : market(dataset), ...s ? [whole(s.trades), inR(s.expectancy_r), inR(s.total_r), change(s.growth), fall(s.max_drawdown)] : Array(5).fill('')]))}</div>
    <div class="wide curves">${r.rows.filter(row => row.stats && row.curve.net.length > 1).map(({dataset, stats, curve: {day, net}}) => html`<figure>${line(net, run.spec.equity)}<figcaption>${market(dataset)}, ${change(stats.growth)}<small>${day[0]} to ${day.at(-1)}. Dashed: the account at the start.</small></figcaption></figure>`)}</div>`}</div>`;
}
function line(values, start) {
  const low = Math.min(start, ...values), wide = Math.max(start, ...values) - low || 1, y = v => +(100 - (v - low) / wide * 100).toFixed(2);
  return html`<svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true"><path class="even" d="M0 ${y(start)}H100"/><path d="M${values.map((v, i) => `${+(i / (values.length - 1) * 100).toFixed(2)} ${y(v)}`).join('L')}"/></svg>`;
}

export function tune(run, r, trouble) {
  if (run.kind === 'holdout') return notHere(run);
  const names = Object.keys(run.strategy.params), many = Object.values(run.strategy.params).some(v => v.length > 1), python = run.spec.strategy.file?.endsWith('.py');
  const pairs = [['Trades', s => whole(s.trades)], ['Average', s => inR(s.expectancy_r)], ['Growth', s => change(s.growth)], ['Drawdown', s => fall(s.max_drawdown)]];
  const row = ({params, train, check}, i) => [html`${settings(params, names)}${i === undefined ? html`<small>as it was</small>` : !python && html`<button class="link" data-use="${i}" aria-label="Use ${settings(params, names)}">Use these</button>`}`, ...pairs.flatMap(([, show]) => [show(train), show(check)])];
  return html`<p>Is there a better setting? This tries every value from the ranges on the older 70% of the prices and shows what the best did on the newer ones, which did not choose them.</p>
    ${r && html`${table(html`<b>The best settings: ${names.join(', ')}</b>Older prices: ${period(...r.stretches.train)}. Newer ones: ${period(...r.stretches.check)}.`, ['', ...pairs.flatMap(([label]) => [`${label}, older`, 'newer'])],
      [Object.assign(row(r.original), {cls: 'first'}), ...r.top.map(row)], {cls: 'heads tuned', note: r.note})}${python && html`<p class="small mut">To use one, write it into strategies/${run.spec.strategy.file}.</p>`}`}
    ${many ? start('tune', r, trouble) : html`<p>This strategy has no settings to vary. Press "vary" beside a number in the form, run it again, then come back.</p>`}`;
}

/* The indicators drawn over the candles, and under the chart those that have a scale of their own. */
const last = values => values.findLast(v => v !== null);
export function lines({all, lines}, dec) {
  const others = all.filter(l => !lines.includes(l)).map(l => `${l.text} ${last(l.values) === undefined ? NONE : +last(l.values).toPrecision(4)}`);
  return html`${lines.length > 0 && html`<p class="now">${lines.map((l, i) => html`<span>${key(STROKES[i % STROKES.length])}${l.text} ${last(l.values)?.toFixed(dec) ?? NONE}</span>`)}</p>`}
    ${others.length > 0 && html`<p class="mut">Not on the scale of the price, so only the last value: ${others.join(', ')}.</p>`}${!all.length && html`<p>The rules use no indicator that can be drawn.</p>`}
    <button class="link" data-erase>${lines.length ? 'Take them off the chart' : 'Close'}</button>`;
}

export function runs(log, current) {
  if (!log.length) return html`<p>No runs yet. Every finished backtest is kept here.</p>`;
  return html`<div class="row"><button class="btn ghost" id="compare" disabled>Compare</button><p class="small mut">Tick two to six runs to compare them.</p></div><div id="compared" class="stack"></div>
    <div class="scroll tall"><table class="data" id="log"><caption><span>All runs, newest first</span></caption><thead><tr><th scope="col">Strategy</th><th scope="col" class="l">Tick</th><th scope="col" class="l">Prices</th><th scope="col" class="l">Verdict</th><th scope="col">Trades</th><th scope="col">Average</th><th scope="col">Growth</th><th scope="col">Drawdown</th><th scope="col" class="l">Date</th></tr></thead>
    <tbody>${log.map(r => html`<tr aria-current="${r.id === current}"><th scope="row"><button class="link" data-open="${r.id}">${r.name}</button></th><td class="l"><label class="tick"><input type="checkbox" value="${r.id}" aria-label="Compare ${r.name}, ${r.created}"></label></td>
      <td class="l">${r.symbol} ${lbl(r.step / 60)}</td><td class="l">${r.kind === 'holdout' ? 'Holdout: ' : ''}${r.trades ? r.verdict : 'No trades'}</td><td>${whole(r.trades)}</td><td>${inR(r.expectancy_r)}</td><td>${change(r.growth)}</td><td>${fall(r.max_drawdown)}</td><td class="l">${r.created}</td></tr>`)}</tbody></table></div>`;
}
export function comparison(reply, log) {
  const chosen = reply.runs.map(id => log.find(r => r.id === id)), letter = i => String.fromCharCode(65 + i), start = reply.curves.map(c => c[0]);
  const lines = reply.curves.map((c, i) => ({values: c.map(v => v / start[i] * 100), stroke: STROKES[i]}));
  return html`${plot('Compared accounts by day', reply.day, [{cls: 'high', format: whole, lines}], saysCompared(reply))}
    ${table(html`<b>Side by side</b>Every account starts at 100 on the first shared day`, ['Run', 'Prices', 'Trades', 'Average', 'Growth', 'Drawdown'], chosen.map((r, i) => [html`${key(STROKES[i])}${letter(i)} ${r.name}`, `${r.symbol} ${lbl(r.step / 60)}`, whole(r.trades), inR(r.expectancy_r), change(r.growth), fall(r.max_drawdown)]), {left: [1]})}
    ${table(html`<b>Correlation of the daily results</b>`, ['', ...chosen.map((_, i) => letter(i))], reply.correlation.map((row, i) => [letter(i), ...row.map(v => signed(v))]), {note: 'Near +1.00 two runs win and lose on the same days, so running both does not spread the risk.'})}`;
}
export const saysAccount = run => i => html`<span>${key('')}Net ${whole(run.curve.net[i])}</span><span>${key('thin')}Gross ${whole(run.curve.gross[i])}</span><span>Drawdown ${fall(run.curve.drawdown[i])}</span>`;
export const saysCompared = reply => i => reply.curves.map((c, k) => html`<span>${key(STROKES[k])}${String.fromCharCode(65 + k)} ${num(c[i] / c[0] * 100, 1)}</span>`);

/* ---------- paper trading ---------- */
const pair = s => `${s.symbol} ${lbl(s.step / 60)}`;
const stillOpen = s => [s.open || []].flat();        /* a session kept by an older version has one trade or null */
const STATES = {                                     /* of a session, the most urgent first: the word and what it means */
  limit: ['Stopped by itself', () => 'It fell further than 99 of 100 simulated years did, so it opens nothing more until you start it again.'],
  error: ['Cannot go on', s => s.error],
  alert: ['Alert', () => 'It has fallen further than 19 of 20 simulated years did. That can be bad luck, but a strategy that has stopped working begins like this too.'],
  running: ['Running', s => `It goes on with every newer file of ${pair(s)} that you load. Nothing is bought or sold.`],
  waiting: ['Waiting for prices', s => `It trades only what comes after the moment you pressed Start. Press "Edit inputs" and load a newer file of ${pair(s)}.`],
  stopped: ['Stopped', s => `It opens nothing more until you start it again.${stillOpen(s).length ? ' What is still open closes at the first price that comes in.' : ''}`],
};
export const idle = s => ['limit', 'stopped'].includes(s.state);
const HAPPENED = {
  start: () => 'You started it.',
  stop: () => 'You stopped it.',
  prices: e => html`${e.name} brought ${count(e.bars, 'bar')}, up to <time>${when(e.last)}</time>.${e.differ > 0 && ` ${count(e.differ, 'older bar')} in it did not match. The session keeps what it had seen.`}`,
  refused: e => `${e.name} was not used. ${e.text}`,
  alert: e => `Alert: it had fallen ${num(e.fall)} R.`,
  limit: e => `It stopped by itself: it had fallen ${num(e.fall)} R.`,
};
const local = t => when(t - new Date(t * 1000).getTimezoneOffset() * 60);
const brief = s => STATES[s.state][0] + (['limit', 'alert', 'running'].includes(s.state) ? `, fall now ${num(s.fall)}\u00a0R` : '');

/* What stands beside the Stop button that is always in sight. It leads to the most urgent session. */
export function strip(on) {
  const kinds = Object.keys(STATES).map(state => on.filter(s => s.state === state)).filter(list => list.length), [[first]] = kinds;
  const [name, text] = on.length > 1 ? [`${on.length} strategies`, kinds.map(list => `${list.length} ${STATES[list[0].state][0].toLowerCase()}`).join(', ')]
    : [first.name, first.log.findLast(e => e.name)?.kind === 'refused' ? 'Last price file not used' : brief(first)];
  return html`<button class="link" data-session="${first.run}"><b>Paper: ${name}</b> <span>${text}</span></button>`;
}

function offer(run, lines) {                          /* before Start: what paper trading is */
  if (run.kind === 'holdout') return html`<section class="stack"><h3 class="word">Not from here</h3><p>This is the look at the locked prices. Paper trading starts from the backtest it belongs to.</p>
    <button class="btn ghost" data-session="${run.spec.study}">Go to that backtest</button></section>`;
  if (!lines) return html`<section class="stack"><h3 class="word">Too few trades</h3><p>Paper trading needs a backtest with at least 30 trades, to know how far the strategy falls in a normal year. This one has ${run.figures.net.trades}.</p></section>`;
  const used = Object.entries(run.strategy.used || {}).map(([name, value]) => `${name} ${value}`).join(', ');
  return html`<section class="stack"><h3 class="word" tabindex="-1">Not started</h3>
    <p>Paper trading goes on with this strategy on prices that are still to come. Nothing is bought or sold. The settings stay as the backtest left them${used && ': ' + used}.</p>
    ${run.verdict.word !== 'Passes these tests' && html`<p>The backtest says: ${run.verdict.word}. Paper trading does not make that better, it only shows what comes next.</p>`}
    <dl class="cells three">${lines}</dl><p class="small mut">Both come from ${whole(run.monte_carlo.runs)} simulated years of this backtest: 1 of 20 fell further than the alert, 1 of 100 further than the stop. 1 R is the money at risk in a trade.</p>
    <button class="btn" data-paper="start">Start</button></section>`;
}
function session(s, lines) {
  const [word, means] = STATES[s.state], limit = s.limits[99], width = r => Math.min(100, r / limit * 100) + '%';
  const file = s.log.findLast(e => e.name), odd = file && (file.kind === 'refused' || file.differ > 0);
  return html`<section class="stack"><h3 class="word" tabindex="-1">${word}</h3><p>${means(s)}</p>${odd && html`<p class="notice">${HAPPENED[file.kind](file)}</p>`}
    <dl class="cells three">${cell('Fall now', num(s.fall) + ' R')}${lines}</dl>
    <div class="gauge" role="meter" aria-label="Fall" aria-valuemin="0" aria-valuemax="${limit}" aria-valuenow="${Math.min(s.fall, limit)}" aria-valuetext="${num(s.fall)} R of ${num(limit)} R"><i style="width:${width(s.fall)}"></i><b style="left:${width(s.limits[95])}"></b></div>
    <p class="small mut">The fall is how far it is below its highest point since Start, in R, after every closed trade.${idle(s) && ' It begins at zero when you start again.'}</p>
    <p class="small">The last price it knows is ${about(s.age)} old: the bar of <time>${when(s.last)}</time>, on the clock of your file.</p>
    ${idle(s) ? html`<button class="btn" data-paper="start">Start again</button>` : html`<button class="btn ghost" data-paper="stop">Stop</button>`}</section>`;
}
function traded(run, s) {                             /* its figures beside those of the backtest, its account, its trades */
  const at = places(run), open = stillOpen(s), list = [...s.trades, ...open].toReversed();
  const rows = [['Days', f => whole(f.years * 365.25)], ...pickFigures('Trades', 'Win rate', 'Average per trade', '95% range of that average', 'Sum of all trades', 'Growth of the account', 'Deepest drawdown', 'Longest losing streak')];
  return html`<div>${table(html`<b>Paper and backtest</b>Both after costs.`, ['', 'Paper', 'Backtest'], rows.map(([label, show]) => [label, show(s.figures.net), show(run.figures.net)]), {note: s.why.expectancy_r})}</div>
    ${s.curve.day.length > 1 && html`<div class="wide stack"><p class="small mut">The account on paper by day, open trades included. Below it the drawdown.</p>${account(s)}</div>`}
    ${list.length > 0 && html`<div>${table(html`<b>Trades on paper</b>The newest first, on the clock of your file.${open.length > 0 && ' Grey ones are still open, at the last price. They do not count yet.'}`, ['Entry', 'Net R', 'Side', 'Exit', 'In', 'Out'],
      list.map(t => Object.assign([when(t.entry_time), signed(t.r), t.side > 0 ? 'Long' : 'Short', open.includes(t) ? 'Open' : EXITS[t.reason], num(t.entry, at), num(t.exit, at)], {cls: open.includes(t) && 'few'})), {left: [2, 3], cls: 'tall'})}</div>`}`;
}
export function paper(run, sessions) {
  const s = sessions.find(s => s.run === run.id), others = sessions.filter(x => x !== s), limits = s ? s.limits : run.monte_carlo?.year_drawdown_r;
  const lines = limits && [cell('Alert at', num(limits[95]) + ' R'), cell('Stops at', num(limits[99]) + ' R')];
  return html`<div class="sets">${s ? session(s, lines) : offer(run, lines)}${s?.figures && traded(run, s)}
    ${s && html`<div>${table(html`<b>What happened</b>The newest first, on your clock.`, ['', ''], s.log.toReversed().map(e => [local(e.at), HAPPENED[e.kind](e)]), {left: [1], cls: 'tall words'})}</div>`}
    ${part('What it cannot tell you', '', html`<p>It is slow to notice trouble. If a strategy that earned 0.15 R a trade stopped working today, the alert would come within a year only 18% of the time with 40 trades a year, 30% with 100 and 42% with 200. This one makes about ${whole(run.figures.net.per_year)} a year.</p>
      <p>In 1 of 20 years the alert comes although nothing has changed. And no alert does not mean that it works.</p>`)}
    ${others.length > 0 && part('Other strategies on paper', '', others.map(o => html`<p><button class="link" data-session="${o.run}">${pair(o)}, ${o.name}</button><br>Started on ${day(o.log[0].at)}. ${brief(o)}</p>`))}</div>`;
}

/* ---------- the printed page ---------- */
const first = (list, n, what) => [list.slice(0, n), list.length > n && `And ${count(list.length - n, what)} more in the terminal.`];
export function report(run) {
  const {data: d, spec, windows: w} = run, {costs: c, sizing: z, kronos: k} = spec, half = Math.ceil(FIGURES.length / 2), names = Object.keys(run.strategy.params);
  const [list, more] = first(w.list, 8, 'window'), [lines, cut] = first(spec.strategy.text.trim().split('\n'), 20, 'line');
  const facts = [['Prices', html`${d.symbol} ${lbl(spec.step / 60)}, ${period(d.first, d.last)}, ${whole(d.bars)} bars, clock ${d.clock}`], ['File', `${d.name}, id ${d.id}`],
    ['Costs', `${c.file_spread ? 'spread of each bar from the file' : `spread ${c.spread} pips`}, slippage ${c.slippage} pips a fill, commission ${c.commission} a lot each way, overnight ${c.funding_long}% (long) and ${c.funding_short}% (short) a year`],
    ['Size', `${z.kind === 'risk' ? `${share(z.risk)} of the account at risk per trade` : `volatility of ${share(z.vol_target, 0)} a year`}, leverage up to ${z.max_leverage}, account of ${whole(spec.equity)} at the start`],
    k && ['Kronos', `${k.history} bars of history, ${k.samples} paths, seed ${k.seed}`], ['Program', `code ${spec.code}${spec.model ? ', model ' + spec.model : ''}`]].filter(Boolean);
  const measured = () => html`${account(run)}
    <section class="halves">${figures(run, FIGURES.slice(0, half), `${count(run.trades.length, 'trade')} ${basis(run)}`)}${figures(run, FIGURES.slice(half), html`Net is after costs, gross before. ${[...new Set(Object.values(run.why))].join(' ')}`)}</section>
    <section class="halves"><div>${!list.length ? html`<p class="small mut">${w.note}</p>` : table(names.length ? `Windows, with the ${names.join(', ')} chosen before each` : 'Windows', ['', names.length ? 'Settings' : '', 'Trades', 'Sum'], list.map(x => [period(...x.test), names.length ? settings(x.params, names) : '', whole(x.trades), inR(x.total_r)]), {note: more})}</div>${costs(run, 'What the costs took')}</section>`;
  return html`<header><h1>${title(run)}</h1><p class="small">${run.kind === 'holdout' ? 'Holdout' : 'Backtest'} of ${run.created}, run ${run.id}</p></header>
    <section class="halves"><div class="stack"><p class="word">${run.trades.length ? run.verdict.word : 'No trades'}</p><p>${run.verdict.text}</p></div>${reasons(run.verdict.reasons, run.warnings)}</section>
    ${run.trades.length ? measured() : html`<section class="halves">${funnel(run)}</section>`}
    <section class="halves"><dl>${facts.map(([name, text]) => html`<dt>${name}</dt><dd>${text}</dd>`)}</dl><pre>${lines.join('\n')}${cut && '\n' + cut}</pre></section>
    <footer>Not financial advice. A backtest describes the past; it promises nothing about the future.</footer>`;
}
