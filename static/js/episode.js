// One episode: its transcript to read, and the audio that goes with it.
//
// The words follow the audio (the line being spoken is marked, and the page scrolls with it until
// you scroll yourself), and the audio follows the words (select any line to hear it). ?t=754 opens
// the page at that second, which is what every citation and search hit links to; ?q= highlights
// a word throughout.
//
// Where Whisper's word timings are known, it goes down to the word: the word being spoken is lit
// (with the CSS Custom Highlight API, so the transcript's DOM is never rewritten for it), a click
// plays from the word under the pointer, and a quotation is timed from its first word to its last.
//
// Where `ragio context` has listened to the episode, each paragraph names its speaker, the words
// spoken over music are underlined, sounds are noted where they start, and the score (score.js)
// lays the whole hour out above the text.
//
// What the ad server inserted into the file at download (`ragio repeats`) is shown where it is
// heard, set apart under a heading that says so and why: search and answers leave it out.

import {
  buildHash, citeQuote, findInSegments, fmtDuration, fmtTime, highlightParts, insertedParts, safeUrl, segmentAt, seriesOf, spanText, spansIn, speakerOf,
  voiceEvidence, voiceName, voiceSlots, wordAt, wordFrom, wordTo,
} from './core.js';
import { momentUrl } from './components.js';
import { openListen } from './listen.js';
import { save } from './notebook.js';
import { cueMoment, getTranscript, playMoment, playerState } from './player.js';
import { score, voiceMark } from './score.js';
import { tagEditor } from './tags.js';
import { capabilities, copyText, failure, fill, h, icon, notice, prose, spinner, statusBadge, statusHint, store } from './ui.js';

const SCROLL_KEYS = new Set(['PageUp', 'PageDown', 'Home', 'End', 'ArrowUp', 'ArrowDown', ' ']);
const WORD_HIGHLIGHT = 'ragio-word';

/** The text node and offset at character `offset` of an element's text, or null past its end. */
function textPosition(el, offset) {
  const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
  let left = offset;
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    if (left <= node.length) return { node, offset: left };
    left -= node.length;
  }
  return null;
}

/** How many characters of an element's text come before a DOM position inside it. */
function charOffset(el, node, offset) {
  const range = document.createRange();
  range.selectNodeContents(el);
  range.setEnd(node, offset);
  return range.toString().length;
}

/** The DOM position under the pointer: caretPositionFromPoint where it exists, else the WebKit name. */
function caretAt(x, y) {
  if (document.caretPositionFromPoint) {
    const at = document.caretPositionFromPoint(x, y);
    return at && { node: at.offsetNode, offset: at.offset };
  }
  if (document.caretRangeFromPoint) {
    const at = document.caretRangeFromPoint(x, y);
    return at && { node: at.startContainer, offset: at.startOffset };
  }
  return null;
}

