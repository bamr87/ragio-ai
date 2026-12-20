// Ask: a question in, a streamed answer out, every claim tied to a source you can play.
//
// The answer lives in `state`, not in the DOM, so it survives a trip to a transcript and back,
// and a stream that is still running keeps filling it while another view is on screen.

import { answerMarkdown, citeStart, parseAnswer } from './core.js';
import { sourceCard } from './components.js';
import { playMoment } from './player.js';
import { ApiError, copyText, fill, h, prose, request, store } from './ui.js';

const EXAMPLES = [
  'Which episodes talk about the placebo effect, and how do they differ?',
  'How has the show treated free will over the years?',
  'What have they said about memory and sleep?',
];
const RECENT_MAX = 8;

const state = { question: '', answer: '', sources: [], status: 'idle', error: '', controller: null };
let view = null;  // the mounted DOM, or null while another view is showing

export function render(main, { stack }) {
  const input = h('input', {
    id: 'ask-input', name: 'q', type: 'text', required: true, minLength: 2, maxLength: 2000, autocomplete: 'off',
    placeholder: 'Ask anything across the archive', value: state.question,
  });
  const submit = h('button', { class: 'button button-primary', type: 'submit' }, 'Ask');
  // Stop hides itself, so hand the focus back to the question rather than dropping it on the page.
  const stop = h('button', { class: 'button', type: 'button', hidden: true, onclick: () => { state.controller?.abort(); input.focus(); } }, 'Stop');
  const form = h('form', { class: 'query-form', role: 'search', onsubmit: (event) => {
    event.preventDefault();
    const question = input.value.trim();
    if (question.length >= 2) ask(question);
  } }, h('label', { class: 'sr-only', for: 'ask-input' }, 'Your question'), input, submit, stop);

  view = {
    input, submit, stop,
    offline: h('p', { class: 'callout', hidden: true }),
    starters: h('div', { class: 'starters' }),
    answer: h('div', { class: 'answer', 'aria-live': 'polite', 'aria-busy': 'false', hidden: true }),
    answerTools: h('div', { class: 'answer-tools', hidden: true }),
    sources: h('section', { class: 'sources', 'aria-label': 'Sources', hidden: true }),
  };
  main.append(
    h('div', { class: 'view-head' },
      h('h1', {}, 'Ask the archive'),
      h('p', { class: 'lede' }, 'Answers are written only from what was said on air, and cite the moment. Select a citation to hear it.')),
    form, view.offline, view.starters, view.answer, view.answerTools, view.sources);

  paint();
  paintOffline(stack());
  const onStack = (event) => paintOffline(event.detail);
  document.addEventListener('ragio:stack', onStack);
  return {
    focus: () => input.focus(),
    destroy: () => { view = null; document.removeEventListener('ragio:stack', onStack); },
  };
}

function paintOffline(stack) {
  if (!view) return;
  const down = stack && stack.qdrant === false;
  view.offline.hidden = !down;
  if (down) {
    fill(view.offline,
      h('strong', {}, 'The vector index is not running, '),
      prose('so questions cannot be answered right now (start it with `make up`). '),
      h('a', { href: '#/search' }, 'Exact-word search'), ' and ', h('a', { href: '#/episodes' }, 'transcripts'), ' still work.');
  }
}

async function ask(question) {
  state.controller?.abort();
  const controller = new AbortController();
  Object.assign(state, { question, answer: '', sources: [], status: 'streaming', error: '', controller });
  remember(question);
  paint();
  try {
    const response = await request('/api/ask/stream', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ question }), signal: controller.signal,
    });
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let cut;
      while ((cut = buffer.indexOf('\n\n')) >= 0) {
        const line = buffer.slice(0, cut).trim();
        buffer = buffer.slice(cut + 2);
        if (!line.startsWith('data: ')) continue;
        const event = JSON.parse(line.slice(6));
        if (event.type === 'sources') { state.sources = event.sources; paintSources(); }
        if (event.type === 'token') { state.answer += event.text; paintAnswer(); }
        if (event.type === 'error') throw new ApiError(503, event.message || 'The answer stopped with an error.');
      }
    }
    if (state.controller === controller) state.status = 'done';
  } catch (err) {
    if (state.controller !== controller) return;  // a newer question took over
    if (err.name === 'AbortError') {
      state.status = 'done';
    } else {
      state.status = 'error';
      state.error = err.message;
    }
  }
  if (state.controller === controller) paint();
}

