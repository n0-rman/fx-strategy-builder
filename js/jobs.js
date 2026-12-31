/* The job in the background: one at a time, whichever tool started it. */
import {OFFLINE, about, api, html, whole} from './common.js';

export let job = null;                               /* {id, who started it: the name of a tool} */
const wait = ms => new Promise(done => setTimeout(done, ms));

/* Shows in `box` how far it is until it is over, and returns how it ended. */
export async function finish(id, who, box, heading) {
  const going = $(`#tools a[href="#/${who}"] small`);
  job = {id, who};
  box.innerHTML = html`<div class="stack">${heading}<p></p><progress aria-label="Progress"></progress><p class="mut"></p><button class="btn ghost" data-cancel>Cancel</button></div>`;
  const [stage, left] = box.querySelectorAll('p'), bar = box.querySelector('progress');
  let reply;
  do {
    try { reply = await api('jobs/' + id); } catch (e) {
      reply = e.offline ? {state: 'running', lost: true} : {state: 'failed', error: e.message};
    }
    if (reply.state !== 'running') break;
    const {done, total, seconds_left: seconds} = reply;
    if (!reply.lost) stage.textContent = reply.stage + (total ? `: ${whole(done)} of ${whole(total)}` : '');
    if (total) Object.assign(bar, {max: total, value: done}); else if (!reply.lost) bar.removeAttribute('value');
    left.textContent = reply.lost ? OFFLINE + ' I keep trying.' : seconds == null ? '' : about(seconds) + ' left for this step';
    if (!reply.lost) going.textContent = total ? Math.floor(done / total * 100) + '%' : '';
    await wait(1000);
  } while (true);
  job = null;
  going.textContent = '';
  return reply;
}
/* A click on Cancel, wherever the job is shown. What goes wrong is said by `trouble`. */
export function cancel(button, trouble) {
  button.textContent = 'Cancelling ...';
  api(`jobs/${job.id}/cancel`, {}).catch(trouble);
}
