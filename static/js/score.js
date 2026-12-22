// The score: one episode on one time axis, a lane per voice and a lane each for music, sounds,
// phone-quality audio and sponsor messages. It shows the shape of the hour at a glance, reads out
// everything known about the second under the pointer, and a click goes there.
//
// Lanes are told apart by their labels; colour only repeats which voice is which, the same colour
// the transcript below uses. Everything drawn here is also in the transcript as text.

import { fmtTime, scoreLanes, spokenNow, timeTicks } from './core.js';
import { h, icon } from './ui.js';

const LANE_ICONS = { music: 'music', sound: 'sound', line: 'phone', section: 'megaphone' };
const STEP = { ArrowLeft: -10, ArrowRight: 10, ArrowDown: -10, ArrowUp: 10, PageDown: -60, PageUp: 60 };

/** The coloured mark that stands for a voice, beside its name. */
export function voiceMark(slot) {
  return h('span', { class: `voice-mark voice-${slot || 'other'}`, 'aria-hidden': 'true' });
}

/**
 * `go(seconds)` is called for a click or Enter; `solo(speaker index or null)` when a voice's label
 * is pressed, to pick out what it says. Returns {el, at(seconds)}: `at` moves the playhead.
 */
export function score(doc, { go, solo }) {
  const { lanes, duration } = scoreLanes(doc);
  const share = (seconds) => `${((Math.min(Math.max(seconds, 0), duration) / duration) * 100).toFixed(3)}%`;
  let cursor = 0, picked = null;

  const readout = h('span', { class: 'meta score-readout' });
  const rest = 'point at a moment to read it, select it to go there';
  readout.textContent = rest;
  const head = h('span', { class: 'score-playhead', hidden: true });
  const cross = h('span', { class: 'score-cross', hidden: true });

  const labels = lanes.map((lane) => {
    if (lane.speaker === undefined) {
      return h('span', { class: 'score-label' }, lane.kind === 'others' ? voiceMark('other') : icon(LANE_ICONS[lane.kind]), h('span', {}, lane.label));
    }
    return h('button', { class: 'score-label', type: 'button', 'aria-pressed': 'false', title: `Pick out what ${lane.label} says`,
      dataset: { speaker: String(lane.speaker) },
      onclick: () => {
        picked = picked === lane.speaker ? null : lane.speaker;
        for (const label of labels) {
          if (label.dataset.speaker) label.setAttribute('aria-pressed', String(Number(label.dataset.speaker) === picked));
        }
        solo(picked);
      } }, voiceMark(lane.slot), h('span', {}, lane.label));
  });
  const tracks = lanes.map((lane) => h('span', { class: `score-track score-${lane.kind}${lane.slot ? ` voice-${lane.slot}` : ''}` },
    lane.marks.map(([start, end]) => h('i', { style: `left:${share(start)};width:${share(end - start)}` }))));
  const plot = h('div', { class: 'score-plot', role: 'slider', tabIndex: 0, 'aria-label': 'Moment in the episode',
    'aria-valuemin': '0', 'aria-valuemax': String(Math.floor(duration)), 'aria-valuenow': '0', 'aria-valuetext': fmtTime(0) },
  tracks, cross, head);

  function show(seconds) {
    cursor = Math.min(Math.max(seconds, 0), duration);
    cross.hidden = false;
    cross.style.left = share(cursor);
    const said = [fmtTime(cursor), ...spokenNow(doc, cursor).map((part) => part.text)];
    readout.replaceChildren(h('strong', {}, said[0]), said.length > 1 ? ` · ${said.slice(1).join(' · ')}` : ' · nothing marked here');
    plot.setAttribute('aria-valuenow', String(Math.floor(cursor)));
    plot.setAttribute('aria-valuetext', said.join(', '));
  }
  const clear = () => { cross.hidden = true; readout.textContent = rest; };
  const under = (event) => {
    const box = plot.getBoundingClientRect();
    return ((event.clientX - box.left) / box.width) * duration;
  };
  plot.addEventListener('pointermove', (event) => show(under(event)));
  plot.addEventListener('pointerleave', () => { if (document.activeElement !== plot) clear(); });
  plot.addEventListener('focus', () => { if (plot.matches(':focus-visible')) show(cursor); });
  plot.addEventListener('blur', clear);
  plot.addEventListener('click', (event) => { show(under(event)); go(cursor); });
  plot.addEventListener('keydown', (event) => {
    if (event.key in STEP) show(cursor + STEP[event.key]);
    else if (event.key === 'Home') show(0);
    else if (event.key === 'End') show(duration);
    else if (event.key === 'Enter' || event.key === ' ') go(cursor);
    else return;
    event.preventDefault();
    event.stopPropagation();  // the page's own keys (scrolling, play and pause) are not meant here
  });

  const el = h('figure', { class: 'score' },
    h('figcaption', {}, 'Voices and sound', ' ', readout),
    h('div', { class: 'score-body' },
      h('div', { class: 'score-labels' }, labels),
      plot,
      h('div', { class: 'score-axis', 'aria-hidden': 'true' }, timeTicks(duration).map((tick) =>
        h('span', { style: `left:${share(tick)}` }, fmtTime(tick))))));
  return {
    el,
    at: (seconds) => { head.hidden = seconds === null; if (seconds !== null) head.style.left = share(seconds); },
  };
}
