// One episode: its transcript to read, and the audio that goes with it.
//
// The words follow the audio (the line being spoken is marked, and the page scrolls with it until
// you scroll yourself), and the audio follows the words (select any line to hear it). ?t=754 opens
// the page at that second, which is what every citation and search hit links to; ?q= highlights
// a word throughout.

import { citeQuote, findInSegments, fmtDuration, fmtTime, highlightParts, safeUrl, segmentAt } from './core.js';
import { momentUrl } from './components.js';
import { cueMoment, getTranscript, playMoment, playerState } from './player.js';
import { copyText, failure, fill, h, icon, notice, prose, spinner, statusBadge, statusHint } from './ui.js';

const SCROLL_KEYS = new Set(['PageUp', 'PageDown', 'Home', 'End', 'ArrowUp', 'ArrowDown', ' ']);

export function render(main, { id, params, ready, restoring }) {
  let doc = null;
  let segments = [];   // every segment in order
  let spans = [];      // the element for each, same index
  let speaking = -1;
  let follow = true;
  let matches = 0;     // how many times the find text occurs
  let current = -1;    // which occurrence is selected
  const tools = {};
  const body = h('div', {}, spinner('Loading the transcript…'));
  main.append(h('a', { class: 'back-link', href: '#/episodes' }, icon('back'), 'All episodes'), body);

  const reduceMotion = () => matchMedia('(prefers-reduced-motion: reduce)').matches;
  const bring = (el) => el.scrollIntoView({ block: 'center', behavior: reduceMotion() ? 'auto' : 'smooth' });

  function show(loaded) {
    doc = loaded;
    const ep = doc.episode;
    segments = doc.paragraphs.flatMap((p) => p.segments);
    document.title = `${ep.title} · Ragio-Lab`;
    const page = safeUrl(ep.page_url);
    const head = h('header', { class: 'episode-head' },
      h('h1', {}, ep.title),
      h('p', { class: 'meta episode-meta' },
        [ep.published, fmtDuration(ep.duration_sec), doc.words ? `${doc.words.toLocaleString()} words` : '']
          .filter(Boolean).join(' · '), ' ', statusBadge(ep.status),
        page ? h('a', { class: 'text-button', href: page, target: '_blank', rel: 'noopener noreferrer' }, 'Episode page', icon('external')) : null));

    if (!segments.length) {
      fill(body, head, notice('No transcript yet',
        ep.status === 'failed' && ep.error ? `The pipeline failed on this episode: ${ep.error}` : statusHint(ep.status),
        ep.has_audio ? h('button', { class: 'button button-primary', type: 'button',
          onclick: () => playMoment({ episodeId: id, start: 0, title: ep.title }) }, 'Play the audio') : null));
      return;
    }

    tools.play = h('button', { class: 'button button-primary', type: 'button', disabled: !ep.has_audio });
    const slug = `radiolab-${ep.published || 'undated'}-${ep.title.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 60)}`;
    const download = (fmt, label) => h('a', { class: 'text-button', download: `${slug}.${fmt}`,
      href: `/api/episodes/${encodeURIComponent(id)}/transcript?format=${fmt}` }, label);
    const actions = h('div', { class: 'actions' },
      tools.play,
      h('button', { class: 'text-button', type: 'button',
        onclick: () => copyText(momentUrl(id, playerState().episodeId === id ? playerState().time : Number(params.get('t')) || 0), 'Link to this moment copied') },
      icon('link'), 'Copy link'),
      h('span', { class: 'meta downloads' }, icon('download'), 'Transcript', download('txt', 'Text'), download('vtt', 'WebVTT'), download('srt', 'SRT')));

    const about = (ep.description || ep.summary) ? h('details', { class: 'about' },
      h('summary', {}, 'About this episode'),
      ep.description ? h('p', {}, ep.description) : null,
      ep.summary ? h('div', { class: 'ai-summary' },
        h('p', { class: 'meta' }, 'Summary written by the local model from the transcript'),
        h('p', {}, ep.summary)) : null) : null;

    tools.find = h('input', { id: 'find-input', type: 'search', autocomplete: 'off', placeholder: 'Find in this transcript',
      oninput: () => find(tools.find.value),
      onkeydown: (event) => { if (event.key === 'Enter') { event.preventDefault(); step(event.shiftKey ? -1 : 1); } } });
    tools.count = h('span', { class: 'find-count meta', 'aria-live': 'polite' });
    tools.prev = h('button', { class: 'icon-button', type: 'button', 'aria-label': 'Previous match', disabled: true, onclick: () => step(-1) }, icon('up'));
    tools.next = h('button', { class: 'icon-button', type: 'button', 'aria-label': 'Next match', disabled: true, onclick: () => step(1) }, icon('down'));
    tools.follow = h('button', { class: 'toggle', type: 'button', 'aria-pressed': 'true',
      title: 'Keep the line being spoken in view', onclick: () => setFollow(!follow, true) }, 'Follow audio');
    tools.quote = h('button', { class: 'button', type: 'button', hidden: true, onclick: copyQuote }, icon('quote'), 'Copy quote with citation');
    const bar = h('div', { class: 'transcript-tools' },
      h('label', { class: 'sr-only', for: 'find-input' }, 'Find in this transcript'),
      h('div', { class: 'find' }, icon('search'), tools.find, tools.count, tools.prev, tools.next),
      tools.quote, tools.follow);

    spans = [];
    const transcript = h('article', { class: 'transcript', 'aria-label': 'Transcript' }, doc.paragraphs.map((para) =>
      h('section', { class: 'para' },
        h('button', { class: 'para-time', type: 'button', disabled: !ep.has_audio,
          'aria-label': `Play from ${para.start_hms}`,
          onclick: () => listen(para.start) }, para.start_hms),
        h('p', {}, para.segments.map((segment, i) => {
          const span = h('span', { class: 'seg' }, segment.text);
          span.dataset.i = String(spans.length);
          spans.push(span);
          return [i ? ' ' : null, span];
        })))));
    transcript.addEventListener('click', (event) => {
      const span = event.target.closest('.seg');
      if (!span || !ep.has_audio || !getSelection().isCollapsed) return;  // selecting text is not asking to play
      listen(segments[Number(span.dataset.i)].start);
    });
    tools.transcript = transcript;

    fill(body, head, actions,
      ep.has_audio ? null : h('p', { class: 'callout' }, prose('The audio for this episode is not on disk, so it can be read but not played. Run `python -m ragio download`.')),
      about, bar, transcript,
      h('p', { class: 'meta provenance' }, 'Transcribed locally with Whisper. Timestamps are from the audio file on this machine; names and rare words may be misheard.'));
    arrive(params, !restoring);
    onTick({ detail: playerState() });  // already loaded in the player, perhaps paused: mark its line now
  }

  function listen(start) {
    setFollow(true);
    playMoment({ episodeId: id, start, title: doc.episode.title });
  }

  /** Apply ?t= and ?q=: go to the second, mark the word. Runs on first load and on every new link here. */
  function arrive(query, scroll = true) {
    if (!segments.length) return;
    const t = Number(query.get('t'));
    const hasTime = query.has('t') && Number.isFinite(t) && t >= 0;
    const q = query.get('q') || '';
    fill(tools.play, icon('play', { filled: true }), hasTime && t > 0 ? `Play from ${fmtTime(t)}` : 'Play episode');
    tools.play.onclick = () => listen(hasTime ? t : 0);
    if (tools.find.value !== q) tools.find.value = q;
    find(q, hasTime ? t : null);
    if (hasTime) {
      const target = spans[Math.max(0, segmentAt(segments, t))];
      for (const el of tools.transcript.querySelectorAll('.is-target')) el.classList.remove('is-target');
      target.classList.add('is-target');
      if (doc.episode.has_audio) cueMoment({ episodeId: id, start: t, title: doc.episode.title });
      // Wait for layout, or the scroll lands short of text that has not been measured yet.
      if (scroll) requestAnimationFrame(() => target.scrollIntoView({ block: 'center' }));
    }
  }

  // --- find in the transcript -----------------------------------------------------------------------

  function find(needle, nearTime = null) {
    matches = 0;
    current = -1;
    const wanted = needle.trim().length >= 2 ? needle.trim() : '';
    let at = 0;
    for (const para of doc.paragraphs) {
      const texts = para.segments.map((segment) => segment.text);
      const found = wanted ? findInSegments(texts, wanted) : null;
      texts.forEach((text, i) => {
        const span = spans[at + i];
        const hits = found ? found.perSegment[i] : [];
        if (!hits.length) {
          if (span.childElementCount) span.textContent = text;
          return;
        }
        let k = 0;
        fill(span, ...highlightParts(text, hits.map((hit) => hit.range)).map((part) => {
          if (!part.hit) return part.text;
          const mark = h('mark', {}, part.text);
          mark.dataset.m = String(matches + hits[k++].match);
          return mark;
        }));
      });
      matches += found ? found.count : 0;
      at += texts.length;
    }
    tools.prev.disabled = tools.next.disabled = matches < 2;
    if (!wanted) { tools.count.textContent = ''; return; }
    if (!matches) { tools.count.textContent = 'No matches'; return; }
    // Coming from a search hit, start at the mention nearest that second rather than the first one.
    let first = 0;
    if (nearTime !== null) {
      const marks = [...tools.transcript.querySelectorAll('mark')];
      const near = marks.find((mark) => segments[Number(mark.closest('.seg').dataset.i)].end >= nearTime);
      if (near) first = Number(near.dataset.m);
    }
    select(first, nearTime === null && document.activeElement === tools.find);
  }

  function select(match, scroll) {
    for (const el of tools.transcript.querySelectorAll('mark.is-current')) el.classList.remove('is-current');
    current = match;
    const marks = tools.transcript.querySelectorAll(`mark[data-m="${match}"]`);
    for (const el of marks) el.classList.add('is-current');
    tools.count.textContent = `${match + 1} of ${matches}`;
    if (scroll && marks.length) { setFollow(false); bring(marks[0]); }
  }

  function step(by) {
    if (matches) select((current + by + matches) % matches, true);
  }

  // --- follow the audio -----------------------------------------------------------------------------

  function setFollow(on, jump = false) {
    follow = on;
    if (tools.follow) tools.follow.setAttribute('aria-pressed', String(on));
    if (on && jump && speaking >= 0) bring(spans[speaking]);
  }

  function onTick(event) {
    const { episodeId, index, playing } = event.detail;
    const now = episodeId === id ? index : -1;
    if (now === speaking || !spans.length) return;
    if (speaking >= 0) spans[speaking].classList.remove('is-speaking');
    speaking = now;
    if (now < 0) return;
    spans[now].classList.add('is-speaking');
    if (!follow || !playing) return;
    const rect = spans[now].getBoundingClientRect();
    const top = (tools.follow.closest('.transcript-tools').getBoundingClientRect().bottom || 0) + 24;
    const bottom = innerHeight - (document.getElementById('player').offsetHeight || 0) - 48;
    if (rect.top < top || rect.bottom > bottom) bring(spans[now]);
  }

  const stopFollowing = () => { if (follow && speaking >= 0) setFollow(false); };
  const onKey = (event) => { if (SCROLL_KEYS.has(event.key) && !event.target.closest('input, textarea, button, select')) stopFollowing(); };

  // --- quote the selection --------------------------------------------------------------------------

  function selected() {
    const selection = getSelection();
    if (!tools.transcript || selection.isCollapsed || !selection.rangeCount) return null;
    const range = selection.getRangeAt(0);
    if (!tools.transcript.contains(range.commonAncestorContainer)) return null;
    const segOf = (node) => (node.nodeType === Node.ELEMENT_NODE ? node : node.parentElement)?.closest('.seg');
    const inRange = spans.filter((span) => range.intersectsNode(span));
    const first = segOf(range.startContainer) || inRange[0];
    const last = segOf(range.endContainer) || inRange[inRange.length - 1];
    if (!first || !last) return null;
    return { text: selection.toString(), first: segments[Number(first.dataset.i)], last: segments[Number(last.dataset.i)] };
  }

  const onSelection = () => { if (tools.quote) tools.quote.hidden = !selected(); };

  function copyQuote() {
    const picked = selected();
    if (!picked) return;
    const ep = doc.episode;
    const sameLine = picked.first === picked.last;
    copyText(citeQuote(picked.text, {
      title: ep.title, published: ep.published, page_url: safeUrl(ep.page_url),
      start_hms: fmtTime(picked.first.start), end_hms: sameLine ? '' : fmtTime(picked.last.end),
    }), 'Quote and citation copied');
  }

  document.addEventListener('ragio:tick', onTick);
  document.addEventListener('selectionchange', onSelection);
  addEventListener('wheel', stopFollowing, { passive: true });
  addEventListener('touchmove', stopFollowing, { passive: true });
  addEventListener('keydown', onKey);

  async function load() {
    try {
      show(await getTranscript(id));
    } catch (err) {
      fill(body, err.status === 404
        ? notice('No such episode', 'The link names an episode that is not in the catalog.', h('a', { class: 'button', href: '#/episodes' }, 'Browse episodes'))
        : failure(err, load));
    }
    ready();
  }
  load();

  return {
    key: id,
    async: true,
    focus: () => tools.find?.focus(),
    update: ({ params: next }) => { params = next; if (doc) arrive(next); },
    destroy: () => {
      document.removeEventListener('ragio:tick', onTick);
      document.removeEventListener('selectionchange', onSelection);
      removeEventListener('wheel', stopFollowing);
      removeEventListener('touchmove', stopFollowing);
      removeEventListener('keydown', onKey);
    },
  };
}
