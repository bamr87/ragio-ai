// Unit tests for the UI's pure logic (static/js/core.js). No browser, no dependencies:
//   node --test tests/ui/        (tests/test_ui.py runs this from pytest, so CI runs it too)
import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  answerMarkdown, buildHash, citeBibtex, citeMarkdown, citeQuote, citeStart, citeText, findInSegments, findMatches,
  fmtDuration, fmtSpan, fmtTime, highlightParts, insertedParts, itemSource, jobProgress, momentHash, notebookMarkdown, parseAnswer, parseRoute, parseTime, safeUrl,
  scoreLanes, segmentAt, spansAt, spansIn, speakerOf, spokenNow, statusCounts, stepCommand, timeTicks, voiceEvidence, voiceName, voiceSlots, voicesLine,
  wordAt, wordFrom, wordTo, yearSeries,
  browseParams, browseState, cleanTag, countBy, facetCounts, filterEpisodes, groupEpisodes, lengthOf, mergedTags, parseTags,
  peopleOf, renamedTag, seriesOf, sortEpisodes, tagCounts, tagMap, valuesOf, withTag, withoutTag, yearOf,
} from '../../static/js/core.js';

const SOURCE = {
  label: 'E1', episode_id: 'a1b2c3d4e5f6', title: 'Placebo', published: '2007-05-18',
  page_url: 'https://radiolab.org/podcast/91539-placebo', start: 754.2, end: 842.9, start_hms: '12:34', end_hms: '14:02',
};

test('fmtTime and parseTime agree with the server', () => {
  assert.deepEqual([0, 59.9, 60, 754.2, 3600, 3723].map(fmtTime), ['0:00', '0:59', '1:00', '12:34', '1:00:00', '1:02:03']);
  assert.equal(fmtTime(-3), '0:00');
  assert.equal(fmtTime(undefined), '0:00');
  assert.deepEqual(['12:34', '1:02:03', '0:05', ' 2:00 '].map(parseTime), [754, 3723, 5, 120]);
  assert.deepEqual(['1234', '12:3', 'abc', '', '1:2:3'].map(parseTime), [null, null, null, null, null]);
});

test('fmtDuration', () => {
  assert.deepEqual([3480, 3720, 20, 0, null].map(fmtDuration), ['58 min', '1 h 2 min', '1 min', '', '']);
});

test('safeUrl lets only http(s) through', () => {
  assert.equal(safeUrl('https://example.org/a?b=1'), 'https://example.org/a?b=1');
  for (const bad of ['javascript:alert(1)', 'data:text/html,x', '/relative', '', null, 'ftp://x']) assert.equal(safeUrl(bad), '');
});

test('routes parse and build', () => {
  assert.equal(parseRoute('').name, 'ask');
  assert.equal(parseRoute('#/').name, 'ask');
  assert.equal(parseRoute('#/search?q=free+will&mode=meaning').params.get('q'), 'free will');
  assert.equal(parseRoute('#/notebook').name, 'notebook');
  const episode = parseRoute('#/episode/a1b2c3d4e5f6?t=754&q=sugar%20pill');
  assert.deepEqual([episode.name, episode.id, episode.params.get('t'), episode.params.get('q')], ['episode', 'a1b2c3d4e5f6', '754', 'sugar pill']);
  for (const stray of ['#main-content', '#/nope', '#/episode', '#/episode/a/b', '#/ask/extra', '#search']) {
    assert.equal(parseRoute(stray).name, 'notfound', stray);
  }
  assert.equal(buildHash('search', '', { q: '"free will" -judge', mode: '', year: 2012, sort: null }), '#/search?q=%22free+will%22+-judge&year=2012');
  assert.equal(buildHash('episodes'), '#/episodes');
  assert.equal(momentHash('a1b2', 754.9), '#/episode/a1b2?t=754');
  assert.equal(momentHash('a1b2', 0, 'sugar pill'), '#/episode/a1b2?t=0&q=sugar+pill');
  const back = parseRoute(buildHash('episode', 'id with/slash', { q: 'a&b=c' }));
  assert.deepEqual([back.id, back.params.get('q')], ['id with/slash', 'a&b=c']);
});

