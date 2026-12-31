/* Shared by the other modules: asking the server, HTML that escapes its values, numbers and dates as text. */

export const OFFLINE = 'The server does not answer. Start it in the project folder with ".venv/bin/python server.py".';

/* The JSON reply. Errors carry what the server says about them: field, choices, problems, quality, status. */
export async function api(path, body, signal) {
  const options = body && {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)};
  let reply;
  try { reply = await fetch('api/' + path, {...options, signal}) } catch (e) {
    throw e.name === 'AbortError' ? e : Object.assign(new Error(OFFLINE), {offline: true});
  }
  const data = await reply.json().catch(() => ({}));
  if (!reply.ok) throw Object.assign(new Error(data.error || 'The server answered ' + reply.status + '.'), data, {status: reply.status});
  return data;
}

/* The bars of a stored price file as the chart wants them; `step` in seconds. */
export async function bars(dataset, step) {
  const b = await api(`datasets/${dataset}/bars?step=${step}`);
  return b.time.map((time, i) => ({time, open: b.open[i], high: b.high[i], low: b.low[i], close: b.close[i], volume: b.volume[i]}));
}

/* html`<b>${text}</b>` escapes every value, except what was itself made with html`...`. null, undefined and false leave no trace. */
class Html extends String {}
const put = v => v instanceof Html ? v : Array.isArray(v) ? v.map(put).join('') : v == null || v === false ? '' : esc(v);
export const html = (parts, ...values) => new Html(String.raw({raw: parts}, ...values.map(put)));

export const NONE = '\u2013';                          /* undefined values are shown as a dash */
const digits = (v, d) => Math.abs(v).toLocaleString('en-US', {minimumFractionDigits: d, maximumFractionDigits: d});
const minus = (v, d) => +v.toFixed(d) < 0 ? '\u2212' : '';
const shown = write => (v, d = 2) => v == null ? NONE : write(v, d);
export const num = shown((v, d) => minus(v, d) + digits(v, d));
export const whole = v => num(v, 0);
export const signed = shown((v, d) => (minus(v, d) || (+v.toFixed(d) > 0 ? '+' : '')) + digits(v, d));    /* money and R always carry + or - */
export const inR = v => v == null ? NONE : signed(v) + ' R';
export const share = (v, d = 1) => v == null ? NONE : num(v * 100, d) + '%';
export const change = (v, d = 1) => v == null ? NONE : signed(v * 100, d) + '%';
export const fall = v => v == null ? NONE : change(-Math.abs(v));                                        /* drawdowns are losses */

export const lbl = m => m < 60 ? 'M' + m : m < 1440 ? 'H' + m / 60 : 'D' + m / 1440;                       /* bar sizes, from minutes */
export const count = (n, unit) => (+n.toFixed(2)).toLocaleString('en-US') + ' ' + unit + (n === 1 ? '' : 's');
export const span = m => m < 60 ? count(m, 'minute') : m < 1440 ? count(m / 60, 'hour') : count(m / 1440, 'day');
export const when = t => new Date(t * 1000).toISOString().slice(0, 16).replace('T', ' ');
export const day = t => when(t).slice(0, 10);
export const period = (a, b) => html`<time>${day(a)}</time> to <time>${day(b)}</time>`;
export const about = s => s < 60 ? 'less than a minute' : 'about ' + (s < 5400 ? count(Math.round(s / 60), 'minute') : s < 129600 ? count(+(s / 3600).toFixed(1), 'hour') : count(Math.round(s / 86400), 'day'));

/* What this browser tab still knows after a reload. Without storage it starts empty. */
export const remember = (key, value) => { try { sessionStorage.setItem(key, value); } catch { /* storage is switched off */ } };
export const remembered = key => { try { return sessionStorage.getItem(key); } catch { return null; } };

export function download(name, text, type) {          /* hands a text over as a file */
  const href = URL.createObjectURL(new Blob([text], {type}));
  Object.assign(document.createElement('a'), {href, download: name}).click();
  setTimeout(() => URL.revokeObjectURL(href), 1000);
}

/* A table in its own scroll box. `left` lists the columns that hold words, next to the first. Cells are text or html`...`. */
export function table(caption, head, rows, {left = [], note, cls = ''} = {}) {
  const side = i => !i || left.includes(i) ? 'l' : '';
  return html`<div class="scroll ${cls}"><table class="data"><caption><span>${caption}</span></caption>${head.some(Boolean) && html`<thead><tr>${head.map((h, i) =>
    html`<th scope="col" class="${side(i)}">${h}</th>`)}</tr></thead>`}<tbody>${rows.map(r => html`<tr class="${r.cls}">${r.map((c, i) =>
    i ? html`<td class="${side(i)}">${c}</td>` : html`<th scope="row">${c}</th>`)}</tr>`)}</tbody></table></div>${note && html`<p class="mut small">${note}</p>`}`;
}

/* Boxes that scroll can be reached with the keyboard; boxes that fit are not a stop on the way. */
export function scrollBoxes() {
  for (const box of $$('.scroll')) {
    const scrolls = box.scrollWidth > box.clientWidth + 1 || box.scrollHeight > box.clientHeight + 1;
    if (scrolls && !box.querySelector('[tabindex="0"]')) Object.assign(box, {tabIndex: 0, role: 'region', ariaLabel: box.querySelector('caption').textContent});
    else box.removeAttribute('tabindex');
  }
}
addEventListener('resize', scrollBoxes);
