// Ragio-Lab's UI: one page, six views, no build step. This file is the shell: it routes
// location.hash to a view (static/js/<view>.js), keeps the header honest about what is running,
// and owns the keyboard. See DESIGN.md § 6.1.

import { parseRoute } from './js/core.js';
import * as ask from './js/ask.js';
import * as episode from './js/episode.js';
import * as episodes from './js/episodes.js';
import * as notebook from './js/notebook.js';
import * as pipeline from './js/pipeline.js';
import { initPlayer, playerState, saveNow, seekBy, toggle } from './js/player.js';
import * as search from './js/search.js';
import { fill, h, icon, navigate, notice, store } from './js/ui.js';

const notfound = {
  render(main) {
    main.append(h('h1', { class: 'sr-only' }, 'Page not found'), notice('Nothing at this address', 'The link does not name a page of this app.',
      h('a', { class: 'button button-primary', href: '#/ask' }, 'Ask a question'),
      h('a', { class: 'button', href: '#/search' }, 'Search the transcripts'),
      h('a', { class: 'button', href: '#/episodes' }, 'Browse episodes')));
    return { destroy: () => {} };
  },
};
const VIEWS = { ask, search, episodes, episode, notebook, pipeline, notfound };
const TITLES = { ask: 'Ask', search: 'Search', episodes: 'Episodes', episode: 'Episode', notebook: 'Notebook', pipeline: 'Pipeline', notfound: 'Not found' };

const main = document.getElementById('main-content');
const scrolls = new Map();  // hash → how far down the reader was, for Back and Forward
let mounted = null;         // {name, key, hash, handle}
let linked = false;         // this navigation came from a link, not from Back or Forward
let focusNext = false;      // put the cursor in the next view's search box (Ctrl+K from elsewhere)
let stack = null;           // {db, qdrant} as /readyz last reported them; null until known

function route() {
  const hash = location.hash;
  if (hash && !hash.startsWith('#/')) return;  // an in-page anchor such as #main-content, not a route
  const target = parseRoute(hash);
  const key = target.name === 'episode' ? target.id : '';
  const fromLink = linked;
  linked = false;

  if (mounted && mounted.name === target.name && mounted.key === key && mounted.handle.update) {
    mounted.hash = hash;
    mounted.handle.update({ params: target.params });
    return;
  }
  if (mounted) {
    scrolls.set(mounted.hash, scrollY);
    mounted.handle.destroy();
  }
  fill(main);
  main.dataset.view = target.name;
  document.title = `${TITLES[target.name]} · Ragio-Lab`;
  for (const link of document.querySelectorAll('[data-nav]')) {
    const here = link.dataset.nav === (target.name === 'episode' ? 'episodes' : target.name);
    if (here) link.setAttribute('aria-current', 'page'); else link.removeAttribute('aria-current');
  }

  const restore = fromLink ? 0 : scrolls.get(hash) || 0;
  let settled = false;
  const settle = () => { if (!settled) { settled = true; scrollTo(0, restore); } };
  const handle = VIEWS[target.name].render(main, {
    id: target.id, params: target.params, stack: () => stack,
    restoring: restore > 0,
    ready: settle,  // a view that loads data calls this once its content has its full height
  });
  mounted = { name: target.name, key, hash, handle };
  if (!restore || !handle.async) settle();
  if (focusNext) handle.focus?.();
  focusNext = false;
}

// --- what is running: the header pill, from /readyz -------------------------------------------------

async function checkStack() {
  const pill = document.getElementById('stack-status');
  let label, state, title;
  try {
    const body = await (await fetch('/readyz')).json();
    stack = { db: body.checks.db === 'ok', qdrant: body.checks.qdrant === 'ok' };
    if (stack.db && stack.qdrant) {
      [label, state, title] = ['Ready', 'ok', 'SQLite and Qdrant answer. Asking also needs Ollama, which is only checked when you ask.'];
    } else if (stack.db) {
      [label, state, title] = ['Words only', 'partial', `Qdrant is not answering (${body.checks.qdrant}). Exact-word search and transcripts still work; asking and search by meaning do not.`];
    } else {
      [label, state, title] = ['Database error', 'down', `SQLite is not answering: ${body.checks.db}`];
    }
  } catch (_) {
    stack = null;
    [label, state, title] = ['Server offline', 'down', 'The server did not answer. Is `make serve` still running?'];
  }
  pill.hidden = false;
  pill.dataset.state = state;
  pill.title = title;
  pill.lastElementChild.textContent = label;
  document.dispatchEvent(new CustomEvent('ragio:stack', { detail: stack }));
}

