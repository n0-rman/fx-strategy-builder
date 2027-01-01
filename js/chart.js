/* The one chart of the page. Its candles stay: they are set again only for another price file, another timeframe or "Merge candles", and then
   the same dates stay in view. A forecast, trades and indicators are overlays, which come and go without moving the picture. Only the person
   moves it: by hand, by choosing a trade, or with the button that appears while the overlay is out of the picture. */
import {count, lbl, span} from './common.js';

const MAXBARS = 12000;
const lay = {hist: 1, mean: 1, band: 1, paths: 1, trades: 1}, cfg = {sma: {on: 0, p: [20]}, ema: {on: 0, p: [50]}, bb: {on: 0, p: [20, 2]}};
const box = $('#chart'), calm = matchMedia('(prefers-reduced-motion: reduce)'), ease = x => 1 - Math.pow(1 - x, 3);
let chart, candle, hi, lo, mid, axis, ix, paths = [], drawn = [];
let file = null, tf = 0, size = 0, v = [];           /* the prices on the chart; minutes per bar as chosen, per candle on screen; those candles */
let over = {}, past = null;                          /* the overlays, see overlay(); [high, low] of a forecast that lies among the candles */
let drawing = 0, moving = 0;                         /* running animations */

let goal = null;                                     /* the library moves the picture one frame after it was asked to; until then, where it will be */
const range = () => goal || chart.timeScale().getVisibleLogicalRange();
function look(from, to) {
  goal = {from, to};
  chart.timeScale().setVisibleLogicalRange(goal);
  requestAnimationFrame(() => { goal = null; });
}
const line = (color, w = 1, st = 0) => chart.addLineSeries({color, lineWidth: w, lineStyle: st, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false});

/* ---------- moments and places: candle i is drawn from place i - 0.5 to i + 0.5 ---------- */
function at(t) {                                     /* the last candle that starts at or before t */
  let a = 0, b = v.length - 1;
  while (a < b) { const m = a + b + 1 >> 1; if (v[m].time <= t) a = m; else b = m - 1; }
  return a;
}
function place(t) {
  const i = at(t), part = (t - v[i].time) / (size * 60);
  return i - .5 + (i < v.length - 1 ? Math.min(1, part) : part);
}
function moment(x) {
  const i = Math.min(v.length - 1, Math.max(0, Math.floor(x + .5)));
  return v[i].time + (x + .5 - i) * size * 60;
}

/* ---------- candles ---------- */
function resample(c, m) {                            /* longer bars */
  if (m <= file.step) return c;
  const s = m * 60, o = [];
  for (const x of c) {
    const k = Math.floor(x.time / s) * s, l = o[o.length - 1];
    if (l && l.time === k) { l.high = Math.max(l.high, x.high); l.low = Math.min(l.low, x.low); l.close = x.close; l.volume += x.volume; }
    else o.push({time: k, open: x.open, high: x.high, low: x.low, close: x.close, volume: x.volume});
  }
  return o;
}
/* Puts a price file {c: bars, step: minutes, dec: decimals} on the chart. The same file again changes nothing. */
export function put(next) {
  if (!build()) return false;
  if (next !== file) {
    const r = v.length ? range() : null, dates = r && r.to < v.length - 1 && [moment(r.from), moment(r.to)];
    file = next;
    draw(dates && dates[0] >= file.c[0].time && dates[1] <= file.c.at(-1).time && dates);
  }
  return true;
}
function change() {                                  /* another timeframe, or "Merge candles" */
  const r = range();
  draw([moment(r.from), moment(r.to)]);
}
function draw(dates) {                               /* the whole history; "Merge candles" joins neighbours until at most about MAXBARS remain */
  const opts = [file.step, ...[15, 60, 240, 1440].filter(m => m > file.step)], merge = $('#merge');
  if (!opts.includes(tf)) tf = opts.find(m => file.c.length * file.step / m <= MAXBARS) || opts.at(-1);
  if ($('#tfs').textContent !== opts.map(lbl).join('')) $('#tfs').innerHTML = opts.map(m => `<button data-tf="${m}">${lbl(m)}</button>`).join('');
  $$('#tfs button').forEach(b => { b.ariaPressed = +b.dataset.tf === tf; });
  const bars = resample(file.c, tf), n = Math.ceil(bars.length / MAXBARS);
  merge.disabled = n < 2;
  size = merge.checked ? tf * n : tf;
  v = size > tf ? resample(file.c, size) : bars;
  candle.setData(v);
  indicators();
  rules();
  overlays();
  const room = Math.ceil($('#days').value * 1440 / size) + 2, back = Math.min(v.length, Math.max(80, room * 3));
  chart.timeScale().applyOptions({minBarSpacing: Math.min(.5, box.clientWidth / (v.length + room))});    /* zooming out ends when everything is in the picture */
  if (dates) look(place(dates[0]), place(dates[1])); else look(v.length - back, v.length + room);        /* first the latest candles, with room for the forecast */
}

