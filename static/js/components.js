// Pieces more than one view shows: a play button for a moment, the copy-citation actions, and the
// card for a cited passage (an answer's source, or a by-meaning search result).

import { citeMarkdown, citeText, momentHash, safeUrl, voicesLine } from './core.js';
import { playMoment } from './player.js';
import { saveButton } from './notebook.js';
import { copyText, h, icon } from './ui.js';

/** Text only a screen reader gets: context for a button whose visible label is short. */
const quiet = (text) => h('span', { class: 'sr-only' }, text);

/**
 * ▶ 12:34–14:02: plays the range and stops at its end. Its spoken name is "Play 12:34–14:02,
 * <title>": the visible time stays part of the name, so "click 12:34" works by voice too.
 */
export function playButton(moment) {
  const span = moment.end_hms ? `${moment.start_hms}–${moment.end_hms}` : moment.start_hms;
  return h('button', {
    class: 'play-button', type: 'button',
    onclick: () => playMoment({ episodeId: moment.episode_id, start: moment.start, end: moment.end ?? null, title: moment.title }),
  }, icon('play', { filled: true }), quiet('Play '), h('span', {}, span), moment.title ? quiet(`, ${moment.title}`) : null);
}

/** An absolute link to a moment in this app, for the clipboard. */
export function momentUrl(episodeId, seconds) {
  return location.origin + location.pathname + momentHash(episodeId, seconds);
}

/** Copy citation · Copy Markdown · Copy link, for anything with a title and a time range. */
export function citeActions(source) {
  const about = quiet(` for ${source.title} at ${source.start_hms}`);
  const action = (label, onclick) => h('button', { class: 'text-button', type: 'button', onclick }, label, about.cloneNode(true));
  return [
    action('Copy citation', () => copyText(citeText(source), 'Citation copied')),
    action('Copy Markdown', () => copyText(citeMarkdown(source), 'Markdown citation copied')),
    action('Copy link', () => copyText(momentUrl(source.episode_id, source.start), 'Link to this moment copied')),
  ];
}

/** Who speaks in a passage and what is heard behind them, where `ragio context` has run. */
function heard({ speakers = [], sounds = [], section = null }) {
  if (!speakers.length && !sounds.length && !section) return null;
  return h('p', { class: 'meta source-heard' },
    section ? h('span', {}, icon('megaphone'), section) : null,
    speakers.length ? h('span', {}, icon('quote'), quiet('Speaking: '), voicesLine(speakers)) : null,
    sounds.length ? h('span', {}, icon('music'), quiet('Heard: '), sounds.join(', ')) : null);
}

/**
 * A cited passage: what was said (an excerpt), where, and what you can do with it.
 * `source` is a /api/ask source, or a /api/search passage given the same field names; `context`
 * says where it was found, for the notebook (`asked “…”`).
 */
export function sourceCard(source, { context = '' } = {}) {
  const page = safeUrl(source.page_url);
  return h('article', { class: 'source', id: source.label ? `source-${source.label}` : null },
    h('header', { class: 'source-head' },
      source.label ? h('span', { class: 'source-label' }, source.label) : null,
      h('a', { class: 'source-title', href: momentHash(source.episode_id, source.start) }, source.title),
      h('span', { class: 'meta' }, [source.published, `${source.start_hms}–${source.end_hms}`].filter(Boolean).join(' · '))),
    heard(source),
    source.excerpt ? h('p', { class: 'excerpt' }, source.excerpt) : null,
    h('div', { class: 'actions' },
      playButton(source),
      h('a', { class: 'text-button', href: momentHash(source.episode_id, source.start) }, 'Read in transcript'),
      citeActions(source),
      saveButton({ ...source, context }),
      page ? h('a', { class: 'text-button', href: page, target: '_blank', rel: 'noopener noreferrer' },
        'Episode page', icon('external')) : null));
}
