// Episodes: the whole catalog to search, filter, sort, group and tag, how far the pipeline has
// taken each one, and the way into a transcript.
//
// What an episode can be found by comes from /api/episodes: its title and date, its summary's
// themes and people (`index --summaries`), the voices named in it and the sounds heard in it
// (`ragio context`), and the reader's own tags (tags.js, kept in this browser). The whole state is
// in the URL (#/episodes?theme=memory|sleep&group=year), so Back and a copied link bring it back.

import {
  FACETS, GROUPS, HAS, LENGTHS, SORTS, STATUSES, browseParams, browseState, buildHash, cleanTag, countBy, facetCounts, filterEpisodes,
  fmtDuration, fold, groupEpisodes, lengthOf, peopleOf, seriesOf, sortEpisodes, statusCounts, yearOf,
} from './core.js';
import { api, failure, fill, h, icon, notice, replaceHash, spinner, statusBadge, statusLabel, statusTitle, toast } from './ui.js';
import { addTag, allTags, exportTags, importTags, removeTag, renameTag, setTags, tagEditor, tagOptions, tags } from './tags.js';

const GROUPS_OPEN = 12;   // up to this many groups start open; more start closed, and fill when opened
const GROUPS_SHOWN = 120; // groups listed before "Show all"
const SUGGESTED = 8;      // themes and people offered from the episodes shown
const LINE_VALUES = 12;   // values of one kind on a row before "and N more"
const WIDE = '(min-width: 40.01rem)';  // narrower, the filters start folded away (app.css's phone layout)