/* ---------- indicators ---------- */
const sma = (c, n) => { const o = []; let s = 0; c.forEach((x, i) => { s += x.close; if (i >= n) s -= c[i - n].close; if (i >= n - 1) o.push({time: x.time, value: s / n}); }); return o; };
const ema = (c, n) => { const k = 2 / (n + 1), o = []; let e; c.forEach((x, i) => { e = i ? x.close * k + e * (1 - k) : x.close; if (i >= n - 1) o.push({time: x.time, value: e}); }); return o; };
function boll(c, n, m) {
  const U = [], M = [], B = [];
  for (let i = n - 1; i < c.length; i++) {
    let s = 0, q = 0;
    for (let j = i - n + 1; j <= i; j++) { s += c[j].close; q += c[j].close * c[j].close; }
    const mu = s / n, sd = Math.sqrt(Math.max(0, q / n - mu * mu)), t = c[i].time;
    M.push({time: t, value: mu}); U.push({time: t, value: mu + m * sd}); B.push({time: t, value: mu - m * sd});
  }
  return [U, M, B];
}
function indicators() {
  const n = k => Math.max(2, Math.round(cfg[k].p[0])) || 2, b = cfg.bb.on ? boll(v, n('bb'), cfg.bb.p[1] || 2) : [[], [], []];
  ix.sma.setData(cfg.sma.on ? sma(v, n('sma')) : []); ix.ema.setData(cfg.ema.on ? ema(v, n('ema')) : []);
  ix.bbU.setData(b[0]); ix.bbM.setData(b[1]); ix.bbL.setData(b[2]);
}

/* The indicators of a strategy: {time, step: seconds, lines: [{values}]}. Each value stands at the candle in which its bar ended. They have no say in the
   scale, so the candles stay where they are. The strokes are those of the curves in js/results.js. */
const PENS = [['#000000', 2, 0], ['#000000', 2, 2], ['#767676', 1, 0], ['#000000', 2, 1], ['#767676', 1, 2], ['#767676', 1, 1]];
function rules() {
  const {time = [], step, lines = []} = over.lines || {}, slots = lines.length ? time.map(t => v[at(t + step - 1)].time) : [];
  while (drawn.length) chart.removeSeries(drawn.pop());
  drawn = lines.map(({values}, i) => {
    const s = line(...PENS[i % PENS.length]), points = [];
    s.applyOptions({autoscaleInfoProvider: () => null});
    values.forEach((value, k) => {
      if (value === null) return;
      if (points.at(-1)?.time === slots[k]) points.at(-1).value = value; else points.push({time: slots[k], value});
    });
    s.setData(points);
    return s;
  });
}

/* ---------- overlays ---------- */
/* What the tool in front draws over the candles.  forecast: {times, low, mid, high, paths, step: minutes, from: {time, value}}, from being the bar
   it was made at.  quiet: that forecast belongs to the other tool. It is not drawn but keeps its room in both scales, so changing tools does not
   move a single candle.  trades: those to mark.  chosen: the one shown with its levels.  lines: see rules(). */