test('citations', () => {
  assert.equal(citeText(SOURCE), 'Radiolab, "Placebo" (2007-05-18), 12:34–14:02, https://radiolab.org/podcast/91539-placebo');
  assert.equal(citeMarkdown(SOURCE), 'Radiolab, "[Placebo](https://radiolab.org/podcast/91539-placebo)" (2007-05-18), 12:34–14:02');
  const bare = { ...SOURCE, title: 'Stress [live]', published: '', page_url: '' };
  assert.equal(citeText(bare), 'Radiolab, "Stress [live]", 12:34–14:02');
  assert.equal(citeMarkdown(bare), 'Radiolab, "Stress \\[live\\]", 12:34–14:02');
  assert.equal(citeText({ ...SOURCE, end_hms: '' }), 'Radiolab, "Placebo" (2007-05-18), 12:34, https://radiolab.org/podcast/91539-placebo');
  assert.equal(citeQuote('  the pills\n were   fake ', { ...SOURCE, end_hms: '' }),
    '“the pills were fake”\n— Radiolab, "Placebo" (2007-05-18), 12:34, https://radiolab.org/podcast/91539-placebo');
  assert.equal(answerMarkdown(' Why? ', 'Because [E1].\n', [SOURCE]),
    '**Why?**\n\nBecause [E1].\n\n- [E1] Radiolab, "[Placebo](https://radiolab.org/podcast/91539-placebo)" (2007-05-18), 12:34–14:02\n');
  assert.equal(answerMarkdown('Why?', 'Nobody knows.', []), '**Why?**\n\nNobody knows.\n');
});

test('parseAnswer turns citations into parts and leaves everything else alone', () => {
  const parts = parseAnswer('First [E1 @ 12:34], then [E2] and [E1, E3 @ 1:02:03]; range [E2 @ 4:05–5:10].', ['E1', 'E2', 'E3']);
  assert.deepEqual(parts.filter((p) => p.type === 'cite'), [
    { type: 'cite', label: 'E1', seconds: 754 }, { type: 'cite', label: 'E2', seconds: null },
    { type: 'cite', label: 'E1', seconds: null }, { type: 'cite', label: 'E3', seconds: 3723 },
    { type: 'cite', label: 'E2', seconds: 245 },
  ]);
  assert.equal(parts.filter((p) => p.type === 'text').map((p) => p.text).join('|'), 'First |, then | and |; range |.');
});

test('parseAnswer keeps unknown labels, half-written citations and other brackets as text', () => {
  const text = 'See [E9], [E1 @ 12', known = ['E1'];
  assert.deepEqual(parseAnswer(text, known), [{ type: 'text', text }]);
  assert.deepEqual(parseAnswer('[see note] [E1 or so] [E1, E9]', known), [{ type: 'text', text: '[see note] [E1 or so] [E1, E9]' }]);
  assert.deepEqual(parseAnswer('', known), []);
});

test('parseAnswer honours bold and italic, and nothing else', () => {
  assert.deepEqual(parseAnswer('**Short answer:** it *really* varies [E1].', ['E1']), [
    { type: 'bold', text: 'Short answer:' }, { type: 'text', text: ' it ' }, { type: 'italic', text: 'really' },
    { type: 'text', text: ' varies ' }, { type: 'cite', label: 'E1', seconds: null }, { type: 'text', text: '.' },
  ]);
  for (const plain of ['2 * 3 * 4', 'a*b*c', '* a list item', '<b>not markup</b> <script>x</script>', '**unclosed']) {
    assert.deepEqual(parseAnswer(plain, []), [{ type: 'text', text: plain }], plain);
  }
});

test('citeStart plays from the cited second only when it lies in the source', () => {
  assert.equal(citeStart(SOURCE, 800), 800);
  assert.equal(citeStart(SOURCE, 754), 754);      // the model rounds 754.2 down to 12:34
  assert.equal(citeStart(SOURCE, 5), 754.2);      // a time from some other passage
  assert.equal(citeStart(SOURCE, 900), 754.2);
  assert.equal(citeStart(SOURCE, null), 754.2);
});

test('segmentAt finds the line being spoken', () => {
  const segments = [{ start: 0, end: 4 }, { start: 4, end: 8 }, { start: 30, end: 34 }];
  assert.deepEqual([-1, 0, 3.9, 4, 20, 30, 999].map((t) => segmentAt(segments, t)), [-1, 0, 0, 1, 1, 2, 2]);
  assert.equal(segmentAt([], 5), -1);
  assert.equal(segmentAt([{ start: 2, end: 3 }], 1), -1);
});

