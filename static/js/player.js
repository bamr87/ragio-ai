// The one audio player. It plays the episode's own file (GET /api/episodes/{id}/audio, the file the
// transcript was timed on) and seeks with Range requests, so a cited second starts at once, keeps
// playing past the cited range if you let it, and needs no ffmpeg cut. While it plays it says what
// is being spoken (the caption) and tells the rest of the page (`ragio:tick`), which is how the
// transcript follows along.

import { fmtTime, momentHash, segmentAt, spokenNow, voiceSlots } from './core.js';
import { save } from './notebook.js';
import { voiceMark } from './score.js';
import { api, fill, h, icon, navigate, prose, store, toast } from './ui.js';

const audio = new Audio();
audio.preload = 'none';

const state = {
  episodeId: null,
  episode: null,     // {id, title, published, page_url, …} once the transcript has loaded
  segments: [],      // every segment of the episode, in order: the captions
  doc: null,         // the transcript document: who speaks, and what is heard, at each second
  heard: '',         // what the "now" line shows, so a tick that changes nothing does nothing
  index: -1,         // the segment being spoken
  stopAt: null,      // pause here: the end of the cited range
  pendingStart: null,
  seeking: false,    // the listener is dragging the seek bar
};

const SPEEDS = [1, 1.25, 1.5, 2, 0.75];
const transcripts = new Map();  // episode id → Promise of the transcript document
const el = {};

/** The transcript document for an episode, fetched once per page load. */
export function getTranscript(episodeId) {
  if (!transcripts.has(episodeId)) {
    const pending = api(`/api/episodes/${encodeURIComponent(episodeId)}/transcript`, { params: { words: 'true' } });
    pending.catch(() => transcripts.delete(episodeId));  // a failure may be retried
    transcripts.set(episodeId, pending);
    if (transcripts.size > 6) transcripts.delete(transcripts.keys().next().value);
  }
  return transcripts.get(episodeId);
}

export function playerState() {
  return { episodeId: state.episodeId, time: now(), playing: !audio.paused && !audio.error, index: state.index };
}

/**
 * Play an episode from `start` seconds, pausing at `end` when one is given (a cited range).
 * Call it straight from the click: browsers only let audio start inside a user gesture.
 */
export function playMoment({ episodeId, start = 0, end = null, title = '' }) {
  load(episodeId, start, title);
  state.stopAt = end !== null && end > start ? end : null;
  audio.play().catch(() => { /* reported by the `error` event; an interrupted play() is not an error */ });
}

/** Show the player ready at `start` without playing: what a deep link does. */
export function cueMoment({ episodeId, start = 0, title = '' }) {
  if (state.episodeId === episodeId && !audio.paused) return;  // do not yank what is already playing
  load(episodeId, start, title);
  state.stopAt = null;
}

function load(episodeId, start, title) {
  if (state.episodeId === episodeId && audio.src) {
    if (audio.readyState < 1) state.pendingStart = start;  // cued, never loaded: the same rule as below
    audio.currentTime = start;
  } else {
    state.episodeId = episodeId;
    state.episode = null;
    state.segments = [];
    state.doc = null;
    state.index = -1;
    state.pendingStart = start;
    // The #t= media fragment starts the download at that second; loadedmetadata double-checks it.
    audio.src = `/api/episodes/${encodeURIComponent(episodeId)}/audio#t=${start.toFixed(1)}`;
    el.title.textContent = title || 'Loading…';
    el.caption.textContent = '';
    getTranscript(episodeId).then((doc) => {
      if (state.episodeId !== episodeId) return;
      state.episode = doc.episode;
      state.doc = doc;
      state.segments = doc.paragraphs.flatMap((p) => p.segments);
      el.title.textContent = doc.episode.title;
      setMediaSession(doc.episode);
      tick();
    }).catch(() => { /* the audio still plays; there are just no captions */ });
  }
  el.root.hidden = false;
  document.body.classList.add('has-player');
  paintTime(start, audio.duration);
}

export function toggle() {
  if (!state.episodeId) return;
  if (audio.paused) {
    state.stopAt = null;  // pressing play after a cited range ended carries on
    audio.play().catch(() => {});
  } else {
    audio.pause();
  }
}

/** Save the line being spoken to the notebook (the player's bookmark button, and the s key). */
export function saveNow() {
  const segment = state.segments[state.index];
  if (!state.episodeId || !state.episode || !segment) {
    toast('Nothing to save yet: play an episode with a transcript first.');
    return;
  }
  const ep = state.episode;
  save({ episode_id: ep.id, title: ep.title, published: ep.published, page_url: ep.page_url,
    start: segment.start, end: segment.end, excerpt: segment.text, context: 'from the player' });
}

export function seekBy(delta) {
  if (!state.episodeId) return;
  state.stopAt = null;
  audio.currentTime = Math.max(0, Math.min((audio.duration || Infinity) - 1, audio.currentTime + delta));
}

function close() {
  audio.pause();
  audio.removeAttribute('src');
  audio.load();
  state.episodeId = null;
  state.segments = [];
  state.doc = null;
  el.root.hidden = true;
  document.body.classList.remove('has-player');
  announce();
}

function announce() {
  document.dispatchEvent(new CustomEvent('ragio:tick', { detail: playerState() }));
}

/** Where the listener is: the audio clock, or the cued second while nothing has loaded yet. */
function now() {
  return state.pendingStart !== null && audio.readyState < 1 ? state.pendingStart : audio.currentTime || 0;
}

