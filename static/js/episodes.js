// Episodes: the whole catalog, how far the pipeline has taken it, and the way into a transcript.

import { STATUSES, buildHash, fmtDuration, statusCounts } from './core.js';
import { api, failure, fill, h, notice, replaceHash, spinner, statusBadge, statusLabel, statusTitle } from './ui.js';

export function render(main, { params, ready }) {
  const filter = { q: params.get('q') || '', status: STATUSES.includes(params.get('status')) ? params.get('status') : '' };
  const input = h('input', { id: 'episodes-filter', type: 'search', autocomplete: 'off', value: filter.q,
    placeholder: 'Filter by title', oninput: () => { filter.q = input.value; apply(); } });
  const body = h('div', {}, spinner('Loading the catalog…'));
  let rows = [];
  let count = null;

  main.append(
    h('div', { class: 'view-head' },
      h('h1', {}, 'Episodes'),
      h('p', { class: 'lede' }, 'Everything in the feed, and how far the pipeline has taken each one. ',
        h('a', { href: '#/pipeline' }, 'Watch and run the pipeline'), '.')),
    body);

  function apply() {
    replaceHash(buildHash('episodes', '', { q: filter.q.trim(), status: filter.status }));
    const wanted = filter.q.trim().toLowerCase();
    let shown = 0;
    for (const { ep, el } of rows) {
      const visible = (!filter.status || ep.status === filter.status) && (!wanted || ep.title.toLowerCase().includes(wanted));
      el.hidden = !visible;
      shown += visible;
    }
    count.textContent = shown === rows.length ? `${rows.length.toLocaleString()} episodes` : `${shown.toLocaleString()} of ${rows.length.toLocaleString()} episodes`;
    for (const chip of body.querySelectorAll('.stage')) chip.setAttribute('aria-pressed', String(chip.dataset.status === filter.status));
    body.querySelector('.empty-filter').hidden = shown > 0;
  }

  function show(episodes) {
    if (!episodes.length) {
      fill(body, notice('No episodes yet', 'Run `make pipeline` to catalog the feed and take three episodes end to end.'));
      return;
    }
    const counts = statusCounts(episodes);
    const present = STATUSES.filter((status) => counts[status]);
    rows = episodes.map((ep) => ({ ep, el: row(ep) }));
    count = h('p', { class: 'meta', 'aria-live': 'polite' });
    fill(body,
      // One whole split into its parts: a thin bar, and the chips beside it carry names and numbers.
      h('div', { class: 'pipeline', role: 'img', 'aria-label': present.map((status) => `${counts[status]} ${statusLabel(status).toLowerCase()}`).join(', ') },
        present.map((status) => h('span', { class: `pipeline-part stage-${status}`, style: `flex-grow:${counts[status]}` }))),
      h('div', { class: 'stages', role: 'group', 'aria-label': 'Filter by pipeline stage' },
        present.map((status) => h('button', {
          class: 'stage', type: 'button', dataset: { status }, 'aria-pressed': 'false', title: statusTitle(status),
          onclick: () => { filter.status = filter.status === status ? '' : status; apply(); },
        }, h('span', { class: `swatch stage-${status}`, 'aria-hidden': 'true' }), statusLabel(status), h('strong', {}, counts[status].toLocaleString())))),
      h('div', { class: 'list-tools' },
        h('label', { class: 'sr-only', for: 'episodes-filter' }, 'Filter episodes by title'), input, count),
      h('ul', { class: 'episode-list' }, rows.map((entry) => entry.el)),
      h('p', { class: 'meta empty-filter', hidden: true }, 'No episode matches that filter.'));
    apply();
  }

  function row(ep) {
    return h('li', { class: 'episode-row' },
      h('span', { class: 'episode-date' }, ep.published || '—'),
      h('div', { class: 'episode-main' },
        h('a', { class: 'episode-title', href: buildHash('episode', ep.id) }, ep.title),
        ep.has_context ? h('span', { class: 'meta episode-context' }, 'speakers and sound') : null,
        ep.status === 'failed' && ep.error ? h('p', { class: 'episode-error' }, ep.error) : null),
      h('span', { class: 'meta episode-duration' }, fmtDuration(ep.duration_sec)),
      h('span', { class: 'episode-status' }, statusBadge(ep.status)));
  }

  async function load() {
    try {
      show(await api('/api/episodes'));  // read on every visit: the pipeline may have moved on
    } catch (err) {
      fill(body, failure(err, load));
    }
    ready();
  }
  load();

  return { async: true, focus: () => input.focus(), destroy: () => {} };
}