test('findMatches and highlightParts', () => {
  assert.deepEqual(findMatches('A Placebo, placebos; PLACEBO.', 'placebo'), [[2, 9], [11, 18], [21, 28]]);
  assert.deepEqual(findMatches('sugar  pill and sugar\npill', 'sugar pill'), [[0, 11], [16, 26]]);
  assert.deepEqual(findMatches('what (exactly) is a.b?', '(exactly) is a.b?'), [[5, 22]]);
  assert.deepEqual(findMatches('anything', '   '), []);
  assert.deepEqual(highlightParts('the placebo effect', [[4, 11]]),
    [{ text: 'the ', hit: false }, { text: 'placebo', hit: true }, { text: ' effect', hit: false }]);
  assert.deepEqual(highlightParts('abc', []), [{ text: 'abc', hit: false }]);
  assert.equal(highlightParts('…so, the pain eased', [[1, 3], [9, 13]]).map((p) => p.text).join(''), '…so, the pain eased');
});

test('findInSegments finds a phrase that two segments share', () => {
  const texts = ['We are asking about the placebo', 'effect and why sugar pills work.', 'The placebo effect again.'];
  const found = findInSegments(texts, 'placebo effect');
  assert.equal(found.count, 2);
  assert.deepEqual(found.perSegment, [
    [{ range: [24, 31], match: 0 }],
    [{ range: [0, 6], match: 0 }],
    [{ range: [4, 18], match: 1 }],
  ]);
  assert.equal(texts[0].slice(24, 31) + ' ' + texts[1].slice(0, 6), 'placebo effect');
  assert.deepEqual(findInSegments(texts, 'nowhere'), { perSegment: [[], [], []], count: 0 });
});

test('yearSeries fills the silent years so time reads evenly', () => {
  assert.deepEqual(yearSeries([{ year: 2007, n: 3 }, { year: 2010, n: 1 }]),
    [{ year: 2007, n: 3 }, { year: 2008, n: 0 }, { year: 2009, n: 0 }, { year: 2010, n: 1 }]);
  assert.deepEqual(yearSeries([]), []);
  assert.deepEqual(yearSeries([{ year: 2012, n: 2 }]), [{ year: 2012, n: 2 }]);
});

test('statusCounts', () => {
  const counts = statusCounts([{ status: 'indexed' }, { status: 'indexed' }, { status: 'failed' }]);
  assert.deepEqual([counts.indexed, counts.failed, counts.catalogued], [2, 1, 0]);
});

test('word timings: the spoken word, and the word under a click or a selection', () => {
  // "will, or is it decided?" as ragio/transcript.py align_words returns it
  const words = [[5, 6, 0, 5], [6, 7, 6, 8], [7, 8, 9, 11], [8.5, 9, 12, 14], [9, 10, 15, 23]];
  assert.deepEqual([4.9, 5, 5.9, 6, 8.2, 8.4, 9.9, 10.3, 10.31, 99].map((t) => wordAt(words, t)), [-1, 0, 0, 1, 2, -1, 4, 4, -1, -1]);
  assert.equal(wordAt([], 3), -1);
  assert.deepEqual([0, 4, 5, 6, 13, 22, 23, 40].map((o) => wordFrom(words, o)), [0, 0, 1, 1, 3, 4, 4, 4]);
  assert.deepEqual([0, 1, 5, 6, 7, 14, 23].map((o) => wordTo(words, o)), [0, 0, 0, 0, 1, 3, 4]);
});

test('BibTeX for a source', () => {
  assert.equal(citeBibtex(SOURCE), [
    '@misc{radiolab_a1b2c3d4e5f6_754,', '  author = {{Radiolab}},', '  title = {Placebo},', '  howpublished = {Podcast episode},',
    '  year = {2007},', '  month = {5},', '  note = {Cited passage: 12:34--14:02},', '  url = {https://radiolab.org/podcast/91539-placebo}', '}',
  ].join('\n'));
  const odd = citeBibtex({ ...SOURCE, title: 'R&D: 100% {raw} ~ $x^2$ #1_a \\', published: '', page_url: '', end_hms: '' });
  assert.ok(odd.includes('title = {R\\&D: 100\\% \\{raw\\} \\textasciitilde{} \\$x\\textasciicircum{}2\\$ \\#1\\_a \\textbackslash{}}'), odd);
  assert.ok(odd.includes('note = {Cited passage: 12:34}') && !odd.includes('year =') && !odd.includes('url ='));
});

