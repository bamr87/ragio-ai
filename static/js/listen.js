// Deep listen: ask the audio model about a moment the transcript cannot describe, such as who is
// speaking and how they sound, the music under them, or what the tape sounds like
// (POST /api/listen, DESIGN.md § 5 step 7). Offered only when GET /api/capabilities says an audio
// model is configured; the clip is at most deep_listen_max_seconds long.

import { citeText, fmtTime } from './core.js';
import { playButton } from './components.js';
import { ApiError, api, capabilities, copyText, fill, h, modal, spinner } from './ui.js';

const PRESETS = [
  ['Voices', 'Who is speaking, and how do they sound? Describe tone, pace and emotion.'],
  ['Music and sound', 'What music or sound design is under this moment, and what does it do?'],
  ['The tape', 'Describe the recording itself: where it seems to be, the room, any background sound.'],
];
const DEFAULT_PROMPT = 'Describe what you hear: who is speaking, the tone, and any music or sound design.';

/** Open the deep-listen dialog for a moment: {episode_id, title, published, page_url, start, end}. */
export async function openListen(moment) {
  const { deep_listen_max_seconds: max = 180 } = await capabilities();
  const source = { ...moment, start_hms: fmtTime(moment.start), end_hms: fmtTime(moment.end) };
  const tooLong = moment.end - moment.start > max;
  const prompt = h('textarea', { id: 'listen-prompt', rows: 3, maxLength: 1000 });
  prompt.value = DEFAULT_PROMPT;
  const result = h('div', { class: 'listen-result', 'aria-live': 'polite' });
  const ask = h('button', { class: 'button button-primary', type: 'submit', disabled: tooLong }, 'Listen');
  let controller = null;

  const form = h('form', { class: 'listen-form', onsubmit: async (event) => {
    event.preventDefault();
    controller?.abort();
    controller = new AbortController();
    ask.disabled = true;
    fill(result, spinner('Listening… an audio model can take a minute or two.'));
    try {
      const { answer } = await api('/api/listen', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, signal: controller.signal,
        body: JSON.stringify({ episode_id: moment.episode_id, start: moment.start, end: moment.end, prompt: prompt.value.trim() || DEFAULT_PROMPT }),
      });
      fill(result,
        h('p', { class: 'meta' }, 'What the audio model heard. It describes the sound, and can be wrong.'),
        h('p', { class: 'listen-answer' }, answer),
        h('button', { class: 'text-button', type: 'button',
          onclick: () => copyText(`${answer.trim()}\n— the audio model, listening to ${citeText(source)}`, 'Answer and citation copied') },
        'Copy answer with citation'));
    } catch (err) {
      if (err.name === 'AbortError') return;
      fill(result, h('p', { class: 'answer-error', role: 'alert' }, reason(err)));
    } finally {
      ask.disabled = tooLong;
    }
  } },
  h('div', { class: 'chips', role: 'group', 'aria-label': 'Questions to start from' },
    PRESETS.map(([label, text]) => h('button', { class: 'chip', type: 'button', onclick: () => { prompt.value = text; prompt.focus(); } }, label))),
  h('label', { for: 'listen-prompt' }, 'Ask about the sound'),
  prompt,
  h('div', { class: 'notice-actions' }, ask, h('button', { class: 'button', type: 'button', onclick: () => dialog.close() }, 'Close')));

  const dialog = modal('Listen closely',
    h('h2', {}, 'Listen closely'),
    h('p', { class: 'meta' }, `${moment.title} · ${source.start_hms}–${source.end_hms}`),
    h('div', { class: 'actions' }, playButton(source)),
    tooLong ? h('p', { class: 'callout' }, `Deep listen takes up to ${Math.round(max / 60)} minutes of audio. Select a shorter passage.`) : form,
    result);
  dialog.addEventListener('close', () => controller?.abort());
  if (!tooLong) prompt.focus();
}

function reason(err) {
  if (!(err instanceof ApiError)) return 'The request failed.';
  if (err.status === 501) return 'Deep listen is off on this server: set RAGIO_AUDIO_BACKEND and restart it.';
  if (err.status === 503) return `The audio model did not answer: ${err.message}`;
  if (err.status === 0) return 'The server did not answer. Is `make serve` still running?';
  return err.message;
}
