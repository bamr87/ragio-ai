// DOM helpers, the one HTTP client, toasts and the clipboard. Everything that reaches the page
// from the API goes through h(), which only ever sets text nodes and attributes: no markup is
// built from strings, so a title or a transcript line cannot inject any.

const SVG_NS = 'http://www.w3.org/2000/svg';

/** h('a', {class: 'x', href: '#/ask', onclick: fn}, 'text', node, [more]) → Element. */
export function h(tag, props = {}, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === 'class') el.className = value;
    else if (key === 'dataset') Object.assign(el.dataset, value);
    else if (key.startsWith('on')) el.addEventListener(key.slice(2), value);
    else if (key in el && typeof value !== 'string') el[key] = value;
    else el.setAttribute(key, value === true ? '' : value);
  }
  append(el, children);
  return el;
}

function append(el, children) {
  for (const child of children) {
    if (child === null || child === undefined || child === false) continue;
    if (Array.isArray(child)) append(el, child);
    else el.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
}

/** Replace an element's children, with h()'s rules: arrays are flattened, null and false skipped.
 *  (The DOM's own replaceChildren would print them as "null" and "[object HTMLElement]".) */
export function fill(el, ...children) {
  el.textContent = '';
  append(el, children);
  return el;
}

// 24×24 outline icons. The path data is fixed here, never taken from data.
const ICONS = {
  play: 'M8 5.5v13l11-6.5z',
  pause: 'M8 5v14M16 5v14',
  back: 'M11 7 6 12l5 5M6 12h12',
  search: 'M10.5 17a6.5 6.5 0 1 1 0-13 6.5 6.5 0 0 1 0 13zm5-1.5L20 20',
  close: 'M6 6l12 12M18 6 6 18',
  copy: 'M9 9h10v11H9zM5 15V4h10',
  link: 'M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1M14 10a4 4 0 0 0-5.7 0l-3 3A4 4 0 0 0 11 18.7l1-1',
  external: 'M14 5h5v5M19 5l-8 8M11 7H5v12h12v-6',
  up: 'M6 14l6-6 6 6',
  down: 'M6 10l6 6 6-6',
  download: 'M12 4v11M7 11l5 5 5-5M5 20h14',
  upload: 'M12 20V9M7 13l5-5 5 5M5 4h14',
  trash: 'M5 7h14M10 7V4h4v3M7 7l1 13h8l1-13',
  sun: 'M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8zM12 2v2M12 20v2M2 12h2M20 12h2M5 5l1.5 1.5M17.5 17.5 19 19M19 5l-1.5 1.5M6.5 17.5 5 19',
  moon: 'M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z',
  auto: 'M12 3a9 9 0 1 0 0 18zM12 3a9 9 0 0 1 0 18',
  quote: 'M5 17v-5a5 5 0 0 1 5-5M14 17v-5a5 5 0 0 1 5-5M5 12h4v5H5zM14 12h4v5h-4z',
  ear: 'M7 10a5 5 0 0 1 10 0c0 3-3 3.5-3 6.5a2.5 2.5 0 0 1-5 0M10 10a2 2 0 0 1 4 0',
  bookmark: 'M7 4h10v16l-5-3.5L7 20z',
  music: 'M9 18a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0zm0 0V5l11-2v13m0 0a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0z',
  sound: 'M4 10v4M8 7v10M12 4v16M16 8v8M20 10v4',
  phone: 'M6 3h3l2 5-2.5 1.5a11 11 0 0 0 6 6L16 13l5 2v3a3 3 0 0 1-3 3A15 15 0 0 1 3 6a3 3 0 0 1 3-3z',
  megaphone: 'M4 10v4h3l9 4V6l-9 4zM19.5 9.5a4 4 0 0 1 0 5M8 14l1 5h2',
  tag: 'M3 4h8l10 10-7 7L4 11zM7.5 8a.5.5 0 1 0 0-1 .5.5 0 0 0 0 1z',
};

export function icon(name, { filled = false } = {}) {
  const svg = document.createElementNS(SVG_NS, 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('class', 'icon');
  svg.setAttribute('aria-hidden', 'true');
  svg.setAttribute('focusable', 'false');
  const path = document.createElementNS(SVG_NS, 'path');
  path.setAttribute('d', ICONS[name]);
  if (filled) path.setAttribute('class', 'icon-filled');
  svg.append(path);
  return svg;
}

// --- HTTP: one client, one error shape -------------------------------------------------------------

export class ApiError extends Error {
  constructor(status, detail) {
    super(detail || (status ? `The server answered ${status}.` : 'The server could not be reached.'));
    this.status = status;
    this.detail = detail;
  }

  /** A dependency (Qdrant, Ollama) is down: the parts of the app that only need SQLite still work. */
  get isOutage() {
    return this.status === 503;
  }
}

async function errorFrom(response) {
  let detail = '';
  try {
    const body = await response.json();
    detail = typeof body.detail === 'string' ? body.detail : Array.isArray(body.detail) ? body.detail.map((d) => d.msg).join('; ') : '';
  } catch (_) { /* not JSON: the status is all there is to say */ }
  return new ApiError(response.status, detail);
}

/** fetch → the response, or an ApiError that carries the API's own `detail`. */
export async function request(path, { params, ...init } = {}) {
  const url = new URL(path, location.origin);
  for (const [key, value] of Object.entries(params || {})) {
    if (value !== '' && value !== null && value !== undefined) url.searchParams.set(key, value);
  }
  let response;
  try {
    response = await fetch(url, init);
  } catch (err) {
    if (err.name === 'AbortError') throw err;
    throw new ApiError(0, '');
  }
  if (!response.ok) throw await errorFrom(response);
  return response;
}

export async function api(path, options) {
  return (await request(path, options)).json();
}

/** What this server is set up to do (GET /api/capabilities), asked once per page load. */
let capabilitiesOnce = null;
export function capabilities() {
  if (!capabilitiesOnce) {
    capabilitiesOnce = api('/api/capabilities').catch(() => {
      capabilitiesOnce = null;  // ask again next time
      return {};
    });
  }
  return capabilitiesOnce;
}

/** A modal dialog, added to the page while open and removed when closed (Escape closes it). */
export function modal(label, ...children) {
  const dialog = h('dialog', { class: 'dialog', 'aria-label': label }, children);
  dialog.addEventListener('click', (event) => { if (event.target === dialog) dialog.close(); });
  dialog.addEventListener('close', () => dialog.remove());
  document.body.append(dialog);
  dialog.showModal();
  return dialog;
}

// --- toast: the one polite announcer ----------------------------------------------------------------

let toastTimer = 0;

/** Say something briefly. `action` ({label, run}) adds one button, such as Undo, and keeps it up longer. */
export function toast(message, kind = 'info', action = null) {
  const el = document.getElementById('toast');
  const hide = () => el.classList.remove('is-visible', 'has-action');
  fill(el, message, action ? h('button', { class: 'toast-action', type: 'button', onclick: () => { hide(); action.run(); } }, action.label) : null);
  el.dataset.kind = kind;
  el.classList.add('is-visible');
  el.classList.toggle('has-action', !!action);
  clearTimeout(toastTimer);
  toastTimer = setTimeout(hide, action ? 7000 : kind === 'error' ? 6000 : 2600);
}

/** Copy text and say so. Falls back to a selection when the page is not a secure context. */
export async function copyText(text, what = 'Copied') {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
    } else {
      const area = h('textarea', { class: 'sr-only', readOnly: true, 'aria-hidden': 'true' });
      area.value = text;
      document.body.append(area);
      area.select();
      const ok = document.execCommand('copy');
      area.remove();
      if (!ok) throw new Error('copy refused');
    }
    toast(what);
  } catch (_) {
    toast('Could not copy: the browser refused clipboard access.', 'error');
  }
}

