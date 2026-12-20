// Unit tests for the UI's pure logic (static/js/core.js). No browser, no dependencies:
//   node --test tests/ui/        (tests/test_ui.py runs this from pytest, so CI runs it too)
import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  answerMarkdown, buildHash, citeBibtex, citeMarkdown, citeQuote, citeStart, citeText, findInSegments, findMatches,
  fmtDuration, fmtTime, highlightParts, itemSource, momentHash, notebookMarkdown, parseAnswer, parseRoute, parseTime, safeUrl,
  segmentAt, statusCounts, wordAt, wordFrom, wordTo, yearSeries,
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
