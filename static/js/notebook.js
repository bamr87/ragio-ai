// The notebook: moments the reader saved, from an answer's sources, a search hit, a selection in a
// transcript or the player, each with a note. It lives in this browser's localStorage (nothing is
// sent anywhere) and leaves as Markdown, BibTeX or JSON; JSON comes back in through Import.
//
// The data functions (saved, save, update, remove, move, importItems) are used by the other views;
// `render` is the #/notebook view.

import { citeBibtex, citeText, fmtTime, itemSource, momentHash, notebookMarkdown, safeUrl } from './core.js';
import { playButton } from './components.js';
import { copyText, fill, h, icon, notice, store, toast } from './ui.js';

const KEY = 'notebook';
const SCHEMA = 'ragio-notebook/v1';
const FIELDS = ['episode_id', 'title', 'published', 'page_url', 'start', 'end', 'quote', 'excerpt', 'note', 'context', 'saved_at'];

// --- data -------------------------------------------------------------------------------------------

/** Every saved moment, in the reader's order. */
export function saved() {
  const items = store.get(KEY, []);
  return Array.isArray(items) ? items.filter(valid) : [];
}

function valid(item) {
  return item && typeof item === 'object' && typeof item.id === 'string' && typeof item.episode_id === 'string'
    && typeof item.title === 'string' && Number.isFinite(item.start) && Number.isFinite(item.end) && item.end >= item.start;
}

function write(items) {
  store.set(KEY, items);
  document.dispatchEvent(new CustomEvent('ragio:notebook', { detail: { count: items.length } }));
}

function clean(moment) {
  const item = {};
  for (const field of FIELDS) {
    const value = moment[field];
    if (value === undefined || value === null || value === '') continue;
    item[field] = typeof value === 'string' ? value.slice(0, field === 'note' ? 20_000 : 2_000) : value;
  }
  item.page_url = safeUrl(item.page_url || '') || undefined;
  return item;
}

/**
 * Save a moment: {episode_id, title, published, page_url, start, end} and, as there are, the
 * reader's `quote`, an `excerpt` for context, and `context` (where it was saved from). The same
 * moment saved twice is kept once. Says so in a toast, with Undo.
 */
export function save(moment) {
  const items = saved();
  const same = items.find((item) => item.episode_id === moment.episode_id && Math.abs(item.start - moment.start) < 0.5
    && Math.abs(item.end - moment.end) < 0.5 && (item.quote || '') === (moment.quote || ''));
  if (same) {
    toast('Already in your notebook', 'info', { label: 'Open', run: () => { location.hash = '#/notebook'; } });
    return same.id;
  }
  const item = { id: newId(), ...clean(moment), saved_at: new Date().toISOString() };
  write([...items, item]);
  toast(`Saved to your notebook (${items.length + 1})`, 'info', { label: 'Undo', run: () => remove(item.id, { quiet: true }) });
  return item.id;
}

export function update(id, patch) {
  // Rebuilt from the cleaned fields, so a field cleared by the patch (an emptied note) is dropped.
  write(saved().map((item) => (item.id === id ? { id, ...clean({ ...item, ...patch }) } : item)));
}

export function remove(id, { quiet = false } = {}) {
  const items = saved();
  const at = items.findIndex((item) => item.id === id);
  if (at < 0) return;
  const [gone] = items.splice(at, 1);
  write(items);
  if (!quiet) {
    toast('Removed from your notebook', 'info', { label: 'Undo', run: () => {
      const now = saved();
      now.splice(Math.min(at, now.length), 0, gone);
      write(now);
    } });
  }
}

export function move(id, by) {
  const items = saved();
  const at = items.findIndex((item) => item.id === id);
  const to = at + by;
  if (at < 0 || to < 0 || to >= items.length) return;
  [items[at], items[to]] = [items[to], items[at]];
  write(items);
}

/** Add the moments of an exported notebook; returns how many were new. */
export function importItems(data) {
  const incoming = Array.isArray(data) ? data : data && Array.isArray(data.items) ? data.items : null;
  if (!incoming) throw new Error('This is not a Ragio-Lab notebook export.');
  const items = saved();
  const known = new Set(items.map((item) => item.id));
  let added = 0;
  for (const raw of incoming) {
    const item = { ...clean(raw || {}), id: typeof raw?.id === 'string' && !known.has(raw.id) ? raw.id : newId() };
    if (!valid(item) || items.some((x) => x.id === raw?.id)) continue;
    items.push(item);
    known.add(item.id);
    added += 1;
  }
  write(items);
  return added;
}

function newId() {
  return (crypto.randomUUID ? crypto.randomUUID() : `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`);
}

/** A "Save" button for a moment, for a card or a row. */
export function saveButton(moment, label = 'Save') {
  return h('button', { class: 'text-button', type: 'button', onclick: () => save(moment) },
    icon('bookmark'), label, h('span', { class: 'sr-only' }, ` ${moment.title} at ${fmtTime(moment.start)} to your notebook`));
}

// --- the view ---------------------------------------------------------------------------------------

