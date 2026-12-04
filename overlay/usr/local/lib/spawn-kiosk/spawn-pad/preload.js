// Native controller mode: the controller drives Spawn's own pages.
//
// Loaded into Spawn's frames by ./main.js (a session preload, beside Spawn's
// own). It acts only in the top frame on spawn.co, and only while the broker
// reports native mode. The broker reads every controller (gamepad.py with
// padnative.py: Xbox, PlayStation, Switch, Steam and any other pad, with
// their touchpads, gyro and paddles) and sends what to do, over
// spawn-point:pad-nav:
//   up|down|left|right   move to the nearest button or link that way
//   press                press it (in a text field, the on-screen keyboard opens)
//   back                 close a dialog, or go back
//   search               open search
//   page -1|1            a screen up / down
//   scroll DX DY         scroll what the focus is in, by pixels
//   point X Y            point at a spot (fractions of the window): what is
//                        there takes the focus; "point end" stops
// After a move it asks for a short rumble (spawn-point:pad-buzz).
// It stands aside whenever something else has the controller: while a game
// fills the window, pointer lock or fullscreen is on, or Spawn's own rail is
// open (Select opens it; Spawn reads the controller there itself through the
// Gamepad API).
//
// The page structure this relies on (checked against www.spawn.co,
// 2026-12-03): real <a href>/<button> elements throughout, horizontal game
// shelves that scroll, a search combobox, Radix-style dialogs that close on
// Escape, games in an <iframe> filling the window, and the in-world rail
// ([data-testid="rail-room"]) with its own Gamepad API handler on Select.
'use strict';
const { ipcRenderer } = require('electron');

const CHANNEL = 'spawn-point:pad';
const HOSTS = /^(?:www\.|next\.)?spawn\.co$/;
const TARGETS = [
  'a[href]', 'button', 'input:not([type="hidden"])', 'select', 'textarea', 'summary',
  '[role="button"]', '[role="link"]', '[role="tab"]', '[role="menuitem"]', '[role="option"]',
  '[role="switch"]', '[role="checkbox"]', '[role="radio"]', '[role="combobox"]',
  '[tabindex]:not([tabindex="-1"])', '[contenteditable="true"]',
].join(', ');
const MODALS = 'dialog[open], [role="dialog"], [role="alertdialog"], [aria-modal="true"]';
const RAIL = '[data-testid="rail-room"], [data-rail-recent="column"]';
const TEXT = /^(?:text|search|email|url|tel|password|number)$/;
const STYLE = `
html.spawn-point-pad *:focus:not(iframe) { outline: 3px solid #fff !important; outline-offset: 3px !important; }
html.spawn-point-pad * { scroll-margin: 96px 64px; }
#spawn-point-pointer { position: fixed; z-index: 2147483647; width: 22px; height: 22px; margin: -11px 0 0 -11px;
  border: 3px solid #fff; border-radius: 50%; box-shadow: 0 0 0 2px rgba(0,0,0,.6); pointer-events: none; display: none; }
`;

if (globalThis.top === globalThis && HOSTS.test(location.hostname)) start();

function start() {
  let on = false;

  ipcRenderer.invoke(CHANNEL).then(set, () => {});
  ipcRenderer.on(CHANNEL, (_event, value) => set(value));
  ipcRenderer.on(CHANNEL + '-nav', (_event, line) => {
    if (!on || typeof line !== 'string' || standingAside()) {
      pointer(null);
      return;
    }
    const [verb, ...args] = line.split(' ');
    if (move.directions.includes(verb)) {
      if (move(verb)) ipcRenderer.send(CHANNEL + '-buzz');
    } else if (verb === 'press') activate();
    else if (verb === 'back') back();
    else if (verb === 'search') search();
    else if (verb === 'page') page(Number(args[0]) < 0 ? -1 : 1);
    else if (verb === 'scroll') scroll(Number(args[0]) || 0, Number(args[1]) || 0);
    else if (verb === 'point') pointAt(args[0] === 'end' ? null : [Number(args[0]), Number(args[1])]);
  });
  document.addEventListener('DOMContentLoaded', mark);

  function set(value) {
    on = value === true;
    mark();
    if (!on) pointer(null);
  }

  function mark() {
    const root = document.documentElement;
    if (!root) return;
    root.classList.toggle('spawn-point-pad', on);
    if (on && document.head && !document.getElementById('spawn-point-pad')) {
      const style = document.createElement('style');
      style.id = 'spawn-point-pad';
      style.textContent = STYLE;
      document.head.append(style);
    }
  }
}

// -- when to stand aside --------------------------------------------------------

function standingAside() {
  if (document.pointerLockElement || document.fullscreenElement) return true;
  const rail = document.querySelector(RAIL);
  if (rail && shown(rail)) return true;
  if (modal()) return false;
  if (document.activeElement && document.activeElement.tagName === 'IFRAME') return true;
  return gameFillsWindow();
}

