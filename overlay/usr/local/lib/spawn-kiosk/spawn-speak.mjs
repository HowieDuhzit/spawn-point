// Spoken notices and menu reading: Spawn Point's own voice.
//
// tiny-voca (github.com/n4ze3m/tiny-voca, vendored in ./tiny-voca) turns text
// into speech on the CPU, offline: the model is loaded once and stays ready.
// The console overlay sends one JSON line per utterance on
// $XDG_RUNTIME_DIR/spawn-point/speak.sock:
//   {"text": "...", "kind": "menu" | "notice", "voice": "M2" | "F2"}
// A menu line replaces any menu line not yet finished, so scrolling never
// queues up; notices wait their turn. Nothing is spoken while voice prompts
// hold Spawn's talk button (Spawn would hear it), and while speech plays
// $XDG_RUNTIME_DIR/spawn-point/speaking exists so spawn-voice ignores a wake
// word coming out of the speakers.
//
// Runs as the kiosk user (spawn-speak.service) only while the owner has
// spoken notices or menu reading on. Its state goes to speak.json.

import { spawn } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { createServer } from "node:net";
import { join } from "node:path";
import { parseArgs } from "node:util";
import { readGGUF, TinyVoca } from "./tiny-voca/tiny-voca.js";
import { fromGGUF } from "./tiny-voca/dizione/engine.js";
import { utterancesOf, wav } from "./tiny-voca/text.js";

const MODEL = "/opt/spawn-speak/tiny-voca.gguf";
const VOICES = ["M2", "F2"];
const MAX_TEXT = 400;
const MAX_NOTICES = 4;
// The tail of the speaking marker: the wake detector runs a little behind the audio.
const MARKER_TAIL_MS = 700;

const { values: args } = parseArgs({ options: {
  model: { type: "string", default: MODEL },
  // Tests: write each utterance as a WAV here instead of playing it.
  output: { type: "string" },
  runtime: { type: "string", default: join(process.env.XDG_RUNTIME_DIR || "/run/user/0", "spawn-point") },
} });
mkdirSync(args.runtime, { recursive: true, mode: 0o700 });
const STATUS = join(args.runtime, "speak.json");
const SOCKET = join(args.runtime, "speak.sock");
const MARKER = join(args.runtime, "speaking");
const VOICE_STATUS = join(args.runtime, "voice.json");

function emit(event, fields = {}) {
  const record = { event, ...fields };
  console.log(JSON.stringify(record));
  try {
    const tmp = join(args.runtime, ".speak.json");
    writeFileSync(tmp, JSON.stringify({ ...record, at: Date.now() / 1000 }));
    renameSync(tmp, STATUS);
  } catch { }
}

let voca, phonemizer;
try {
  if (!existsSync(args.model)) throw new Error("the speech model is missing");
  const file = readGGUF(new Uint8Array(readFileSync(args.model)).buffer);
  voca = new TinyVoca(file);
  phonemizer = await fromGGUF(file);
} catch (e) {
  emit("error", { code: "setup", message: String(e.message || e) });
  process.exit(2);
}
const RATE = voca.config.sample_rate;
const LIMIT = voca.config.max_tokens - 12;

// Voice prompts hold Spawn's talk button: anything said now goes to Spawn.
function voiceHolding() {
  try {
    const v = JSON.parse(readFileSync(VOICE_STATUS, "utf8"));
    return v.event === "holding" && Date.now() / 1000 - (v.at || 0) < 65;
  } catch { return false; }
}

const pcm = (audio) => {
  const out = Buffer.alloc(audio.length * 2);
  for (let i = 0; i < audio.length; i++) out.writeInt16LE(Math.round(Math.max(-0.99, Math.min(0.99, audio[i])) * 32767), i * 2);
  return out;
};

