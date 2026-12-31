/* FORM of a strategy. The text is the strategy: the form reads it, shows what it can, and changes only the lines a person changes. What it cannot show
   stays a line of text. A place in the text has the name the server gives it when it finds a problem there: "stop", "params ema_fast", "manage trail". */
import {html} from './common.js';

const RULES = ['entry_long', 'entry_short', 'exit_long', 'exit_short'], SECTIONS = ['manage', 'params', 'defaults', 'kronos'];
const ORDER = ['name', ...RULES, 'stop', 'target', 'target_r', 'risk_per_trade', 'timeframe', 'require', ...SECTIONS];
const COMPARE = {__proto__: null, '>': 'is above', '<': 'is below', '>=': 'is at least', '<=': 'is at most', crosses_above: 'crosses above', crosses_below: 'crosses below', '==': 'is', '!=': 'is not'};
const SIGNS = {__proto__: null, '': 'as it is', '*': 'times', '/': 'divided by', '+': 'plus', '-': 'minus'};
export const EMPTY = `name: New strategy
entry_long: "close > highest(20)"
stop: "atr(14) * 1.5"
target_r: 2
risk_per_trade: 0.01
`;
const box = $('#form');
let words = new Map(), keys = new Map(), written;    /* the words of the language, the lines below manage, and who wants to know of a change */
let file = null, now = '', past = [], later = [];    /* the strategy in the form, its text, and the texts before and after it */
let faults = [], slip = null, choosing = null;       /* what the server found, a number that was none, and the open list: {key, i, side, query} */

/* ---------- the text: lines, and what stands where ---------- */
const LINE = /^(\s*)([\w ]*\w)\s*:(?=\s|$)/, VALUE = /^(\s*)("(?:[^"\\]|\\.)*"|'[^']*'|\[[^\]"'#]*\]|[^\s"'[\]{}&*!|>%@`#,][^#]*?)?(\s+#.*|\s*)$/;
function read(text) {                                /* {rows, found}: found has {n, to, head, value, quote, tail} by place; `raw` if only a person can read it */
  const rows = text.split('\n'), found = new Map();
  let top = '';
  rows.forEach((row, n) => {
    if (/^\s*(#|$)/.test(row)) return;
    const [start, indent, name] = LINE.exec(row) || [''], word = name?.toLowerCase().replace(/\s+/g, ' ');
    const [, gap = '', given = '', tail = ''] = VALUE.exec(row.slice(start.length)) || [null], quote = /^["']/.test(given) ? given[0] : '';
    const entry = {n, to: n + 1, head: start + gap, value: given, quote, tail, raw: !name || VALUE.exec(row.slice(start.length)) === null};
    if (quote) try { entry.value = quote === '"' ? JSON.parse(given) : given.slice(1, -1); } catch { entry.raw = true; }
    if (/^\s/.test(row) && top) {
      const above = found.get(top);
      above.to = n + 1;
      if (!SECTIONS.includes(top) || above.value || above.raw) return above.raw = true;
      const last = [...found.values()].at(-1);
      if (!name && last !== above && last.raw) return last.to = n + 1;      /* the second line of a list */
      entry.raw ||= !given;
      const where = `${top} ${word}`;
      return found.set(entry.raw || found.has(where) ? `${top} ?${n}` : where, entry);
    }
    top = !name || found.has(word) ? '?' + n : word;
    found.set(top, entry);
  });
  return {rows, found};
}
const below = (found, top) => [...found.keys()].filter(where => where.startsWith(top + ' '));
const isRule = where => where === 'require' || ['condition', 'distance'].includes(kind(where));

function put(text, where, value) {                   /* the text with another value there; everything else keeps its place */
  const {rows, found} = read(text), old = found.get(where), [top, name] = where.split(' ');
  let quote = old ? old.quote : isRule(where) ? '"' : '';
  if (where === 'name') { if (quote || !/^[a-z_][\w ]*$/i.test(value)) [value, quote] = [JSON.stringify(value), '']; }
  else if (isRule(where)) { value = value.replace(/["'\\]/g, ''); if (/[#:{}&|!%@`]/.test(value)) quote ||= '"'; }
  value = quote + value + quote;
  if (name && found.get(top)?.value) return text;     /* a section on one line is left to the person */
  if (old) {
    const row = rows[old.n], tail = old.tail.trim() ? old.tail.replace(/^\s+/, gap => ' '.repeat(Math.max(2, row.length - old.tail.length + gap.length - old.head.length - value.length))) : old.tail;
    rows[old.n] = old.head + (/\s$/.test(old.head) ? '' : ' ') + value + tail;      /* a note behind it stays in its column */
    return rows.join('\n');
  }
  const section = name && found.get(top), before = ORDER.slice(0, ORDER.indexOf(top)).findLast(key => found.has(key));
  const at = section ? section.to : before ? found.get(before).to : [...found.values()][0]?.n ?? 0;
  const indent = section && below(found, top).length ? /^\s*/.exec(rows[found.get(below(found, top).at(-1)).n])[0] : '  ';
  rows.splice(at, 0, ...!name ? [`${top}: ${value}`] : section ? [`${indent}${name}: ${value}`] : [...rows[at - 1]?.trim() ? [''] : [], top + ':', `  ${name}: ${value}`]);
  return rows.join('\n');
}
function cut(text, where) {                          /* the text without that line, and without a heading that has nothing below it any more */
  const {rows, found} = read(text), [top, name] = where.split(' '), alone = name && found.has(where) && below(found, top).length === 1;
  const old = found.get(alone ? top : where);
  if (!old) return text;
  rows.splice(old.n, old.to - old.n);
  if (alone && !rows[old.n - 1]?.trim() && !rows[old.n]?.trim()) rows.splice(old.n - 1, 1);
  return rows.join('\n');
}
export const withName = (text, name) => put(text, 'name', name);
export const withDefaults = (text, params) => Object.entries(params).reduce((text, [name, value]) => put(text, 'defaults ' + name, String(value)), text);