test('the notebook as Markdown', () => {
  const items = [
    { id: 'a', episode_id: 'e1', title: 'Placebo', published: '2007-05-18', page_url: 'https://example.org/p', start: 754.2, end: 757.9,
      quote: 'the pills  were fake', note: '  Compare with Stress.  ' },
    { id: 'b', episode_id: 'e2', title: 'Memory', published: '', start: 60, end: 60.4, excerpt: '…a river, they said…' },
  ];
  assert.deepEqual(itemSource(items[1]), { ...items[1], start_hms: '1:00', end_hms: '' });
  assert.equal(notebookMarkdown(items, { origin: 'http://localhost:8000/', exportedAt: '2026-12-20' }), [
    '# Ragio-Lab notebook', '', 'Exported 2026-12-20 · 2 moments', '',
    '## Placebo · 12:34–12:37', '', '> “the pills were fake”', '', 'Compare with Stress.', '',
    '— Radiolab, "[Placebo](https://example.org/p)" (2007-05-18), 12:34–12:37 · [open](http://localhost:8000/#/episode/e1?t=754)', '',
    '## Memory · 1:00', '', '> …a river, they said…', '',
    '— Radiolab, "Memory", 1:00 · [open](http://localhost:8000/#/episode/e2?t=60)', '',
  ].join('\n'));
  assert.equal(notebookMarkdown([]), '# Ragio-Lab notebook\n\n0 moments\n');
});

// --- speakers and sound ---

const speaker = (idx, seconds, more = {}) => ({ idx, seconds, name: null, source: null, evidence: null, evidence_start: null, label: `Voice ${idx + 1}`, minor: false, ...more });
const HEARD = {
  paragraphs: [
    { segments: [{ start: 0, end: 4, text: 'a', speaker: 0 }, { start: 4, end: 8, text: 'b', speaker: 0 }] },
    { segments: [{ start: 8, end: 20, text: 'c', speaker: 1 }] },
    { segments: [{ start: 30, end: 31, text: 'd', speaker: 2 }, { start: 32, end: 33, text: 'e', speaker: null }] },
  ],
  context: {
    duration: 60,
    speakers: [speaker(0, 8, { name: 'Ada Marsh', label: 'Ada Marsh', source: 'introduced', evidence: "I'm Ada Marsh", evidence_start: 65 }),
      speaker(1, 12, { name: 'Ines Roth', label: 'Ines Roth', source: 'suggested', evidence: 'the chemist, Ines Roth', evidence_start: 7 }),
      speaker(2, 1, { label: 'Another voice', minor: true })],
    spans: [{ layer: 'music', start: 2, end: 10, label: 'Music', detail: 'piano' }, { layer: 'line', start: 8, end: 20, label: 'Phone-quality audio', detail: null }],
  },
};

test('spokenNow says who speaks and what is heard at a second, and nothing where nothing is known', () => {
  assert.deepEqual(spokenNow(HEARD, 3).map((part) => part.text), ['Ada Marsh', 'Music (piano)']);
  assert.deepEqual(spokenNow(HEARD, 9).map((part) => [part.kind, part.text]), [['voice', 'Ines Roth?'], ['music', 'Music (piano)'], ['line', 'Phone-quality audio']]);
  assert.deepEqual(spokenNow(HEARD, 25), [], 'nobody is speaking between two lines');
  assert.deepEqual(spokenNow({ paragraphs: HEARD.paragraphs, context: null }, 3), []);
  assert.deepEqual(spokenNow(null, 3), []);
});

test('a name nobody has confirmed is shown as one, with why', () => {
  const [ada, ines, brief] = HEARD.context.speakers;
  assert.equal(voiceName(ada), 'Ada Marsh');
  assert.equal(voiceName(ines), 'Ines Roth?');
  assert.equal(voiceEvidence(ada), "Says “I'm Ada Marsh” at 1:05.");
  assert.match(voiceEvidence(ines), /^Suggested by the local model from “the chemist, Ines Roth” at 0:07\. Not confirmed\.$/);
  assert.equal(voiceEvidence(speaker(4, 90)), 'The episode has not named this voice.');
  assert.equal(voiceEvidence(brief), '');
});

