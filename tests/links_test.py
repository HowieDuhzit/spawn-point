"""Spawn link handling (PLAN 1.4, 1.3 backend): validation, conversion, warm and
cold hand-off, the offline Wi-Fi wait, and the bash launchers.

Host-safe and fail closed: every machine action in spawn_links.py goes through
its SYSTEM seam. Each scenario swaps in a recording fake, asserts the swap, and
also replaces subprocess/os.exec/os.killpg inside the module with functions
that raise, so a missed seam aborts instead of reaching systemctl, qs,
nm-online or Spawn. The bash launchers run from temporary copies whose
interpreter and /opt/spawn paths are rewritten to a stub, checked before launch.
"""
import importlib.util
import json
import os
import pathlib
import shutil
import stat
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
BIN = ROOT / "overlay/usr/local/bin"
LIB = ROOT / "overlay/usr/local/share/spawn-kiosk/browser/spawn_links.py"

sys.dont_write_bytecode = True  # never leave __pycache__ in the overlay
spec = importlib.util.spec_from_file_location("spawn_links", LIB)
L = importlib.util.module_from_spec(spec)
spec.loader.exec_module(L)


def _forbidden(*a, **k):
    raise AssertionError(f"unstubbed machine action reached: {a!r}")


class _Trap:
    def __getattr__(self, name):
        return _forbidden


# Fail closed: nothing in the module can reach a real process or exec.
L.subprocess = _Trap()
L.os.execve = _forbidden
L.os.killpg = _forbidden
L.SYSTEM = None  # a scenario that forgets to install the fake crashes


class Fake:
    real = False

    def __init__(self, tmp, mainpid="0", exe=None, forward_ok=True, run=None, spawn_main=False):
        self.tmp, self.mainpid, self.exe, self.forward_ok = tmp, mainpid, exe, forward_ok
        self.spawn_main = spawn_main
        self.calls, self.t, self._run = [], 1_000_000.0, run

    def run(self, argv, timeout):
        self.calls.append(("run", list(argv)))
        if self._run:
            return self._run(argv)
        if argv[:3] == [L.SYSTEMCTL, "--user", "show"]:
            return 0, self.mainpid + "\n"
        return 0, ""

    def forward(self, argv, timeout):
        self.calls.append(("forward", list(argv)))
        return self.forward_ok

    def exe_of(self, pid):
        self.calls.append(("exe_of", pid))
        return self.exe

    def spawn_main_running(self):
        return self.spawn_main

    def prepare_profile(self, profile): pass
    def execve(self, path, argv, env):
        self.calls.append(("execve", list(argv)))

    def runtime_dir(self):
        return os.path.join(self.tmp, "spawn-point")

    def now(self):
        return self.t

    def monotonic(self):
        return self.t

    def sleep(self, s):
        self.t += s


def install(fake):
    L.SYSTEM = fake
    assert L.SYSTEM is fake and not getattr(L.SYSTEM, "real", True), "seam swap missed"
    return fake


