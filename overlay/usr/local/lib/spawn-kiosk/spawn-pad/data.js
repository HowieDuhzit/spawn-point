// Spawn Point's native home screen (shell.qml) reads Spawn through here. Loaded by
// main.js in Spawn's main process.
//
// It serves $XDG_RUNTIME_DIR/spawn-point/spawn-data.sock (the kiosk user's own
// runtime dir, socket 0600), one request per line:
//   get ID PATH   answers "ID STATUS JSON" on one line. PATH must be under one of
//                 ALLOWED, read-only (GET), and is fetched through Spawn's own
//                 session, so Spawn's sign-in never leaves Spawn. STATUS 0 and
//                 null: refused or failed.
//   open ID PATH  shows that www.spawn.co page in Spawn's window: moved by the
//                 page's own router when it has one (no reload), else loaded.
//                 Answers "ID ok" or "ID error".
// Answers come in completion order; ID (1-32 of [A-Za-z0-9_-]) pairs them up.
// The paths and their shapes were mapped from the live site on 2026-12-04
// (docs/notes/N-native-home.md); they are Spawn's, undocumented, and may change,
// so the home screen treats every failure as "show the website instead".
'use strict';
const { BrowserWindow, app, session } = require('electron');
const fs = require('fs');
const net = require('net');
const path = require('path');

const ORIGIN = 'https://www.spawn.co';
const RUNTIME = path.join(process.env.XDG_RUNTIME_DIR || `/run/user/${process.getuid()}`, 'spawn-point');
const SOCKET = path.join(RUNTIME, 'spawn-data.sock');
const ALLOWED = ['/api/discovery/', '/api/search', '/api/games/live', '/api/social/me', '/api/boxes', '/api/version'];
const MAX_BODY = 4 << 20;
const SAFE_PATH = /^\/[A-Za-z0-9\-._~/?=&%,@:+]*$/;

// The URL for PATH, or null when PATH is not one we may ask for.
function apiUrl(p) {
  if (typeof p !== 'string' || p.length > 2048 || !SAFE_PATH.test(p) || p.includes('..') || p.includes('//')) return null;
  const url = new URL(p, ORIGIN);
  if (url.origin !== ORIGIN || !ALLOWED.some((prefix) => url.pathname.startsWith(prefix) || url.pathname === prefix.replace(/\/$/, ''))) return null;
  return url;
}

function pageUrl(p) {
  if (typeof p !== 'string' || p.length > 2048 || !SAFE_PATH.test(p) || p.includes('..') || p.includes('//')) return null;
  const url = new URL(p, ORIGIN);
  return url.origin === ORIGIN && !url.pathname.startsWith('/api/') ? url : null;
}

async function get(p) {
  const url = apiUrl(p);
  if (!url) return [0, null];
  try {
    const response = await session.defaultSession.fetch(url.href, { method: 'GET', headers: { accept: 'application/json' } });
    const text = await response.text();
    if (text.length > MAX_BODY) return [0, null];
    return [response.status, JSON.parse(text)];
  } catch {
    return [0, null];
  }
}

// Spawn's own window: the one showing www.spawn.co.
function spawnWindow() {
  const windows = BrowserWindow.getAllWindows().filter((w) => !w.isDestroyed());
  const onSpawn = windows.filter((w) => {
    try { return new URL(w.webContents.getURL()).origin === ORIGIN; } catch { return false; }
  });
  return onSpawn[0] || windows[0] || null;
}

async function open(p) {
  const url = pageUrl(p);
  const win = url && spawnWindow();
  if (!win) return false;
  const target = url.pathname + url.search;
  try {
    const routed = await win.webContents.executeJavaScript(
      `(() => { const r = window.next && window.next.router; if (!r || typeof r.push !== 'function') return false; r.push(${JSON.stringify(target)}); return true; })()`);
    if (!routed) await win.webContents.loadURL(url.href);
  } catch {
    try { await win.webContents.loadURL(url.href); } catch { return false; }
  }
  if (typeof win.show === 'function') win.show();
  if (typeof win.focus === 'function') win.focus();
  return true;
}

function serve(client) {
  let buffer = '';
  client.setEncoding('utf8');
  client.on('error', () => {});
  client.on('data', (data) => {
    buffer += data;
    if (buffer.length > 65536) { client.destroy(); return; }
    let newline;
    while ((newline = buffer.indexOf('\n')) >= 0) {
      const line = buffer.slice(0, newline);
      buffer = buffer.slice(newline + 1);
      const [verb, id, target, ...extra] = line.split(' ');
      if (extra.length || target === undefined || !/^[A-Za-z0-9_-]{1,32}$/.test(id)) continue;
      const answer = (text) => { if (!client.destroyed) client.write(`${id} ${text}\n`); };
      if (verb === 'get') get(target).then(([status, body]) => answer(`${status} ${JSON.stringify(body)}`));
      else if (verb === 'open') open(target).then((ok) => answer(ok ? 'ok' : 'error'));
    }
  });
}

function listen() {
  fs.mkdirSync(RUNTIME, { recursive: true, mode: 0o700 });
  try { fs.unlinkSync(SOCKET); } catch {}
  const server = net.createServer(serve);
  server.on('error', () => {});
  // Created 0600 (umask), never briefly open to others; chmod again once bound.
  const umask = process.umask(0o177);
  try {
    server.listen(SOCKET, () => { try { fs.chmodSync(SOCKET, 0o600); } catch {} });
  } finally {
    process.umask(umask);
  }
  app.on('will-quit', () => { try { fs.unlinkSync(SOCKET); } catch {} });
}

app.whenReady().then(listen);
module.exports = { apiUrl, pageUrl };