test('voiceSlots gives colours to the most heard voices, six at most', () => {
  assert.deepEqual([...voiceSlots(HEARD.context.speakers)], [[1, 1], [0, 2]], 'a voice barely heard gets none');
  assert.equal(voiceSlots(Array.from({ length: 9 }, (_, i) => speaker(i, 10))).size, 6);
});

test('scoreLanes lays the episode out: voices, the others, then the layers that have something', () => {
  const { lanes, duration } = scoreLanes(HEARD);
  assert.equal(duration, 60);
  assert.deepEqual(lanes.map((lane) => [lane.label, lane.marks]), [
    ['Ines Roth?', [[8, 20]]], ['Ada Marsh', [[0, 8]]], ['Other voices', [[30, 33]]], ['Music', [[2, 10]]], ['Phone quality', [[8, 20]]]]);
});

test('spans at a second and in a range', () => {
  const { spans } = HEARD.context;
  assert.equal(spansAt(spans, 8).length, 2);
  assert.equal(spansAt(spans, 10).length, 1, 'a span ends before its last second');
  assert.equal(spansIn(spans, 9, 30, 1).length, 1, 'one second shared is not more than one');
});

test('a speaker is found by number, because joined voices leave gaps', () => {
  const context = { speakers: [speaker(0, 5), speaker(4, 9)] };
  assert.equal(speakerOf(context, 4).label, 'Voice 5');
  assert.equal(speakerOf(context, 1), null);
  assert.equal(speakerOf(null, 0), null);
});

test('timeTicks are round, few and clear of the end', () => {
  assert.deepEqual(timeTicks(3667), [0, 900, 1800, 2700, 3600].filter((t) => t <= 3667 - 270));
  assert.deepEqual(timeTicks(33), [0, 15]);
});

test('voicesLine names who it can and counts the rest', () => {
  assert.equal(voicesLine(['Voice 20', 'Ada Marsh', 'Voice 3', 'Ines Roth?']), 'Ada Marsh, Ines Roth? and 2 unnamed voices');
  assert.equal(voicesLine(['Ada Marsh', 'Voice 3']), 'Ada Marsh and 1 unnamed voice');
  assert.equal(voicesLine(['Voice 4', 'Voice 3']), '2 unnamed voices');
  assert.equal(voicesLine(['Voice 4']), 'Voice 4');
  assert.equal(voicesLine(['Ada Marsh']), 'Ada Marsh');
});

// --- pipeline ---------------------------------------------------------------------------------------

test('the pipeline view has a route of its own', () => {
  assert.equal(parseRoute('#/pipeline').name, 'pipeline');
  assert.equal(buildHash('pipeline'), '#/pipeline');
});

test('fmtSpan rounds a span of time to the units a reader wants', () => {
  assert.deepEqual([0, 45, 59.4, 600, 3600, 9000, 47 * 3600, 48 * 3600, 300000].map(fmtSpan),
    ['0 s', '45 s', '59 s', '10 min', '1 h', '2 h 30 min', '47 h', '2 d', '3 d 11 h']);
  assert.equal(fmtSpan(-5), '0 s');
  assert.equal(fmtSpan(null), '0 s');
});

const TRANSCRIBE = {
  name: 'transcribe',
  options: [
    { name: 'limit', flag: '--limit', kind: 'int' },
    { name: 'retry_failed', flag: '--retry-failed', kind: 'bool' },
    { name: 'backend', flag: '--backend', kind: 'choice', choices: ['faster-whisper', 'mlx'] },
  ],
};

test('stepCommand writes the command the server will run, leaving out what is not set', () => {
  assert.equal(stepCommand(TRANSCRIBE), 'python -m ragio transcribe');
  assert.equal(stepCommand(TRANSCRIBE, { limit: null, retry_failed: false, backend: null }), 'python -m ragio transcribe');
  assert.equal(stepCommand(TRANSCRIBE, { limit: 5, retry_failed: true, backend: 'mlx' }),
    'python -m ragio transcribe --limit 5 --retry-failed --backend mlx');
  assert.equal(stepCommand({ name: 'chunk', options: [] }, {}), 'python -m ragio chunk');
});