function remember(question) {
  const recent = store.get('recent', []).filter((q) => q !== question);
  store.set('recent', [question, ...recent].slice(0, RECENT_MAX));
}

function paint() {
  if (!view) return;
  const streaming = state.status === 'streaming';
  view.submit.disabled = streaming;
  view.stop.hidden = !streaming;
  paintStarters();
  paintAnswer();
  paintSources();
}

function paintStarters() {
  const chip = (question) => h('button', { class: 'chip', type: 'button', onclick: () => {
    view.input.value = question;
    ask(question);
  } }, question);
  const recent = store.get('recent', []);
  view.starters.hidden = state.status !== 'idle';
  fill(view.starters,
    recent.length ? h('div', { class: 'starter-group' },
      h('h2', {}, 'Recent questions',
        h('button', { class: 'text-button', type: 'button', onclick: () => { store.set('recent', []); paintStarters(); } }, 'Clear')),
      h('div', { class: 'chips' }, recent.map(chip))) : null,
    h('div', { class: 'starter-group' }, h('h2', {}, 'Try'), h('div', { class: 'chips' }, EXAMPLES.map(chip))));
}

function paintAnswer() {
  if (!view) return;
  const { answer, sources, status, error } = state;
  view.answer.hidden = status === 'idle';
  view.answer.setAttribute('aria-busy', String(status === 'streaming'));
  view.answer.classList.toggle('is-error', status === 'error');

  const byLabel = new Map(sources.map((source) => [source.label, source]));
  const nodes = parseAnswer(answer, [...byLabel.keys()]).map((part) => {
    if (part.type === 'bold') return h('strong', {}, part.text);
    if (part.type === 'italic') return h('em', {}, part.text);
    if (part.type !== 'cite') return part.text;
    const source = byLabel.get(part.label);
    const start = citeStart(source, part.seconds);
    return h('button', {
      class: 'cite', type: 'button', title: `${source.title} · ${source.start_hms}–${source.end_hms}`,
      'aria-label': `Play source ${part.label}: ${source.title}`,
      onclick: () => {
        playMoment({ episodeId: source.episode_id, start, end: source.end, title: source.title });
        const card = document.getElementById(`source-${part.label}`);
        card?.classList.remove('is-flash');
        void card?.offsetWidth;  // restart the highlight animation
        card?.classList.add('is-flash');
      },
    }, part.label);
  });
  if (status === 'streaming') {
    nodes.push(answer ? h('span', { class: 'caret', 'aria-hidden': 'true' }) : h('span', { class: 'thinking' }, sources.length ? 'Reading the sources…' : 'Searching the archive…'));
  }
  if (status === 'error') {
    nodes.push(h('p', { class: 'answer-error', role: 'alert' },
      h('strong', {}, answer ? 'The answer stopped: ' : 'Could not answer: '), error.replace(/\.$/, ''), '. ',
      'Asking needs Qdrant and Ollama running; ', h('a', { href: '#/search' }, 'exact-word search'), ' does not.'));
  }
  if (status === 'done' && !answer) nodes.push(h('span', { class: 'thinking' }, 'Stopped before an answer was written.'));
  fill(view.answer, ...nodes);

  view.answerTools.hidden = !(status === 'done' && answer);
  if (!view.answerTools.hidden && !view.answerTools.childElementCount) {
    view.answerTools.append(h('button', { class: 'text-button', type: 'button',
      onclick: () => copyText(answerMarkdown(state.question, state.answer, state.sources), 'Answer and references copied as Markdown') },
    'Copy answer with references'));
  }
}

function paintSources() {
  if (!view) return;
  view.sources.hidden = !state.sources.length;
  fill(view.sources,
    h('h2', {}, `Sources (${state.sources.length})`),
    h('p', { class: 'meta' }, 'The passages the answer was written from, best match first.'),
    state.sources.map((source) => sourceCard(source, { context: `asked “${clip(state.question)}”` })));
}

/** A question, cut to fit beside a saved moment. */
function clip(text, max = 80) {
  return text.length > max ? `${text.slice(0, max - 1)}…` : text;
}
