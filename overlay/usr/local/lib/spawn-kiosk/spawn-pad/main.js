// Native controller mode, in Spawn's main process. Loaded by
// /opt/spawn/resources/app/boot.js (written by ./shim) before Spawn's own code.
//
// It adds ./preload.js to Spawn's session, beside Spawn's own preload, and
// tells the pages whether native mode is on: the controller broker
// (gamepad.py) writes mouse, native, native-paused (the console menu or
// keyboard holds the pad) or game to $XDG_RUNTIME_DIR/spawn-point/padmode.
// Pages ask on load and are told of every change, over the spawn-point:pad
// IPC channel.
//
// What the controller does arrives from the broker too: padnative.py turns
// each controller's sticks, touchpads, gyro and paddles into "nav ..." lines
// on the broker's socket (controller.sock), and they go to the pages on
// spawn-point:pad-nav. A page that moved the focus answers on
// spawn-point:pad-buzz, and "buzz" goes back for a short rumble.
'use strict';
const { app, ipcMain, session, webContents } = require('electron');
const fs = require('fs');
const net = require('net');
const path = require('path');

const CHANNEL = 'spawn-point:pad';
const PRELOAD = path.join(__dirname, 'preload.js');
const RUNTIME = path.join(process.env.XDG_RUNTIME_DIR || `/run/user/${process.getuid()}`, 'spawn-point');
const MODE = path.join(RUNTIME, 'padmode');
const BROKER = path.join(RUNTIME, 'controller.sock');

function read() {
  try {
    return fs.readFileSync(MODE, 'utf8').trim() === 'native';
  } catch {
    return false;
  }
}

let native = read();
ipcMain.handle(CHANNEL, () => native);
// Polled (stat every 200 ms): the file may not exist yet, and is replaced, not edited.
fs.watchFile(MODE, { interval: 200 }, () => {
  const now = read();
  if (now === native) return;
  native = now;
  for (const contents of pages()) contents.send(CHANNEL, native);
}).unref();

function pages() {
  return webContents.getAllWebContents().filter((contents) => !contents.isDestroyed());
}

// The broker's socket: "nav" lines in, "buzz" out. It may start after Spawn,
// or restart: keep reconnecting.
let broker = null;
function connect() {
  const socket = net.createConnection(BROKER);
  let buffer = '';
  socket.setEncoding('utf8');
  socket.on('connect', () => { broker = socket; });
  socket.on('data', (data) => {
    buffer += data;
    if (buffer.length > 65536) buffer = '';
    let newline;
    while ((newline = buffer.indexOf('\n')) >= 0) {
      const line = buffer.slice(0, newline);
      buffer = buffer.slice(newline + 1);
      if (native && line.startsWith('nav '))
        for (const contents of pages()) contents.send(CHANNEL + '-nav', line.slice(4));
    }
  });
  socket.on('error', () => {});
  socket.on('close', () => {
    if (broker === socket) broker = null;
    setTimeout(connect, 2000).unref();
  });
}
connect();
ipcMain.on(CHANNEL + '-buzz', () => {
  if (broker) broker.write('buzz\n');
});

// The native home screen's window onto Spawn (dev branch): see data.js.
try {
  require('./data.js');
} catch (error) {
  console.error('[spawn-point] native home data unavailable:', error && error.message);
}

// Before Spawn's own ready handlers run (this file is loaded first), so the
// preload is in place before the first page loads.
app.whenReady().then(() => {
  const ses = session.defaultSession;
  if (typeof ses.registerPreloadScript === 'function')
    ses.registerPreloadScript({ type: 'frame', id: 'spawn-point-pad', filePath: PRELOAD });
  else
    ses.setPreloads([...ses.getPreloads(), PRELOAD]);
});