export function render(main, { params, ready }) {
  const state = browseState(params);
  let episodes = [];
  let groupsShown = GROUPS_SHOWN;
  let timer = 0;
  const el = {};
  const body = h('div', {}, spinner('Loading the catalog…'));

  main.append(
    h('div', { class: 'view-head' },
      h('h1', {}, 'Episodes'),
      h('p', { class: 'lede' }, 'Everything in the feed: search it, narrow it by year, length, theme, person, sound or your own tags, '
        + 'and group it. Themes and people come from each episode\'s summary, written by the local model. ',
      h('a', { href: '#/pipeline' }, 'Watch and run the pipeline'), '.')),
    body);

  const onTags = () => { if (el.manager) drawManager(); };
  document.addEventListener('ragio:tags', onTags);
  const wide = matchMedia(WIDE);
  const onWide = () => { if (wide.matches && el.filters) el.filters.open = true; };  // its summary is hidden there
  wide.addEventListener('change', onWide);

  // --- changing the state ----------------------------------------------------------------------------

  function set(patch) {
    Object.assign(state, patch);
    groupsShown = GROUPS_SHOWN;
    apply();
  }

  function addFacet(facet, value) {
    if (state[facet].some((x) => fold(x) === fold(value))) return;
    set({ [facet]: [...state[facet], value] });
  }

  function dropFacet(facet, value) {
    set({ [facet]: state[facet].filter((x) => fold(x) !== fold(value)) });
  }

  function clearFilters() {
    set({ q: '', status: '', from: null, to: null, length: '', series: '', has: '',
      ...Object.fromEntries(Object.keys(FACETS).map((facet) => [facet, []])) });
    el.search.value = '';
  }

  /** Narrow the list to one group's episodes. */
  function narrow(by, group) {
    if (by === 'year') set({ from: Number(group.key), to: Number(group.key) });
    else if (by === 'series' || by === 'length' || by === 'status') set({ [by]: group.key });
    else addFacet(by, group.label);
  }

  // --- the controls, built once -------------------------------------------------------------------------

  function select(id, label, options, value, onchange) {
    const control = h('select', { id, onchange: () => onchange(control.value) },
      options.map(([key, text]) => h('option', { value: key, selected: key === value }, text)));
    return { control, field: h('label', { class: 'inline-field', for: id }, label, control) };
  }

  /** A field that adds one value of a facet: type, or pick from what the episodes shown have. */
  function facetField(facet) {
    const id = `facet-${facet}`;
    const options = h('datalist', { id: `${id}-options` });
    const input = h('input', {
      id, class: 'facet-input', type: 'text', autocomplete: 'off', list: `${id}-options`, placeholder: `Add a ${FACETS[facet].toLowerCase()}`,
      onkeydown: (event) => { if (event.key === 'Enter') { event.preventDefault(); pick(); } },
      // Picking an option from the list is an input without typing: take it at once.
      oninput: (event) => { if (!event.inputType || event.inputType === 'insertReplacementText') pick(true); },
    });
    function pick(quiet = false) {
      const typed = input.value.trim();
      if (!typed) return;
      const known = [...options.children].map((option) => option.value).find((value) => fold(value) === fold(typed));
      if (!known) {
        if (!quiet) toast(`No ${FACETS[facet].toLowerCase()} “${typed}” among the episodes shown`);
        return;
      }
      input.value = '';
      addFacet(facet, known);
      input.focus();
    }
    return { input, options, field: h('span', { class: 'facet-field' }, h('label', { class: 'sr-only', for: id }, `Filter by ${FACETS[facet].toLowerCase()}`), input, options) };
  }

  function build() {
    const counts = statusCounts(episodes);
    const present = STATUSES.filter((status) => counts[status]);
    const years = episodes.map(yearOf).filter(Boolean);
    const span = years.length ? Array.from({ length: Math.max(...years) - Math.min(...years) + 1 }, (_, i) => String(Math.min(...years) + i)) : [];

    el.search = h('input', {
      id: 'episodes-filter', type: 'search', autocomplete: 'off', value: state.q,
      placeholder: 'Search titles, summaries, themes, people, sounds and your tags',
      oninput: () => { state.q = el.search.value; clearTimeout(timer); timer = setTimeout(() => set({}), 120); },
    });
    el.sort = select('episodes-sort', 'Sort', Object.entries(SORTS), state.sort, (sort) => set({ sort }));
    el.group = select('episodes-group', 'Group by', Object.entries(GROUPS), state.group, (group) => set({ group }));
    el.detail = h('input', { id: 'episodes-detail', type: 'checkbox', checked: state.detail, onchange: () => set({ detail: el.detail.checked }) });
    el.from = select('episodes-from', 'From', [['', 'any year'], ...span.map((y) => [y, y])], state.from ? String(state.from) : '',
      (from) => set({ from: from ? Number(from) : null }));
    el.to = select('episodes-to', 'to', [['', 'any year'], ...span.map((y) => [y, y])], state.to ? String(state.to) : '',
      (to) => set({ to: to ? Number(to) : null }));
    el.length = select('episodes-length', 'Length', [], state.length, (length) => set({ length }));
    el.series = select('episodes-series', 'Series', [], state.series, (series) => set({ series }));
    el.has = select('episodes-has', 'With', [['', 'anything'], ...Object.entries(HAS)], state.has, (has) => set({ has }));
    el.facets = Object.fromEntries(Object.keys(FACETS).map((facet) => [facet, facetField(facet)]));
    el.stages = present.map((status) => h('button', {
      class: 'stage', type: 'button', dataset: { status }, 'aria-pressed': 'false', title: statusTitle(status),
      onclick: () => set({ status: state.status === status ? '' : status }),
    }, h('span', { class: `swatch stage-${status}`, 'aria-hidden': 'true' }), statusLabel(status), h('strong', {}, counts[status].toLocaleString())));
    el.active = h('div', { class: 'active-filters', role: 'group', 'aria-label': 'Filters in use' });
    el.count = h('p', { class: 'meta browse-count', 'aria-live': 'polite' });
    el.suggest = h('div', { class: 'suggest' });
    el.list = h('div', { class: 'browse-list' });
    el.manager = h('details', { class: 'tag-manager' });
    el.bulk = bulkForm();
    el.bulkToggle = h('button', {
      class: 'text-button', type: 'button', 'aria-expanded': 'false',
      onclick: () => {
        const opening = el.bulk.hidden;
        el.bulk.hidden = !opening;
        el.bulkToggle.setAttribute('aria-expanded', String(opening));
        if (opening) el.bulk.querySelector('input').focus();
      },
    }, icon('tag'), h('span', {}));

    fill(body,
      // One whole split into its parts: a thin bar, and the chips beside it carry names and numbers.
      h('div', { class: 'pipeline', role: 'img', 'aria-label': present.map((status) => `${counts[status]} ${statusLabel(status).toLowerCase()}`).join(', ') },
        present.map((status) => h('span', { class: `pipeline-part stage-${status}`, style: `flex-grow:${counts[status]}` }))),
      h('div', { class: 'stages', role: 'group', 'aria-label': 'Filter by pipeline stage' }, el.stages),
      h('div', { class: 'list-tools' },
        h('label', { class: 'sr-only', for: 'episodes-filter' }, 'Search the episodes'), el.search),
      h('div', { class: 'browse-controls' }, el.sort.field, el.group.field,
        h('label', { class: 'inline-field', for: 'episodes-detail' }, el.detail, 'Show summaries')),
      el.filters = h('details', { class: 'browse-filter-box', open: wide.matches },
        h('summary', {}, 'Filters'),
        h('div', { class: 'browse-filters', role: 'group', 'aria-label': 'Filters' },
          h('span', { class: 'inline-field' }, el.from.field, el.to.field),
          el.length.field, el.series.field, el.has.field,
          Object.values(el.facets).map((facet) => facet.field))),
      el.active,
      h('div', { class: 'browse-summary' }, el.count, el.bulkToggle, el.manager),
      el.bulk,
      el.suggest,
      el.list);
    drawManager();
  }

  // --- tags for many episodes at once, and the tags themselves -----------------------------------------

  function bulkForm() {
    const input = h('input', { id: 'bulk-tag', class: 'tag-input', type: 'text', autocomplete: 'off', list: 'tag-options', maxlength: '200' });
    const ids = () => filterEpisodes(episodes, state, tags()).map((ep) => ep.id);
    const run = (add) => {
      const tag = cleanTag(input.value.replace(/,/g, ' '));
      if (!tag) { input.focus(); return; }
      const before = tags();
      const shown = ids();
      if (add) {
        const added = addTag(shown, tag);
        toast(`Tagged ${added.toLocaleString()} ${added === 1 ? 'episode' : 'episodes'} “${tag}”`, 'info', { label: 'Undo', run: () => { setTags(before); set({}); } });
      } else {
        removeTag(shown, tag);
        toast(`Took “${tag}” off the episodes shown`, 'info', { label: 'Undo', run: () => { setTags(before); set({}); } });
      }
      input.value = '';
      set({});
    };
    tagOptions();  // the shared list of tags exists before the field names it
    return h('form', { class: 'bulk-tag', hidden: true, onsubmit: (event) => { event.preventDefault(); run(true); } },
      h('label', { for: 'bulk-tag' }, 'A tag for every episode shown'), input,
      h('button', { class: 'button', type: 'submit' }, 'Add'),
      h('button', { class: 'text-button', type: 'button', onclick: () => run(false) }, 'Remove from these'));
  }

  function drawManager() {
    const counted = allTags();
    const fileInput = h('input', { type: 'file', accept: 'application/json,.json', hidden: true,
      onchange: async () => { const file = fileInput.files[0]; if (file) { await importTags(file); set({}); } fileInput.value = ''; } });
    const open = el.manager.open;
    fill(el.manager,
      h('summary', {}, `Your tags (${counted.length})`),
      counted.length ? h('ul', { class: 'tag-manager-list' }, counted.map(({ value, n }) => managed(value, n)))
        : h('p', { class: 'meta' }, 'None yet. Tag an episode with the tag button on its row, or every episode shown with "Tag these".'),
      h('p', { class: 'meta' }, 'Kept in this browser only.'),
      h('div', { class: 'actions' },
        counted.length ? h('button', { class: 'text-button', type: 'button', onclick: exportTags }, icon('download'), 'Export tags') : null,
        h('button', { class: 'text-button', type: 'button', onclick: () => fileInput.click() }, icon('upload'), 'Import tags'), fileInput));
    el.manager.open = open;
  }

  function managed(tag, n) {
    const item = h('li', {});
    const show = () => fill(item,
      h('button', { class: 'tag tag-filter', type: 'button', title: 'Show the episodes with this tag', onclick: () => addFacet('tag', tag) }, tag),
      h('span', { class: 'meta' }, `${n.toLocaleString()} ${n === 1 ? 'episode' : 'episodes'}`),
      h('button', { class: 'text-button', type: 'button', onclick: edit }, 'Rename', h('span', { class: 'sr-only' }, ` ${tag}`)),
      h('button', { class: 'text-button', type: 'button', onclick: drop }, 'Delete', h('span', { class: 'sr-only' }, ` ${tag}`)));
    const edit = () => {
      const input = h('input', { class: 'tag-input', type: 'text', value: tag, maxlength: '200', 'aria-label': `New name for the tag ${tag}`,
        onkeydown: (event) => {
          if (event.key === 'Escape') { event.preventDefault(); show(); }
          if (event.key === 'Enter') {
            event.preventDefault();
            const to = cleanTag(input.value.replace(/,/g, ' '));
            if (!to || fold(to) === fold(tag)) { show(); return; }
            renameTag(tag, to);
            set({ tag: state.tag.map((x) => (fold(x) === fold(tag) ? to : x)) });
          }
        } });
      fill(item, input, h('span', { class: 'meta' }, 'Enter to rename, Escape to keep'));
      input.focus();
      input.select();
    };
    const drop = () => {
      const before = tags();
      removeTag(Object.keys(before), tag);
      toast(`Deleted the tag “${tag}”`, 'info', { label: 'Undo', run: () => { setTags(before); set({}); } });
      set({ tag: state.tag.filter((x) => fold(x) !== fold(tag)) });
    };
    show();
    return item;
  }

  // --- drawing the list ------------------------------------------------------------------------------------

  function apply() {
    replaceHash(buildHash('episodes', '', browseParams(state)));
    const map = tags();
    const shown = sortEpisodes(filterEpisodes(episodes, state, map), state.sort);
    const without = (patch) => filterEpisodes(episodes, { ...state, ...patch }, map);

    for (const chip of el.stages) chip.setAttribute('aria-pressed', String(chip.dataset.status === state.status));
    el.sort.control.value = state.sort;
    el.group.control.value = state.group;
    el.from.control.value = state.from ? String(state.from) : '';
    el.to.control.value = state.to ? String(state.to) : '';
    el.has.control.value = state.has;
    options(el.length.control, 'any length', countBy(without({ length: '' }), (ep) => lengthOf(ep.duration_sec)),
      state.length, (key) => LENGTHS.find((length) => length.key === key).label, LENGTHS.map((length) => length.key));
    options(el.series.control, 'any series', countBy(without({ series: '' }), (ep) => seriesOf(ep.title)), state.series);
    for (const [facet, field] of Object.entries(el.facets)) {
      fill(field.options, facetCounts(shown, facet, map).filter(({ value }) => !state[facet].some((x) => fold(x) === fold(value)))
        .map(({ value }) => h('option', { value })));
    }
    drawActive();
    drawSuggestions(shown, map);

    const total = episodes.length.toLocaleString();
    const groups = groupEpisodes(shown, state.group, { sort: state.sort, tags: map });
    const many = state.group !== 'none' && Object.keys(FACETS).includes(state.group);
    el.count.textContent = (shown.length === episodes.length ? `${total} episodes` : `${shown.length.toLocaleString()} of ${total} episodes`)
      + (state.group === 'none' ? '' : ` in ${groups.length.toLocaleString()} ${groups.length === 1 ? 'group' : 'groups'}${many ? ' (an episode is in a group for each of its values)' : ''}`);
    el.bulkToggle.lastChild.textContent = `Tag ${shown.length === episodes.length ? 'all' : 'these'} ${shown.length.toLocaleString()}`;
    el.bulkToggle.hidden = !shown.length;

    if (!shown.length) {
      fill(el.list, h('div', { class: 'empty-filter' }, h('p', { class: 'meta' }, 'No episode matches these filters.'),
        h('button', { class: 'button', type: 'button', onclick: clearFilters }, 'Clear the filters')));
    } else if (state.group === 'none') {
      fill(el.list, h('ul', { class: 'episode-list' }, shown.map((ep) => row(ep, map))));
    } else {
      const open = groups.length <= GROUPS_OPEN;
      fill(el.list, groups.slice(0, groupsShown).map((group) => groupBox(group, open, map, shown.length)),
        groups.length > groupsShown ? h('button', { class: 'button more', type: 'button', onclick: () => { groupsShown = Infinity; apply(); } },
          `Show all ${groups.length.toLocaleString()} groups`) : null);
    }
  }

  /** Fill a <select> with "any …" and the values present, each with how many episodes have it. */
  function options(control, any, counted, value, label = (key) => key, order = null) {
    const list = order ? order.map((key) => counted.find((entry) => entry.value === key)).filter(Boolean) : counted;
    if (value && !list.some((entry) => entry.value === value)) list.unshift({ value, n: 0 });
    fill(control, h('option', { value: '' }, any),
      list.map((entry) => h('option', { value: entry.value, selected: entry.value === value }, `${label(entry.value)} (${entry.n.toLocaleString()})`)));
    control.value = value;
  }

  function drawActive() {
    const chip = (text, onclick) => h('button', { class: 'chip chip-removable', type: 'button', onclick },
      text, icon('close'), h('span', { class: 'sr-only' }, ' (remove this filter)'));
    const chips = [
      state.q.trim() ? chip(`“${state.q.trim()}”`, () => { el.search.value = ''; set({ q: '' }); }) : null,
      state.status ? chip(`Stage: ${statusLabel(state.status)}`, () => set({ status: '' })) : null,
      state.from || state.to ? chip(state.from === state.to ? `In ${state.from}` : `${state.from || '…'} to ${state.to || '…'}`, () => set({ from: null, to: null })) : null,
      state.length ? chip(LENGTHS.find((length) => length.key === state.length).label, () => set({ length: '' })) : null,
      state.series ? chip(`Series: ${state.series}`, () => set({ series: '' })) : null,
      state.has ? chip(`With ${HAS[state.has].toLowerCase()}`, () => set({ has: '' })) : null,
      ...Object.keys(FACETS).flatMap((facet) => state[facet].map((value) => chip(`${FACETS[facet]}: ${value}`, () => dropFacet(facet, value)))),
    ].filter(Boolean);
    fill(el.active, chips, chips.length > 1 ? h('button', { class: 'text-button', type: 'button', onclick: clearFilters }, 'Clear all') : null);
    el.active.hidden = !chips.length;
    el.filters.firstChild.textContent = chips.length ? `Filters (${chips.length} in use)` : 'Filters';
  }

  /** The themes and people most common among the episodes shown, one click from narrowing to them. */
  function drawSuggestions(shown, map) {
    const line = (facet, label) => {
      const top = facetCounts(shown, facet, map).filter(({ value, n }) => n > 1 && n < shown.length
        && !state[facet].some((x) => fold(x) === fold(value))).slice(0, SUGGESTED);
      return top.length ? h('p', { class: 'suggest-line' }, h('span', { class: 'meta' }, label),
        top.map(({ value, n }) => h('button', { class: 'chip', type: 'button', onclick: () => addFacet(facet, value),
          'aria-label': `Filter by ${FACETS[facet].toLowerCase()} ${value}, ${n} episodes` }, value, h('span', { class: 'meta' }, ` ${n}`)))) : null;
    };
    fill(el.suggest, shown.length > 1 ? [line('theme', 'Themes here'), line('person', 'People here')] : null);
  }

  function groupBox(group, open, map, shown) {
    const list = h('ul', { class: 'episode-list' });
    const n = group.episodes.length;
    const label = state.group === 'status' ? statusLabel(group.key) : group.label;
    const box = h('details', { class: 'episode-group', open },
      h('summary', {}, h('span', { class: 'group-label' }, label), h('span', { class: 'meta' }, `${n.toLocaleString()} ${n === 1 ? 'episode' : 'episodes'}`)),
      group.key && n < shown
        ? h('button', { class: 'text-button group-narrow', type: 'button', onclick: () => narrow(state.group, group) }, `Show only ${label}`) : null,
      list);
    const rows = () => { if (!list.childElementCount) fill(list, group.episodes.map((ep) => row(ep, map))); };
    if (open) rows();
    box.addEventListener('toggle', () => { if (box.open) rows(); });
    return box;
  }

  function row(ep, map) {
    const own = h('span', { class: 'episode-tags' });
    const drawTags = () => fill(own, (tags()[ep.id] || []).map((tag) => h('button', {
      class: 'tag tag-filter', type: 'button', title: 'Show the episodes with this tag', onclick: () => addFacet('tag', tag),
    }, tag)));
    const slot = h('div', { class: 'episode-tag-editor', hidden: true,
      onkeydown: (event) => { if (event.key === 'Escape') { event.preventDefault(); close(); toggle.focus(); } } });
    const toggle = h('button', {
      class: 'icon-button episode-tag-button', type: 'button', 'aria-expanded': 'false', 'aria-label': `Your tags for ${ep.title}`, title: 'Your tags',
      onclick: () => (slot.hidden ? openEditor() : close()),
    }, icon('tag'));
    const openEditor = () => {
      fill(slot, tagEditor(ep, { onchange: drawTags }), h('button', { class: 'text-button', type: 'button', onclick: () => { close(); toggle.focus(); } }, 'Done'));
      slot.hidden = false;
      own.hidden = true;  // the editor lists them, each removable
      toggle.setAttribute('aria-expanded', 'true');
      slot.querySelector('input').focus();
    };
    // Rows stay put while tags are edited; the list is drawn again with them when the editor closes.
    const close = () => {
      slot.hidden = true;
      own.hidden = false;
      fill(slot);
      toggle.setAttribute('aria-expanded', 'false');
      if (state.tag.length || state.has === 'tagged' || state.has === 'untagged' || state.group === 'tag' || state.q.trim()) {
        const focus = document.activeElement === toggle;
        apply();
        if (focus) el.list.querySelector(`[data-episode="${CSS.escape(ep.id)}"] .episode-tag-button`)?.focus();
      }
    };
    if (map[ep.id]?.length) drawTags();
    return h('li', { class: 'episode-row', dataset: { episode: ep.id } },
      h('span', { class: 'episode-date' }, ep.published || '—'),
      h('div', { class: 'episode-main' },
        h('a', { class: 'episode-title', href: buildHash('episode', ep.id) }, ep.title),
        ep.has_context ? h('span', { class: 'meta episode-context' }, 'speakers and sound') : null,
        own,
        state.detail ? about(ep) : null,
        ep.status === 'failed' && ep.error ? h('p', { class: 'episode-error' }, ep.error) : null,
        slot),
      h('span', { class: 'meta episode-duration' }, fmtDuration(ep.duration_sec)),
      h('span', { class: 'episode-status' }, statusBadge(ep.status)),
      toggle);
  }

  /** The summary, and its themes, people and sounds, each one click from filtering by it. */
  function about(ep) {
    const line = (label, facet, values) => {
      if (!values.length) return null;
      const chosen = new Set(state[facet].map(fold));
      return h('p', { class: 'facet-line' }, h('span', { class: 'meta facet-name' }, label),
        values.slice(0, LINE_VALUES).map((value) => h('button', {
          class: 'facet-value', type: 'button', 'aria-pressed': String(chosen.has(fold(value))),
          onclick: () => (chosen.has(fold(value)) ? dropFacet(facet, value) : addFacet(facet, value)),
        }, value)),
        values.length > LINE_VALUES ? h('span', { class: 'meta' }, `and ${values.length - LINE_VALUES} more`) : null);
    };
    return h('div', { class: 'episode-about' },
      ep.summary ? h('p', { class: 'episode-summary' }, ep.summary) : h('p', { class: 'meta' }, 'No summary yet: run `python -m ragio index --summaries`.'),
      line('Themes', 'theme', ep.themes || []), line('People', 'person', peopleOf(ep)), line('Heard', 'sound', ep.sounds || []));
  }

  async function load() {
    try {
      episodes = await api('/api/episodes');  // read on every visit: the pipeline may have moved on
      if (!episodes.length) {
        fill(body, notice('No episodes yet', 'Run `make pipeline` to catalog the feed and take three episodes end to end.'));
      } else {
        build();
        apply();
      }
    } catch (err) {
      fill(body, failure(err, load));
    }
    ready();
  }
  load();

  return {
    async: true,
    focus: () => (el.search || body).focus?.(),
    destroy: () => { clearTimeout(timer); document.removeEventListener('ragio:tags', onTags); wide.removeEventListener('change', onWide); },
  };
}
