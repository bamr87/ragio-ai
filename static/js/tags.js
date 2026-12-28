// The reader's own tags on episodes. Like the notebook they live in this browser's localStorage,
// never on the server (ADR 0004): {episode id: [tag]}. They leave and come back as JSON.
//
// The data functions are used by the Episodes view and an episode's page; `tagEditor` is the one
// control that changes one episode's tags.

import { mergedTags, parseTags, renamedTag, tagCounts, tagMap, withTag, withoutTag } from './core.js';
import { fill, h, icon, saveFile, store, toast } from './ui.js';

const KEY = 'tags';
const SCHEMA = 'ragio-tags/v1';
const OPTIONS = 'tag-options';  // one <datalist> of every tag, shared by every tag input on the page

/** Every tag, as {episode id: [tag]}. */
export function tags() {
  return tagMap(store.get(KEY, {}));
}

export function tagsOf(id) {
  return tags()[id] || [];
}

/** Store a whole map (as an Undo does). */
export function setTags(map) {
  store.set(KEY, map);
  tagOptions();
  document.dispatchEvent(new CustomEvent('ragio:tags'));
}

/** Tag these episodes. Returns how many of them did not have the tag. */
export function addTag(ids, tag) {
  const before = tags();
  const after = withTag(before, ids, tag);
  const added = ids.filter((id) => (after[id] || []).length > (before[id] || []).length).length;
  setTags(after);
  return added;
}

export function removeTag(ids, tag) {
  setTags(withoutTag(tags(), ids, tag));
}

export function renameTag(from, to) {
  setTags(renamedTag(tags(), from, to));
}

/** [{value, n}] of every tag, the most used first. */
export function allTags() {
  return tagCounts(tags());
}

export function exportTags() {
  const day = new Date().toISOString().slice(0, 10);
  saveFile(`ragio-tags-${day}.json`,
    JSON.stringify({ schema: SCHEMA, exported_at: new Date().toISOString(), tags: tags() }, null, 2) + '\n', 'application/json');
}

/** Add the tags of an exported file to these; says how many were new. */
export async function importTags(file) {
  try {
    const data = JSON.parse(await file.text());
    if (!data || typeof data !== 'object' || (data.schema && data.schema !== SCHEMA)) throw new Error('it is not a Ragio-Lab tags export');
    const [map, added] = mergedTags(tags(), data);
    setTags(map);
    toast(added ? `Imported ${added} ${added === 1 ? 'tag' : 'tags'}` : 'Nothing new to import');
  } catch (err) {
    toast(`Could not import ${file.name}: ${err instanceof SyntaxError ? 'it is not JSON' : err.message}`, 'error');
  }
}

/** The page's one list of tags to choose from (<datalist id="tag-options">), kept in step with what is stored. */
export function tagOptions() {
  let list = document.getElementById(OPTIONS);
  if (!list) {
    list = h('datalist', { id: OPTIONS });
    document.body.append(list);
  }
  fill(list, allTags().map(({ value }) => h('option', { value })));
}

let editors = 0;

/** An episode's tags, each removable, and a field that adds more (commas separate them). */
export function tagEditor(ep, { onchange = () => {} } = {}) {
  tagOptions();
  const id = `tag-input-${++editors}`;
  const list = h('ul', { class: 'tag-list' });
  const input = h('input', {
    id, class: 'tag-input', type: 'text', autocomplete: 'off', list: OPTIONS, maxlength: '200', placeholder: 'Add a tag',
    onkeydown: (event) => {
      if (event.key === 'Enter' || event.key === ',') { event.preventDefault(); add(); }
    },
  });
  function add() {
    const typed = parseTags(input.value);
    if (!typed.length) return;
    let map = tags();
    for (const tag of typed) map = withTag(map, [ep.id], tag);
    setTags(map);
    input.value = '';
    draw();
    onchange();
  }
  function draw() {
    fill(list, tagsOf(ep.id).map((tag) => h('li', { class: 'tag' }, h('span', {}, tag),
      h('button', {
        class: 'tag-remove', type: 'button', 'aria-label': `Remove the tag ${tag} from ${ep.title}`,
        onclick: () => { removeTag([ep.id], tag); draw(); onchange(); input.focus(); },
      }, icon('close')))));
  }
  draw();
  return h('div', { class: 'tag-editor', role: 'group', 'aria-label': `Your tags for ${ep.title}` },
    list, h('label', { class: 'sr-only', for: id }, `Add a tag to ${ep.title}`), input,
    h('button', { class: 'text-button', type: 'button', onclick: add }, 'Add'));
}
