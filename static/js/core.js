// Pure logic for the UI: nothing here touches the DOM, the network or storage, so it runs under
// `node --test` as well as in the browser (tests/ui/core.test.mjs, run by tests/test_ui.py).

export const SHOW = 'Radiolab';

/** 754.2 → "12:34"; past the hour "1:02:03". Same rule as ragio/transcript.py fmt_ts. */
export function fmtTime(seconds) {
  const s = Math.max(0, Math.floor(Number(seconds) || 0));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
  const pad = (n) => String(n).padStart(2, '0');
  return h ? `${h}:${pad(m)}:${pad(sec)}` : `${m}:${pad(sec)}`;
}

/** "12:34" → 754, "1:02:03" → 3723; null when it is not a timestamp. */
export function parseTime(text) {
  if (!/^\d{1,3}(:\d{2}){1,2}$/.test(String(text).trim())) return null;
  return String(text).trim().split(':').reduce((total, part) => total * 60 + Number(part), 0);
}

/** 3480 → "58 min"; 3720 → "1 h 2 min"; nothing for an unknown duration. */
export function fmtDuration(seconds) {
  if (!seconds || seconds < 0) return '';
  const minutes = Math.max(1, Math.round(seconds / 60));
  return minutes < 60 ? `${minutes} min` : `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
}

/** The feed's links: only absolute http(s) ever becomes an href. */
export function safeUrl(url) {
  try {
    const parsed = new URL(url);
    return /^https?:$/.test(parsed.protocol) ? parsed.href : '';
  } catch (_) {
    return '';
  }
}

// --- routes: #/ask · #/search?q=… · #/episodes · #/episode/<id>?t=754&q=… -------------------------

/** A location.hash → {name, id, params}. Anything that is not a route is `notfound`. */
export function parseRoute(hash) {
  const raw = String(hash || '').replace(/^#/, '');
  if (raw === '' || raw === '/') return { name: 'ask', id: '', params: new URLSearchParams() };
  const [path, query = ''] = raw.split('?');
  const parts = path.split('/').filter(Boolean).map(decodeURIComponent);
  const params = new URLSearchParams(query);
  if (path.startsWith('/') && parts.length === 1 && ['ask', 'search', 'episodes', 'notebook', 'pipeline'].includes(parts[0])) {
    return { name: parts[0], id: '', params };
  }
  if (path.startsWith('/') && parts.length === 2 && parts[0] === 'episode') {
    return { name: 'episode', id: parts[1], params };
  }
  return { name: 'notfound', id: '', params };
}

/** The reverse: empty, null and undefined parameters are left out. */
export function buildHash(name, id = '', params = {}) {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== '' && value !== null && value !== undefined) query.set(key, String(value));
  }
  const text = query.toString();
  return `#/${name}${id ? '/' + encodeURIComponent(id) : ''}${text ? '?' + text : ''}`;
}

/** Where a moment lives in this app: the transcript, scrolled to that second. */
export function momentHash(episodeId, seconds, q = '') {
  return buildHash('episode', episodeId, { t: Math.floor(seconds), q });
}

// --- citations (the same strings ragio/cite.py writes; tests/test_ui.py holds the two together) ---

function citationParts(source) {
  const span = source.end_hms ? `${source.start_hms}–${source.end_hms}` : source.start_hms;
  return { date: source.published ? ` (${source.published})` : '', span, url: source.page_url || '' };
}

export function citeText(source) {
  const { date, span, url } = citationParts(source);
  return `${SHOW}, "${source.title}"${date}, ${span}${url ? ', ' + url : ''}`;
}

export function citeMarkdown(source) {
  const { date, span, url } = citationParts(source);
  const title = source.title.replace(/[[\]]/g, '\\$&');
  return `${SHOW}, "${url ? `[${title}](${url})` : title}"${date}, ${span}`;
}

