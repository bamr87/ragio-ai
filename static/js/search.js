// Search: the same box, two ways to look.
//   Exact words  GET /api/find    SQLite FTS5: instant, and works with Qdrant and Ollama off.
//   By meaning   GET /api/search  hybrid retrieval: finds passages that say it in other words.
// The query, mode, order and year live in the URL, so a result page can be bookmarked and Back
// returns to it.

import { buildHash, highlightParts, momentHash, yearSeries } from './core.js';
import { playButton, sourceCard } from './components.js';
import { save } from './notebook.js';
import { api, failure, fill, h, icon, marked, notice, replaceHash, spinner } from './ui.js';

const PAGE = 20;
const EXAMPLES = ['"placebo effect"', 'memory -sleep', 'neuro*', 'crispr OR cas9'];
const SORTS = [['relevance', 'Best match'], ['mentions', 'Most passages'], ['newest', 'Newest first'], ['oldest', 'Oldest first']];

export function render(main, { params, ready }) {
  const query = { q: '', mode: 'words', sort: 'relevance', year: '' };
  let controller = null;
  let typing = 0;

  const input = h('input', { id: 'search-input', name: 'q', type: 'search', autocomplete: 'off', maxLength: 500,
    placeholder: 'Words that were said, or what you are looking for' });
  const modes = h('div', { class: 'segmented', role: 'radiogroup', 'aria-label': 'How to search' },
    [['words', 'Exact words'], ['meaning', 'By meaning']].map(([value, label]) => h('label', {},
      h('input', { type: 'radio', name: 'mode', value, onchange: () => { query.mode = value; query.year = ''; commit(); } }),
      h('span', {}, label))));
  const hint = h('p', { class: 'hint' });
  const results = h('div', { class: 'results', 'aria-live': 'polite' });

  main.append(
    h('div', { class: 'view-head' },
      h('h1', {}, 'Search the transcripts'),
      h('p', { class: 'lede' }, 'Every hit starts at the second it was said. Play it, or read on from there.')),
    h('form', { class: 'query-form', role: 'search', onsubmit: (event) => { event.preventDefault(); clearTimeout(typing); query.q = input.value.trim(); query.year = ''; commit(); } },
      h('label', { class: 'sr-only', for: 'search-input' }, 'Search the transcripts'), input,
      h('button', { class: 'button button-primary', type: 'submit' }, 'Search')),
    h('div', { class: 'search-options' }, modes, hint), results);

  input.addEventListener('input', () => {
    if (query.mode !== 'words') return;  // by-meaning costs an embedding per search: wait for Enter
    clearTimeout(typing);
    typing = setTimeout(() => { query.q = input.value.trim(); query.year = ''; commit(); }, 220);
  });

  function read(from) {
    query.q = from.get('q') || '';
    query.mode = from.get('mode') === 'meaning' ? 'meaning' : 'words';
    query.sort = SORTS.some(([value]) => value === from.get('sort')) ? from.get('sort') : 'relevance';
    query.year = /^\d{4}$/.test(from.get('year') || '') ? from.get('year') : '';
    if (input.value.trim() !== query.q) input.value = query.q;
    run();
  }

  /** The query changed here, in the page: put it in the URL (without a history entry) and search. */
  function commit() {
    replaceHash(buildHash('search', '', {
      q: query.q, mode: query.mode === 'meaning' ? 'meaning' : '', sort: query.sort === 'relevance' ? '' : query.sort, year: query.year }));
    run();
  }

  function run() {
    for (const radio of modes.querySelectorAll('input')) radio.checked = radio.value === query.mode;
    fill(hint, ...(query.mode === 'words'
      ? ['Words must share a passage. ', h('code', {}, '"exact phrase"'), ' ', h('code', {}, 'prefix*'), ' ', h('code', {}, 'either OR other'), ' ', h('code', {}, '-excluded')]
      : ['Finds passages about your words even when they are phrased differently. Needs Qdrant and Ollama running.']));
    controller?.abort();
    controller = new AbortController();
    if (query.q.length < 2) {
      ready();
      fill(results, notice('Two ways to search',
        'Exact words finds every passage where the words were said. By meaning finds passages about them.',
        EXAMPLES.map((example) => h('button', { class: 'chip', type: 'button', onclick: () => { input.value = example; query.q = example; query.mode = 'words'; commit(); } }, example))));
      return;
    }
    (query.mode === 'words' ? findWords : findMeaning)(controller.signal).then(ready);
  }

  async function findWords(signal, offset = 0, into = null) {
    if (!into) results.classList.add('is-stale');  // keep the last results on screen while typing
    let out;
    try {
      out = await api('/api/find', { signal, params: {
        q: query.q, sort: query.sort, limit: PAGE, offset, year_from: query.year, year_to: query.year } });
    } catch (err) {
      if (err.name === 'AbortError') return;
      results.classList.remove('is-stale');
      fill(results, err.status === 400 ? notice('Nothing to search for', err.message) : failure(err, run));
      return;
    }
    results.classList.remove('is-stale');
    if (into) {
      into.append(...out.episodes.map(wordsEpisode));
    } else {
      const list = h('div', { class: 'result-list' }, out.episodes.map(wordsEpisode));
      fill(results, summary(out), timeline(out), list);
      if (!out.episodes.length) {
        list.append(notice(query.year ? `No passage from ${query.year} says that` : 'No passage says that',
          'Check the spelling, try fewer words, or search by meaning instead.',
          h('button', { class: 'button', type: 'button', onclick: () => { query.mode = 'meaning'; query.year = ''; commit(); } }, 'Search by meaning')));
      }
      into = list;
    }
    results.querySelector('.more')?.remove();
    const shown = offset + out.episodes.length;
    if (shown < out.episodes_total) {
      results.append(h('button', { class: 'button more', type: 'button', onclick: () => findWords(signal, shown, into) },
        `Show more episodes (${out.episodes_total - shown} left)`));
    }
  }

  function summary(out) {
    const count = `${out.total.toLocaleString()} ${out.total === 1 ? 'passage' : 'passages'} in ${out.episodes_total.toLocaleString()} ${out.episodes_total === 1 ? 'episode' : 'episodes'}`;
    const sort = h('select', { id: 'search-sort', onchange: (event) => { query.sort = event.target.value; commit(); } },
      SORTS.map(([value, label]) => h('option', { value, selected: value === query.sort }, label)));
    return h('div', { class: 'result-summary' },
      h('p', {}, h('strong', {}, count), query.year ? [' from ', query.year, ' ',
        h('button', { class: 'chip chip-active', type: 'button', 'aria-label': `Remove the ${query.year} filter`,
          onclick: () => { query.year = ''; commit(); } }, `${query.year} ×`)] : null),
      h('label', { class: 'inline-field', for: 'search-sort' }, 'Order', sort));
  }

  /**
   * Passages per year as columns. One series, so one colour and no legend; a year is a filter.
   * The value of the column under the pointer or the focus is read out in the caption line, where
   * it covers nothing and a touch screen shows it too.
   */
  function timeline(out) {
    const series = yearSeries(out.years);
    if (series.length < 2) return null;  // a one-bar chart says nothing the count above does not
    const max = Math.max(...series.map((entry) => entry.n));
    const passages = (n) => `${n.toLocaleString()} ${n === 1 ? 'passage' : 'passages'}`;
    const readout = h('span', { class: 'meta timeline-readout' });
    const rest = () => fill(readout, ' · select a year to narrow the list');
    const show = (entry) => fill(readout, ' · ', h('strong', {}, passages(entry.n)), ` in ${entry.year}`);
    rest();
    const bars = series.map((entry) => {
      const selected = query.year === String(entry.year);
      const bar = h('button', {
        class: `timeline-bar${selected ? ' is-selected' : ''}`, type: 'button',
        disabled: entry.n === 0, 'aria-pressed': String(selected),
        'aria-label': `${entry.year}: ${passages(entry.n)}`,
        onclick: () => { query.year = selected ? '' : String(entry.year); commit(); },
      }, h('span', { class: 'timeline-fill', style: `height:${entry.n ? Math.max(4, Math.round((entry.n / max) * 100)) : 0}%` },
        entry.n === max ? h('span', { class: 'timeline-value' }, entry.n.toLocaleString()) : null));
      bar.addEventListener('pointerenter', () => show(entry));
      bar.addEventListener('focus', () => show(entry));
      bar.addEventListener('pointerleave', rest);
      bar.addEventListener('blur', rest);
      return bar;
    });
    const first = series[0].year, last = series[series.length - 1].year;
    return h('figure', { class: `timeline${query.year ? ' has-selection' : ''}` },
      h('figcaption', {}, 'Passages per year of broadcast', readout),
      h('div', { class: 'timeline-chart' },
        h('div', { class: 'timeline-plot' }, bars),
        h('div', { class: 'timeline-axis', 'aria-hidden': 'true' }, h('span', {}, first), h('span', {}, last))));
  }

  function wordsEpisode(ep) {
    const term = ep.hits.length && ep.hits[0].highlights.length
      ? ep.hits[0].snippet.slice(...ep.hits[0].highlights[0]) : '';
    return h('section', { class: 'result' },
      h('header', { class: 'result-head' },
        h('h2', {}, h('a', { href: buildHash('episode', ep.episode_id, { q: term }) }, ep.title)),
        h('span', { class: 'meta' }, [ep.published, `${ep.n} ${ep.n === 1 ? 'passage' : 'passages'}`].filter(Boolean).join(' · '))),
      h('ol', { class: 'hits' }, ep.hits.map((hit) => h('li', { class: 'hit' },
        playButton({ ...hit, end_hms: '', episode_id: ep.episode_id, title: ep.title }),
        h('a', { class: 'hit-text', href: momentHash(ep.episode_id, hit.start, term) },
          hit.speaker ? h('span', { class: 'meta hit-speaker' }, hit.speaker) : null,
          marked(highlightParts(hit.snippet, hit.highlights))),
        h('button', { class: 'icon-button hit-save', type: 'button',
          'aria-label': `Save ${ep.title} at ${hit.start_hms} to your notebook`, title: 'Save to your notebook',
          onclick: () => save({ episode_id: ep.episode_id, title: ep.title, published: ep.published, page_url: ep.page_url,
            start: hit.start, end: hit.end, excerpt: hit.snippet, context: `searched “${query.q}”` }) }, icon('bookmark'))))),
      ep.n > ep.hits.length ? h('a', { class: 'text-button', href: buildHash('episode', ep.episode_id, { q: term }) },
        `All mentions in the transcript →`) : null);
  }

  async function findMeaning(signal) {
    fill(results, spinner('Searching by meaning…'));
    let episodes;
    try {
      episodes = await api('/api/search', { signal, params: { q: query.q } });
    } catch (err) {
      if (err.name === 'AbortError') return;
      fill(results, err.isOutage
        ? notice('Search by meaning is offline', `${err.message}. It needs Qdrant and Ollama; exact-word search does not.`,
          h('button', { class: 'button', type: 'button', onclick: () => { query.mode = 'words'; commit(); } }, 'Search exact words instead'))
        : failure(err, run));
      return;
    }
    if (!episodes.length) {
      fill(results, notice('Nothing close to that', 'Try other words, or exact-word search.'));
      return;
    }
    const passages = episodes.reduce((total, ep) => total + ep.passages.length, 0);
    fill(results,
      h('div', { class: 'result-summary' }, h('p', {}, h('strong', {}, `${passages} ${passages === 1 ? 'passage' : 'passages'} in ${episodes.length} ${episodes.length === 1 ? 'episode' : 'episodes'}`), ', closest first')),
      h('div', { class: 'result-list' }, episodes.map((ep) => h('section', { class: 'result' },
        ep.passages.map((passage) => sourceCard({ ...passage,
          excerpt: passage.text.length > 280 ? passage.text.slice(0, 280) + '…' : passage.text }, { context: `searched “${query.q}” by meaning` }))))));
  }

  read(params);
  return {
    async: true,
    focus: () => { input.focus(); input.select(); },
    update: ({ params: next }) => read(next),
    destroy: () => { controller?.abort(); clearTimeout(typing); },
  };
}