# ---------------------------------------------------------------- accepted
# (input, deep link, app destination). Destinations were checked against the
# app's own resolveDeepLinkDestination with WHATWG URL (node) on 2026-10-28.
ACCEPT = [
    ("https://www.spawn.co/play/abc?x=1", "spawn://play/abc?x=1", "https://www.spawn.co/play/abc?x=1"),
    ("https://spawn.co/play/abc#top", "spawn://play/abc#top", "https://www.spawn.co/play/abc#top"),
    ("http://www.spawn.co/play/abc", "spawn://play/abc", "https://www.spawn.co/play/abc"),
    ("HTTPS://WWW.SPAWN.CO/Play/AbC", "spawn://Play/AbC", "https://www.spawn.co/Play/AbC"),
    ("https://www.spawn.co/", "spawn://", "https://www.spawn.co/"),
    ("https://www.spawn.co", "spawn://", "https://www.spawn.co/"),
    ("https://www.spawn.co/?ref=x", "spawn://?ref=x", "https://www.spawn.co/?ref=x"),
    ("https://www.spawn.co/@howie/game", "spawn://%40howie/game", "https://www.spawn.co/%40howie/game"),
    ("https://www.spawn.co/%40howie/game", "spawn://%40howie/game", "https://www.spawn.co/%40howie/game"),
    ("https://www.spawn.co/cdn", "spawn://cdn", "https://www.spawn.co/cdn"),
    ("https://www.spawn.co/desktop-links?to=%2F%40a", "spawn://desktop-links?to=%2F%40a",
     "https://www.spawn.co/desktop-links?to=%2F%40a"),
    ("spawn://play/abc?x=1#h", "spawn://play/abc?x=1#h", "https://www.spawn.co/play/abc?x=1#h"),
    ("SPAWN://play/abc", "spawn://play/abc", "https://www.spawn.co/play/abc"),
    ("spawn://", "spawn://", "https://www.spawn.co/"),
    ("spawn://auth/callback?code=abc-123_x.y~z", "spawn://auth/callback?code=abc-123_x.y~z",
     "https://www.spawn.co/auth/callback?code=abc-123_x.y~z"),
    ("spawn://%40howie/game", "spawn://%40howie/game", "https://www.spawn.co/%40howie/game"),
]
for url, deep, dest in ACCEPT:
    got = L.to_deep_link(url)
    assert got == deep, (url, got)
    assert L.deep_link_destination(got) == dest, (url, L.deep_link_destination(got))
    assert L.to_deep_link(got) == got, "canonical form must be stable"

# ---------------------------------------------------------------- rejected
REJECT = [
    "", "spawn:", "spawn:play/abc", "spawn:///evil.com/x", "spawn://@evil.com/x",
    "spawn://user:pw@x/y", "spawn://a:1/b", "spawn://x/../../evil", "spawn://x/%2e%2e/y",
    "spawn://%2e%2e/x", "spawn://x//y", "spawn://x/y\n", "spawn://x/%0a", "spawn://x/%zz",
    "spawn://x/y z", "spawn://x/<script>", "spawn://x/y#a#b", "spawn://x\\y",
    "https://spawn.co.evil.com/", "https://evilspawn.co/", "https://spawn.co@evil.com/",
    "https://www.spawn.co@evil.com/play", "https://evil.com#@spawn.co", "https://evil.com\\@spawn.co",
    "https://evil.com?.spawn.co", "https://spawn.co:443@evil.com/", "https://spawn.co:8443/x",
    "https://spawn.co./x", "https://spawn%2eco/x", "https://xn--spwn-4ve.co/", "https://spаwn.co/",
    "https://www.spawn.co/play\tabc", "https://www.spawn.co/play\r\nSet-Cookie:x", "https://www.spawn.co/a\x00",
    " https://www.spawn.co/", "https://www.spawn.co/ ", "//www.spawn.co/x", "https:www.spawn.co/x",
    "https:///www.spawn.co/x", "javascript:alert(1)", "JaVaScRiPt://www.spawn.co/%0aalert(1)",
    "data:text/html,<h1>x", "file:///etc/passwd", "ftp://www.spawn.co/x", "https://localhost/x",
    "https://next.spawn.co/play", "https://kiln.spawn.co/x", "https://www.spawn.co/cdn/a.png",
    "https://www.spawn.co/CDN/a.png", "https://www.spawn.co/magic/x", "https://www.spawn.co/%63dn/a.png",
    "https://www.spawn.co/./cdn/a.png", "https://www.spawn.co/x/../cdn/a.png", "https://www.spawn.co//evil.com",
    "https://www.spawn.co/" + "a" * 2100, "spawn://" + "a" * 2100,
]
for url in REJECT:
    try:
        L.to_deep_link(url)
    except L.Rejected:
        continue
    raise AssertionError(f"accepted trick URL {url!r}")
