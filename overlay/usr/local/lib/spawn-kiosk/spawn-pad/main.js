// Native controller mode, in Spawn's main process. Loaded by
// /opt/spawn/resources/app/boot.js (written by ./shim) before Spawn's own code.
//
// It adds ./preload.js to Spawn's session, beside Spawn's own preload, and
// tells the pages whether native mode is on: the controller broker
// (gamepad.py) writes mouse, native, native-paused (the console menu or
// keyboard holds the pad) or game to $XDG_RUNTIME_DIR/spawn-point/padmode. Pages ask on load and are told of
// every change, over the spawn-point:pad IPC channel.
'use strict';
const { app, ipcMain, session, webContents } = require('electron');
const fs = require('fs');
const path = require('path');

const CHANNEL = 'spawn-point:pad';
const PRELOAD = path.join(__dirname, 'preload.js');
const MODE = path.join(process.env.XDG_RUNTIME_DIR || `/run/user/${process.getuid()}`, 'spawn-point', 'padmode');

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
  for (const contents of webContents.getAllWebContents())
    if (!contents.isDestroyed()) contents.send(CHANNEL, native);
}).unref();

// Before Spawn's own ready handlers run (this file is loaded first), so the
// preload is in place before the first page loads.
app.whenReady().then(() => {
  const ses = session.defaultSession;
  if (typeof ses.registerPreloadScript === 'function')
    ses.registerPreloadScript({ type: 'frame', id: 'spawn-point-pad', filePath: PRELOAD });
  else
    ses.setPreloads([...ses.getPreloads(), PRELOAD]);
});