test('jobProgress: the share done, the time left from the time per episode so far, and the speed', () => {
  const now = 10_000;
  const job = { total: 10, done: 3, failed: 1, busy: 400, audio: 1600, item_started: now - 30 };
  const p = jobProgress(job, now);
  assert.equal(p.finished, 4);
  assert.equal(p.fraction, 0.4);
  assert.equal(p.left, 100 * 6 - 30);   // 100 s an episode, 6 to go, 30 s into the current one
  assert.equal(p.speed, 4);
  assert.equal(p.onItem, 30);
  // Before an episode is finished there is no estimate; a step that hears no audio has no speed.
  assert.deepEqual(jobProgress({ total: 5, done: 0, failed: 0, busy: 0, audio: 0, item_started: null }, now),
    { finished: 0, fraction: 0, left: null, speed: null, onItem: 0 });
  // A step that cannot know its total (reading the feed) has no share and no estimate.
  assert.equal(jobProgress({ total: null, done: 0, failed: 0, busy: 0, audio: 0 }, now).fraction, null);
  // The current episode taking longer than the average never makes the time left negative.
  assert.equal(jobProgress({ total: 2, done: 1, failed: 0, busy: 100, audio: 0, item_started: now - 500 }, now).left, 0);
});

test('insertedParts names what was inserted at download, with where it was heard, and nothing else', () => {
  const doc = { repeats: [
    { origin: 'inserted', label: 'Inserted at download', start: 1, end: 98, episodes: 559, first_year: 2006, last_year: 2026,
      why: 'heard in old and new episodes alike' },
    { origin: 'produced', label: 'Recurring in the show', start: 3000, end: 3012, episodes: 40, first_year: 2008, last_year: 2015 },
    { origin: 'inserted', start: 1500, end: 1530, episodes: 12, first_year: 2026, last_year: 2026 },
  ] };
  assert.deepEqual(insertedParts(doc).map((part) => [part.layer, part.label, part.start, part.end, part.detail]), [
    ['section', 'Inserted at download', 1, 98, 'heard in 559 episodes, 2006–2026; left out of search and answers'],
    ['section', 'Inserted at download', 1500, 1530, 'heard in 12 episodes, 2026; left out of search and answers'],
  ]);
  assert.equal(insertedParts(doc)[0].why, 'heard in old and new episodes alike');
  assert.deepEqual(insertedParts({ repeats: [] }), []);
  assert.deepEqual(insertedParts({}), [], 'a transcript from before `ragio repeats` has none');
  assert.deepEqual(insertedParts(null), []);
});

// --- the episode list ---------------------------------------------------------------------------------

const EPISODES = [
  { id: 'a', title: 'More Perfect: Cruel and Unusual', published: '2026-03-01', duration_sec: 3900, status: 'indexed', has_context: true,
    summary: 'About punishment.', themes: ['justice', 'law'], people: ['Jad Abumrad', 'José Ruiz'], voices: ['Jad Abumrad'], sounds: ['Laughter'] },
  { id: 'b', title: 'Memory and Forgetting', published: '2007-06-08', duration_sec: 3500, status: 'indexed', has_context: true,
    summary: 'How we remember.', themes: ['memory', 'sleep'], people: ['Oliver Sacks'], voices: ['Robert Krulwich'], sounds: ['Laughter', 'Chewing, mastication'] },
  { id: 'c', title: 'More Perfect: The Imperfect Plaintiffs', published: '2016-07-02', duration_sec: 1500, status: 'chunked', has_context: false,
    summary: null, themes: [], people: [], voices: [], sounds: [] },
  { id: 'd', title: 'Sleep', published: null, duration_sec: null, status: 'failed', has_context: false,
    summary: 'On sleep and memory.', themes: ['Sleep', 'memory'], people: ['Jose Ruiz'], voices: [], sounds: [] },
];
const ids = (list) => list.map((ep) => ep.id);
const state = (query = '') => browseState(new URLSearchParams(query));

test('series, year, length and people of an episode', () => {
  assert.deepEqual(EPISODES.map((ep) => seriesOf(ep.title)), ['More Perfect', '', 'More Perfect', '']);
  assert.equal(seriesOf('A: b'), '');                         // too short to be a series
  assert.equal(seriesOf('What time is it: now'), 'What time is it');
  assert.deepEqual(EPISODES.map(yearOf), [2026, 2007, 2016, null]);
  assert.deepEqual([0, 600, 1200, 2399, 3599, 3600, null].map(lengthOf), ['', 'short', 'mid', 'mid', 'full', 'long', '']);
  assert.deepEqual(peopleOf(EPISODES[0]), ['Jad Abumrad', 'José Ruiz']);  // the named voice once
  assert.deepEqual(valuesOf(EPISODES[1], 'tag', { b: ['to hear'] }), ['to hear']);
});