assert len(("https://www.spawn.co/" + "a" * 2027).encode()) == 2048
L.to_deep_link("https://www.spawn.co/" + "a" * 2027)  # exactly 2 KiB is fine

# -------------------------------------------------------------- warm / cold
with tempfile.TemporaryDirectory() as tmp:
    f = install(Fake(tmp, mainpid="4242", exe=L.SPAWN_EXE))
    assert L.open_link("https://www.spawn.co/play/abc") == "warm"
    assert ("forward", [L.SPAWN_LAUNCH, "--forward", "spawn://play/abc"]) in f.calls
    assert not any(c[0] == "run" and "start" in c[1] for c in f.calls), "warm must not start the unit"
    assert not any(c[1][:1] == [L.SPAWN_BROWSER] for c in f.calls if c[0] == "run"), "page link keeps the pane"
    assert not os.path.exists(os.path.join(tmp, "spawn-point/pending-url"))

    # spawn:// hand-back from the pane also closes the pane.
    f = install(Fake(tmp, mainpid="4242", exe=L.SPAWN_EXE))
    L.open_link("spawn://auth/done")
    assert ("run", [L.SPAWN_BROWSER, "--close"]) in f.calls

    # Service active but still in spawn-launch's waits (MainPID is bash): cold.
    f = install(Fake(tmp, mainpid="4242", exe="/usr/bin/bash"))
    assert L.open_link("spawn://play/abc") == "cold"
    assert not any(c[0] == "forward" for c in f.calls), "never start a second, unmanaged Spawn"
    assert ("run", [L.SYSTEMCTL, "--user", "start", "--no-block", L.APP_UNIT]) in f.calls
    pending = os.path.join(tmp, "spawn-point/pending-url")
    assert stat.S_IMODE(os.stat(pending).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(os.path.dirname(pending)).st_mode) == 0o700
    assert L.take_pending() == "spawn://play/abc" and not os.path.exists(pending)
    assert L.take_pending() is None, "consumed once"

    # Spawn relaunched itself into its own scope; spawn-launch waits on it
    # (MainPID is bash), and that copy holds the lock: warm, forwarded to it.
    f = install(Fake(tmp, mainpid="4242", exe="/usr/bin/bash", spawn_main=True))
    assert L.open_link("spawn://play/abc") == "warm"
    assert ("forward", [L.SPAWN_LAUNCH, "--forward", "spawn://play/abc"]) in f.calls
    assert not any(c[0] == "run" and "start" in c[1] for c in f.calls)
    try: os.unlink(os.path.join(tmp, "spawn-point/pending-url"))
    except FileNotFoundError: pass

    # Not running at all (MainPID 0): cold.
    f = install(Fake(tmp, mainpid="0"))
    assert L.open_link("https://spawn.co/@a/b") == "cold"
    assert not any(c[0] in ("forward", "exe_of") for c in f.calls)
    assert L.take_pending() == "spawn://%40a/b"

    # A running app that refuses a forward must leave the auth browser intact.
    # Queuing a cold link here would never be consumed by the already-running service.
    f = install(Fake(tmp, mainpid="77", exe=L.SPAWN_EXE, forward_ok=False))
    try:
        L.open_link("spawn://x")
        raise AssertionError("failed warm handoff silently queued")
    except L.Rejected:
        pass
    assert not any(c[0] == "run" and c[1] == [L.SPAWN_BROWSER, "--close"] for c in f.calls)

    # Stale and tampered pending files are dropped.
    f = install(Fake(tmp))
    L.write_pending("spawn://old")
    f.t += L.PENDING_MAX_AGE_S + 1
    assert L.take_pending() is None and not os.path.exists(pending)
    with open(pending, "w") as fh:
        json.dump({"url": "https://evil.com/", "at": f.t}, fh)
    assert L.take_pending() is None
    with open(pending, "w") as fh:
        fh.write("spawn://not-json")
    assert L.take_pending() is None

    # Rejected links act on nothing.
    f = install(Fake(tmp))
    for bad in ("https://spawn.co@evil.com/", "https://example.com/", "spawn:///evil.com"):
        try:
            L.open_link(bad)
            raise AssertionError(bad)
        except L.Rejected:
            pass
    assert f.calls == [], f.calls

    # spawn-browser routing.
    f = install(Fake(tmp, mainpid="0"))
    assert L.route("https://www.spawn.co/play/q", {}) == ("app", "spawn://play/q")
    assert L.route("https://www.spawn.co/play/q", {}) == ("web", "https://www.spawn.co/play/q"), "loop guard"
    f.t += L.LOOP_WINDOW_S + 1
    assert L.route("https://www.spawn.co/play/q", {})[0] == "app"
    assert L.route("https://www.spawn.co/play/r", {L.FROM_APP_ENV: "1"})[0] == "web", "sent out by the app"
    for web in ("https://accounts.google.com/o/oauth2/auth?x=1", "https://www.spawn.co/desktop-links",
                "https://www.spawn.co/desktop-connect?handoff=example", "https://www.spawn.co/auth/callback?code=example",
                "https://www.spawn.co/desktop-connect/return#handoff=example",
                "https://www.spawn.co/cdn/a.png", "https://kiln.spawn.co/", "http://localhost:3000/x",
                "https://spawn.co.evil.com/"):
        assert L.route(web, {}) == ("web", web), web
    for bad in ("file:///etc/passwd", "javascript:alert(1)", "https://a@b.com/", "https://x/\n", "spawn://x"):
        try:
            L.route(bad, {})
            raise AssertionError(bad)
        except L.Rejected:
            pass