function tick() {
  const time = now();
  if (state.stopAt !== null && time >= state.stopAt) {
    state.stopAt = null;
    audio.pause();
  }
  const index = segmentAt(state.segments, time);
  if (index !== state.index) {
    state.index = index;
    const segment = state.segments[index];
    // More than a breath after the last words: music or silence, so no stale caption.
    el.caption.textContent = segment && time <= segment.end + 2 ? segment.text : '';
  }
  paintNow(time);
  if (!state.seeking) paintTime(time, audio.duration);
  announce();
}

/** Who is speaking and what else is heard this second, beside the title. */
function paintNow(time) {
  const parts = spokenNow(state.doc, time);
  const heard = parts.map((part) => part.text).join(' · ');
  if (heard === state.heard) return;
  state.heard = heard;
  const slots = state.doc && state.doc.context ? voiceSlots(state.doc.context.speakers) : new Map();
  fill(el.now, parts.map((part) => h('span', { class: `now-${part.kind}` },
    part.kind === 'voice' ? voiceMark(slots.get(part.speaker)) : icon({ music: 'music', sound: 'sound', line: 'phone', section: 'megaphone' }[part.kind]),
    h('span', { class: 'now-text' }, part.text))));
}

function paintTime(time, duration) {
  const total = Number.isFinite(duration) ? duration : state.doc?.context?.duration || state.episode?.duration_sec || 0;
  el.seek.max = String(Math.max(1, Math.floor(total)));
  el.seek.value = String(Math.floor(time));
  el.seek.setAttribute('aria-valuetext', `${fmtTime(time)} of ${fmtTime(total)}`);
  el.time.textContent = fmtTime(time);
  el.duration.textContent = total ? fmtTime(total) : '–:––';
}

function paintToggle() {
  const playing = !audio.paused && !audio.error;
  fill(el.toggle, icon(playing ? 'pause' : 'play', { filled: !playing }));
  el.toggle.setAttribute('aria-label', playing ? 'Pause' : 'Play');
}

function setMediaSession(episode) {
  if (!('mediaSession' in navigator) || typeof MediaMetadata === 'undefined') return;
  navigator.mediaSession.metadata = new MediaMetadata({ title: episode.title, artist: 'Radiolab', album: 'Ragio-Lab' });
  navigator.mediaSession.setActionHandler('seekbackward', () => seekBy(-15));
  navigator.mediaSession.setActionHandler('seekforward', () => seekBy(30));
}

/** Wire the player bar that index.html holds. Called once at start-up. */
export function initPlayer() {
  for (const id of ['root', 'toggle', 'back', 'forward', 'title', 'now', 'caption', 'seek', 'time', 'duration', 'speed', 'save', 'close']) {
    el[id] = document.getElementById(id === 'root' ? 'player' : `player-${id}`);
  }
  el.close.append(icon('close'));
  paintToggle();

  el.toggle.addEventListener('click', toggle);
  el.back.addEventListener('click', () => seekBy(-15));
  el.forward.addEventListener('click', () => seekBy(30));
  el.close.addEventListener('click', close);
  el.save.append(icon('bookmark'));
  el.save.addEventListener('click', saveNow);
  el.title.addEventListener('click', (event) => {
    event.preventDefault();
    if (state.episodeId) navigate(momentHash(state.episodeId, now()));
  });

  const paintSpeed = () => {
    el.speed.textContent = `${audio.playbackRate}×`;
    el.speed.setAttribute('aria-label', `Playback speed ${audio.playbackRate}×`);
  };
  // Loading a new file resets playbackRate to defaultPlaybackRate, so the chosen speed goes in both.
  const setSpeed = (speed) => { audio.defaultPlaybackRate = speed; audio.playbackRate = speed; };
  el.speed.addEventListener('click', () => {
    const next = SPEEDS[(SPEEDS.indexOf(audio.playbackRate) + 1) % SPEEDS.length];
    setSpeed(next);
    store.set('speed', next);
  });
  audio.addEventListener('ratechange', paintSpeed);
  setSpeed(SPEEDS.includes(store.get('speed', 1)) ? store.get('speed', 1) : 1);
  paintSpeed();

  el.seek.addEventListener('pointerdown', () => { state.seeking = true; });
  // A press released where it started fires no `change`: let go of the bar anyway, after any change has run.
  for (const type of ['pointerup', 'pointercancel', 'blur']) {
    el.seek.addEventListener(type, () => setTimeout(() => { state.seeking = false; }, 0));
  }
  el.seek.addEventListener('input', () => { el.time.textContent = fmtTime(Number(el.seek.value)); });
  el.seek.addEventListener('change', () => {
    state.seeking = false;
    state.stopAt = null;
    audio.currentTime = Number(el.seek.value);
  });

  audio.addEventListener('loadedmetadata', () => {
    if (state.pendingStart !== null && Math.abs(audio.currentTime - state.pendingStart) > 1) {
      audio.currentTime = state.pendingStart;
    }
    state.pendingStart = null;
    paintTime(audio.currentTime, audio.duration);
  });
  for (const type of ['timeupdate', 'seeked']) audio.addEventListener(type, tick);
  for (const type of ['play', 'pause', 'ended']) {
    audio.addEventListener(type, () => { paintToggle(); announce(); });
  }
  audio.addEventListener('waiting', () => el.root.classList.add('is-buffering'));
  for (const type of ['playing', 'pause', 'canplay']) {
    audio.addEventListener(type, () => el.root.classList.remove('is-buffering'));
  }
  audio.addEventListener('error', () => {
    if (!state.episodeId) return;
    el.root.classList.remove('is-buffering');
    fill(el.caption, prose('No audio on disk for this episode. Run `python -m ragio download`.'));
    toast('This episode has no audio on disk, so it cannot play. The transcript still reads.', 'error');
    paintToggle();
  });
}
