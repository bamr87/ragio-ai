// Pipeline: where the archive stands, what is running, and the steps to start from here.
// Reads GET /api/pipeline every few seconds while the page is open and visible. Starting and
// stopping a step (POST /api/jobs) are the only requests in the app that change anything; the
// server answers them only for a page opened at localhost (docs/adr/0004).
//
// The page polls, so nothing a reader can focus is rebuilt on a poll unless it changed: running
// runs are updated in place, the step forms are built once, and the lists are redrawn only when
// their content differs.

import { STATUSES, buildHash, fmtSpan, jobProgress, stepCommand } from './core.js';
import { api, failure, fill, h, modal, prose, request, spinner, statusLabel, statusTitle, toast } from './ui.js';

const QUICK = 3000;   // ms between reads while something runs
const CALM = 15000;   // ...and while nothing does
const CONTROL = { 'Content-Type': 'application/json', 'X-Ragio-Control': '1' };

const DOING = {
  catalog: 'Reading the feed', download: 'Downloading audio', transcribe: 'Transcribing', chunk: 'Splitting into passages',
  context: 'Finding speakers and sound', index: 'Indexing', summaries: 'Writing episode summaries',
  update: 'Making new transcripts searchable',
};
const NAMES = {
  catalog: 'Read the feed', download: 'Download audio', transcribe: 'Transcribe', chunk: 'Split into passages',
  context: 'Speakers and sound', index: 'Index', summaries: 'Episode summaries', update: 'Make searchable',
};
const OUTCOMES = { done: 'Done', failed: 'Failed', stopped: 'Stopped', lost: 'Stopped answering', running: 'Running', starting: 'Starting' };
const FROM = { page: 'this page', timer: 'a timer', terminal: 'a terminal' };
const EPISODE_ITEMS = new Set(['download', 'transcribe', 'chunk', 'context', 'summaries']);

const timeOnly = new Intl.DateTimeFormat(undefined, { hour: '2-digit', minute: '2-digit' });
const dayAndTime = new Intl.DateTimeFormat(undefined, { weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });

/** 16:20 today; "Fri 25 Dec, 12:00" on another day. */
function clock(seconds) {
  const date = new Date(seconds * 1000);
  return (date.toDateString() === new Date().toDateString() ? timeOnly : dayAndTime).format(date);
}

/** An amount of audio: "421 hours", or minutes under two hours. */
function hours(seconds) {
  return seconds >= 7200 ? `${Math.round(seconds / 3600).toLocaleString()} hours` : fmtSpan(seconds);
}

function origin(job) {
  const pid = job.pid && job.origin !== 'page' ? `, pid ${job.pid}` : '';
  return `Started from ${FROM[job.origin] || job.origin}${pid}`;
}