export function overlay(next, animate) {
  const same = next.forecast === over.forecast && !drawing, other = next.lines !== over.lines;
  over = next;
  if (other) rules();
  if (same) layers(); else overlays();
  if (animate) reveal();
}
function overlays() {
  cancelAnimationFrame(drawing);
  drawing = 0;
  const f = over.forecast, r = range();
  while (paths.length > (f ? f.paths.length : 0)) chart.removeSeries(paths.pop());
  while (f && paths.length < f.paths.length) paths.push(line('transparent'));
  axis.setData(f ? later(f) : []);
  const lines = f ? curves(f) : [[mid, []], [hi, []], [lo, []]];
  past = over.chosen && f && !over.quiet ? lines.slice(1, 3).map(([, points]) => points) : null;
  lines.forEach(([s, points]) => s.setData(past && (s === hi || s === lo) ? [] : points));
  layers();
  if (r) look(r.from, r.to);                         /* the library moves the picture when slots are added or removed at the right */
}
function layers() {
  const f = over.forecast, drawn = !!f && !over.quiet;
  candle.applyOptions({visible: !!lay.hist});
  mid.applyOptions({visible: !!lay.mean, color: drawn ? '#000000' : 'transparent', lastValueVisible: drawn && !over.chosen, crosshairMarkerVisible: drawn});
  [hi, lo].forEach(s => s.applyOptions({visible: !!lay.band}));
  paths.forEach(s => s.applyOptions({visible: !!lay.paths, color: drawn ? 'rgba(0,0,0,.2)' : 'transparent'}));
  fade(drawn ? 1 : 0);
  signs = lay.trades ? marks() : [];
  $('#note').textContent = `1 candle = ${span(size)}${size > file.step ? ` (merged from ${file.step}-minute data)` : ''}.` +
    (drawn && !over.chosen ? ` The ${f.times.length * f.step / 1440}-day forecast is drawn to the same scale: ${count(later(f).length, 'candle')} wide.` : '');
  levels.update();
  lookout();
}
/* The chart gives every time slot the same width, so the forecast has to use the same slots as the candles. */
const slotOf = t => { const s = size * 60, last = v.at(-1).time; return last + Math.floor((t - last) / s) * s; };
function later(f) {                                  /* every slot from the last candle to the end of the forecast */
  const o = [];
  let k = v.at(-1).time;
  for (const t of f.times) for (let s = t; s < t + f.step * 60; s += size * 60) if (slotOf(s) > k) o.push({time: k = slotOf(s)});
  return o;
}
function curves(f) {                                 /* [series, points]; each value is a close, so it sits in the slot where its step ends */
  const first = {time: v[at(f.from.time)].time, value: f.from.value}, beyond = v.at(-1).time + size * 60;
  const slot = f.times.map(t => { const end = t + f.step * 60 - 1, c = v[at(end)].time; return end >= beyond ? slotOf(end) : end < c + size * 60 ? c : 0; });    /* 0: the market was closed then */
  const points = a => { const o = [first]; slot.forEach((k, i) => { const q = o.at(-1); if (k <= first.time) return; if (q.time === k) q.value = a[i]; else o.push({time: k, value: a[i]}); }); return o; };
  return [[mid, points(f.mid)], [hi, points(f.high)], [lo, points(f.low)], ...paths.map((s, i) => [s, points(f.paths[i])])];
}
function fade(b) {                                   /* the range, from 0 (invisible) to 1 */
  const edge = `rgba(0,0,0,${b})`, shade = `rgba(0,0,0,${.12 * b})`, white = `rgba(255,255,255,${b})`;
  hi.applyOptions({topColor: shade, bottomColor: shade, lineColor: edge});
  lo.applyOptions({topColor: white, bottomColor: white, lineColor: edge});
}
function reveal() {                                  /* draws a new forecast from left to right; the range fades in behind the mean path */
  if (calm.matches) return;
  const all = curves(over.forecast), n = all[0][1].length, t0 = performance.now(), r = range();
  let shown = Math.min(2, n);
  all.forEach(([s, points]) => s.setData(points.slice(0, shown)));
  look(r.from, r.to);
  fade(0);
  drawing = requestAnimationFrame(function step(now) {      /* adds only the new points each frame instead of redrawing every line */
    const p = Math.min(1, Math.max(0, (now - t0) / 2600)), upto = Math.ceil(n * ease(p));
    for (; shown < upto; shown++) all.forEach(([s, points]) => s.update(points[shown]));
    fade(ease(Math.max(0, (p - .25) / .75)));
    drawing = p < 1 && requestAnimationFrame(step);
  });
}