// A game frame that takes input and is what's on top in the middle of the
// window. Spawn keeps a warm game frame over every page while browsing, but
// inert, aria-hidden and click-through, so that one doesn't count.
function gameFillsWindow() {
  const area = innerWidth * innerHeight;
  for (const frame of document.querySelectorAll('iframe')) {
    if (frame.closest('[inert], [aria-hidden="true"]') || getComputedStyle(frame).pointerEvents === 'none') continue;
    const r = frame.getBoundingClientRect();
    const w = Math.min(r.right, innerWidth) - Math.max(r.left, 0);
    const h = Math.min(r.bottom, innerHeight) - Math.max(r.top, 0);
    if (w <= 0 || h <= 0 || w * h < area * 0.5 || !shown(frame)) continue;
    const x = Math.max(r.left, 0) + w / 2, y = Math.max(r.top, 0) + h / 2;
    if (document.elementFromPoint(x, y) === frame) return true;
  }
  return false;
}

function shown(el) {
  if (!el.checkVisibility({ opacityProperty: true, visibilityProperty: true })) return false;
  const r = el.getBoundingClientRect();
  return r.width >= 4 && r.height >= 4;
}

function modal() {
  const open = [...document.querySelectorAll(MODALS)].filter(shown);
  return open[open.length - 1] || null;
}

// -- moving focus ---------------------------------------------------------------

function targets(scope) {
  const out = [];
  const kept = new Set();
  for (const el of scope.querySelectorAll(TARGETS)) {
    if (el.disabled || el.closest('[inert], [aria-hidden="true"]') || !shown(el)) continue;
    const r = el.getBoundingClientRect();
    // A button wrapped in another of nearly the same size is one target.
    const outer = el.parentElement && el.parentElement.closest(TARGETS);
    if (outer && kept.has(outer)) {
      const o = outer.getBoundingClientRect();
      if (o.width * o.height <= r.width * r.height * 2) continue;
    }
    kept.add(el);
    out.push({ el, r });
  }
  return out;
}

function inView(r) {
  return r.bottom > 0 && r.right > 0 && r.top < innerHeight && r.left < innerWidth;
}

// Set when the right stick or LB / RB scrolls: the next move starts from
// what is on screen rather than jumping back to the focus.
let scrolledAway = false;

function current(items) {
  const active = document.activeElement;
  if (!active || active === document.body) return null;
  const item = items.find((i) => i.el === active || i.el.contains(active));
  if (!item || (scrolledAway && !inView(item.r))) return null;
  return item;
}

// Returns true when the focus moved.
function move(dir) {
  const items = targets(modal() || document);
  if (!items.length) return false;
  const from = current(items);
  scrolledAway = false;
  if (!from) {
    // Nothing focused (first press, or scrolled away): start at the first
    // thing in view, in reading order (rows 24 px tall, then left to right).
    const visible = items.filter((i) => inView(i.r));
    visible.sort((a, b) => (Math.floor(a.r.top / 24) - Math.floor(b.r.top / 24)) || (a.r.left - b.r.left));
    if (!visible.length) return false;
    focus(visible[0].el);
    return true;
  }
  const best = nearest(from.r, items.filter((i) => i !== from), dir);
  if (best) {
    focus(best.el);
    return true;
  }
  window.scrollBy({ top: { up: -1, down: 1 }[dir] * innerHeight * 0.4 || 0, behavior: 'smooth' });
  return false;
}
move.directions = ['up', 'down', 'left', 'right'];

// The nearest target ahead: its near edge past ours in that direction, scored
// by the gap along the way plus four times the sideways miss, so moving down
// from a shelf lands on the next shelf, under the card, not on a far corner.
// Left and right stay in the row: at its end they go nowhere.
function nearest(a, items, dir) {
  const vertical = dir === 'up' || dir === 'down';
  const sign = dir === 'up' || dir === 'left' ? -1 : 1;
  let best = null, bestScore = Infinity;
  for (const item of items) {
    const b = item.r;
    const gap = vertical
      ? (sign > 0 ? b.top - a.bottom : a.top - b.bottom)
      : (sign > 0 ? b.left - a.right : a.left - b.right);
    const ahead = vertical
      ? sign * ((b.top + b.bottom) - (a.top + a.bottom)) > 0
      : sign * ((b.left + b.right) - (a.left + a.right)) > 0;
    if (!ahead || gap < -Math.min(8, (vertical ? a.height : a.width) / 2)) continue;
    const miss = vertical
      ? Math.max(0, b.left - a.right, a.left - b.right)
      : Math.max(0, b.top - a.bottom, a.top - b.bottom);
    if (!vertical && Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) < Math.min(a.height, b.height) / 3) continue;
    const offset = vertical
      ? Math.abs((b.left + b.right) - (a.left + a.right)) / 2
      : Math.abs((b.top + b.bottom) - (a.top + a.bottom)) / 2;
    const score = Math.max(0, gap) + 4 * miss + 0.05 * offset;
    if (score < bestScore) [best, bestScore] = [item, score];
  }
  return best;
}