# ------------------------------------------------------- offline first boot
def offline(answers, online_after=None, dismiss_after=None):
    """answers: qs openPage results in order (then repeats the last)."""
    state = {"qs": 0, "isopen": 0}

    def run(argv):
        if argv[0] == L.QS:
            assert argv[:6] == [L.QS, "-p", L.SHELL_QML, "ipc", "call", "console"], argv
            if argv[6:] == ["openPage", "wifi"]:
                state["qs"] += 1
                return answers[min(state["qs"] - 1, len(answers) - 1)]
            if argv[6:] == ["isOpen"]:
                state["isopen"] += 1
                return (0, "false\n") if dismiss_after and state["isopen"] >= dismiss_after else (0, "true\n")
            if argv[6:] == ["close"]:
                return 0, ""
            raise AssertionError(argv)
        if argv[0] == L.NM_ONLINE:
            f.t += float(argv[argv.index("-t") + 1])
            return (0, "") if online_after is not None and f.t - start >= online_after else (1, "")
        raise AssertionError(argv)

    with tempfile.TemporaryDirectory() as tmp:
        f = install(Fake(tmp, run=run))
        start = f.t
        result = L.offline_wait()
        return result, f, state, f.t - start


fail = (1, "")
res, f, st, took = offline([fail, fail, (0, "true\n")], online_after=60)
assert res == "connected" and st["qs"] == 3, (res, st)
assert any(c[1][6:] == ["close"] for c in f.calls if c[0] == "run"), "menu closed once connected"

res, f, st, took = offline([fail], online_after=None)
assert res == "cap" and L.CONNECT_CAP_S <= took <= L.CONNECT_CAP_S + 10, (res, took)
qs_times = st["qs"]
assert 0 < qs_times <= L.OVERLAY_CAP_S, "overlay retries are bounded"

res, f, st, took = offline([(0, "false\n"), (0, "true\n")], dismiss_after=3)
assert res == "dismissed" and took < 60, (res, took)

res, f, st, took = offline([fail], online_after=0)
assert res == "connected" and not any(c[1][6:] == ["close"] for c in f.calls if c[0] == "run")