/* ---------- trades ---------- */
const tint = t => t.side > 0 ? '#1559d6' : '#d11f1f';      /* bought blue, sold red; terminal.css has the same two for the key */
let signs = [];                                      /* what marks() found; drawn here and not by the library, whose arrows change with the zoom */
function marks() {                                   /* an arrow where a trade begins and a small square where it ends; the chosen one is larger */
  const list = new Set([...over.trades || [], ...over.chosen ? [over.chosen] : []]), taken = {};
  const sign = (t, time, below, arrow) => {          /* `off`: pixels from the candle, further out where another sign is already */
    const i = at(time), big = arrow && t === over.chosen ? 1.5 : 1, key = i + (below ? 'b' : 'a'), off = taken[key] || 4;
    taken[key] = off + (arrow ? 18 * big : 7) + 3;
    return {t, i, below, arrow, big, off};
  };
  return [...list].flatMap(t => [sign(t, t.entry_time, t.side > 0, true), ...t === over.chosen ? [] : [sign(t, t.exit_time, t.side < 0, false)]]);
}
function spot({i, below, off}) {                     /* the end of the sign that is next to the candle */
  return [chart.timeScale().logicalToCoordinate(i), candle.priceToCoordinate(below ? v[i].low : v[i].high) + (below ? off : -off)].map(Math.round);      /* whole pixels, or the edges would blur differently at every zoom */
}
const ARROW = [[0, 0], [8, 9], [3, 9], [3, 18], [-3, 18], [-3, 9], [-8, 9]];      /* pixels; its tip points up */
function signed({context: c, mediaSize: {width}}) {
  for (const s of signs) {
    const [x, y] = spot(s), way = s.below ? 1 : -1;
    if (x < -10 || x > width + 10) continue;
    c.fillStyle = tint(s.t);
    c.beginPath();
    if (s.arrow) ARROW.forEach(([dx, dy]) => c.lineTo(x + dx * s.big, y + way * dy * s.big));
    else c.rect(x - 3.5, y, 7, 7 * way);
    c.fill();
  }
}
/* The chosen trade: a hairline at the moment of the decision, its levels from the entry to the exit, and a square at the price it ended at.
   The library itself has no such lines. */
const levels = {
  attached({requestUpdate}) { this.update = requestUpdate; },
  paneViews: () => pane,
  hitTest(x, y) {                                    /* the sign under the pointer */
    const s = signs.findLast(one => {
      const [sx, sy] = spot(one), deep = (y - sy) * (one.below ? 1 : -1);
      return Math.abs(x - sx) <= 8 * one.big && deep >= -2 && deep <= (one.arrow ? 18 * one.big : 7) + 2;
    });
    return s ? {externalId: s.t.n, zOrder: 'normal'} : null;
  },
  autoscaleInfo(from, to) {
    const t = over.chosen;
    if (!t || at(t.signal) > to || at(t.exit_time) < from) return null;
    const prices = [...lay.trades ? [t.entry, t.exit, t.stop, t.target ?? t.entry] : [], ...past && lay.band ? past.flat().map(p => p.value) : []];
    return prices.length ? {priceRange: {minValue: Math.min(...prices), maxValue: Math.max(...prices)}} : null;
  },
};
const pane = [{zOrder: () => 'bottom', renderer: () => ({draw: target => past && lay.band && target.useMediaCoordinateSpace(expected)})},
  {renderer: () => ({draw: target => target.useMediaCoordinateSpace(signed)})},
  {renderer: () => ({draw: target => lay.trades && over.chosen && target.useMediaCoordinateSpace(trade)})}];