/* ---------- rules: parts joined by and / or; a part is {text, left, cmp, right}, without `left` if the form cannot show it ---------- */
const TOKEN = /\s*((?:\d+\.?\d*|\.\d+)(?:e[-+]?\d+)?(?![\w.])|[a-z_]\w*|[<>=!]=|[-+*/()<>,])/y;
function tokens(text) {
  const out = [], end = text.trimEnd().length;
  TOKEN.lastIndex = 0;
  while (TOKEN.lastIndex < end) {
    const token = TOKEN.exec(text)?.[1];
    if (!token) return null;
    out.push({token, end: TOKEN.lastIndex});
  }
  return out;
}
const NUMBER = /^-?(\d+\.?\d*|\.\d+)(e[-+]?\d+)?$/, bare = atom => atom.replace(/^-/, '');
function readSide(left, params) {                    /* a word with its numbers, or a number; then perhaps a sign and one more number */
  const atom = () => { const sign = left[0] === '-' ? left.shift() : '', x = left.shift(); return NUMBER.test(x) || params.has(x) ? sign + x : null; };
  const out = {}, many = words.get(left[0])?.args.length;
  if (many === undefined) out.number = atom();
  else {
    out.word = left.shift();
    out.args = [];
    if (many) {
      let next = left.shift();
      while (next === (out.args.length ? ',' : '(')) { out.args.push(atom()); next = left.shift(); }
      if (next !== ')' || out.args.length !== many || out.args.includes(null)) return null;
    }
  }
  if (left[0] in SIGNS) { out.op = left.shift(); out.by = atom(); }
  return out.number === null || out.by === null ? null : out;
}
const writeSide = s => (s.word ? s.word + (s.args.length ? `(${s.args.join(', ')})` : '') : s.number) + (s.op ? ` ${s.op} ${s.by}` : '');
const isShape = s => words.get(s.word)?.kind === 'condition';
function readPart(text, params) {
  const left = tokens(text.toLowerCase())?.map(t => t.token) || [], a = readSide(left, params);
  if (!a || isShape(a) && (a.op || left.length)) return {text};
  if (!left.length) return {text, left: a};
  const cmp = left.shift(), b = cmp in COMPARE && readSide(left, params);
  return b && !left.length && !isShape(b) ? {text, left: a, cmp, right: b} : {text};
}
const writePart = p => writeSide(p.left) + (p.right ? ` ${p.cmp} ${writeSide(p.right)}` : '');
function readRule(text, params) {
  const parts = [], joins = new Set();
  let depth = 0, from = 0;
  for (const {token, end} of tokens(text.toLowerCase()) || []) {
    depth += token === '(' ? 1 : token === ')' ? -1 : 0;
    if (depth || token !== 'and' && token !== 'or') continue;
    joins.add(token);
    parts.push(text.slice(from, end - token.length));
    from = end;
  }
  const mixed = joins.size > 1;                      /* that needs brackets first, which the server says */
  return {join: mixed ? 'and' : [...joins][0] || 'and', parts: (mixed ? [text] : [...parts, text.slice(from)]).map(part => {
    const p = readPart(part.trim(), params);
    return p.left && !p.right && !isShape(p.left) ? {text: p.text} : p;
  })};
}

