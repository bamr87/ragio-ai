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
  if (path.startsWith('/') && parts.length === 1 && ['ask', 'search', 'episodes', 'notebook'].includes(parts[0])) {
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