/** BibTeX `@misc` for a source, character for character what ragio/cite.py writes. */
export function citeBibtex(source) {
  const tex = (text) => text.replace(/[\\&%$#_{}~^]/g, (ch) => ({ '\\': '\\textbackslash{}', '~': '\\textasciitilde{}', '^': '\\textasciicircum{}' }[ch] || `\\${ch}`));
  const published = source.published || '';
  const fields = [['author', `{${SHOW}}`], ['title', tex(source.title)], ['howpublished', 'Podcast episode']];
  if (/^\d{4}/.test(published)) fields.push(['year', published.slice(0, 4)]);
  if (/^\d{4}-\d{2}-\d{2}$/.test(published)) fields.push(['month', String(Number(published.slice(5, 7)))]);
  fields.push(['note', `Cited passage: ${source.end_hms ? `${source.start_hms}--${source.end_hms}` : source.start_hms}`]);
  if (source.page_url) fields.push(['url', source.page_url]);
  const body = fields.map(([name, value]) => `  ${name} = {${value}}`).join(',\n');
  return `@misc{radiolab_${source.episode_id}_${Math.floor(source.start)},\n${body}\n}`;
}

/** A quotation and where it was said, for notes: the words, then the citation. */
export function citeQuote(quote, source) {
  return `“${quote.replace(/\s+/g, ' ').trim()}”\n— ${citeText(source)}`;
}

/** An answer with its sources as a Markdown references list. */
export function answerMarkdown(question, answer, sources) {
  const refs = sources.map((source) => `- [${source.label}] ${citeMarkdown(source)}`).join('\n');
  return `**${question.trim()}**\n\n${answer.trim()}\n${refs ? '\n' + refs + '\n' : ''}`;
}

// --- the notebook ---------------------------------------------------------------------------------

/** One saved moment's citation fields: the source shape the citation functions take. */
export function itemSource(item) {
  return { ...item, start_hms: fmtTime(item.start), end_hms: Math.floor(item.end) > Math.floor(item.start) ? fmtTime(item.end) : '' };
}

/**
 * The notebook as Markdown, in the reader's order: for each moment its quotation or excerpt, the
 * reader's note, and its citation with a link back to the moment in this app (`origin`).
 */
export function notebookMarkdown(items, { origin = '', exportedAt = '' } = {}) {
  const lines = ['# Ragio-Lab notebook', '', `${exportedAt ? `Exported ${exportedAt} · ` : ''}${items.length} ${items.length === 1 ? 'moment' : 'moments'}`];
  for (const item of items) {
    const source = itemSource(item);
    const span = source.end_hms ? `${source.start_hms}–${source.end_hms}` : source.start_hms;
    lines.push('', `## ${item.title} · ${span}`, '');
    const words = (item.quote || item.excerpt || '').replace(/\s+/g, ' ').trim();
    if (words) lines.push(`> ${item.quote ? `“${words}”` : words}`, '');
    if (item.note && item.note.trim()) lines.push(item.note.trim(), '');
    lines.push(`— ${citeMarkdown(source)}${origin ? ` · [open](${origin}${momentHash(item.episode_id, item.start)})` : ''}`);
  }
  return lines.join('\n') + '\n';
}

// --- the answer text: citations become buttons, **bold** and *italic* are honoured ------------------

const CITE_GROUP = /\[(E\d+[^[\]\n]{0,80})\]/g;
const CITE_ITEM = /^E(\d+)(?:\s*@\s*(\d{1,3}(?::\d{2}){1,2}))?(?:\s*[–-]\s*\d{1,3}(?::\d{2}){1,2})?$/;
const EMPHASIS = /\*\*([^*\n]+)\*\*|(?<![*\w])\*([^*\s][^*\n]*)\*(?![*\w])/g;

/**
 * Split an answer into parts: {type:'text'|'bold'|'italic', text} and {type:'cite', label, seconds}.
 * The model is asked to cite as [E2 @ 14:02]; it also writes [E2], [E1, E3] and [E1 @ 1:05–2:10].
 * A bracket that names a label that is not among the sources stays plain text.
 */
export function parseAnswer(text, labels) {
  const known = new Set(labels);
  const parts = [];
  const pushText = (chunk) => {
    let last = 0;
    for (const m of chunk.matchAll(EMPHASIS)) {
      if (m.index > last) parts.push({ type: 'text', text: chunk.slice(last, m.index) });
      parts.push(m[1] !== undefined ? { type: 'bold', text: m[1] } : { type: 'italic', text: m[2] });
      last = m.index + m[0].length;
    }
    if (last < chunk.length) parts.push({ type: 'text', text: chunk.slice(last) });
  };
  let last = 0;
  for (const m of text.matchAll(CITE_GROUP)) {
    const items = m[1].split(/[,;]/).map((item) => CITE_ITEM.exec(item.trim()));
    if (items.some((item) => !item || !known.has(`E${item[1]}`))) continue;
    pushText(text.slice(last, m.index));
    for (const item of items) {
      parts.push({ type: 'cite', label: `E${item[1]}`, seconds: item[2] ? parseTime(item[2]) : null });
    }
    last = m.index + m[0].length;
  }
  pushText(text.slice(last));
  return parts;
}

/** Where a citation starts playing: the time the model named if it lies in the source, else its start. */
export function citeStart(source, seconds) {
  return seconds !== null && seconds >= Math.floor(source.start) && seconds <= source.end ? seconds : source.start;
}

// --- transcripts ----------------------------------------------------------------------------------

/** The index of the segment being spoken at `time`: the last one that has started. -1 before the first. */
export function segmentAt(segments, time) {
  let lo = 0, hi = segments.length - 1, found = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (segments[mid].start <= time) { found = mid; lo = mid + 1; } else { hi = mid - 1; }
  }
  return found;
}

// Word timings: a segment may carry `words`, [[start, end, from, to], ...] in seconds and in
// character offsets into its text (ragio/transcript.py align_words).

/**
 * The word being spoken at `time`: the last one that has started, held for `hold` seconds after
 * it ends so the highlight does not flicker between words. -1 before the first word or in a pause.
 */
export function wordAt(words, time, hold = 0.3) {
  let lo = 0, hi = words.length - 1, found = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (words[mid][0] <= time) { found = mid; lo = mid + 1; } else { hi = mid - 1; }
  }
  return found >= 0 && time <= words[found][1] + hold ? found : -1;
}