# ------------------------------------------------------- bash launchers
SHIM = r'''
import importlib.util, json, os, sys
sys.dont_write_bytecode = True
cfg = json.load(open(os.environ["SPAWN_TEST_FAKE"]))
spec = importlib.util.spec_from_file_location("spawn_links", cfg["lib"])
L = importlib.util.module_from_spec(spec); spec.loader.exec_module(L)
def log(*rec):
    with open(cfg["log"], "a") as fh: fh.write(json.dumps(rec) + "\n")
def forbidden(*a, **k): raise SystemExit("unstubbed action: %r" % (a,))
class Trap:
    def __getattr__(self, n): return forbidden
L.subprocess = Trap(); L.os.execve = forbidden; L.os.killpg = forbidden
class Fake:
    real = False
    def run(self, argv, timeout):
        log("run", argv)
        return (0, cfg.get("mainpid", "0") + "\n") if argv[:3] == [L.SYSTEMCTL, "--user", "show"] else (0, "")
    def forward(self, argv, timeout): log("forward", argv); return True
    def exe_of(self, pid): return cfg.get("exe")
    def spawn_main_running(self): return cfg.get("spawn_main", False)
    def prepare_profile(self, profile): pass
    def execve(self, path, argv, env): log("execve", argv, sorted(env)); raise SystemExit(0)
    def runtime_dir(self): return cfg["runtime"]
    def now(self): import time; return time.time()
    def monotonic(self): import time; return time.monotonic()
    def sleep(self, s): pass
L.SYSTEM = Fake()
assert L.SYSTEM.real is False
sys.exit(L.main(sys.argv[1:]))
'''


def stage(tmp, tool, cfg):
    """Copy a launcher with python and /opt/spawn rewritten to stubs; verify first."""
    src = (BIN / tool).read_text()
    shim = os.path.join(tmp, "shim.py")
    pathlib.Path(shim).write_text(SHIM)
    app = os.path.join(tmp, "opt-spawn")
    os.makedirs(app, exist_ok=True)
    out = src.replace('/usr/bin/python3 -I "$lib"', f'{sys.executable} -I {shim}').replace("/opt/spawn", app)
    assert '-I "$lib"' not in out and "/opt/spawn" not in out.replace(app, ""), "stub rewrite missed"
    dst = os.path.join(tmp, tool)
    pathlib.Path(dst).write_text(out)
    cfgp = os.path.join(tmp, "fake.json")
    cfg = {"lib": str(LIB), "log": os.path.join(tmp, "log"), "runtime": os.path.join(tmp, "rt"), **cfg}
    pathlib.Path(cfgp).write_text(json.dumps(cfg))
    stubs = os.path.join(tmp, "stubs")
    os.makedirs(stubs, exist_ok=True)
    return dst, app, stubs, cfg, cfgp


def stub(path, body):
    pathlib.Path(path).write_text("#!/bin/sh\n" + body + "\n")
    os.chmod(path, 0o755)


def run_tool(dst, stubs, cfgp, *args):
    env = {"PATH": f"{stubs}:/usr/bin:/bin", "SPAWN_TEST_FAKE": cfgp, "HOME": os.path.dirname(dst)}
    for cmd in ("nm-online", "pkill", "pgrep", "systemctl", "sleep"):
        if os.path.exists(os.path.join(stubs, cmd)):
            assert shutil.which(cmd, path=env["PATH"]) == os.path.join(stubs, cmd), cmd
    return subprocess.run(["bash", dst, *args], env=env, capture_output=True, text=True, timeout=60)


def log_of(cfg):
    try:
        return [json.loads(x) for x in open(cfg["log"])]
    except FileNotFoundError:
        return []