function focus(el) {
  el.focus({ preventScroll: true, focusVisible: true });
  if (document.activeElement !== el) {
    el.setAttribute('tabindex', '-1');  // a clickable role="button" that wasn't focusable
    el.focus({ preventScroll: true, focusVisible: true });
  }
  el.scrollIntoView({ block: 'nearest', inline: 'nearest', behavior: 'smooth' });
}

// -- buttons --------------------------------------------------------------------

function isText(el) {
  return !!el && (el.tagName === 'TEXTAREA' || el.isContentEditable
    || (el.tagName === 'INPUT' && TEXT.test(el.type || 'text')));
}

function activate() {
  const el = document.activeElement;
  if (!el || el === document.body) return;
  if (isText(el)) el.click();  // focus is already there: the on-screen keyboard is open or opens
  else if (el.tagName === 'SELECT' && el.showPicker) el.showPicker();
  else el.click();
}

function back() {
  const dialog = modal();
  if (dialog) {
    key('Escape');
    // Not every dialog listens for Escape: its own close button then. Closed,
    // Spawn's search hands focus back to its text box: let go of it, or the
    // on-screen keyboard would open.
    setTimeout(() => {
      if (shown(dialog)) {
        const close = dialog.querySelector('[aria-label*="close" i], [data-dismiss], button[type="reset"]');
        if (close) close.click();
      } else if (isText(document.activeElement)) {
        document.activeElement.blur();
      }
    }, 80);
  } else if (isText(document.activeElement)) {
    document.activeElement.blur();
  } else {
    history.back();
  }
}

function key(name) {
  const target = document.activeElement || document.body;
  const init = { key: name, code: name, keyCode: name === 'Escape' ? 27 : 0, bubbles: true, cancelable: true };
  target.dispatchEvent(new KeyboardEvent('keydown', init));
  target.dispatchEvent(new KeyboardEvent('keyup', init));
}

function search() {
  const box = [...document.querySelectorAll('input[role="combobox"], input[type="search"]')].find(shown);
  if (!box) return;
  focus(box);
  box.click();
}

function page(sign) {
  scrolledAway = true;
  window.scrollBy({ top: sign * innerHeight * 0.8, behavior: 'smooth' });
}

// Scroll what the focus is in: a shelf sideways, else the page.
function scroll(dx, dy) {
  if (!dx && !dy) return;
  scrolledAway = true;
  if (dx) {
    const shelf = scroller(document.activeElement, 'x');
    if (shelf) shelf.scrollLeft += dx;
    else window.scrollBy(dx, 0);
  }
  if (dy) {
    const pane = scroller(document.activeElement, 'y');
    if (pane) pane.scrollTop += dy;
    else window.scrollBy(0, dy);
  }
}

// Pointing (gyro, held trigger): a ring where it points, and the target
// under it takes the focus, so A presses it.
function pointer(at) {
  let ring = document.getElementById('spawn-point-pointer');
  if (!at) {
    if (ring) ring.style.display = 'none';
    return;
  }
  if (!ring && document.body) {
    ring = document.createElement('div');
    ring.id = 'spawn-point-pointer';
    document.body.append(ring);
  }
  if (ring) {
    ring.style.left = at[0] + 'px';
    ring.style.top = at[1] + 'px';
    ring.style.display = 'block';
  }
}

function pointAt(fraction) {
  if (!fraction || !fraction.every(Number.isFinite)) {
    pointer(null);
    return;
  }
  const x = Math.min(1, Math.max(0, fraction[0])) * innerWidth;
  const y = Math.min(1, Math.max(0, fraction[1])) * innerHeight;
  pointer([x, y]);
  const scope = modal() || document;
  const hit = targets(scope).filter((i) => i.r.left <= x && x <= i.r.right && i.r.top <= y && y <= i.r.bottom)
    .sort((a, b) => a.r.width * a.r.height - b.r.width * b.r.height)[0];
  if (hit && document.activeElement !== hit.el) {
    hit.el.focus({ preventScroll: true, focusVisible: true });
    ipcRenderer.send(CHANNEL + '-buzz');
  }
}

function scroller(el, axis) {
  for (let node = el && el.parentElement; node && node !== document.body; node = node.parentElement) {
    const style = getComputedStyle(node);
    const overflow = axis === 'x' ? style.overflowX : style.overflowY;
    const more = axis === 'x' ? node.scrollWidth > node.clientWidth + 4 : node.scrollHeight > node.clientHeight + 4;
    if (more && /(auto|scroll)/.test(overflow)) return node;
  }
  return null;
}