export function render(main, { id, params, ready, restoring }) {
  let doc = null;
  let segments = [];   // every segment in order
  let spans = [];      // the element for each, same index
  let speaking = -1;
  let follow = true;
  let matches = 0;     // how many times the find text occurs
  let current = -1;    // which occurrence is selected
  let raf = 0;         // the animation frame that moves the word highlight while audio plays
  let lit = '';        // "segment:word" that is lit, so a frame that changes nothing does nothing
  const tools = {};
  const wordHighlight = typeof Highlight === 'function' && CSS.highlights ? new Highlight() : null;
  if (wordHighlight) CSS.highlights.set(WORD_HIGHLIGHT, wordHighlight);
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
    const series = seriesOf(ep.title);
    const head = h('header', { class: 'episode-head' },
      h('h1', {}, ep.title),
      h('p', { class: 'meta episode-meta' },
        [ep.published, fmtDuration(ep.duration_sec), doc.words ? `${doc.words.toLocaleString()} words` : '']
          .filter(Boolean).join(' · '), ' ', statusBadge(ep.status),
        series ? h('a', { class: 'text-button', href: buildHash('episodes', '', { series }) }, `More of ${series}`) : null,
        page ? h('a', { class: 'text-button', href: page, target: '_blank', rel: 'noopener noreferrer' }, 'Episode page', icon('external')) : null),
      h('div', { class: 'episode-own-tags' }, h('span', { class: 'meta' }, icon('tag'), 'Your tags'), tagEditor(ep)));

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
      h('span', { class: 'meta downloads' }, icon('download'), 'Transcript', download('txt', 'Text'), download('vtt', 'WebVTT'), download('srt', 'SRT')),
      h('p', { class: 'meta hint' }, 'Select words in the transcript to quote them with a citation, save them to your notebook, or ask about the sound.'));

    // Each theme and person links to the episodes that share it.
    const told = ep.about || {};
    const links = (label, key, values = []) => (values.length ? h('p', { class: 'facet-line' }, h('span', { class: 'meta facet-name' }, label),
      values.map((value) => h('a', { class: 'facet-value', href: buildHash('episodes', '', { [key]: value }),
        title: `Every episode with ${value}` }, value))) : null);
    const about = (ep.description || told.summary) ? h('details', { class: 'about' },
      h('summary', {}, 'About this episode'),
      ep.description ? h('p', {}, ep.description) : null,
      told.summary ? h('div', { class: 'ai-summary' },
        h('p', { class: 'meta' }, 'Summary written by the local model from the transcript'),
        h('p', {}, told.summary),
        links('Themes', 'theme', told.themes), links('People', 'person', told.people)) : null) : null;

    tools.find = h('input', { id: 'find-input', type: 'search', autocomplete: 'off', placeholder: 'Find in this transcript',
      oninput: () => find(tools.find.value),
      onkeydown: (event) => { if (event.key === 'Enter') { event.preventDefault(); step(event.shiftKey ? -1 : 1); } } });
    tools.count = h('span', { class: 'find-count meta', 'aria-live': 'polite' });
    tools.prev = h('button', { class: 'icon-button', type: 'button', 'aria-label': 'Previous match', disabled: true, onclick: () => step(-1) }, icon('up'));
    tools.next = h('button', { class: 'icon-button', type: 'button', 'aria-label': 'Next match', disabled: true, onclick: () => step(1) }, icon('down'));
    tools.follow = h('button', { class: 'toggle', type: 'button', 'aria-pressed': 'true',
      title: 'Keep the line being spoken in view', onclick: () => setFollow(!follow, true) }, 'Follow audio');
    // Shown while text in the transcript is selected: what can be done with a quotation.
    tools.selection = h('div', { class: 'selection-tools', role: 'group', 'aria-label': 'Selected text', hidden: true },
      h('span', { class: 'meta selection-time', 'aria-live': 'polite' }),
      h('button', { class: 'button', type: 'button', onclick: copyQuote }, icon('quote'), 'Copy quote with citation'),
      h('button', { class: 'button', type: 'button', onclick: saveQuote }, icon('bookmark'), 'Save to notebook'));
    capabilities().then(({ deep_listen: on }) => {
      if (on && ep.has_audio) {
        tools.selection.append(h('button', { class: 'button', type: 'button', onclick: listenClosely }, icon('ear'), 'Ask about the sound'));
      }
    });
    spans = [];
    const transcript = h('article', { class: `transcript${doc.context ? ' has-context' : ''}`, 'aria-label': 'Transcript' }, transcriptBody());
    const layers = doc.context ? [layerToggle(transcript, 'voices', 'Voices', 'Name who is speaking'),
      layerToggle(transcript, 'sound', 'Sound', 'Show the music and sounds behind the words')] : [];
    const bar = h('div', { class: 'transcript-tools' },
      h('label', { class: 'sr-only', for: 'find-input' }, 'Find in this transcript'),
      h('div', { class: 'find' }, icon('search'), tools.find, tools.count, tools.prev, tools.next),
      layers, tools.follow, tools.selection);
    if (doc.context) {
      tools.score = score(doc, {
        go: (seconds) => (ep.has_audio ? listen(seconds) : bring(spans[Math.max(0, segmentAt(segments, seconds))])),
        solo: (speaker) => {
          transcript.classList.toggle('is-solo', speaker !== null);
          for (const el of transcript.querySelectorAll('.para')) el.classList.toggle('is-picked', el.dataset.speaker === String(speaker));
        },
      });
    }
    transcript.addEventListener('click', (event) => {
      const span = event.target.closest('.seg');
      if (!span || !ep.has_audio || !getSelection().isCollapsed) return;  // selecting text is not asking to play
      listen(timeAt(span, event.clientX, event.clientY));
    });
    tools.transcript = transcript;

    fill(body, head, actions,
      ep.has_audio ? null : h('p', { class: 'callout' }, prose('The audio for this episode is not on disk, so it can be read but not played. Run `python -m ragio download`.')),
      about, tools.score?.el, doc.context ? voiceList() : null, bar, transcript,
      h('p', { class: 'meta provenance' }, 'Transcribed locally with Whisper. Timestamps are from the audio file on this machine; names and rare words may be misheard.',
        doc.context ? ' Speakers, music and sounds were detected by local models: a change of voice can be a word off, one person can appear as two voices, and quiet sounds are missed.'
          : prose(` To see who is speaking and what is heard behind the words, run \`python -m ragio context --episode ${id}\`.`)));
    arrive(params, !restoring);
    onTick({ detail: playerState() });  // already loaded in the player, perhaps paused: mark its line now
  }

  // --- who is speaking, and what is behind the words --------------------------------------------------

  /** The paragraphs, with the wordless stretches between them. */
  function transcriptBody() {
    const { has_audio: playable } = doc.episode;
    const context = doc.context;
    const slots = context ? voiceSlots(context.speakers) : new Map();
    const layer = (name) => (context ? context.spans.filter((span) => span.layer === name) : []);
    const music = layer('music'), sounds = layer('sound'), line = layer('line');
    const sections = [...insertedParts(doc), ...layer('section')];  // inserted first: it names the whole slot
    const cues = context ? [...context.cues] : [];
    const noted = new Set();   // a span is noted once, where it starts
    const rows = [];
    let last = '';
    let part = null;

    const cueRow = (cue) => h('p', { class: 'cue' },
      h('button', { class: 'para-time', type: 'button', disabled: !playable, 'aria-label': `Play from ${fmtTime(cue.start)}`,
        onclick: () => listen(cue.start) }, fmtTime(cue.start)),
      h('span', { class: 'cue-label' }, icon('music'), `${cue.label}, ${Math.round(cue.end - cue.start)} seconds without words`));

    doc.paragraphs.forEach((para, at) => {
      while (cues.length && cues[0].start < para.start) rows.push(cueRow(cues.shift()));
      const next = doc.paragraphs[at + 1];
      const until = next ? next.start : para.end + 1;
      const section = spansIn(sections, para.start, para.end, (para.end - para.start) / 2)[0] || null;
      if (section !== part) {
        part = section;
        last = '';
        if (section) {
          rows.push(h('p', { class: 'part-head meta', title: section.why || '' }, icon('megaphone'),
            `${section.label} · ${fmtTime(section.start)}–${fmtTime(section.end)}${section.detail ? ` · ${section.detail}` : ''}`));
        }
      }
      const speaker = speakerOf(context, para.speaker);
      const phone = spansIn(line, para.start, para.end, (para.end - para.start) / 2).length > 0;
      const heading = context ? `${speaker ? speaker.idx : ''}:${phone}` : '';
      const voice = context && heading !== last ? h('h3', { class: 'para-voice' },
        voiceMark(speaker && slots.get(speaker.idx)),
        h('span', { title: speaker ? voiceEvidence(speaker) : '' }, speaker ? voiceName(speaker) : 'Unknown voice'),
        phone ? h('span', { class: 'para-line meta' }, icon('phone'), 'phone-quality audio') : null) : null;
      last = heading;
      const beds = music.filter((span) => !noted.has(span) && span.start < until && span.end > para.start);
      beds.forEach((span) => noted.add(span));

      rows.push(h('section', { class: `para voice-${(speaker && slots.get(speaker.idx)) || 'other'}${section ? ' in-part' : ''}`,
        dataset: context ? { speaker: String(para.speaker) } : {} },
      h('button', { class: 'para-time', type: 'button', disabled: !playable,
        'aria-label': `Play from ${para.start_hms}`,
        onclick: () => listen(para.start) }, para.start_hms),
      h('div', { class: 'para-text' }, voice, h('p', {}, para.segments.map((segment, i) => {
        const over = spansIn(music, segment.start, segment.end, (segment.end - segment.start) / 2).length > 0;
        const span = h('span', { class: `seg${over ? ' over-music' : ''}` }, segment.text);
        span.dataset.i = String(spans.length);
        spans.push(span);
        const heard = sounds.filter((sound) => !noted.has(sound) && sound.start < segment.end && sound.end > para.start);
        heard.forEach((sound) => noted.add(sound));
        return [i ? ' ' : null, heard.map((sound) => h('span', { class: 'sound-chip' }, `[${sound.label}] `)), span];
      }))),
      context ? h('aside', { class: 'para-heard' }, beds.map((span) => h('button', { class: 'heard-note', type: 'button', disabled: !playable,
        title: 'Hear this music', onclick: () => listen(span.start) },
      icon('music'), h('span', {}, spanText(span), h('span', { class: 'heard-time' }, ` ${fmtTime(span.start)}–${fmtTime(span.end)}`))))) : null));
    });
    rows.push(...cues.map(cueRow));
    return rows;
  }

  /** Who the voices are and how each got its name: the score's voice lanes as a list. */
  function voiceList() {
    const { speakers } = doc.context;
    const slots = voiceSlots(speakers);
    const main = speakers.filter((speaker) => !speaker.minor).sort((a, b) => b.seconds - a.seconds);
    const minor = speakers.length - main.length;
    return h('details', { class: 'about voices' },
      h('summary', {}, `Who is speaking: ${main.length} ${main.length === 1 ? 'voice' : 'voices'}, ${main.filter((speaker) => speaker.name).length} named`),
      h('ul', {}, main.map((speaker) => h('li', {},
        voiceMark(slots.get(speaker.idx)),
        h('strong', {}, voiceName(speaker)),
        h('span', { class: 'meta' }, fmtTime(speaker.seconds)),
        h('span', { class: 'meta' }, voiceEvidence(speaker), speaker.evidence_start !== null && doc.episode.has_audio
          ? [' ', h('button', { class: 'text-button', type: 'button', onclick: () => listen(speaker.evidence_start) }, 'Hear it')] : null)))),
      minor ? h('p', { class: 'meta' }, `And ${minor} more heard for under four seconds each.`) : null,
      h('p', { class: 'meta' }, 'To name or correct a voice, run ', h('code', {}, `python -m ragio speakers ${id} --name 3="Full Name"`), ' with its number from ', h('code', {}, `python -m ragio speakers ${id}`), '.'));
  }

  /** A switch for one layer of the transcript, remembered between episodes. */
  function layerToggle(transcript, name, label, title) {
    const button = h('button', { class: 'toggle', type: 'button', title, onclick: () => set(button.getAttribute('aria-pressed') !== 'true') }, label);
    const set = (on) => {
      button.setAttribute('aria-pressed', String(on));
      transcript.classList.toggle(`hide-${name}`, !on);
      store.set(`layer.${name}`, on);
    };
    set(store.get(`layer.${name}`, true));
    return button;
  }

  function listen(start) {
    setFollow(true);
    playMoment({ episodeId: id, start, title: doc.episode.title });
  }

  /** When the word under the pointer is spoken; the line's start where words are not timed. */
  function timeAt(span, x, y) {
    const segment = segments[Number(span.dataset.i)];
    const caret = segment.words && caretAt(x, y);
    if (!caret || !span.contains(caret.node)) return segment.start;
    return segment.words[wordFrom(segment.words, charOffset(span, caret.node, caret.offset))][0];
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
    lit = '';  // the spans' text nodes were replaced: the lit word's range points at old ones
    paintWord();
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

  /** Light the word being spoken, if words are timed and the player is in this episode. */
  function paintWord() {
    if (!wordHighlight || !spans.length) return;
    const { episodeId, time } = playerState();
    const i = episodeId === id ? segmentAt(segments, time) : -1;
    const words = i >= 0 ? segments[i].words : null;
    const w = words ? wordAt(words, time) : -1;
    const key = w >= 0 ? `${i}:${w}` : '';
    if (key === lit) return;
    lit = key;
    wordHighlight.clear();
    if (w < 0) return;
    const from = textPosition(spans[i], words[w][2]), to = textPosition(spans[i], words[w][3]);
    if (!from || !to) return;
    const range = new Range();
    range.setStart(from.node, from.offset);
    range.setEnd(to.node, to.offset);
    wordHighlight.add(range);
  }

  // timeupdate comes four times a second and a word lasts about a third of one, so while the audio
  // plays the word is moved on every frame; a pause or a seek paints it once, from the tick.
  function frame() {
    raf = 0;
    paintWord();
    const { episodeId, playing } = playerState();
    if (playing && episodeId === id) raf = requestAnimationFrame(frame);
  }

  function onTick(event) {
    if (wordHighlight && !raf) raf = requestAnimationFrame(frame);
    const { episodeId, index, playing, time } = event.detail;
    tools.score?.at(episodeId === id ? time : null);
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
    // Timed from the first selected word to the last where words are timed, else line to line.
    const a = segments[Number(first.dataset.i)], b = segments[Number(last.dataset.i)];
    let start = a.start, end = b.end;
    if (a.words && first.contains(range.startContainer)) {
      start = a.words[wordFrom(a.words, charOffset(first, range.startContainer, range.startOffset))][0];
    }
    if (b.words && last.contains(range.endContainer)) {
      end = b.words[wordTo(b.words, charOffset(last, range.endContainer, range.endOffset))][1];
    }
    return { text: selection.toString(), start, end: Math.max(start, end) };
  }

  /** The citation fields of the selected words: this episode, and their time range. */
  function selectionSource(picked) {
    const ep = doc.episode;
    const end = Math.floor(picked.end) > Math.floor(picked.start) ? fmtTime(picked.end) : '';
    return { episode_id: id, title: ep.title, published: ep.published, page_url: safeUrl(ep.page_url),
      start: picked.start, end: picked.end, start_hms: fmtTime(picked.start), end_hms: end };
  }

  function onSelection() {
    if (!tools.selection) return;
    const picked = selected();
    tools.selection.hidden = !picked;
    if (picked) {
      const source = selectionSource(picked);
      tools.selection.firstElementChild.textContent = source.end_hms ? `${source.start_hms}–${source.end_hms}` : source.start_hms;
    }
  }

  function saveQuote() {
    const picked = selected();
    if (picked) save({ ...selectionSource(picked), quote: picked.text.replace(/\s+/g, ' ').trim() });
  }

  function listenClosely() {
    const picked = selected();
    if (picked) openListen(selectionSource(picked));
  }

  function copyQuote() {
    const picked = selected();
    if (!picked) return;
    copyText(citeQuote(picked.text, selectionSource(picked)), 'Quote and citation copied');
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
      cancelAnimationFrame(raf);
      if (wordHighlight) CSS.highlights.delete(WORD_HIGHLIGHT);
      document.removeEventListener('ragio:tick', onTick);
      document.removeEventListener('selectionchange', onSelection);
      removeEventListener('wheel', stopFollowing);
      removeEventListener('touchmove', stopFollowing);
      removeEventListener('keydown', onKey);
    },
  };
}