IME = ["--enable-wayland-ime", "--wayland-text-input-version=3"]
with tempfile.TemporaryDirectory() as tmp:
    dst, app, stubs, cfg, cfgp = stage(tmp, "spawn-launch", {})
    stub(os.path.join(stubs, "nm-online"), f'echo "$@" >> {tmp}/nm.log; exit 0')
    stub(os.path.join(app, "spawn-desktop"), f'printf "%s\\n" "$@" > {tmp}/argv; echo "$SPAWN_POINT_FROM_APP" > {tmp}/marker')
    # Cold start: a pending link is consumed and passed last.
    os.makedirs(cfg["runtime"], mode=0o700)
    import time as _t
    pathlib.Path(cfg["runtime"], "pending-url").write_text(json.dumps({"url": "spawn://play/abc", "at": _t.time()}))
    p = run_tool(dst, stubs, cfgp)
    assert p.returncode == 0, p.stderr
    argv = pathlib.Path(tmp, "argv").read_text().split()
    assert argv == ["--ozone-platform=wayland", "--class=Spawn", *IME, "spawn://play/abc"], argv
    assert pathlib.Path(tmp, "marker").read_text().strip() == "1"
    assert not os.path.exists(os.path.join(cfg["runtime"], "pending-url"))
    assert pathlib.Path(tmp, "nm.log").read_text().split() == ["-q", "-t", "30"]
    # No pending link: no URL argument.
    p = run_tool(dst, stubs, cfgp)
    assert pathlib.Path(tmp, "argv").read_text().split() == ["--ozone-platform=wayland", "--class=Spawn", *IME]
    # Forward mode skips the network wait.
    os.unlink(os.path.join(tmp, "nm.log"))
    p = run_tool(dst, stubs, cfgp, "--forward", "spawn://x/y")
    assert p.returncode == 0 and not os.path.exists(os.path.join(tmp, "nm.log"))
    assert pathlib.Path(tmp, "argv").read_text().split()[-1] == "spawn://x/y"
    assert run_tool(dst, stubs, cfgp, "--forward", "https://evil.com/").returncode == 2
    # pgrep answers from a script: one exit code per call (0 = a Spawn main
    # process is running), then "none".
    stub(os.path.join(stubs, "pgrep"), f'echo "$@" >> {tmp}/pgrep.log; set -- $(cat {tmp}/pg); '
         f'[ $# -gt 0 ] || exit 1; rc=$1; shift; echo "$@" > {tmp}/pg; exit $rc')
    stub(os.path.join(stubs, "sleep"), 'exit 0')
    stub(os.path.join(app, "spawn-desktop"), f'echo ran >> {tmp}/ran; exit 7')
    ran = pathlib.Path(tmp, "ran")
    def launch_with(seq, *args):
        pathlib.Path(tmp, "pg").write_text(seq)
        ran.unlink(missing_ok=True)
        return run_tool(dst, stubs, cfgp, *args)
    # Spawn starts, relaunches itself out of the unit and exits; the launcher
    # stays up while the relaunched copy runs, then reports Spawn's status.
    p = launch_with("1 0 0 1")
    assert p.returncode == 7 and ran.read_text() == "ran\n" and pathlib.Path(tmp, "pg").read_text().split() == [], p
    pg = pathlib.Path(tmp, "pgrep.log").read_text().splitlines()
    assert all(f"^{app}/spawn-desktop(-bin)? --ozone-platform=wayland" in line and "-u" in line for line in pg), pg
    # A relaunched copy still holds the lock at start: adopt it, never a rival.
    p = launch_with("0 0 1")
    assert p.returncode == 0 and not ran.exists(), "started a rival to the running Spawn"
    # Nothing running: Spawn starts and exits; its status is the unit's.
    p = launch_with("1 1")
    assert p.returncode == 7 and ran.read_text() == "ran\n"
    # Forward mode never checks for or waits on the running copy.
    p = launch_with("0 0 0", "--forward", "spawn://x/y")
    assert p.returncode == 7 and pathlib.Path(tmp, "pg").read_text().split() == ["0", "0", "0"]
    # --stop (ExecStopPost) stops the relaunch scopes of the user manager only.
    stub(os.path.join(stubs, "systemctl"), f'echo "$@" > {tmp}/sc.log')
    assert run_tool(dst, stubs, cfgp, "--stop").returncode == 0
    assert pathlib.Path(tmp, "sc.log").read_text().split() == ["--user", "stop", "app-spawn\\x2ddesktop-*.scope"]