// --- theme: light, dark, or whatever the system says ------------------------------------------------

const THEMES = ['auto', 'light', 'dark'];

function paintTheme(theme) {
  const button = document.getElementById('theme-button');
  document.documentElement.dataset.theme = theme;
  fill(button, icon({ auto: 'auto', light: 'sun', dark: 'moon' }[theme]));
  button.setAttribute('aria-label', `Theme: ${theme}. Select to change.`);
  button.title = `Theme: ${theme}`;
}

function initTheme() {
  let theme = THEMES.includes(store.get('theme', 'auto')) ? store.get('theme', 'auto') : 'auto';
  paintTheme(theme);
  document.getElementById('theme-button').addEventListener('click', () => {
    theme = THEMES[(THEMES.indexOf(theme) + 1) % THEMES.length];
    store.set('theme', theme);
    paintTheme(theme);
  });
}

// --- keyboard ---------------------------------------------------------------------------------------

function initKeyboard() {
  const dialog = document.getElementById('shortcuts');
  document.getElementById('shortcuts-button').addEventListener('click', () => dialog.showModal());
  dialog.addEventListener('click', (event) => { if (event.target === dialog) dialog.close(); });

  document.addEventListener('keydown', (event) => {
    if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
      event.preventDefault();
      if (mounted.name === 'search') mounted.handle.focus(); else { focusNext = true; navigate('#/search'); }
      return;
    }
    if (event.metaKey || event.ctrlKey || event.altKey) return;
    if (event.target.closest('input, textarea, select, [contenteditable]')) {
      if (event.key === 'Escape') event.target.blur();
      return;
    }
    if (dialog.open) return;
    switch (event.key) {
      case '/': event.preventDefault(); mounted?.handle.focus?.(); break;
      case '?': dialog.showModal(); break;
      case 'k': if (playerState().episodeId) { event.preventDefault(); toggle(); } break;
      case 'j': seekBy(-10); break;
      case 'l': seekBy(10); break;
      case 's': if (playerState().episodeId) saveNow(); break;
      default:
    }
  });
}

// --- start ------------------------------------------------------------------------------------------

document.querySelector('.skip-link').addEventListener('click', (event) => {
  event.preventDefault();  // #main-content is an anchor, not a route: move focus, leave the URL alone
  main.focus();
});
document.addEventListener('click', (event) => { if (event.target.closest('a[href^="#/"]')) linked = true; });
document.addEventListener('ragio:navigate', () => { linked = true; });
document.addEventListener('ragio:rehash', () => { if (mounted) mounted.hash = location.hash; });
addEventListener('hashchange', route);
addEventListener('focus', checkStack);
if ('scrollRestoration' in history) history.scrollRestoration = 'manual';

fetch('/version').then((response) => response.json()).then((version) => {
  document.getElementById('app-version').textContent = `v${version.version}${version.commit ? ` (${version.commit})` : ''}`;
}).catch(() => { /* the footer simply shows no version */ });

// The notebook's size beside its name in the header.
function paintNotebookCount() {
  const count = notebook.saved().length;
  const badge = document.getElementById('notebook-count');
  badge.hidden = !count;
  badge.textContent = String(count);
  badge.setAttribute('aria-label', `${count} saved`);
}
document.addEventListener('ragio:notebook', paintNotebookCount);
addEventListener('storage', (event) => { if (event.key === 'ragio.notebook') paintNotebookCount(); });  // another tab

initTheme();
paintNotebookCount();
initPlayer();
initKeyboard();
route();
checkStack();