/** The word at or after character `offset`: where a click or a selection's start lands. */
export function wordFrom(words, offset) {
  const i = words.findIndex((word) => word[3] > offset);
  return i < 0 ? words.length - 1 : i;
}

/** The word at or before character `offset`: where a selection's end lands. */
export function wordTo(words, offset) {
  for (let i = words.length - 1; i >= 0; i -= 1) if (words[i][2] < offset) return i;
  return 0;
}

/** [start, end) ranges where `needle` occurs in `text`, ignoring case. */
export function findMatches(text, needle) {
  const wanted = needle.trim();
  if (!wanted) return [];
  // Any run of blanks in the needle matches any run of blanks in the text.
  const pattern = wanted.split(/\s+/).map((word) => word.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('\\s+');
  return Array.from(text.matchAll(new RegExp(pattern, 'giu')), (m) => [m.index, m.index + m[0].length]);
}

/** Cut `text` at the given sorted ranges: [{text, hit}] with nothing lost. */
export function highlightParts(text, ranges) {
  const parts = [];
  let last = 0;
  for (const [start, end] of ranges) {
    if (start < last || end <= start) continue;
    if (start > last) parts.push({ text: text.slice(last, start), hit: false });
    parts.push({ text: text.slice(start, end), hit: true });
    last = end;
  }
  if (last < text.length) parts.push({ text: text.slice(last), hit: false });
  return parts;
}

/**
 * A paragraph's segments joined by single spaces, searched as one text, so a phrase split over
 * two segments is still found. Returns, per segment, the ranges local to that segment's text,
 * each tagged with the number of the match it belongs to: [{range:[a,b], match}].
 */
export function findInSegments(texts, needle) {
  const offsets = [];
  let joined = '';
  for (const text of texts) {
    offsets.push(joined.length);
    joined += text + ' ';
  }
  const perSegment = texts.map(() => []);
  findMatches(joined, needle).forEach(([start, end], match) => {
    texts.forEach((text, i) => {
      const a = Math.max(start, offsets[i]) - offsets[i];
      const b = Math.min(end, offsets[i] + text.length) - offsets[i];
      if (b > a) perSegment[i].push({ range: [a, b], match });
    });
  });
  return { perSegment, count: findMatches(joined, needle).length };
}

// --- speakers and sound (`context` in the transcript document, from ragio/context.py) ----------------

/** Voices that get a colour of their own; the rest share a neutral one. */
export const VOICE_SLOTS = 6;

/** The people in a passage, named ones first: a list of "Voice 12, Voice 31" tells a reader only
 * how many there are. `labels` is a source's `speakers`. */
export function voicesLine(labels) {
  const named = labels.filter((label) => !/^Voice \d+$/.test(label));
  const rest = labels.length - named.length;
  if (!rest) return named.join(', ');
  if (labels.length === 1) return labels[0];
  return named.length ? `${named.join(', ')} and ${rest} unnamed ${rest === 1 ? 'voice' : 'voices'}` : `${rest} unnamed voices`;
}

/** speaker index → colour slot 1…6, by how long each voice speaks. A slot never changes with a filter. */
export function voiceSlots(speakers) {
  const ranked = speakers.filter((speaker) => !speaker.minor).sort((a, b) => b.seconds - a.seconds || a.idx - b.idx);
  return new Map(ranked.slice(0, VOICE_SLOTS).map((speaker, i) => [speaker.idx, i + 1]));
}

/** The speaker with this number: joined voices leave gaps, so it is not a place in the list. */
export function speakerOf(context, idx) {
  return (context && context.speakers.find((speaker) => speaker.idx === idx)) || null;
}

/** A voice's name as shown: a name nobody has confirmed carries a question mark. */
export function voiceName(speaker) {
  return speaker ? speaker.label + (speaker.source === 'suggested' ? '?' : '') : '';
}

/** Why a voice has its name, in a sentence. */
export function voiceEvidence(speaker) {
  if (!speaker.name) return speaker.minor ? '' : 'The episode has not named this voice.';
  if (speaker.source === 'edited') return 'You named this voice.';
  const when = speaker.evidence_start === null ? '' : ` at ${fmtTime(speaker.evidence_start)}`;
  return speaker.source === 'suggested'
    ? `Suggested by the local model from “${speaker.evidence}”${when}. Not confirmed.`
    : `Says “${speaker.evidence}”${when}.`;
}

export function spanText(span) {
  return span.detail ? `${span.label} (${span.detail})` : span.label;
}

/**
 * The material the ad server inserted into the file at download (ragio/repeats.py), as parts of the
 * transcript beside its sponsor messages and credits: {label, start, end, detail, why}.
 */
export function insertedParts(doc) {
  return ((doc && doc.repeats) || []).filter((span) => span.origin === 'inserted').map((span) => {
    const years = span.first_year && span.last_year
      ? (span.first_year === span.last_year ? `, ${span.first_year}` : `, ${span.first_year}–${span.last_year}`) : '';
    return { layer: 'section', label: span.label || 'Inserted at download', start: span.start, end: span.end,
      detail: `heard in ${span.episodes} episodes${years}; left out of search and answers`, why: span.why || '' };
  });
}

/** The spans that cover a second. */
export function spansAt(spans, time) {
  return spans.filter((span) => span.start <= time && time < span.end);
}

/** The spans that share at least `least` seconds with [start, end]. */
export function spansIn(spans, start, end, least = 0) {
  return spans.filter((span) => Math.min(span.end, end) - Math.max(span.start, start) > least);
}

/** Everything known about one second: [{kind: 'voice'|'music'|'sound'|'line'|'section', text, speaker?}]. */
export function spokenNow(doc, time) {
  if (!doc || !doc.context) return [];
  const segments = doc.paragraphs.flatMap((para) => para.segments);
  const segment = segments[segmentAt(segments, time)];
  const speaker = segment && time <= segment.end + 0.5 ? speakerOf(doc.context, segment.speaker) : null;
  return [
    ...(speaker ? [{ kind: 'voice', text: voiceName(speaker), speaker: speaker.idx }] : []),
    ...spansAt(doc.context.spans, time).map((span) => ({ kind: span.layer, text: spanText(span) })),
  ];
}

/**
 * The lanes of the score: {duration, lanes: [{kind, label, marks: [[start, end], …], speaker?, slot?}]}.
 * A lane per voice with a colour, most heard first, one for all other voices, then one per layer
 * that has anything in it. A voice's lines with less than `join` seconds between them are one mark.
 */
export function scoreLanes(doc, join = 1.5) {
  const { speakers, spans, duration } = doc.context;
  const slots = voiceSlots(speakers);
  const marks = new Map();
  for (const segment of doc.paragraphs.flatMap((para) => para.segments)) {
    const key = slots.has(segment.speaker) ? segment.speaker : 'others';
    if (!marks.has(key)) marks.set(key, []);
    const list = marks.get(key), last = list[list.length - 1];
    if (last && segment.start - last[1] < join) last[1] = Math.max(last[1], segment.end);
    else list.push([segment.start, segment.end]);
  }
  const lanes = [...slots].map(([speaker, slot]) => ({
    kind: 'voice', speaker, slot, label: voiceName(speakerOf(doc.context, speaker)), marks: marks.get(speaker) || [] }));
  if (marks.has('others')) lanes.push({ kind: 'others', label: 'Other voices', marks: marks.get('others') });
  for (const [kind, label] of [['music', 'Music'], ['sound', 'Sounds'], ['line', 'Phone quality'], ['section', 'Sponsors, credits']]) {
    const inLayer = spans.filter((span) => span.layer === kind).map((span) => [span.start, span.end]);
    if (inLayer.length) lanes.push({ kind, label, marks: inLayer });
  }
  const last = Math.max(1, ...lanes.flatMap((lane) => lane.marks.map((mark) => mark[1])));
  return { lanes, duration: Math.max(duration || 0, last) };
}

/** Round times for an axis: about `count` of them, never crowding the end. */
export function timeTicks(duration, count = 6) {
  const step = [15, 30, 60, 120, 300, 600, 900, 1800, 3600].find((size) => duration / size <= count) || 7200;
  return Array.from({ length: Math.ceil(duration / step) }, (_, i) => i * step).filter((tick) => tick <= duration - step * 0.3);
}

// --- search timeline ------------------------------------------------------------------------------

/** [{year, n}] with the years nobody mentioned it filled in as zero, so time reads evenly. */
export function yearSeries(years) {
  if (!years.length) return [];
  const counts = new Map(years.map((entry) => [entry.year, entry.n]));
  const first = Math.min(...counts.keys()), last = Math.max(...counts.keys());
  return Array.from({ length: last - first + 1 }, (_, i) => ({ year: first + i, n: counts.get(first + i) || 0 }));
}

/** Count episodes per pipeline status, in pipeline order. */
export const STATUSES = ['indexed', 'chunked', 'transcribed', 'downloaded', 'catalogued', 'failed'];
export function statusCounts(episodes) {
  const counts = Object.fromEntries(STATUSES.map((status) => [status, 0]));
  for (const ep of episodes) counts[ep.status] = (counts[ep.status] || 0) + 1;
  return counts;
}

// --- the episode list: search, filters, sorting, groups and the reader's tags (#/episodes) ---------

export const SORTS = { new: 'Newest first', old: 'Oldest first', title: 'Title, A to Z', long: 'Longest first', short: 'Shortest first' };
export const GROUPS = { none: 'Nothing', year: 'Year', series: 'Series', length: 'Length', status: 'Pipeline stage',
  theme: 'Theme', person: 'Person', sound: 'Sound heard', tag: 'Your tags' };
export const LENGTHS = [
  { key: 'short', label: 'Under 20 min', below: 1200 },
  { key: 'mid', label: '20 to 40 min', below: 2400 },
  { key: 'full', label: '40 to 60 min', below: 3600 },
  { key: 'long', label: 'Over an hour', below: Infinity },
];
export const HAS = { context: 'Speakers and sound', summary: 'A summary', tagged: 'One of your tags', untagged: 'None of your tags' };
/** The filters an episode can match several values of; every value chosen must match. */
export const FACETS = { theme: 'Theme', person: 'Person', sound: 'Sound', tag: 'Tag' };
const NONE = { theme: 'No themes', person: 'No one named', sound: 'No sounds found', tag: 'Not tagged' };
const LIST_SEP = '|';  // between values in the URL: sound labels can hold a comma ("Chewing, mastication")
export const TAG_MAX = 40;

const own = (object, key) => Object.prototype.hasOwnProperty.call(object, key);
/** For comparing words: lower case, without accents. */
export const fold = (text) => String(text ?? '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();

/** "More Perfect: Cruel and Unusual" → "More Perfect": the part of a title before its colon. */
export function seriesOf(title) {
  const m = /^([^:]{2,40}):\s/.exec(String(title || ''));
  return m ? m[1].trim() : '';
}

export function yearOf(ep) {
  const year = Number(String(ep.published || '').slice(0, 4));
  return Number.isInteger(year) && year > 0 ? year : null;
}

/** One of LENGTHS' keys, or '' when the length is unknown. */
export function lengthOf(seconds) {
  return seconds > 0 ? LENGTHS.find((length) => seconds < length.below).key : '';
}

/** The voices named in the episode first, then the people its summary names, each once. */
export function peopleOf(ep) {
  const seen = new Map();
  for (const name of [...(ep.voices || []), ...(ep.people || [])]) if (!seen.has(fold(name))) seen.set(fold(name), name);
  return [...seen.values()];
}

/** An episode's values for one of FACETS. `tags` is the reader's {episode id: [tag]}. */
export function valuesOf(ep, facet, tags = {}) {
  if (facet === 'theme') return ep.themes || [];
  if (facet === 'person') return peopleOf(ep);
  if (facet === 'sound') return ep.sounds || [];
  if (facet === 'tag') return tags[ep.id] || [];
  return [];
}

/** The list's state from its URL, with anything unknown dropped. */
export function browseState(params) {
  const get = (key) => (params.get(key) || '').trim();
  const list = (key) => [...new Set(get(key).split(LIST_SEP).map((value) => value.trim()).filter(Boolean))];
  const year = (key) => (/^\d{4}$/.test(get(key)) ? Number(get(key)) : null);
  return {
    q: params.get('q') || '',
    status: STATUSES.includes(get('status')) ? get('status') : '',
    from: year('from'), to: year('to'),
    length: LENGTHS.some((length) => length.key === get('length')) ? get('length') : '',
    series: get('series'),
    has: own(HAS, get('has')) ? get('has') : '',
    ...Object.fromEntries(Object.keys(FACETS).map((facet) => [facet, list(facet)])),
    sort: own(SORTS, get('sort')) ? get('sort') : 'new',
    group: own(GROUPS, get('group')) ? get('group') : 'none',
    detail: get('detail') === '1',
  };
}

/** The reverse, for buildHash: defaults are left out, so the plain list has a plain URL. */
export function browseParams(state) {
  return {
    q: state.q.trim(), status: state.status, from: state.from ?? '', to: state.to ?? '', length: state.length,
    series: state.series, has: state.has,
    ...Object.fromEntries(Object.keys(FACETS).map((facet) => [facet, state[facet].join(LIST_SEP)])),
    sort: state.sort === 'new' ? '' : state.sort, group: state.group === 'none' ? '' : state.group, detail: state.detail ? '1' : '',
  };
}

const haystacks = new WeakMap();
/** Every word of the query is in the title, the summary, a theme, a person, a sound or a tag. */
export function matchesText(ep, query, tags = {}) {
  const words = fold(query).split(/\s+/).filter(Boolean);
  if (!words.length) return true;
  if (!haystacks.has(ep)) {
    haystacks.set(ep, fold([ep.title, ep.summary, ...(ep.themes || []), ...peopleOf(ep), ...(ep.sounds || [])].join('\n')));
  }
  const text = `${haystacks.get(ep)}\n${fold((tags[ep.id] || []).join('\n'))}`;
  return words.every((word) => text.includes(word));
}

/** The episodes that pass every filter of `state`, in the order given. */
export function filterEpisodes(episodes, state, tags = {}) {
  const chosen = Object.keys(FACETS).filter((facet) => state[facet].length)
    .map((facet) => [facet, state[facet].map(fold)]);
  return episodes.filter((ep) => {
    const year = yearOf(ep);
    const tagged = (tags[ep.id] || []).length > 0;
    if ((state.status && ep.status !== state.status)
      || ((state.from || state.to) && year === null)  // null <= 2016 is true in JavaScript
      || (state.from && year < state.from) || (state.to && year > state.to)
      || (state.length && lengthOf(ep.duration_sec) !== state.length)
      || (state.series && seriesOf(ep.title) !== state.series)
      || (state.has === 'context' && !ep.has_context) || (state.has === 'summary' && !ep.summary)
      || (state.has === 'tagged' && !tagged) || (state.has === 'untagged' && tagged)) return false;
    for (const [facet, wanted] of chosen) {
      const values = new Set(valuesOf(ep, facet, tags).map(fold));
      if (!wanted.every((value) => values.has(value))) return false;
    }
    return matchesText(ep, state.q, tags);
  });
}

/** A sorted copy. Undated and unknown lengths go last; ties go newest first. */
export function sortEpisodes(episodes, sort) {
  const date = (ep) => ep.published || '';
  const length = (ep) => (ep.duration_sec > 0 ? ep.duration_sec : null);
  const last = (a, b, compare) => (a === null || a === '' ? (b === null || b === '' ? 0 : 1) : b === null || b === '' ? -1 : compare());
  const compare = {
    new: (a, b) => date(b).localeCompare(date(a)),
    old: (a, b) => last(date(a), date(b), () => date(a).localeCompare(date(b))),
    title: (a, b) => a.title.localeCompare(b.title, undefined, { sensitivity: 'base', numeric: true }),
    long: (a, b) => last(length(a), length(b), () => length(b) - length(a)),
    short: (a, b) => last(length(a), length(b), () => length(a) - length(b)),
  }[sort] || ((a, b) => date(b).localeCompare(date(a)));
  return [...episodes].sort((a, b) => compare(a, b) || date(b).localeCompare(date(a)) || String(a.id).localeCompare(String(b.id)));
}

/**
 * [{key, label, episodes}] in reading order, each group's episodes in the order given. Under a
 * facet an episode is in a group for each of its values, and the episodes with none come last.
 */
export function groupEpisodes(episodes, by, { sort = 'new', tags = {} } = {}) {
  if (!by || by === 'none') return [{ key: '', label: '', episodes }];
  const groups = new Map();
  const put = (key, label, ep) => {
    if (!groups.has(key)) groups.set(key, { key, label, episodes: [] });
    const group = groups.get(key);
    if (group.episodes.at(-1) !== ep) group.episodes.push(ep);  // "José" and "Jose" are one value
  };
  for (const ep of episodes) {
    if (by === 'year') { const year = yearOf(ep); put(year ? String(year) : '', year ? String(year) : 'No date', ep); }
    else if (by === 'series') { const series = seriesOf(ep.title); put(series, series || 'Not in a series', ep); }
    else if (by === 'length') {
      const length = lengthOf(ep.duration_sec);
      put(length, length ? LENGTHS.find((x) => x.key === length).label : 'Length unknown', ep);
    } else if (by === 'status') put(ep.status || '', ep.status || 'Unknown', ep);
    else {
      const values = valuesOf(ep, by, tags);
      if (!values.length) put('', NONE[by] || 'None', ep);
      for (const value of values) put(fold(value), value, ep);
    }
  }
  const named = [...groups.values()].filter((group) => group.key !== '');
  const order = {
    year: (a, b) => (sort === 'old' ? a.key - b.key : b.key - a.key),
    length: (a, b) => LENGTHS.findIndex((x) => x.key === a.key) - LENGTHS.findIndex((x) => x.key === b.key),
    status: (a, b) => STATUSES.indexOf(a.key) - STATUSES.indexOf(b.key),
  }[by] || ((a, b) => b.episodes.length - a.episodes.length || a.label.localeCompare(b.label));
  return [...named.sort(order), ...(groups.has('') ? [groups.get('')] : [])];
}

/** [{value, n}] for one of FACETS over these episodes, the most common first. */
export function facetCounts(episodes, facet, tags = {}) {
  const counts = new Map();
  for (const ep of episodes) {
    for (const value of valuesOf(ep, facet, tags)) {
      const entry = counts.get(fold(value));
      if (entry) entry.n += 1;
      else counts.set(fold(value), { value, n: 1 });
    }
  }
  return [...counts.values()].sort((a, b) => b.n - a.n || a.value.localeCompare(b.value));
}

/** [{value, n}] of one value per episode (its series, its length), the most common first. */
export function countBy(episodes, keyOf) {
  const counts = new Map();
  for (const ep of episodes) {
    const key = keyOf(ep);
    if (key) counts.set(key, (counts.get(key) || 0) + 1);
  }
  return [...counts].map(([value, n]) => ({ value, n })).sort((a, b) => b.n - a.n || a.value.localeCompare(b.value));
}

/** A tag as typed, tidied: one line without "|", at most TAG_MAX characters; '' if nothing is left. */
export function cleanTag(text) {
  return String(text ?? '').replace(/[|\s]+/g, ' ').trim().slice(0, TAG_MAX).trim();
}

/** "memory, to hear again" → ["memory", "to hear again"]: commas separate tags. */
export function parseTags(text) {
  const out = new Map();
  for (const part of String(text ?? '').split(',')) {
    const tag = cleanTag(part);
    if (tag && !out.has(fold(tag))) out.set(fold(tag), tag);
  }
  return [...out.values()];
}

/** The reader's tags as stored, checked: {episode id: [tag]}, with anything else dropped. */
export function tagMap(raw) {
  const out = {};
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return out;
  for (const [id, list] of Object.entries(raw)) {
    if (!id || !Array.isArray(list)) continue;
    const tags = parseTags(list.filter((tag) => typeof tag === 'string').map((tag) => tag.replace(/,/g, ' ')).join(','));
    if (tags.length) out[id] = tags.slice(0, 50);
  }
  return out;
}

/** A copy of `map` with `tag` on each of `ids`. */
export function withTag(map, ids, tag) {
  const clean = cleanTag(String(tag ?? '').replace(/,/g, ' '));
  if (!clean) return map;
  const out = { ...map };
  for (const id of ids) {
    const have = out[id] || [];
    if (!have.some((x) => fold(x) === fold(clean))) out[id] = [...have, clean];
  }
  return out;
}

/** A copy of `map` without `tag` on any of `ids`. */
export function withoutTag(map, ids, tag) {
  const out = { ...map };
  for (const id of ids) {
    if (!out[id]) continue;
    const kept = out[id].filter((x) => fold(x) !== fold(tag));
    if (kept.length) out[id] = kept;
    else delete out[id];
  }
  return out;
}

/** A copy of `map` with every `from` tag called `to` instead (joined with a `to` already there). */
export function renamedTag(map, from, to) {
  const ids = Object.keys(map).filter((id) => map[id].some((x) => fold(x) === fold(from)));
  return withTag(withoutTag(map, ids, from), ids, to);
}

/** [{value, n}] of the reader's tags, the most used first. */
export function tagCounts(map) {
  return countBy(Object.values(map).flat().map((value) => ({ value })), (entry) => entry.value);
}

/** The tags of an export ({schema, tags} or a bare map) added to `map`: [the new map, how many were new]. */
export function mergedTags(map, data) {
  const incoming = tagMap(data && typeof data === 'object' && 'tags' in data ? data.tags : data);
  let out = map, added = 0;
  for (const [id, tags] of Object.entries(incoming)) {
    for (const tag of tags) {
      const before = (out[id] || []).length;
      out = withTag(out, [id], tag);
      added += (out[id] || []).length - before;
    }
  }
  return [out, added];
}

// --- pipeline -------------------------------------------------------------------------------------

/** A span of time, roughly: 45 → "45 s", 600 → "10 min", 9000 → "2 h 30 min", 300000 → "3 d 11 h". */
export function fmtSpan(seconds) {
  const s = Math.max(0, Math.round(Number(seconds) || 0));
  if (s < 60) return `${s} s`;
  const minutes = Math.round(s / 60);
  if (minutes < 60) return `${minutes} min`;
  const hours = Math.floor(minutes / 60);
  if (hours < 48) return minutes % 60 ? `${hours} h ${minutes % 60} min` : `${hours} h`;
  const days = Math.floor(hours / 24);
  return hours % 24 ? `${days} d ${hours % 24} h` : `${days} d`;
}

/** The command line a step runs with these option values, exactly as the server builds it
 *  (ragio/jobs.py argv): empty, null and unticked options are left out. */
export function stepCommand(step, values = {}) {
  const words = ['python', '-m', 'ragio', step.name];
  for (const option of step.options || []) {
    const value = values[option.name];
    if (value === undefined || value === null || value === '' || value === false) continue;
    if (option.kind === 'bool') words.push(option.flag);
    else words.push(option.flag, String(value));
  }
  return words.join(' ');
}

/** How far a run has got, and roughly how long it has left: the time per item so far, times the
 *  items still to do, less the time already spent on the current one. `left` is null until an item
 *  is finished; `speed` is audio seconds per second, for the steps that hear audio. */
export function jobProgress(job, now) {
  const finished = (job.done || 0) + (job.failed || 0);
  const fraction = job.total ? Math.min(1, finished / job.total) : null;
  const onItem = job.item_started ? Math.max(0, now - job.item_started) : 0;
  let left = null;
  if (job.total && finished > 0 && job.busy > 0) {
    const each = job.busy / finished;
    left = Math.max(0, each * (job.total - finished) - Math.min(onItem, each));
  }
  const speed = job.audio > 0 && job.busy > 0 ? job.audio / job.busy : null;
  return { finished, fraction, left, speed, onItem };
}