function expected({context: c}) {                    /* the range of a past forecast, under the candles that came true */
  const [high, low] = past.map(points => points.map(p => [chart.timeScale().timeToCoordinate(p.time), candle.priceToCoordinate(p.value)]));
  const trace = points => { c.beginPath(); points.forEach(p => c.lineTo(...p)); };
  Object.assign(c, {fillStyle: 'rgba(0,0,0,.12)', strokeStyle: '#000000', lineWidth: 1});
  trace([...high, ...[...low].reverse()]); c.fill();
  c.setLineDash([2, 2]);
  trace(high); c.stroke(); trace(low); c.stroke();
}
function trade({context: c, mediaSize: {width, height}}) {
  const t = over.chosen, zero = chart.timeScale().logicalToCoordinate(0), gap = chart.timeScale().logicalToCoordinate(1) - zero;
  const x = place => zero + place * gap, crisp = p => Math.round(p) + .5, y = price => candle.priceToCoordinate(price);
  const from = crisp(x(place(t.entry_time))), to = Math.max(from + 12, x(at(t.exit_time) + .5));
  if (from > width || to < 0) return;
  const stroke = (x1, y1, x2, y2, dash = []) => { c.setLineDash(dash); c.beginPath(); c.moveTo(x1, y1); c.lineTo(x2, y2); c.stroke(); };
  const write = (text, x, y) => { c.save(); c.setLineDash([]); Object.assign(c, {strokeStyle: '#ffffff', lineWidth: 5, lineJoin: 'round'}); c.strokeText(text, x, y); c.restore(); c.fillText(text, x, y); };      /* a white rim keeps it readable over candles */
  Object.assign(c, {font: '12px "IBM Plex Mono", monospace', textBaseline: 'middle', strokeStyle: '#000000', fillStyle: '#000000', lineWidth: 1});
  stroke(from, 0, from, height);
  write('Signal', from + 5, 12);
  const rows = [['Target', t.target, [4, 4]], ['Entry', t.entry, []], ['Stop', t.stop, [4, 4]]].filter(([, price]) => price != null)
    .map(([text, price, dash]) => ({text, y: y(price), dash})).sort((a, b) => a.y - b.y);
  let below = -Infinity;
  for (const r of rows) {                            /* labels keep their distance where levels are close */
    stroke(from, crisp(r.y), to, crisp(r.y), r.dash);
    below = Math.max(r.y, below + 17);
    write(r.text, Math.min(to + 6, width - c.measureText(r.text).width - 4), below);
  }
  c.fillStyle = tint(t);
  c.fillRect(x(at(t.exit_time)) - 4, y(t.exit) - 4, 8, 8);
}

/* ---------- finding the overlay ---------- */
function extent() {                                  /* first and last place of the chosen trade, or of the forecast; null when there is neither */
  const t = over.chosen, f = over.quiet ? null : over.forecast;
  if (t) return [at(t.signal), Math.max(at(t.exit_time), f ? at(f.times.at(-1)) : 0)];
  return f && [v.length - 1, v.length - 1 + later(f).length];
}
function lookout() {
  const e = extent(), r = range();
  $('#find').hidden = !e || !r || r.from <= e[0] && r.to >= e[1] - .5;
  $('#find').textContent = over.chosen ? 'Show trade' : 'Show forecast';
}
/* Moves the picture to the overlay. The zoom changes only where the overlay would be cramped (wider than 60% of the picture) or tiny (below 80 px). */
export function bring() {
  const [a, b] = extent(), r = range(), long = b - a + 1, wide = r.to - r.from, px = box.clientWidth;
  const width = long > wide * .6 ? long * 3 : long / wide * px < 80 ? Math.min(wide, Math.max(long / 120, 1 / 14) * px) : wide;      /* then 120 px, but no candle wider than 14 */
  if (width === wide && r.from <= a && r.to >= b) return;
  if (over.chosen) glide((a + b - width) / 2, (a + b + width) / 2); else glide(b + 2 - width, b + 2);
}
function glide(from, to) {
  const r = range(), t0 = performance.now(), wide = to - from;
  cancelAnimationFrame(moving);
  if (calm.matches || Math.abs(from - r.from) > 4 * wide) return look(from, to);
  moving = requestAnimationFrame(function step(now) {
    const p = ease(Math.min(1, Math.max(0, (now - t0) / 350)));
    look(r.from + (from - r.from) * p, r.to + (to - r.to) * p);
    if (p < 1) moving = requestAnimationFrame(step);
  });
}