test('the state survives the URL, unknown values dropped', () => {
  const s = state('q=sleep&theme=memory|sleep&sound=Chewing%2C%20mastication&from=2007&to=2016&length=full&sort=old&group=theme&detail=1&has=summary');
  assert.deepEqual([s.theme, s.sound, s.from, s.to, s.length, s.sort, s.group, s.detail, s.has],
    [['memory', 'sleep'], ['Chewing, mastication'], 2007, 2016, 'full', 'old', 'theme', true, 'summary']);
  assert.deepEqual(state(new URLSearchParams(browseParams(s)).toString()), s);
  const bad = state('sort=toString&group=constructor&has=__proto__&length=huge&from=20&status=lost');
  assert.deepEqual([bad.sort, bad.group, bad.has, bad.length, bad.from, bad.status], ['new', 'none', '', '', null, '']);
  assert.deepEqual(browseParams(state()), { q: '', status: '', from: '', to: '', length: '', series: '', has: '',
    theme: '', person: '', sound: '', tag: '', sort: '', group: '', detail: '' });
});

test('filters: every value chosen must match, words without accents, years leave the undated out', () => {
  assert.deepEqual(ids(filterEpisodes(EPISODES, state('theme=memory'))), ['b', 'd']);
  assert.deepEqual(ids(filterEpisodes(EPISODES, state('theme=memory|SLEEP'))), ['b', 'd']);
  assert.deepEqual(ids(filterEpisodes(EPISODES, state('theme=memory&person=oliver%20sacks'))), ['b']);
  assert.deepEqual(ids(filterEpisodes(EPISODES, state('person=Jose%20Ruiz'))), ['a', 'd']);
  assert.deepEqual(ids(filterEpisodes(EPISODES, state('q=jose'))), ['a', 'd']);
  assert.deepEqual(ids(filterEpisodes(EPISODES, state('q=more%20perfect%20plaintiffs'))), ['c']);
  assert.deepEqual(ids(filterEpisodes(EPISODES, state('q=laughter'))), ['a', 'b']);
  assert.deepEqual(ids(filterEpisodes(EPISODES, state('from=2010'))), ['a', 'c']);
  assert.deepEqual(ids(filterEpisodes(EPISODES, state('to=2016'))), ['b', 'c']);
  assert.deepEqual(ids(filterEpisodes(EPISODES, state('series=More%20Perfect&length=mid'))), ['c']);
  assert.deepEqual(ids(filterEpisodes(EPISODES, state('has=context'))), ['a', 'b']);
  assert.deepEqual(ids(filterEpisodes(EPISODES, state('has=summary&status=failed'))), ['d']);
  const tags = { c: ['to hear'] };
  assert.deepEqual(ids(filterEpisodes(EPISODES, state('tag=To%20Hear'), tags)), ['c']);
  assert.deepEqual(ids(filterEpisodes(EPISODES, state('q=hear'), tags)), ['c']);
  assert.deepEqual(ids(filterEpisodes(EPISODES, state('has=untagged'), tags)), ['a', 'b', 'd']);
  assert.deepEqual(ids(filterEpisodes(EPISODES, state('has=tagged'), tags)), ['c']);
});

test('sorting keeps the undated and the unknown lengths last', () => {
  assert.deepEqual(ids(sortEpisodes(EPISODES, 'new')), ['a', 'c', 'b', 'd']);
  assert.deepEqual(ids(sortEpisodes(EPISODES, 'old')), ['b', 'c', 'a', 'd']);
  assert.deepEqual(ids(sortEpisodes(EPISODES, 'long')), ['a', 'b', 'c', 'd']);
  assert.deepEqual(ids(sortEpisodes(EPISODES, 'short')), ['c', 'b', 'a', 'd']);
  assert.deepEqual(ids(sortEpisodes(EPISODES, 'title')), ['b', 'a', 'c', 'd']);
  assert.deepEqual(ids(EPISODES), ['a', 'b', 'c', 'd']);  // a copy: the list given is not reordered
});