export function render(main) {
  const list = h('ol', { class: 'notebook-list' });
  const count = h('p', { class: 'meta', 'aria-live': 'polite' });
  // Hidden: the Import button opens it, and is the one control a keyboard or a screen reader meets.
  const fileInput = h('input', { type: 'file', accept: 'application/json,.json', hidden: true, onchange: importFile });
  const tools = h('div', { class: 'notebook-tools' },
    h('button', { class: 'button', type: 'button', onclick: () => download('md') }, icon('download'), 'Markdown'),
    h('button', { class: 'button', type: 'button', onclick: () => download('bib') }, icon('download'), 'BibTeX'),
    h('button', { class: 'button', type: 'button', onclick: () => download('json') }, icon('download'), 'JSON'),
    h('button', { class: 'button', type: 'button', onclick: () => fileInput.click() }, icon('upload'), 'Import JSON'),
    fileInput);
  main.append(
    h('div', { class: 'view-head' },
      h('h1', {}, 'Notebook'),
      h('p', { class: 'lede' }, 'Moments you saved, with your notes. They stay in this browser; export them to keep them anywhere.')),
    count, tools, list);

  const typing = new Map();  // item id → {timer, value}: a note typed and not yet written

  function flush(id) {
    const pending = typing.get(id);
    if (!pending) return;
    clearTimeout(pending.timer);
    typing.delete(id);
    update(id, { note: pending.value });
  }

  function paint() {
    const items = saved();
    count.textContent = items.length ? `${items.length} ${items.length === 1 ? 'moment' : 'moments'}` : '';
    for (const button of tools.querySelectorAll('button')) {
      if (!button.textContent.includes('Import')) button.disabled = !items.length;
    }
    if (!items.length) {
      fill(list, h('li', {}, notice('Nothing saved yet',
        'Save a moment from an answer’s sources, a search hit, words you select in a transcript, or the player (press s while it plays).',
        h('a', { class: 'button', href: '#/search' }, 'Search the transcripts'))));
      return;
    }
    fill(list, items.map((item, i) => entry(item, i, items.length)));
  }

  function entry(item, i, total) {
    const source = itemSource(item);
    const span = source.end_hms ? `${source.start_hms}–${source.end_hms}` : source.start_hms;
    const note = h('textarea', { class: 'note-field', rows: 2, id: `note-${item.id}`, placeholder: 'Your note' });
    note.value = item.note || '';
    note.addEventListener('input', () => {
      clearTimeout(typing.get(item.id)?.timer);
      typing.set(item.id, { value: note.value, timer: setTimeout(() => flush(item.id), 400) });
    });
    note.addEventListener('blur', () => flush(item.id));
    return h('li', { class: 'notebook-item' },
      h('header', { class: 'source-head' },
        h('a', { class: 'source-title', href: momentHash(item.episode_id, item.start) }, item.title),
        h('span', { class: 'meta' }, [item.published, span, item.context].filter(Boolean).join(' · '))),
      item.quote ? h('blockquote', { class: 'excerpt quote' }, `“${item.quote}”`)
        : item.excerpt ? h('p', { class: 'excerpt' }, item.excerpt) : null,
      h('label', { class: 'sr-only', for: `note-${item.id}` }, `Note on ${item.title} at ${span}`), note,
      h('div', { class: 'actions' },
        playButton({ ...source, title: item.title }),
        h('a', { class: 'text-button', href: momentHash(item.episode_id, item.start) }, 'Read in transcript'),
        h('button', { class: 'text-button', type: 'button', onclick: () => copyText(citeText(source), 'Citation copied') },
          'Copy citation', h('span', { class: 'sr-only' }, ` for ${item.title} at ${span}`)),
        h('span', { class: 'notebook-order' },
          h('button', { class: 'icon-button', type: 'button', disabled: i === 0, 'aria-label': `Move ${item.title} at ${span} up`,
            onclick: () => { move(item.id, -1); refocus(item.id, 'up'); } }, icon('up')),
          h('button', { class: 'icon-button', type: 'button', disabled: i === total - 1, 'aria-label': `Move ${item.title} at ${span} down`,
            onclick: () => { move(item.id, 1); refocus(item.id, 'down'); } }, icon('down')),
          h('button', { class: 'icon-button', type: 'button', 'aria-label': `Remove ${item.title} at ${span}`,
            onclick: () => remove(item.id) }, icon('trash')))));
  }

  /** After a move the list is redrawn: keep the focus on the same button of the same moment. */
  function refocus(id, which) {
    const items = saved();
    const i = items.findIndex((item) => item.id === id);
    const buttons = list.children[i]?.querySelectorAll('.notebook-order button');
    const target = buttons && buttons[which === 'up' ? 0 : 1];
    (target && !target.disabled ? target : buttons?.[which === 'up' ? 1 : 0])?.focus();
  }

  function download(kind) {
    const items = saved();
    const day = new Date().toISOString().slice(0, 10);
    const origin = location.origin + location.pathname;
    const [text, type] = {
      md: () => [notebookMarkdown(items, { origin, exportedAt: day }), 'text/markdown'],
      bib: () => [items.map((item) => citeBibtex(itemSource(item))).join('\n\n') + '\n', 'application/x-bibtex'],
      json: () => [JSON.stringify({ schema: SCHEMA, exported_at: new Date().toISOString(), items }, null, 2) + '\n', 'application/json'],
    }[kind]();
    const url = URL.createObjectURL(new Blob([text], { type: `${type};charset=utf-8` }));
    const link = h('a', { href: url, download: `ragio-notebook-${day}.${kind}` });
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  async function importFile() {
    const file = fileInput.files[0];
    fileInput.value = '';
    if (!file) return;
    try {
      const added = importItems(JSON.parse(await file.text()));
      toast(added ? `Imported ${added} ${added === 1 ? 'moment' : 'moments'}` : 'Nothing new to import');
    } catch (err) {
      toast(`Could not import ${file.name}: ${err instanceof SyntaxError ? 'it is not JSON' : err.message}`, 'error');
    }
  }

  const onChange = () => { if (!main.contains(document.activeElement) || !document.activeElement.classList.contains('note-field')) paint(); };
  document.addEventListener('ragio:notebook', onChange);
  paint();
  return {
    destroy: () => {
      document.removeEventListener('ragio:notebook', onChange);
      for (const id of [...typing.keys()]) flush(id);  // leaving the page never loses a note
    },
  };
}