/* ---------- the chart itself ---------- */
function build() {
  if (chart) return true;
  if (!window.LightweightCharts) return false;
  chart = LightweightCharts.createChart(box, {width: box.clientWidth, height: box.clientHeight,
    layout: {background: {color: '#ffffff'}, textColor: '#000', fontFamily: 'IBM Plex Mono, monospace'},
    grid: {vertLines: {color: '#f0f0f0'}, horzLines: {color: '#f0f0f0'}},
    rightPriceScale: {borderColor: '#dddddd'}, timeScale: {borderColor: '#dddddd', timeVisible: true, secondsVisible: false, shiftVisibleRangeOnNewBar: false}});
  candle = chart.addCandlestickSeries({upColor: '#ffffff', downColor: '#000000', borderUpColor: '#000000', borderDownColor: '#000000', wickUpColor: '#000000', wickDownColor: '#000000'});
  candle.attachPrimitive(levels);
  const band = c => chart.addAreaSeries({lineColor: '#000000', lineWidth: 1, lineStyle: 2, topColor: c, bottomColor: c, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false});
  hi = band('rgba(0,0,0,0.12)'); lo = band('#ffffff');      /* high band shaded, low band painted white, so only the range between them stays shaded */
  mid = chart.addLineSeries({color: '#000000', lineWidth: 2, priceLineVisible: false});
  axis = line('transparent');                        /* holds no prices, only the time slots the forecast covers */
  ix = {sma: line('#555555'), ema: line('#1a56db'), bbU: line('#9a6700'), bbM: line('#9a6700', 1, 2), bbL: line('#9a6700')};
  chart.subscribeCrosshairMove(p => {
    const d = p.seriesData?.get(candle);
    $('#ohlc').textContent = d ? ['open', 'high', 'low', 'close'].map(k => k[0].toUpperCase() + ' ' + d[k].toFixed(file.dec)).join('   ') : '';
    box.style.cursor = p.hoveredObjectId ? 'pointer' : '';
  });
  chart.subscribeClick(p => { if (p.hoveredObjectId) dispatchEvent(new CustomEvent('trade', {detail: p.hoveredObjectId})); });
  chart.timeScale().subscribeVisibleLogicalRangeChange(lookout);
  new ResizeObserver(() => chart.applyOptions({width: box.clientWidth, height: box.clientHeight})).observe(box);      /* hidden, it reports 0, which the library ignores */
  ['pointerdown', 'wheel'].forEach(type => box.addEventListener(type, () => cancelAnimationFrame(moving), {capture: true, passive: true}));
  tools();
  return true;
}
function tools() {
  const boxes = list => list.map(([k, l]) => `<label><input type="checkbox" data-l="${k}" checked>${l}</label>`).join('');
  $('#lay').innerHTML = boxes([['hist', 'History'], ['mean', 'Mean'], ['band', 'Range'], ['paths', 'Paths']]);
  $('#marks').innerHTML = boxes([['trades', 'Trades']]) + '<span class="sides"><b>▲</b> Buy <b>▼</b> Sell <b>■</b> End</span>';
  $('#ind').innerHTML = [['sma', 'SMA'], ['ema', 'EMA'], ['bb', 'Bollinger']].map(([k, l]) => `<label><input type="checkbox" data-i="${k}">${l}` +
    cfg[k].p.map((p, i) => `<input type="number" aria-label="${l}${i ? ' deviation' : ' period'}" data-k="${k}" data-n="${i}" value="${p}" min="${i ? .5 : 2}" step="${i ? .5 : 1}">`).join('') + '</label>').join('');
  $('#tfs').onclick = e => { const m = +e.target.dataset.tf; if (m && m !== tf) { tf = m; change(); } };
  $('#merge').onchange = change;
  $('#lay').onchange = $('#marks').onchange = e => { lay[e.target.dataset.l] = e.target.checked; layers(); };
  $('#ind').onchange = e => { const t = e.target; if (t.dataset.i) cfg[t.dataset.i].on = t.checked ? 1 : 0; else if (+t.value > 0) cfg[t.dataset.k].p[+t.dataset.n] = +t.value; indicators(); };
  $('#find').onclick = bring;
}