export function render(main, { ready }) {
  const body = h('div', {}, spinner('Reading the pipeline…'));
  const status = h('p', { class: 'meta pl-status', role: 'status' });
  main.append(
    h('div', { class: 'view-head' },
      h('h1', {}, 'Pipeline'),
      h('p', { class: 'lede' }, 'Where the archive stands, what is running, and the steps you can start from here. Runs started in a terminal or by a timer show up too.')),
    status, body);

  let data = null;
  let timer = 0;
  let alive = true;
  let controller = null;
  let shown = false;
  let before = new Map();              // id → the active runs of the last read, to announce the ones that end
  const cards = new Map();             // id → a running run's card and the parts that change
  const forms = new Map();             // step name → its form's parts
  const logs = new Map();              // id → the text last read for an open output
  const drawn = {};                    // section → the content it was last drawn from

  const archive = h('section', { class: 'pl-section', 'aria-labelledby': 'pl-archive' });
  const running = h('section', { class: 'pl-section', 'aria-labelledby': 'pl-running' });
  const steps = h('section', { class: 'pl-section', 'aria-labelledby': 'pl-steps' });
  const recent = h('section', { class: 'pl-section', 'aria-labelledby': 'pl-recent' });
  const settings = h('section', { class: 'pl-section', 'aria-labelledby': 'pl-settings' });

  // --- reading --------------------------------------------------------------------------------------

  async function load() {
    clearTimeout(timer);
    controller?.abort();
    controller = new AbortController();
    try {
      data = await api('/api/pipeline', { signal: controller.signal });
      status.textContent = '';
      paint(data);
    } catch (err) {
      if (err.name === 'AbortError') return;
      if (!shown) {
        fill(body, failure(err, load));
        ready();
      } else {
        status.textContent = `Could not refresh (${err.message}). Trying again.`;
      }
    }
    schedule();
  }

  function schedule() {
    clearTimeout(timer);
    if (!alive || document.hidden) return;
    const busy = data && (data.running.length || data.elsewhere);
    timer = setTimeout(load, busy ? QUICK : CALM);
  }

  function onVisible() {
    if (document.hidden) clearTimeout(timer);
    else load();
  }
  document.addEventListener('visibilitychange', onVisible);

  function paint(d) {
    if (!shown) {
      fill(body, archive, running, steps, recent, settings);
      buildSteps(d);
      paintSettings(d);
      shown = true;
      ready();
    }
    paintArchive(d);
    paintRunning(d);
    paintSteps(d);
    paintRecent(d);
    announce(d);
  }

  /** Draw `section` from `content` only when it differs from what it was last drawn from. */
  function once(section, content, draw) {
    const key = JSON.stringify(content);
    if (drawn[section] === key) return;
    drawn[section] = key;
    draw();
  }

  // --- the archive -------------------------------------------------------------------------------------

  const headline = h('p', { class: 'pl-headline' });
  const bar = h('div', { class: 'pipeline', role: 'img' });
  const chips = h('div', { class: 'stages' });
  const eta = h('p', { class: 'pl-eta' });
  const next = h('p', { class: 'meta' });
  const failedList = h('div', {});
  fill(archive, h('h2', { id: 'pl-archive' }, 'The archive'), headline, bar, chips, eta, next, failedList);

  function paintArchive(d) {
    const counts = d.episodes.by_status;
    const transcribed = (counts.indexed || 0) + (counts.chunked || 0) + (counts.transcribed || 0);
    once('archive', [counts, d.episodes.with_context, d.episodes.failed.map((ep) => ep.id)], () => {
      const present = STATUSES.filter((s) => counts[s]);
      fill(headline,
        h('strong', {}, `${transcribed.toLocaleString()} of ${d.episodes.total.toLocaleString()}`), ' episodes transcribed · ',
        h('strong', {}, (counts.indexed || 0).toLocaleString()), ' searchable by meaning · ',
        h('strong', {}, d.episodes.with_context.toLocaleString()), ' with speakers and sound');
      bar.setAttribute('aria-label', present.map((s) => `${counts[s]} ${statusLabel(s).toLowerCase()}`).join(', '));
      fill(bar, present.map((s) => h('span', { class: `pipeline-part stage-${s}`, style: `flex-grow:${counts[s]}` })));
      fill(chips, present.map((s) => h('a', { class: 'stage', href: buildHash('episodes', '', { status: s }), title: statusTitle(s) },
        h('span', { class: `swatch stage-${s}`, 'aria-hidden': 'true' }), statusLabel(s), h('strong', {}, counts[s].toLocaleString()))));
      fill(failedList, d.episodes.failed.length ? h('details', { class: 'pl-failed' },
        h('summary', {}, `${d.episodes.failed.length} episode${d.episodes.failed.length === 1 ? '' : 's'} failed`),
        h('ul', {}, d.episodes.failed.map((ep) => h('li', {},
          h('a', { href: buildHash('episode', ep.id) }, ep.title), h('span', { class: 'meta' }, ` · ${ep.error || 'no reason recorded'}`))))) : null);
    });

    const t = d.transcription;
    if (!t.left) {
      eta.textContent = 'Every downloaded episode is transcribed.';
    } else if (t.rate) {
      const r = t.rate;
      const over = r.from === 'run' ? 'in this run' : 'over the last 6 hours';
      eta.textContent = `Transcribing at ${r.speed.toFixed(1)}× real time ${over}, about ${r.per_hour.toFixed(1)} episodes an hour. `
        + `The ${t.left.toLocaleString()} waiting hold about ${hours(t.left_seconds)} of audio: `
        + `about ${fmtSpan(t.left_seconds / r.speed)} more, done around ${clock(r.eta)} if it keeps running.`;
    } else {
      eta.textContent = `${t.left.toLocaleString()} episodes wait to be transcribed, about ${hours(t.left_seconds)} of audio. `
        + 'The speed and a finish time show once two have finished.';
    }
    next.textContent = t.next.length ? `Next: ${t.next.map((ep) => ep.title).join(' · ')}` : '';
  }

  // --- running now ---------------------------------------------------------------------------------------

  const away = h('div', { class: 'callout', role: 'note', hidden: true });
  const list = h('ul', { class: 'pl-jobs' });
  const idle = h('p', { class: 'meta' }, 'Nothing is running.');
  fill(running, h('h2', { id: 'pl-running' }, 'Running now'), away, list, idle);

  function paintRunning(d) {
    away.hidden = !d.elsewhere;
    if (d.elsewhere) {
      once('away', d.elsewhere, () => fill(away,
        h('strong', {}, 'A transcription is running where this page cannot see it. '),
        `Its last transcript, “${d.elsewhere.title || d.elsewhere.episode_id}”, was written at ${clock(d.elsewhere.last)}. `
        + 'It started before runs were recorded, so its progress and a Stop button are missing here, though the speed and finish time above count it. '
        + 'Stop it in its terminal (Ctrl+C) and start Transcribe below to watch it here; the episode it was on starts again.'));
    }
    const ids = new Set(d.running.map((job) => job.id));
    for (const [id, card] of cards) {
      if (!ids.has(id)) { card.li.remove(); cards.delete(id); logs.delete(id); }
    }
    for (const job of d.running) {
      if (!cards.has(job.id)) {
        const card = jobCard(job);
        cards.set(job.id, card);
        list.append(card.li);
      }
      updateCard(cards.get(job.id), job, d.now);
    }
    idle.hidden = d.running.length > 0 || !!d.elsewhere;
  }

  function jobCard(job) {
    const fillBar = h('span', { class: 'pl-bar-fill' });
    const card = {
      job,
      title: h('h3', {}, DOING[job.stage] || job.stage),
      from: h('span', { class: 'meta' }),
      stop: h('button', { class: 'button button-quiet', type: 'button', onclick: () => confirmStop(card.job) }, 'Stop'),
      bar: h('div', { class: 'pl-bar', role: 'progressbar', 'aria-valuemin': '0' }, fillBar),
      fillBar,
      facts: h('p', { class: 'meta' }),
      now: h('p', { class: 'pl-now' }),
      message: h('p', { class: 'meta pl-message' }),
      pre: h('pre', { class: 'pl-log', tabindex: '0' }),
    };
    card.output = h('details', {
      class: 'pl-output',
      ontoggle: () => { if (card.output.open) readLog(card.job.id, card.pre); },
    }, h('summary', {}, 'Output'), card.pre);
    card.li = h('li', { class: 'pl-job' },
      h('div', { class: 'pl-job-head' }, card.title, card.from, card.stop),
      card.bar, card.facts, card.now, card.message, card.output);
    return card;
  }

  function updateCard(card, job, now) {
    card.job = job;
    const p = jobProgress(job, now);
    const unit = job.stage === 'update' ? 'steps' : 'episodes';
    card.from.textContent = origin(job);
    card.stop.hidden = !job.stoppable;
    card.bar.hidden = p.fraction === null;
    if (p.fraction !== null) {
      card.bar.setAttribute('aria-valuemax', String(job.total));
      card.bar.setAttribute('aria-valuenow', String(p.finished));
      card.bar.setAttribute('aria-label', `${DOING[job.stage] || job.stage}: ${p.finished} of ${job.total} ${unit}`);
      card.fillBar.style.width = `${(p.fraction * 100).toFixed(1)}%`;
    }
    card.facts.textContent = [
      job.state === 'starting' ? 'Starting…' : null,
      job.total !== null ? `${p.finished.toLocaleString()} of ${job.total.toLocaleString()} ${unit}` : null,
      job.failed ? `${job.failed} failed` : null,
      p.speed ? `${p.speed.toFixed(1)}× real time` : null,
      p.left !== null ? `about ${fmtSpan(p.left)} left` : null,
      `since ${clock(job.started)}`,
      job.quiet > 30 ? `last heard from ${fmtSpan(job.quiet)} ago (a long model call)` : null,
    ].filter(Boolean).join(' · ');
    if (job.item_title) {
      const what = EPISODE_ITEMS.has(job.stage) && job.item_id
        ? h('a', { href: buildHash('episode', job.item_id) }, job.item_title) : job.item_title;
      fill(card.now, 'Now: ', what, h('span', { class: 'meta' }, ` · for ${fmtSpan(p.onItem)}`));
    } else {
      fill(card.now);
    }
    card.message.textContent = job.message || '';
    card.output.hidden = !job.has_log;
    if (card.output.open) readLog(job.id, card.pre);
  }

  async function readLog(id, pre) {
    try {
      const text = await (await request(`/api/jobs/${id}/log`)).text();
      if (logs.get(id) === text) return;
      logs.set(id, text);
      const atEnd = pre.scrollHeight - pre.scrollTop - pre.clientHeight < 24;
      pre.textContent = text;
      if (atEnd) pre.scrollTop = pre.scrollHeight;
    } catch (err) {
      pre.textContent = `Could not read the output: ${err.message}`;
    }
  }

  function confirmStop(job) {
    const doing = (DOING[job.stage] || job.stage).toLowerCase();
    const keep = h('button', { class: 'button', type: 'button', onclick: () => dialog.close() }, 'Keep running');
    const dialog = modal(`Stop ${doing}?`,
      h('h2', {}, `Stop ${doing}?`),
      h('p', {}, job.stage === 'transcribe'
        ? 'Finished episodes are kept. The episode it is on now starts again from the beginning next time.'
        : 'What it has finished is kept, and the next run picks up the rest.'),
      h('div', { class: 'notice-actions' }, keep,
        h('button', { class: 'button button-danger', type: 'button', onclick: () => { dialog.close(); stop(job); } }, 'Stop')));
    keep.focus();
  }

  async function stop(job) {
    try {
      await api(`/api/jobs/${job.id}/stop`, { method: 'POST', headers: CONTROL });
      toast(`Stopping: ${(DOING[job.stage] || job.stage).toLowerCase()}`);
    } catch (err) {
      toast(err.message, 'error');
    }
    load();
  }

  /** Say when a run that was going has ended, and how. */
  function announce(d) {
    const now = new Map(d.running.map((job) => [job.id, job]));
    for (const [id, job] of before) {
      if (now.has(id)) continue;
      const ended = d.recent.find((run) => run.id === id);
      if (!ended) continue;
      const outcome = (OUTCOMES[ended.state] || ended.state).toLowerCase();
      toast(`${NAMES[job.stage] || job.stage}: ${outcome}${ended.state === 'failed' && ended.message ? ` (${ended.message})` : ''}`,
        ended.state === 'failed' || ended.state === 'lost' ? 'error' : 'info');
    }
    before = now;
  }

  // --- run a step -------------------------------------------------------------------------------------

  const closed = h('div', { class: 'callout', role: 'note', hidden: true });
  const stepList = h('ol', { class: 'pl-steps' });

  function buildSteps(d) {
    fill(steps, h('h2', { id: 'pl-steps' }, 'Run a step'),
      h('p', { class: 'meta' }, prose('Each step picks up only what is new and can be stopped and run again. The page runs the same command you would type; its output is kept under `data/jobs/`.')),
      closed, stepList);
    for (const step of d.steps) {
      const fields = step.options.map(field);
      const command = h('code', {}, step.command);
      const waiting = h('span', { class: 'meta' });
      const why = h('p', { class: 'pl-blocked', hidden: true });
      const button = h('button', { class: 'button button-primary', type: 'submit' }, 'Start');
      const form = h('form', { class: 'pl-step-form', onsubmit: (event) => { event.preventDefault(); start(step); } },
        fields.length ? h('div', { class: 'pl-fields' }, fields.map((f) => f.el)) : null,
        button);
      const values = () => Object.fromEntries(fields.map((f) => [f.option.name, f.value()]));
      form.addEventListener('input', () => { command.textContent = stepCommand(step, values()); });
      form.addEventListener('change', () => { command.textContent = stepCommand(step, values()); });
      forms.set(step.name, { button, waiting, why, values, busy: false });
      stepList.append(h('li', { class: 'pl-step' },
        h('div', { class: 'pl-step-head' }, h('h3', {}, step.label), waiting),
        h('p', { class: 'meta' }, step.what),
        form,
        h('p', { class: 'meta pl-command' }, 'Same as ', command),
        why));
    }
  }

  function field(option) {
    const id = `pl-${option.name}-${Math.random().toString(36).slice(2, 8)}`;
    const help = option.help ? h('span', { class: 'pl-help' }, option.help) : null;
    if (option.kind === 'bool') {
      const input = h('input', { id, type: 'checkbox' });
      return { option, value: () => input.checked, el: h('label', { class: 'pl-check', for: id }, input, h('span', {}, option.label, help ? ' ' : null, help)) };
    }
    if (option.kind === 'choice') {
      const select = h('select', { id }, h('option', { value: '' }, 'as set'), option.choices.map((choice) => h('option', { value: choice }, choice)));
      return { option, value: () => select.value || null, el: h('label', { class: 'pl-field', for: id }, h('span', {}, option.label), select, help) };
    }
    const input = h('input', { id, type: 'number', inputmode: 'numeric', min: String(option.minimum), max: String(option.maximum), step: '1', placeholder: 'all' });
    return {
      option,
      value: () => (input.value === '' ? null : Number(input.value)),
      el: h('label', { class: 'pl-field', for: id }, h('span', {}, option.label), input, help),
    };
  }

  function paintSteps(d) {
    closed.hidden = d.control.enabled;
    if (!d.control.enabled) fill(closed, h('strong', {}, 'Steps cannot be started from this page. '), d.control.reason, ' Each step below shows the command to run instead.');
    for (const step of d.steps) {
      const f = forms.get(step.name);
      if (!f) continue;
      f.waiting.textContent = step.waiting === null || step.waiting === undefined ? '' : `${step.waiting.toLocaleString()} waiting`;
      const reason = d.control.enabled ? step.blocked : null;
      f.why.hidden = !reason;
      f.why.textContent = reason || '';
      f.button.disabled = !!step.blocked || f.busy;
    }
  }

  async function start(step) {
    const f = forms.get(step.name);
    const values = f.values();
    for (const option of step.options) {
      const value = values[option.name];
      if (option.kind === 'int' && value !== null && !(Number.isInteger(value) && value >= option.minimum && value <= option.maximum)) {
        toast(`${option.label}: a whole number from ${option.minimum} to ${option.maximum}, or empty for all.`, 'error');
        return;
      }
    }
    f.busy = true;
    f.button.disabled = true;
    try {
      await api('/api/jobs', { method: 'POST', headers: CONTROL, body: JSON.stringify({ stage: step.name, options: values }) });
      toast(`Started: ${step.label}`);
    } catch (err) {
      toast(err.message, 'error');
    } finally {
      f.busy = false;
    }
    load();
  }

  // --- recent runs ---------------------------------------------------------------------------------------

  function paintRecent(d) {
    const done = d.recent.filter((job) => job.state !== 'running' && job.state !== 'starting');
    once('recent', done, () => fill(recent,
      h('h2', { id: 'pl-recent' }, 'Recent runs'),
      done.length ? h('div', { class: 'pl-table-wrap' }, h('table', { class: 'pl-table' },
        h('thead', {}, h('tr', {}, ['Step', 'Started', 'Took', 'Episodes', 'Outcome', 'From', ''].map((label) => h('th', { scope: 'col' }, label)))),
        h('tbody', {}, done.map(row)))) : h('p', { class: 'meta' }, 'No run has been recorded yet. Runs are recorded from the first one started with this version.')));
  }

  function row(job) {
    const took = (job.ended || job.beat) - job.started;
    const count = `${job.done.toLocaleString()}${job.total !== null ? ` of ${job.total.toLocaleString()}` : ''}${job.failed ? `, ${job.failed} failed` : ''}`;
    return h('tr', {},
      h('th', { scope: 'row' }, NAMES[job.stage] || job.stage),
      h('td', {}, clock(job.started)),
      h('td', {}, fmtSpan(took)),
      h('td', { class: 'pl-num' }, job.stage === 'catalog' ? '—' : count),
      h('td', {}, h('span', { class: `badge pl-outcome-${job.state}` }, OUTCOMES[job.state] || job.state),
        job.message ? h('span', { class: 'meta pl-why', title: job.message }, job.message) : null),
      h('td', {}, FROM[job.origin] || job.origin),
      h('td', {}, job.has_log ? h('button', { class: 'text-button', type: 'button', onclick: () => showLog(job) }, 'Output') : null));
  }

  function showLog(job) {
    const pre = h('pre', { class: 'pl-log', tabindex: '0' }, 'Reading…');
    const dialog = modal(`Output of ${NAMES[job.stage] || job.stage}`,
      h('h2', {}, `${NAMES[job.stage] || job.stage}, ${clock(job.started)}`), pre,
      h('div', { class: 'notice-actions' }, h('button', { class: 'button', type: 'button', onclick: () => dialog.close() }, 'Close')));
    dialog.classList.add('dialog-wide');
    logs.delete(job.id);
    readLog(job.id, pre);
  }

  // --- settings ------------------------------------------------------------------------------------------

  function paintSettings(d) {
    const groups = new Map();
    for (const s of d.settings) {
      if (!groups.has(s.group)) groups.set(s.group, []);
      groups.get(s.group).push(s);
    }
    fill(settings,
      h('h2', { id: 'pl-settings' }, 'Settings'),
      h('p', { class: 'meta' }, prose('Read from the environment and `.env` (`.env.example` lists them all). A step started after a change uses it; search and answers use it once the server restarts.')),
      h('div', { class: 'pl-settings' }, [...groups].map(([group, rows]) => h('div', { class: 'pl-setting-group' },
        h('h3', {}, group),
        h('dl', {}, rows.map((s) => h('div', {},
          h('dt', {}, s.label),
          h('dd', {}, s.value ? h('code', { class: 'pl-value' }, s.value) : '—',
            h('span', { class: 'meta' }, ` ${s.env}${s.set ? '' : ' · default'}`)))))))));
  }

  load();

  return {
    async: true,
    destroy() {
      alive = false;
      clearTimeout(timer);
      controller?.abort();
      document.removeEventListener('visibilitychange', onVisible);
    },
  };
}
