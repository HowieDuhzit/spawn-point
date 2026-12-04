"""Kiosk browser lock-down (PLAN 4.1): the kiosk-only policy and the
bubblewrap + Chromium command line. Never launches Chromium or bwrap.

Fail closed: spawn_links.SYSTEM is swapped for a recorder and asserted; the
module's subprocess/os.execve are replaced with functions that raise. The bash
spawn-browser runs from a temporary copy whose interpreter line points at a shim
that installs the same recorder (checked before launch), with pkill/pgrep stubbed.
"""
import importlib.util
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
OVL = ROOT / "overlay"
LIB = OVL / "usr/local/share/spawn-kiosk/browser/spawn_links.py"
POLICY = OVL / "usr/local/share/spawn-kiosk/browser/policies/managed/spawn-point-kiosk.json"
sys.dont_write_bytecode = True  # never leave __pycache__ in the overlay
spec = importlib.util.spec_from_file_location("spawn_links", LIB)
L = importlib.util.module_from_spec(spec)
spec.loader.exec_module(L)


def _forbidden(*a, **k):
    raise AssertionError(f"unstubbed machine action reached: {a!r}")


class _Trap:
    def __getattr__(self, name):
        return _forbidden


L.subprocess = _Trap()
L.os.execve = _forbidden
L.os.killpg = _forbidden
L.SYSTEM = None

# ------------------------------------------------------------------ policy
policy = json.loads(POLICY.read_text())
assert policy["URLBlocklist"][0] == "*" and {"file://*", "chrome://*", "javascript://*", "devtools://*"} <= set(policy["URLBlocklist"])
assert policy["URLAllowlist"] == ["accounts.google.com", "accounts.youtube.com", "spawn.co", "localhost", "127.0.0.1", "fbatattkftnlxclfnuew.supabase.co", "spawn:*"]
assert not any(a.startswith(("file:", "chrome")) for a in policy["URLAllowlist"])
assert policy["DeveloperToolsAvailability"] == 2
assert policy["DownloadRestrictions"] == 3
assert policy["AllowFileSelectionDialogs"] is False and policy["IncognitoModeAvailability"] == 1
assert policy["BrowserSignin"] == 0 and policy["ExtensionInstallBlocklist"] == ["*"]
assert policy["AutoLaunchProtocolsFromOrigins"] == [
    {"protocol": "spawn", "allowed_origins": ["https://www.spawn.co", "https://spawn.co"]}]
# The kiosk policy is only reachable through the bwrap bind; nothing system-wide.
assert not (OVL / "etc/chromium").exists(), "a system-wide Chromium policy would bind the admin's Chromium"
assert POLICY.parent.parent == OVL / L.POLICY_DIR.lstrip("/")
assert [p.name for p in POLICY.parent.parent.iterdir()] == ["managed"]
snippet = (OVL / "usr/local/share/spawn-kiosk/target.d/20-kiosk-browser.sh").read_text()
assert "install -d -o root -g root -m 0755 /etc/chromium /etc/chromium/policies" in snippet
subprocess.run(["bash", "-n", str(OVL / "usr/local/share/spawn-kiosk/target.d/20-kiosk-browser.sh")], check=True)

# ---------------------------------------------------------- command line
WEBGPU = ["--ignore-gpu-blocklist", "--disable-domain-blocking-for-3d-apis"]
IME = ["--enable-wayland-ime", "--wayland-text-input-version=3"]
argv = L.browser_argv("https://accounts.google.com/", "/home/spawn/.local/share/spawn-browser", WEBGPU + IME)
sep = argv.index("--")
assert argv[0] == "/usr/bin/bwrap" and argv[1:sep] == [
    "--dev-bind", "/", "/", "--ro-bind", L.POLICY_DIR, "/etc/chromium/policies"], argv
chromium = argv[sep + 1:]
assert chromium[0] == "/usr/lib/chromium/chromium", "the real binary, not the flags-file launcher"
assert chromium[-1] == "--app=https://accounts.google.com/"
for flag in ["--user-data-dir=/home/spawn/.local/share/spawn-browser", "--class=spawn-browser",
             "--ozone-platform=wayland", *WEBGPU, *IME]:
    assert flag in chromium, flag
assert not any(a in chromium for a in ("--no-sandbox", "--disable-setuid-sandbox", "--disable-namespace-sandbox")
               ), "Chromium's sandbox must stay on"
assert "--disable-userns" not in argv and "--unshare-user" not in argv, "Chromium's namespace sandbox nests in bwrap's"
for bad in ("--no-sandbox", "--disable-namespace-sandbox", "--remote-debugging-port=9222", "--app=https://evil.com", "-x", "--a;b"):
    try:
        L.browser_argv("https://x.y/", "/p", [bad])
        raise AssertionError(bad)
    except L.Rejected:
        pass