with tempfile.TemporaryDirectory() as tmp:
    dst, app, stubs, cfg, cfgp = stage(tmp, "spawn-open-link", {"mainpid": "0"})
    for bad in ("https://example.com/", "https://spawn.co@evil.com/", "javascript:alert(1)", "spawn:///evil"):
        assert run_tool(dst, stubs, cfgp, bad).returncode == 2, bad
    assert log_of(cfg) == []
    p = run_tool(dst, stubs, cfgp, "https://www.spawn.co/play/abc")
    assert p.returncode == 0, p.stderr
    assert ["run", ["/usr/bin/systemctl", "--user", "start", "--no-block", "spawn-app.service"]] in log_of(cfg)
    assert json.loads(pathlib.Path(cfg["runtime"], "pending-url").read_text())["url"] == "spawn://play/abc"

# spawn:// registration guard.
with tempfile.TemporaryDirectory() as tmp:
    mime = os.path.join(tmp, "mimeapps.list")
    base = ("[Default Applications]\nx-scheme-handler/http=spawn-browser.desktop\n"
            "x-scheme-handler/spawn=spawn-desktop.desktop\n")
    pathlib.Path(mime).write_text(base)
    assert L.ensure_handler(mime) is False and pathlib.Path(mime).read_text() == base
    pathlib.Path(mime).write_text(base.replace("spawn=spawn-desktop", "spawn=Spawn") + "[Added Associations]\nx-scheme-handler/spawn=Spawn.desktop\n")
    assert L.ensure_handler(mime) is True
    got = pathlib.Path(mime).read_text()
    assert got.count("x-scheme-handler/spawn=spawn-desktop.desktop") == 1 and "http=spawn-browser.desktop" in got
    assert got.index("spawn=spawn-desktop.desktop") < got.index("[Added Associations]")
    pathlib.Path(mime).write_text("[Added Associations]\nfoo=bar\n")
    L.ensure_handler(mime)
    assert pathlib.Path(mime).read_text().endswith("[Default Applications]\nx-scheme-handler/spawn=spawn-desktop.desktop\n")
    os.unlink(mime)
    L.ensure_handler(mime)
    assert pathlib.Path(mime).read_text() == "[Default Applications]\nx-scheme-handler/spawn=spawn-desktop.desktop\n"

# Static: the shipped launchers keep their contract shape.
launch = (BIN / "spawn-launch").read_text()
assert "nm-online -q -t 30" in launch
assert './spawn-desktop --ozone-platform=wayland --class=Spawn "${extra_flags[@]}" "${diagnostic_flags[@]}" "${args[@]}"' in launch
assert "ExecStopPost=/usr/local/bin/spawn-launch --stop" in (ROOT / "overlay/etc/systemd/user/spawn-app.service").read_text()
assert all(f in launch for f in IME) and "Extra Chromium/Electron flags go here" in launch
assert "/usr/bin/python3 -I" in (BIN / "spawn-open-link").read_text()
assert 'update-desktop-database "$apps"' in launch and "mimeinfo.cache" in launch
assert "update-desktop-database /home/spawn/.local/share/applications" in (ROOT / "scripts/configure-target.sh").read_text()
for tool in ("spawn-open-link", "spawn-browser", "spawn-launch"):
    assert os.stat(BIN / tool).st_mode & 0o111, tool
mime = (ROOT / "overlay/usr/local/share/spawn-kiosk/applications/spawn-desktop.desktop").read_text()
assert "Exec=/usr/local/bin/spawn-open-link %u" in mime and "x-scheme-handler/spawn" in mime

print(f"PASS: links: {len(ACCEPT)} accepted forms, {len(REJECT)} trick/excluded forms rejected, "
      "warm/cold hand-off without a second instance, pending-url consume, browser routing + loop guard, "
      "offline Wi-Fi wait bounded, launchers (stubbed, fail closed)")
