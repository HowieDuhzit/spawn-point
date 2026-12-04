// Native controller mode: the controller drives Spawn's own pages.
//
// Loaded into Spawn's frames by ./main.js (a session preload, beside Spawn's
// own). It acts only in the top frame on spawn.co, and only while the broker
// reports native mode. It reads the controller through the Gamepad API, as a
// game would:
//   d-pad / left stick   move to the nearest button or link that way
//   A                    press it (in a text field, the on-screen keyboard opens)
//   B                    close a dialog, or go back
//   Y                    search
//   LB / RB              a screen up / down
//   right stick          scroll
// It stands aside whenever something else has the controller: while a game
// fills the window, pointer lock or fullscreen is on, or Spawn's own rail is
// open (Select opens it; Spawn reads the controller there itself). Guide,
// Select + Start and L3 + R3 stay the console's (gamepad.py).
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
const BUTTON = { a: 0, b: 1, y: 3, lb: 4, rb: 5, up: 12, down: 13, left: 14, right: 15 };
const FIRST_REPEAT = 400, REPEAT = 130;  // ms, holding a direction
const SCROLL = 1600;                     // px per second, right stick fully over
const STYLE = `
html.spawn-point-pad *:focus:not(iframe) { outline: 3px solid #fff !important; outline-offset: 3px !important; }
html.spawn-point-pad * { scroll-margin: 96px 64px; }
`;

if (globalThis.top === globalThis && HOSTS.test(location.hostname)) start();

function start() {
  let on = false;
  let frame = 0;
  let then = 0;
  // pad index -> { states: buttons at the last frame, armed: buttons seen up
  // since the baseline, sticks: [left, right] seen centred since then }
  const seen = new Map();
  const hold = { dir: null, next: 0 };
  let aside = false;

  ipcRenderer.invoke(CHANNEL).then(set, () => {});
  ipcRenderer.on(CHANNEL, (_event, value) => set(value));
  document.addEventListener('DOMContentLoaded', mark);

  function set(value) {
    on = value === true;
    seen.clear();
    hold.dir = null;
    mark();
    if (on && !frame) frame = requestAnimationFrame(poll);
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

  function poll(now) {
    frame = 0;
    if (!on) return;
    frame = requestAnimationFrame(poll);
    const dt = Math.min(0.05, (now - then) / 1000);
    then = now;
    if (document.hidden) return;
    let pads;
    try {
      pads = navigator.getGamepads();
    } catch {
      return;
    }
    // Away (a game or Spawn's rail has the controller): forget the pads, and
    // on return every button and stick starts again from a baseline. (While
    // the console menu or keyboard holds the pad, the broker reports
    // native-paused and this loop stops: what Chromium reports for a grabbed
    // pad is frozen at the grab, and set() starts a new baseline after.)
    if (standingAside()) {
      if (!aside) {
        aside = true;
        seen.clear();
        hold.dir = null;
      }
      return;
    }
    aside = false;
    const pressed = new Set();
    const down = new Set();
    let lx = 0, ly = 0, rx = 0, ry = 0;
    for (const pad of pads) {
      if (!pad || !pad.connected || pad.mapping !== 'standard') continue;
      const states = pad.buttons.map((button) => button.pressed);
      const [ax = 0, ay = 0, bx = 0, by = 0] = pad.axes;
      const sticks = [Math.hypot(ax, ay), Math.hypot(bx, by)];
      let known = seen.get(pad.index);
      if (!known) {
        // The baseline: a button already down (the L3 + R3 that switched
        // modes, an A that closed the console menu) counts once it is let go.
        seen.set(pad.index, { states, armed: states.map((state) => !state), sticks: sticks.map((v) => v < 0.3) });
        continue;
      }
      states.forEach((state, i) => {
        if (!state) known.armed[i] = true;
        else if (known.armed[i]) {
          down.add(i);
          if (!known.states[i]) pressed.add(i);
        }
      });
      sticks.forEach((v, i) => { if (v < 0.3) known.sticks[i] = true; });
      known.states = states;
      if (known.sticks[0] && sticks[0] > Math.hypot(lx, ly)) [lx, ly] = [ax, ay];
      if (known.sticks[1] && sticks[1] > Math.hypot(rx, ry)) [rx, ry] = [bx, by];
    }
    if (pressed.has(BUTTON.a)) activate();
    else if (pressed.has(BUTTON.b)) back();
    else if (pressed.has(BUTTON.y)) search();
    else if (pressed.has(BUTTON.lb) || pressed.has(BUTTON.rb)) page(pressed.has(BUTTON.rb) ? 1 : -1);
    steer(direction(down, lx, ly), now);
    scroll(rx, ry, dt);
  }

  function direction(down, x, y) {
    for (const name of ['up', 'down', 'left', 'right'])
      if (down.has(BUTTON[name])) return name;
    if (Math.hypot(x, y) < 0.5) return null;
    return Math.abs(x) > Math.abs(y) ? (x < 0 ? 'left' : 'right') : (y < 0 ? 'up' : 'down');
  }

  function steer(dir, now) {
    if (dir !== hold.dir) {
      hold.dir = dir;
      hold.next = now + FIRST_REPEAT;
      if (dir) move(dir);
    } else if (dir && now >= hold.next) {
      hold.next = now + REPEAT;
      move(dir);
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

function move(dir) {
  const items = targets(modal() || document);
  if (!items.length) return;
  const from = current(items);
  scrolledAway = false;
  if (!from) {
    // Nothing focused (first press, or scrolled away): start at the first
    // thing in view, in reading order (rows 24 px tall, then left to right).
    const visible = items.filter((i) => inView(i.r));
    visible.sort((a, b) => (Math.floor(a.r.top / 24) - Math.floor(b.r.top / 24)) || (a.r.left - b.r.left));
    if (visible.length) focus(visible[0].el);
    return;
  }
  const best = nearest(from.r, items.filter((i) => i !== from), dir);
  if (best) focus(best.el);
  else window.scrollBy({ top: { up: -1, down: 1 }[dir] * innerHeight * 0.4 || 0, behavior: 'smooth' });
}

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

// The right stick scrolls what the focus is in: a shelf sideways, else the page.
function scroll(x, y, dt) {
  const curve = (v) => (Math.abs(v) < 0.18 ? 0 : Math.sign(v) * ((Math.abs(v) - 0.18) / 0.82) ** 2);
  const dx = curve(x) * SCROLL * dt, dy = curve(y) * SCROLL * dt;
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

function scroller(el, axis) {
  for (let node = el && el.parentElement; node && node !== document.body; node = node.parentElement) {
    const style = getComputedStyle(node);
    const overflow = axis === 'x' ? style.overflowX : style.overflowY;
    const more = axis === 'x' ? node.scrollWidth > node.clientWidth + 4 : node.scrollHeight > node.clientHeight + 4;
    if (more && /(auto|scroll)/.test(overflow)) return node;
  }
  return null;
}