// One player per utterance; kill() cuts it off mid-word.
class Player {
  constructor() {
    this.chunks = [];
    this.done = new Promise((resolve) => (this.finish = resolve));
    if (args.output) return;
    this.child = spawn("pw-play", ["--raw", `--rate=${RATE}`, "--channels=1", "--format=s16", "--media-role=Accessibility", "-"],
                       { stdio: ["pipe", "ignore", "ignore"] });
    this.child.on("error", (e) => { emit("error", { code: "audio", message: String(e.message || e) }); this.finish(); });
    this.child.on("exit", () => this.finish());
    this.child.stdin.on("error", () => { });
  }
  write(audio) {
    if (args.output) this.chunks.push(audio);
    else this.child.stdin.write(pcm(audio));
  }
  end() {
    if (args.output) {
      const whole = new Float32Array(this.chunks.reduce((n, c) => n + c.length, 0));
      this.chunks.reduce((at, c) => (whole.set(c, at), at + c.length), 0);
      writeFileSync(join(args.output, `${String(++written).padStart(3, "0")}.wav`), new Uint8Array(wav(whole, RATE)));
      this.finish();
    } else this.child.stdin.end();
  }
  kill() {
    if (this.child) this.child.kill();
    this.finish();
  }
}
let written = 0;

const queue = [];
let current = null;  // { item, player, cancelled }
let markerTimer = null;

function marker(on) {
  clearTimeout(markerTimer);
  if (on) { try { writeFileSync(MARKER, ""); } catch { } }
  else markerTimer = setTimeout(() => rmSync(MARKER, { force: true }), MARKER_TAIL_MS);
}

function enqueue(item) {
  if (item.kind === "menu") {
    for (let i = queue.length - 1; i >= 0; i--) if (queue[i].kind === "menu") queue.splice(i, 1);
    if (current && current.item.kind === "menu") { current.cancelled = true; current.player?.kill(); }
    queue.push(item);
  } else if (queue.filter((q) => q.kind === "notice").length < MAX_NOTICES) queue.push(item);
  pump();
}

const tick = () => new Promise((resolve) => setImmediate(resolve));
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

let pumping = false;
async function pump() {
  if (pumping) return;
  pumping = true;
  while (queue.length) {
    if (voiceHolding()) {
      for (let i = queue.length - 1; i >= 0; i--) if (queue[i].kind === "menu") queue.splice(i, 1);
      await sleep(250);
      continue;
    }
    const item = queue.shift();
    const job = current = { item, player: null, cancelled: false };
    try {
      const parts = utterancesOf(item.text, phonemizer, LIMIT);
      for (let seed = 0; seed < parts.length && !job.cancelled; seed++) {
        const { audio } = voca.synthesize(parts[seed].ids, parts[seed].stress, { voice: item.voice, seed });
        if (job.cancelled) break;
        if (!job.player) { marker(true); job.player = new Player(); emit("speaking", { kind: item.kind }); }
        job.player.write(audio);
        await tick();  // let a newer line arrive and cancel this one
      }
      if (job.player) {
        if (job.cancelled) job.player.kill(); else job.player.end();
        await job.player.done;
      }
    } catch (e) {
      emit("error", { code: "speech", message: String(e.message || e).slice(0, 200) });
    }
    current = null;
    if (!queue.length) { marker(false); emit("idle"); }
  }
  pumping = false;
}

function parse(line) {
  let m;
  try { m = JSON.parse(line); } catch { return null; }
  if (!m || typeof m.text !== "string") return null;
  const text = m.text.replace(/[\u0000-\u001f]/g, " ").trim().slice(0, MAX_TEXT);
  if (!text) return null;
  return { text, kind: m.kind === "menu" ? "menu" : "notice", voice: VOICES.includes(m.voice) ? m.voice : VOICES[0] };
}

rmSync(SOCKET, { force: true });
process.umask(0o077);  // the socket is for the kiosk user only
const server = createServer((conn) => {
  let buf = "";
  conn.setEncoding("utf8");
  conn.on("data", (data) => {
    buf += data;
    if (buf.length > 64 * 1024) { conn.destroy(); return; }
    let nl;
    while ((nl = buf.indexOf("\n")) >= 0) {
      const line = buf.slice(0, nl); buf = buf.slice(nl + 1);
      if (line === "stop") { queue.length = 0; if (current) { current.cancelled = true; current.player?.kill(); } continue; }
      const item = parse(line);
      if (item) enqueue(item);
    }
  });
  conn.on("error", () => { });
});
server.listen(SOCKET, () => emit("ready"));

function shutdown() {
  queue.length = 0;
  current?.player?.kill();
  rmSync(MARKER, { force: true });
  rmSync(SOCKET, { force: true });
  emit("off");
  process.exit(0);
}
process.on("SIGTERM", shutdown);
process.on("SIGINT", shutdown);