// --- small shared pieces ----------------------------------------------------------------------------

const STATUS_LABELS = {
  indexed: 'Indexed', chunked: 'Chunked', transcribed: 'Transcribed',
  downloaded: 'Downloaded', catalogued: 'Catalogued', failed: 'Failed',
};
const STATUS_HINTS = {
  indexed: 'Transcribed and indexed: ask, search and read.',
  chunked: 'Transcribed: read it and search its words. Run `python -m ragio index` to ask about it.',
  transcribed: 'Transcribed: read it. Run `python -m ragio chunk` to make it searchable.',
  downloaded: 'Audio is on disk. Run `python -m ragio transcribe` for the transcript.',
  catalogued: 'Known from the feed. Run `python -m ragio download` to fetch the audio.',
  failed: 'A pipeline stage failed for this episode.',
};

export function statusLabel(status) {
  return STATUS_LABELS[status] || status;
}

/** What a status means and what to run next; commands are in `backticks` (see prose()). */
export function statusHint(status) {
  return STATUS_HINTS[status] || '';
}

/** The same sentence for a tooltip, which cannot show markup. */
export function statusTitle(status) {
  return statusHint(status).replaceAll('`', '');
}

export function statusBadge(status) {
  return h('span', { class: `badge badge-${status}`, title: statusTitle(status) }, statusLabel(status));
}