test('groups: in reading order, an episode under each of its values, the ones with none last', () => {
  const label = (groups) => groups.map((g) => [g.label, ids(g.episodes)]);
  assert.deepEqual(label(groupEpisodes(EPISODES, 'none')), [['', ['a', 'b', 'c', 'd']]]);
  assert.deepEqual(label(groupEpisodes(EPISODES, 'year')), [['2026', ['a']], ['2016', ['c']], ['2007', ['b']], ['No date', ['d']]]);
  assert.deepEqual(label(groupEpisodes(EPISODES, 'year', { sort: 'old' })).map(([l]) => l), ['2007', '2016', '2026', 'No date']);
  assert.deepEqual(label(groupEpisodes(EPISODES, 'series')), [['More Perfect', ['a', 'c']], ['Not in a series', ['b', 'd']]]);
  assert.deepEqual(label(groupEpisodes(EPISODES, 'length')),
    [['20 to 40 min', ['c']], ['40 to 60 min', ['b']], ['Over an hour', ['a']], ['Length unknown', ['d']]]);
  assert.deepEqual(label(groupEpisodes(EPISODES, 'status')).map(([l]) => l), ['indexed', 'chunked', 'failed']);
  assert.deepEqual(label(groupEpisodes(EPISODES, 'theme')),
    [['memory', ['b', 'd']], ['sleep', ['b', 'd']], ['justice', ['a']], ['law', ['a']], ['No themes', ['c']]]);
  // "José Ruiz" and "Jose Ruiz" are one person, and an episode is in a group once.
  const person = groupEpisodes([{ ...EPISODES[0], people: ['José Ruiz', 'Jose Ruiz'] }, EPISODES[3]], 'person');
  assert.deepEqual(label(person), [['José Ruiz', ['a', 'd']], ['Jad Abumrad', ['a']]]);
  assert.deepEqual(label(groupEpisodes(EPISODES, 'tag', { tags: { b: ['x'] } })), [['x', ['b']], ['Not tagged', ['a', 'c', 'd']]]);
});

test('counts for the filters', () => {
  assert.deepEqual(facetCounts(EPISODES, 'theme').slice(0, 2), [{ value: 'memory', n: 2 }, { value: 'sleep', n: 2 }]);
  assert.deepEqual(facetCounts(EPISODES, 'sound'), [{ value: 'Laughter', n: 2 }, { value: 'Chewing, mastication', n: 1 }]);
  assert.deepEqual(countBy(EPISODES, (ep) => seriesOf(ep.title)), [{ value: 'More Perfect', n: 2 }]);
});

test('tags: typed, tidied, stored and changed without touching the map given', () => {
  assert.deepEqual(parseTags(' to hear,  Memory , memory,, a|b '), ['to hear', 'Memory', 'a b']);
  assert.equal(cleanTag('x'.repeat(60)).length, 40);
  assert.deepEqual(tagMap({ a: ['x', 'X', 7, 'y,z'], b: 'x', c: [], '': ['q'] }), { a: ['x', 'y z'] });
  assert.deepEqual(tagMap(null), {});
  assert.deepEqual(tagMap(['x']), {});
  const map = { a: ['x'] };
  const tagged = withTag(map, ['a', 'b'], 'X');
  assert.deepEqual(tagged, { a: ['x'], b: ['X'] });
  assert.deepEqual(map, { a: ['x'] });
  assert.deepEqual(withTag(map, ['a'], '  '), map);
  assert.deepEqual(withoutTag(tagged, ['a', 'b', 'z'], 'x'), {});
  assert.deepEqual(renamedTag({ a: ['x', 'y'], b: ['x'] }, 'x', 'y'), { a: ['y'], b: ['y'] });
  assert.deepEqual(tagCounts({ a: ['x', 'y'], b: ['x'] }), [{ value: 'x', n: 2 }, { value: 'y', n: 1 }]);
  assert.deepEqual(mergedTags({ a: ['x'] }, { schema: 'ragio-tags/v1', tags: { a: ['X', 'y'], b: ['z'] } }), [{ a: ['x', 'y'], b: ['z'] }, 2]);
  assert.deepEqual(mergedTags({}, { b: ['z'] }), [{ b: ['z'] }, 1]);
});