/* ---------- one place of the open strategy ---------- */
const paramsOf = ({found}) => new Set(below(found, 'params').map(where => where.slice(7)).filter(name => name[0] !== '?'));
const kind = where => where === 'target_r' ? 'number' : where.startsWith('manage ') ? keys.get(where.slice(7))?.kind : RULES.includes(where) ? 'condition' : ['stop', 'target'].includes(where) ? 'distance' : '';
function model(where, doc = read(now)) {
  const text = doc.found.get(where)?.value ?? '', params = paramsOf(doc);
  if (kind(where) === 'condition') return readRule(text, params);
  const part = given => { const p = readPart(given.trim(), params); return p.right || p.left && isShape(p.left) || kind(where) !== 'distance' && (p.left?.word || p.left?.op) ? {text: p.text} : p; };
  return {parts: kind(where) === 'hours' ? text.replace(/^\[|\]$/g, '').split(',').map(part) : [part(text)]};
}
const joined = (where, {join, parts}) => kind(where) === 'hours' ? `[${parts.map(p => p.text).join(', ')}]` : parts.map(p => p.text).join(` ${join} `);
const ruled = ({found}) => [...found].filter(([where]) => !['name', 'params', 'defaults', 'kronos'].includes(where.split(' ')[0])).map(([where, e]) => SECTIONS.includes(where) ? {...e, to: e.n + 1} : e);      /* the lines that can use a parameter */
const uses = (doc, name) => ruled(doc).some(e => doc.rows.slice(e.n, e.to).some(row => new RegExp(`\\b${name}\\b`, 'i').test(row.replace(/\s#.*/, ''))));
function values(doc, name) {                         /* [from, to, step] or [value], and the value of a single run */
  const range = doc.found.get('params ' + name).value.replace(/^\[|\]$/g, '').split(',').map(x => x.trim()), [a, b, step] = range.map(Number);
  const middle = range.length < 3 ? range[0] : String(+(a + step * (Math.floor((b - a) / step + 1e-9) + 1 >> 1)).toPrecision(12));
  return {range, value: doc.found.get('defaults ' + name)?.value ?? middle};
}

function change(text) {                              /* one step of the person */
  const before = read(now), after = read(text);
  for (const name of paramsOf(before)) if (uses(before, name) && !uses(after, name)) text = cut(cut(text, 'params ' + name), 'defaults ' + name);      /* nothing uses it any more */
  slip = null;
  if (text === now) return draw();
  past.push(now);
  later = [];
  now = text;
  written(text);
}
function save(where, m, i) {                         /* `i`: the part that was changed; the others stay as they were written */
  const p = m.parts[i], params = paramsOf(read(now));
  if (p?.left && writePart(p) !== (was => was.left && writePart(was))(readPart(p.text || '', params))) p.text = writePart(p);
  change(m.parts.length ? put(now, where, joined(where, m)) : cut(now, where));
}
function step(from, to) {
  if (!from.length) return;
  to.push(now);
  [now, slip, choosing] = [from.pop(), null, null];
  written(now);
  if (document.activeElement === document.body || document.activeElement.disabled) ($('#back-step:enabled') || $('#next-step')).focus();      /* what had the focus is gone */
}

/* ---------- numbers that become parameters, and back ---------- */
const tidy = x => String(+x.toPrecision(10));
function around(x, whole, low = -Infinity, high = Infinity) {      /* a range with x in it, two steps to each side where there is room */
  const power = 10 ** Math.floor(Math.log10(Math.abs(x) || 1)), by = whole ? Math.max(1, Math.round(Math.abs(x) / 5)) : Math.abs(x) / power >= 5 ? power : power / 2;
  const least = x > 0 ? Math.max(low, by / 1e6) : low;
  const [from, to] = [-1, 1].map(way => [2, 1, 0].map(n => x + way * n * by).find(v => v >= least - 1e-12 && v <= high) ?? x);
  return from < to ? `[${tidy(from)}, ${tidy(to)}, ${tidy(by)}]` : tidy(x);
}
function vary(at) {
  const m = model(at.where), s = m.parts[at.i][at.side], x = +slotOf(s, at.slot), arg = words.get(s.word)?.args[at.slot], own = keys.get(at.where.slice(7));
  const {found} = read(now), base = arg ? `${s.word}_${arg.name === 'n' ? 'bars' : arg.name}` : own ? `${at.where.slice(7)}_value` : at.where === 'stop' ? 'stop_size' : at.where.startsWith('target') ? 'target_size'
    : `${s.word || m.parts[at.i][at.side === 'left' ? 'right' : 'left']?.word || 'my'}_level`;
  let name = base;
  for (let n = 2; found.has('params ' + name); n++) name = `${base}_${n}`;
  const near = at.side && m.parts[at.i][at.side === 'left' ? 'right' : 'left']?.word, whole = arg || own?.kind === 'whole' || own?.kind === 'hours' || words.get(near)?.group === 'Time';
  slotOf(s, at.slot, name);
  m.parts[at.i].text = writePart(m.parts[at.i]);
  let text = put(put(now, at.where, joined(at.where, m)), 'params ' + name, around(x, whole, arg?.low ?? own?.low, arg?.high ?? own?.high));
  change(put(text, 'defaults ' + name, tidy(x)));
}
function fix(name) {
  const doc = read(now), {value} = values(doc, name);
  for (const e of ruled(doc)) for (let n = e.n; n < e.to; n++)
    doc.rows[n] = doc.rows[n].replace(/^(.*?:)?(.*?)(\s#.*)?$/, (_, head = '', rule, note = '') => head + rule.replace(new RegExp(`\\b${name}\\b`, 'gi'), value) + note);
  change(cut(cut(doc.rows.join('\n'), 'params ' + name), 'defaults ' + name));
}
function slotOf(s, slot, value) {                    /* the number at a slot of a side; with a value it is replaced */
  const [where, key] = slot === 'number' || slot === 'by' ? [s, slot] : [s.args, slot];
  return value === undefined ? where[key] : where[key] = value;
}

/* ---------- the other side ---------- */
const TWINS = [['high', 'low'], ['highest', 'lowest'], ['prev_high', 'prev_low'], ['fractal_high', 'fractal_low'], ['plus_di', 'minus_di'], ['bulls', 'bears'], ['pin_bar_up', 'pin_bar_down']];
const TWIN = Object.fromEntries(TWINS.flatMap(([a, b]) => [[a, b], [b, a]]));
const SAME = ['adx', 'plus_di', 'minus_di', 'atr', 'stdev', 'volume', 'average_volume', 'facilitation', 'hour', 'weekday', 'kronos_width'];      /* mean the same for a long and a short */
const ENDS = {rsi: 100, stochastic: 100, stochastic_signal: 100, mfi: 100, williams: -100, demarker: 1, kronos_prob_up: 1};      /* lowest plus highest value; the rest swings around 0 */
const FLIP = {'>': '<', '<': '>', '>=': '<=', '<=': '>=', crosses_above: 'crosses_below', crosses_below: 'crosses_above'}, TURNED = {'+': '-', '-': '+', '*': '/', '/': '*'};
function mirrored(p) {                               /* the condition for the other side, null if there is no simple one */
  if (!p.left) return null;
  const lead = p.left.word || p.right?.word, twin = s => ({...s, word: TWIN[s.word] || s.word});
  if (!lead) return null;
  if (isShape(p.left)) return {left: twin(p.left)};
  const same = SAME.includes(lead), price = words.get(lead).scale === 'price', ends = ENDS[lead] ?? 0;
  const turn = s => {
    if (s.word) {
      if (SAME.includes(s.word) !== same) return null;
      if (same || !s.op) return twin(s);
      if (!price && '*/'.includes(s.op)) return ends ? null : twin(s);
      return {...twin(s), op: TURNED[s.op]};
    }
    if (same) return s;
    if (price) return null;
    if (s.op) return s.op === '-' && +s.number === ends ? {number: s.by} : null;
    if (NUMBER.test(s.number)) return {number: tidy(ends - s.number)};
    return ends ? {number: String(ends), op: '-', by: s.number} : {number: s.number[0] === '-' ? bare(s.number) : '-' + s.number};
  };
  const left = turn(p.left), right = turn(p.right);
  return left && right && {left, cmp: same ? p.cmp : FLIP[p.cmp] || p.cmp, right};
}
function mirror(from, to) {
  let text = now;
  for (const rule of ['entry_', 'exit_']) {
    if (!read(now).found.has(rule + from)) { text = cut(text, rule + to); continue; }
    const m = model(rule + from), parts = m.parts.map(mirrored), odd = parts.indexOf(null);
    if (odd >= 0) { slip = {where: rule + from, i: odd, message: `The form cannot turn "${m.parts[odd].text}" around. Nothing was mirrored. Write the other side yourself.`}; return draw(); }
    text = put(text, rule + to, parts.map(writePart).join(` ${m.join} `));
  }
  change(text);
}

/* ---------- the form as HTML ---------- */
const why = list => list.map(text => html`<p class="why bad">${text}</p>`);
const about = where => [...faults.filter(p => p.where === where), ...slip?.where === where ? [slip] : []];
function culprit(parts, p) {                         /* which condition of a rule a problem is about, -1 if that is not clear */
  if (p.i !== undefined) return p.i;
  const message = p.message.toLowerCase(), said = [...message.matchAll(/"([^"]+)"/g)].map(m => m[1]);
  const hits = parts.map((part, i) => [part.text.toLowerCase().replace(/\s+/g, ' '), i]).filter(([text]) => said.some(q => text.includes(q)) || (text.match(/[a-z_]\w*/g) || []).some(w => words.has(w) && message.split(/\W+/).includes(w)));
  return parts.length === 1 ? 0 : hits.length === 1 ? hits[0][1] : -1;
}
const place = (where, i, side) => choosing && choosing.where === where && choosing.i === i && choosing.side === side;
function number(value, slot, label, doc) {
  const name = bare(value), used = paramsOf(doc).has(name), closed = ['params', 'defaults'].some(top => doc.found.get(top)?.value || doc.found.get(top)?.raw);
  return html`<span class="num"><input data-slot="${slot}" value="${value}" size="${Math.max(3, value.length)}" aria-label="${label}" autocomplete="off" autocapitalize="off" spellcheck="false">${
    used ? html`<button class="link" data-do="fix" data-name="${name}" aria-label="Make ${name} a fixed number again">fix</button>` : !closed && html`<button class="link" data-do="vary" aria-label="Test a range of values instead of ${value}">vary</button>`}</span>`;
}
function sideView(s, side, where, i, doc) {
  const args = words.get(s.word)?.args || [], name = s.word || 'number', plain = ['number', 'whole', 'hours'].includes(kind(where));
  return html`<span class="part" data-side="${side}">${!plain && html`<button class="word" data-do="choose" aria-expanded="${!!place(where, i, side)}" title="${words.get(s.word)?.says}">${name}</button>`}${
    s.word ? args.map((a, k) => number(s.args[k], k, `${s.word}, ${a.name === 'n' ? 'bars' : a.name}`, doc)) : number(s.number, 'number', 'Number', doc)}${s.op && html`<span>${SIGNS[s.op]}</span>${number(s.by, 'by', `${name}, ${SIGNS[s.op]}`, doc)}`}</span>`;
}
const option = (value, text, on) => html`<option value="${value}" ${on && 'selected'}>${text}</option>`;
function partView(p, where, i, doc) {
  if (!p.left) return html`<input class="own" data-slot="text" value="${p.text}" aria-label="As text" autocomplete="off" autocapitalize="off" spellcheck="false">`;
  const timed = [p.left, p.right].some(s => words.get(s?.word)?.group === 'Time');
  return html`${sideView(p.left, 'left', where, i, doc)}${p.right && html`<select data-slot="cmp" aria-label="Comparison">${Object.entries(COMPARE).filter(([sign]) => timed || sign === p.cmp || !/[=!]=$/.test(sign) || /[<>]/.test(sign)).map(([sign, text]) =>
    option(sign, text, sign === p.cmp))}</select>${sideView(p.right, 'right', where, i, doc)}`}`;
}
function chooser(where, i, p) {
  if (!choosing || choosing.where !== where || choosing.i !== i) return '';
  const {side, query} = choosing, s = p?.[side], find = query.trim().toLowerCase(), fits = w => kind(where) === 'distance' ? w.scale === 'distance' : side === 'left' || w.kind === 'number';
  const list = [...words.values()].filter(w => fits(w) && `${w.word} ${w.group} ${w.says}`.toLowerCase().includes(find)), groups = [...new Set(list.map(w => w.group))];
  const row = (word, says) => html`<button data-word="${word}" aria-pressed="${!!s && (s.word || '') === word}" tabindex="-1"><b>${word || 'number'}</b><span>${says}</span></button>`;
  return html`<div class="choose"><div class="row"><input type="search" id="find-word" aria-label="Search the words" placeholder="Search" value="${query}" autocomplete="off"><button class="link" data-do="close">Close</button></div>
    ${s && !isShape(s) && html`<span class="seg" role="group" aria-label="What is done with it">${Object.entries(SIGNS).map(([sign, text]) => html`<button data-sign="${sign}" aria-pressed="${(s.op || '') === sign}">${text}</button>`)}</span>`}
    <div class="menu">${!find && s && html`<div>${row('', 'A number you write yourself.')}</div>`}${groups.map(g => html`<div role="group" aria-label="${g}"><p class="small mut">${g}</p>${list.filter(w => w.group === g).map(w => row(w.word, w.says))}</div>`)}${!list.length && html`<p>No word has that in it.</p>`}</div></div>`;
}
const rawView = (where, e, doc) => html`<div class="raw" data-key="${where}"><textarea data-raw rows="${e.to - e.n}" aria-label="As text" spellcheck="false">${doc.rows.slice(e.n, e.to).join('\n')}</textarea>${why(about(where).map(p => p.message))}</div>`;

function ruleView(where, doc, title, add) {
  const e = doc.found.get(where), adding = place(where, -1, 'left') && chooser(where, -1);
  if (e?.raw) return html`<div>${title}${rawView(where, e, doc)}</div>`;
  if (!e) return html`<div data-key="${where}">${title}<div data-i="-1"><button class="link" data-do="add">${add}</button>${adding}</div></div>`;
  const m = model(where, doc), told = about(where).map(p => [culprit(m.parts, p), p.message]);
  return html`<div data-key="${where}"><div class="row">${title}${m.parts.length > 1 && html`<span class="seg" role="group" aria-label="How the conditions are joined">${[['and', 'all of these'], ['or', 'any of these']].map(([join, text]) =>
      html`<button data-join="${join}" aria-pressed="${m.join === join}">${text}</button>`)}</span>`}</div>${why(told.filter(([i]) => i < 0).map(([, text]) => text))}
    <ol>${m.parts.map((p, i) => html`<li data-i="${i}"><div class="one"><div class="cond">${partView(p, where, i, doc)}</div><button class="link" data-do="drop" aria-label="Remove condition ${i + 1}">Remove</button></div>${why(told.filter(([k]) => k === i).map(([, text]) => text))}${chooser(where, i, p)}</li>`)}</ol>
    <div data-i="-1"><button class="link" data-do="add">Add a condition</button>${adding}</div></div>`;
}
function numbers(where, doc) {                       /* the numbers of a distance, a parameter-able number or two hours */
  const m = model(where, doc);
  return html`${m.parts.map((p, i) => html`<span class="cond" data-i="${i}">${partView(p, where, i, doc)}</span>`)}${m.parts.map((p, i) => html`<div data-i="${i}">${chooser(where, i, p)}</div>`)}`;
}
const told = where => why(about(where).map(p => p.message));
function lineView(where, doc, label) {
  const e = doc.found.get(where);
  return e?.raw ? html`<div>${label}${rawView(where, e, doc)}</div>` : html`<div class="line" data-key="${where}"><span>${label}</span><div>${e ? numbers(where, doc) : html`<button class="link" data-do="add">Add one</button>`}${told(where)}</div></div>`;
}
function targetView(doc) {
  const where = doc.found.has('target') ? 'target' : 'target_r', e = doc.found.get(where);
  if (e?.raw) return lineView(where, doc, 'Target');
  return html`<div class="line" data-key="${where}"><span>Target</span><div><div class="cond"><select id="aim" aria-label="Kind of target">${[['', 'none'], ['target_r', 'times the stop'], ['target', 'a distance']].map(([key, text]) => option(key, text, e ? key === where : !key))}</select>${e && numbers(where, doc)}</div>${told(where)}</div></div>`;
}
function riskView(doc) {
  const e = doc.found.get('risk_per_trade'), value = e?.value ?? '0.01';
  if (e?.raw) return lineView('risk_per_trade', doc, 'Risk');
  return html`<div class="line" data-key="risk_per_trade"><label for="risk">Risk per trade</label><div><span class="cond"><input id="risk" value="${NUMBER.test(value) ? tidy(value * 100) : value}" size="4" autocomplete="off"><span>% of the account</span></span>${told('risk_per_trade')}</div></div>`;
}
function paramView(name, doc) {
  const {range, value} = values(doc, name), problems = ['params ', 'defaults '].flatMap(top => told(top + name));
  return html`<div class="param" data-key="params ${name}"><div class="row"><b>${name}</b><button class="link end" data-do="fix" data-name="${name}" aria-label="Make ${name} a fixed number again">fix</button></div>
    <div class="range">${['From', 'To', 'Step'].map((label, k) => html`<label>${label}<input data-range="${k}" value="${range[k]}" autocomplete="off"></label>`)}${range.length > 1 && html`<label>Default<input data-default value="${value}" autocomplete="off"></label>`}</div>${problems}</div>`;
}
function manageView(key, doc) {
  const one = keys.get(key), where = 'manage ' + key, e = doc.found.get(where);
  return html`<div class="param" data-key="${where}"><div class="row"><b>${key}</b><button class="link end" data-do="cut" aria-label="Remove ${key}">Remove</button></div><p class="small mut">${one.says}</p>${
    one.kind === 'choice' ? html`<select data-choice aria-label="${key}">${[...new Set([...one.choices, e.value.toLowerCase()])].map(c => option(c, c, c === e.value.toLowerCase()))}</select>` : numbers(where, doc)}${told(where)}</div>`;
}
function view() {
  const doc = read(now), {found} = doc, has = key => found.has(key), sides = [['long', 'short', 'Long'], ['short', 'long', 'Short']];
  const params = below(found, 'params'), managed = below(found, 'manage'), plain = where => where.split(' ')[1][0] !== '?', rawSection = top => found.get(top) && (found.get(top).raw || found.get(top).value);
  const free = [...keys.values()].filter(k => !has('manage ' + k.key)), known = where => plain(where) && keys.has(where.slice(7));
  const rest = [...found].filter(([where, e]) => ['timeframe', 'require', 'kronos'].includes(where) || !ORDER.includes(where.split(' ')[0]) || SECTIONS.slice(0, 3).includes(where) && rawSection(where)
    || /^(params|manage) /.test(where) && (!plain(where) || where.startsWith('manage ') && !known(where)) || where.startsWith('defaults ') && (!plain(where) || !has('params ' + where.slice(9))));
  return html`${has('name') && found.get('name').raw ? rawView('name', found.get('name'), doc) : html`<div class="line" data-key="name"><label for="its-name">Name</label><div><input id="its-name" value="${found.get('name')?.value}" maxlength="80" autocomplete="off">${told('name')}</div></div>`}
    ${sides.map(([side, other, title]) => html`<section><div class="row"><h3>${title}</h3>${has('entry_' + side) && html`<button class="link end" data-mirror="${side}">Mirror to the ${other} side</button>`}</div>
      ${ruleView('entry_' + side, doc, html`<p>Enter when</p>`, `Add a rule to go ${side}`)}${(has('entry_' + side) || has('exit_' + side)) && ruleView('exit_' + side, doc, html`<p>Leave when</p>`, 'Add an exit rule')}</section>`)}
    <section><h3>Stop, target, size</h3>${lineView('stop', doc, 'Stop distance')}${targetView(doc)}${riskView(doc)}</section>
    <section><h3>Parameters</h3>${params.filter(plain).map(where => paramView(where.slice(7), doc))}${told('params')}<p class="small mut">${params.length ? 'A backtest tries every value from a range and chooses on older prices than it is judged on.' : 'Every number is fixed. Press "vary" beside one to let a backtest try several values.'}</p></section>
    <section><h3>While a trade is open</h3>${managed.filter(known).map(where => manageView(where.slice(7), doc))}${!rawSection('manage') && free.length > 0 && html`<details id="more"><summary>Add a line</summary><div class="menu">${free.map(k => html`<button data-line="${k.key}"><b>${k.key}</b><span>${k.says}</span></button>`)}</div></details>`}</section>
    ${rest.length > 0 && html`<section><h3>As text</h3><p class="small mut">What the form has no fields for.</p>${rest.map(([where, e]) => rawView(where, e, doc))}</section>`}`;
}

/* Changes what differs and leaves the rest alone, so that the focus and a click that has begun stay where they are. */
function patch(old, next) {
  if (old.nodeType !== next.nodeType || old.nodeName !== next.nodeName) return old.replaceWith(next);
  if (old.nodeType !== 1) { if (old.data !== next.data) old.data = next.data; return; }
  const other = 'defaultValue' in old && old.defaultValue !== next.defaultValue;
  for (const {name} of [...old.attributes]) if (!next.hasAttribute(name) && name !== 'open') old.removeAttribute(name);
  for (const {name, value} of next.attributes) if (old.getAttribute(name) !== value) old.setAttribute(name, value);
  const was = [...old.childNodes];
  [...next.childNodes].forEach((n, i) => was[i] ? patch(was[i], n) : old.append(n));
  was.slice(next.childNodes.length).forEach(n => n.remove());
  if (other || old.nodeName === 'SELECT' && old.value !== next.value) old.value = next.value;
}
function draw() {
  const next = box.cloneNode(false);
  next.innerHTML = view();
  patch(box, next);
  $('#back-step').disabled = !past.length;
  $('#next-step').disabled = !later.length;
}

/* ---------- for js/inputs.js ---------- */
export function learn(language, manage, changed) {
  words = new Map(language.map(w => [w.word, w]));
  keys = new Map(manage.map(k => [k.key, k]));
  written = changed;
}
export function show(name, text) {
  if (name !== file) [file, now, past, later, slip, choosing] = [name, text, [], [], null, null];
  else if (text !== now) { past.push(now); [now, later] = [text, []]; }
  faults = [];
  draw();
}
export function mark(problems) { faults = problems; draw(); }
export function reach(where) {                       /* the first field of a problem */
  const spot = [...box.querySelectorAll('[data-key]')].find(e => e.dataset.key === where.replace(/^defaults /, 'params '));
  ((spot || box).querySelector('input, select, textarea') || spot.querySelector('button')).focus();
}

/* ---------- controls ---------- */
const at = el => ({where: el.closest('[data-key]')?.dataset.key, i: +(el.closest('[data-i]')?.dataset.i ?? 0), side: el.closest('[data-side]')?.dataset.side || 'left', slot: el.closest('.num')?.querySelector('input').dataset.slot});
const spot = ({where, i, side}) => box.querySelector(`[data-key="${where}"] [data-i="${i}"] ${side ? `[data-side="${side}"] .word` : 'button'}`);
function close() {
  const from = choosing;
  choosing = null;
  draw();
  (spot(from) || spot({...from, side: ''}))?.focus();
}
function choose(word) {
  const {where, i, side} = choosing, w = words.get(word), m = read(now).found.has(where) ? model(where) : {join: 'and', parts: []}, fresh = w && {word, args: w.args.map(a => String(a.default))};
  const p = m.parts[i], old = p?.[side], other = side === 'left' ? 'right' : 'left';
  const usual = () => readPart(w.typical, new Set());
  if (kind(where) !== 'condition') p[side] = fresh ? {...fresh, op: old.op, by: old.by} : {number: '0.001'};
  else if (!p) m.parts.push(usual());
  else if (w && (w.kind === 'condition' || isShape(p.left) || side === 'left' && words.get(old.word)?.scale !== w.scale)) m.parts[i] = usual();
  else p[side] = fresh || {number: {percent: '50', price: '1'}[words.get(p[other]?.word)?.scale] || '0'};
  const k = p ? i : m.parts.length - 1;
  choosing = null;
  save(where, m, k);
  spot({where, i: k, side: m.parts[k].right || side === 'left' ? side : 'left'})?.focus();
}
function add(key, value) { change(put(now, key, value)); reach(key); }

box.addEventListener('click', e => {
  const b = e.target.closest('button');
  if (!b) return;
  const {where, i, side, slot} = at(b), d = {...b.dataset};      /* a copy: the same button may say something else once the form is drawn again */
  if (d.word !== undefined) return choose(d.word);
  if (d.mirror) return mirror(d.mirror, d.mirror === 'long' ? 'short' : 'long');
  if (d.line) { const {default: value} = keys.get(d.line); $('#more').open = false; return add('manage ' + d.line, Array.isArray(value) ? `[${value.join(', ')}]` : String(value)); }
  if (d.join) { const m = model(where); m.join = d.join; return save(where, m); }
  if (d.sign !== undefined) {
    const {where, i, side} = choosing, m = model(where), s = m.parts[i][side], small = ['price', 'distance'].includes(words.get(s.word)?.scale);
    if (d.sign) Object.assign(s, {op: d.sign, by: s.by && '*/'.includes(d.sign) === '*/'.includes(s.op) ? s.by : '*/'.includes(d.sign) ? '2' : small ? '0.001' : '1'}); else { delete s.op; delete s.by; }
    return save(where, m, i);
  }
  if (d.do === 'choose' || d.do === 'add' && kind(where) === 'condition') {
    if (place(where, i, side)) return close();
    choosing = {where, i, side, query: ''};
    draw();
    return $('#find-word').focus();
  }
  if (d.do === 'add') add(where, 'atr(14) * 1.5');
  if (d.do === 'close') close();
  if (d.do === 'vary') vary({where, i, side, slot});
  if (d.do === 'fix') fix(d.name);
  if (d.do === 'cut') { change(cut(now, where)); if (!box.contains(document.activeElement)) $('#more summary').focus(); }
  if (d.do === 'drop') {
    const m = model(where);
    m.parts.splice(i, 1);
    choosing = null;
    save(where, m);
    if (!box.contains(document.activeElement)) spot({where, i: -1}).focus();
  }
});
box.addEventListener('input', e => { if (e.target.id === 'find-word') { choosing.query = e.target.value; draw(); } });
box.addEventListener('change', e => {
  const el = e.target, {where, i, side} = at(el), d = el.dataset, value = el.value.trim();
  const refuse = message => { el.value = el.defaultValue; slip = {where, i, message}; draw(); };
  const numeric = value.replace(',', '.').replace('\u2212', '-').toLowerCase();
  if (el.id === 'find-word' || value === el.defaultValue) return;
  if (el.id === 'its-name') return change(value ? put(now, 'name', value) : cut(now, 'name'));
  if (el.id === 'risk') return NUMBER.test(numeric) ? change(put(now, where, tidy(numeric / 100))) : refuse(`"${value}" is not a number.`);
  if (el.id === 'aim') { const text = cut(cut(now, 'target'), 'target_r'); return change(value ? put(text, value, value === 'target' ? 'atr(14) * 3' : '2') : text); }
  if (d.raw !== undefined) { const {rows, found} = read(now), old = found.get(where); rows.splice(old.n, old.to - old.n, ...value ? el.value.trimEnd().split('\n') : []); return change(rows.join('\n')); }
  if (d.choice !== undefined) return change(put(now, where, value));
  if (d.range || d.default !== undefined) {
    const name = where.slice(7), {range} = values(read(now), name);
    if (!NUMBER.test(numeric) && !(d.range > 0 && !value)) return refuse(`"${value}" is not a number.`);
    if (d.default !== undefined) return change(put(now, 'defaults ' + name, numeric));
    range[d.range] = numeric;
    const [from, to, by] = range;
    if (d.range > 0 && !value || !to && !by) return change(put(cut(now, 'defaults ' + name), where, from));      /* one value is its own default */
    return change(put(now, where, `[${from}, ${to || tidy(+from + +by)}, ${by || tidy(to - from)}]`));
  }
  const m = model(where), p = m.parts[i];
  if (d.slot === 'cmp') p.cmp = value;
  else if (d.slot === 'text') {
    const inner = readRule(value, new Set());
    if (!value) return refuse('This was empty. To take it out, press "Remove".');
    p.text = m.parts.length > 1 && inner.parts.length > 1 && inner.join !== m.join ? `(${value})` : value;
  } else if (NUMBER.test(numeric) || paramsOf(read(now)).has(bare(numeric))) slotOf(p[side], d.slot, numeric);
  else return refuse(`"${value}" is neither a number nor one of the parameters.`);
  save(where, m, i);
});
box.addEventListener('keydown', e => {
  const list = [...box.querySelectorAll('[data-word]')], here = list.indexOf(e.target);
  if (choosing && e.key === 'Escape') return close();
  if (e.target.id === 'find-word' && e.key === 'Enter' && list.length) { e.preventDefault(); return choose(list.at(choosing.query && !list[0].dataset.word ? 1 : 0).dataset.word); }
  if ((here >= 0 || e.target.id === 'find-word') && ['ArrowDown', 'ArrowUp'].includes(e.key)) {
    e.preventDefault();
    (list[here + (e.key === 'ArrowDown' ? 1 : -1)] || $('#find-word')).focus();
  }
});
$('#rules').addEventListener('keydown', e => {       /* undo and redo, unless a field holds something that is not in the strategy yet */
  const key = e.key.toLowerCase(), back = key === 'z' && !e.shiftKey, el = e.target;
  if (box.hidden || !(e.metaKey || e.ctrlKey) || !['z', 'y'].includes(key) || !box.contains(el) && !el.closest('#how') || el.defaultValue !== undefined && el.value !== el.defaultValue) return;
  e.preventDefault();
  if (back) step(past, later); else step(later, past);
});
$('#back-step').onclick = () => step(past, later);
$('#next-step').onclick = () => step(later, past);