/** Plain text in which `backticks` mark a command: the command becomes <code>, the rest stays text. */
export function prose(text) {
  return String(text).split('`').map((piece, i) => (i % 2 ? h('code', {}, piece) : piece));
}

export function spinner(label = 'Loading…') {
  return h('p', { class: 'loading', role: 'status' }, h('span', { class: 'loading-dot', 'aria-hidden': 'true' }), label);
}

/** A centred message for a view with nothing to show: what this is, and what to do next. */
export function notice(title, body, ...actions) {
  return h('div', { class: 'notice' },
    h('h2', {}, title),
    body ? h('p', {}, prose(body)) : null,
    actions.length ? h('div', { class: 'notice-actions' }, actions) : null);
}

/** The same, for a request that failed: the API's own reason and a way to try again. */
export function failure(err, retry) {
  const offline = err instanceof ApiError && err.status === 0;
  return h('div', { class: 'notice notice-error', role: 'alert' },
    h('h2', {}, offline ? 'The server did not answer' : 'That did not work'),
    h('p', {}, prose(offline ? 'Is `make serve` still running?' : err.message)),
    retry ? h('div', { class: 'notice-actions' }, h('button', { class: 'button', type: 'button', onclick: retry }, 'Try again')) : null);
}

/** Text with some character ranges marked: a search snippet, a transcript line. */
export function marked(parts) {
  return parts.map((part) => (part.hit ? h('mark', {}, part.text) : part.text));
}

// --- navigation ---------------------------------------------------------------------------------------

/** Go to a route as a link would: a new history entry, starting at the top of the page. */
export function navigate(hash) {
  document.dispatchEvent(new CustomEvent('ragio:navigate'));
  location.hash = hash;
}

/** Record the view's state in the URL without a history entry (typing in a search box). */
export function replaceHash(hash) {
  history.replaceState(null, '', hash);
  document.dispatchEvent(new CustomEvent('ragio:rehash'));
}

/** Offer text to the reader as a file to download. */
export function saveFile(name, text, type) {
  const url = URL.createObjectURL(new Blob([text], { type: `${type};charset=utf-8` }));
  const link = h('a', { href: url, download: name });
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export const store = {
  get(key, fallback) {
    try {
      const raw = localStorage.getItem(`ragio.${key}`);
      return raw === null ? fallback : JSON.parse(raw);
    } catch (_) {
      return fallback;
    }
  },
  set(key, value) {
    try {
      localStorage.setItem(`ragio.${key}`, JSON.stringify(value));
    } catch (_) { /* private mode or a full quota: the preference just does not persist */ }
  },
};