# ------------------------------------------------- spawn-browser end to end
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
        return (0, "0\n") if argv[:3] == [L.SYSTEMCTL, "--user", "show"] else (0, "")
    def forward(self, argv, timeout): log("forward", argv); return True
    def exe_of(self, pid): return None
    def spawn_main_running(self): return False
    def prepare_profile(self, profile): pass
    def execve(self, path, argv, env): log("execve", argv, env); raise SystemExit(0)
    def runtime_dir(self): return cfg["runtime"]
    def now(self): import time; return time.time()
    def monotonic(self): import time; return time.monotonic()
    def sleep(self, s): pass
L.SYSTEM = Fake()
assert L.SYSTEM.real is False
sys.exit(L.main(sys.argv[1:]))
'''
with tempfile.TemporaryDirectory() as tmp:
    src = (OVL / "usr/local/bin/spawn-browser").read_text()
    shim = os.path.join(tmp, "shim.py")
    pathlib.Path(shim).write_text(SHIM)
    out = src.replace('/usr/bin/python3 -I "$lib"', f"{sys.executable} -I {shim}")
    assert '-I "$lib"' not in out, "stub rewrite missed"
    dst = os.path.join(tmp, "spawn-browser")
    pathlib.Path(dst).write_text(out)
    cfg = {"lib": str(LIB), "log": os.path.join(tmp, "log"), "runtime": os.path.join(tmp, "rt")}
    cfgp = os.path.join(tmp, "fake.json")
    pathlib.Path(cfgp).write_text(json.dumps(cfg))
    stubs = os.path.join(tmp, "stubs")
    os.makedirs(stubs)
    for cmd in ("pkill", "pgrep"):
        pathlib.Path(stubs, cmd).write_text(f'#!/bin/sh\necho {cmd} "$@" >> {tmp}/kill.log\nexit 1\n')
        os.chmod(os.path.join(stubs, cmd), 0o755)
    env = {"PATH": f"{stubs}:/usr/bin:/bin", "SPAWN_TEST_FAKE": cfgp, "HOME": "/home/spawn",
           "SPAWN_POINT_FROM_APP": "1", "WAYLAND_DISPLAY": "wayland-1"}
    for cmd in ("pkill", "pgrep"):
        assert shutil.which(cmd, path=env["PATH"]) == os.path.join(stubs, cmd)

    def run(*args, **extra):
        return subprocess.run(["bash", dst, *args], env={**env, **extra}, capture_output=True, text=True, timeout=60)

    def log():
        try:
            return [json.loads(x) for x in open(cfg["log"])]
        except FileNotFoundError:
            return []

    for bad in ("file:///etc/passwd", "javascript:alert(1)", "chrome://settings", "data:text/html,x", "spawn://x"):
        assert run(bad).returncode == 2, bad
    assert run("https://a@evil.com/").returncode == 2
    assert run("https://x.y/\x01").returncode == 2
    assert log() == [], "rejected URLs act on nothing"

    p = run("https://accounts.google.com/signin")
    assert p.returncode == 0, p.stderr
    kind, got, child_env = log()[-1]
    assert kind == "execve" and got == L.browser_argv(
        "https://accounts.google.com/signin", "/home/spawn/.local/share/spawn-browser", WEBGPU + IME), got
    assert "SPAWN_POINT_FROM_APP" not in child_env and child_env["CHROME_DESKTOP"] == "spawn-browser.desktop"
    assert child_env["WAYLAND_DISPLAY"] == "wayland-1"

    # A Spawn page the app sent out stays in the pane...
    p = run("https://www.spawn.co/play/abc")
    assert log()[-1][0] == "execve" and log()[-1][1][-1] == "--app=https://www.spawn.co/play/abc"
    # ...one from anywhere else goes to the app (cold here: pending + start).
    n = len(log())
    p = run("https://www.spawn.co/play/abc", SPAWN_POINT_FROM_APP="")
    assert p.returncode == 0, p.stderr
    new = log()[n:]
    assert not any(r[0] == "execve" for r in new), "no browser for a Spawn page"
    assert ["run", ["/usr/bin/systemctl", "--user", "start", "--no-block", "spawn-app.service"]] in new
    assert json.loads(pathlib.Path(cfg["runtime"], "pending-url").read_text())["url"] == "spawn://play/abc"

    assert run("--close").returncode == 0
    assert "pkill -TERM -f -- --user-data-dir=/home/spawn/.local/share/spawn-browser" in pathlib.Path(tmp, "kill.log").read_text()

text = (OVL / "usr/local/bin/spawn-browser").read_text()
assert all(f in text for f in WEBGPU + IME) and "Extra Chromium flags go here" in text
# The pane never runs Spawn pages: no unsafe-webgpu (it triggers Chromium's
# unsupported-flag bar), and the keyring stays untouched.
assert "--enable-unsafe-webgpu" not in text.split("chromium_flags=(", 1)[1].split(")", 1)[0]
assert "--password-store=basic" in L.browser_argv("https://accounts.google.com/", "/home/spawn/.local/share/spawn-browser", WEBGPU)
assert "--no-sandbox" not in text
print("PASS: kiosk browser: allowlist policy (Google sign-in + spawn.co + localhost), no DevTools/downloads/file/chrome, "
      "bound only via bwrap (no system-wide policy), Chromium sandbox flags intact, WebGPU + IME flags, Spawn pages to the app")
