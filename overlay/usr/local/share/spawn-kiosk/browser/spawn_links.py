"""Spawn Point link handling: URL validation, deep links, the kiosk browser.

One module behind three thin launchers:

  spawn-open-link URL     -> open URL          spawn:// or a Spawn page URL, into the app
  spawn-browser URL       -> browse URL FLAGS  web links: the app, or the locked-down pane
  spawn-launch (service)  -> offline-wait      Wi-Fi page when offline, then wait (bounded)
                          -> take-pending      cold-start URL left by `open`

Every action that touches the machine (systemctl, qs, nm-online, the forwarding
spawn-launch, exec of bwrap/Chromium, /proc reads, the clock) goes through the
single seam `SYSTEM`. Tests replace it and fail closed if the swap is missing.
URLs are only ever passed as argv elements, never through a shell.

The deep-link form mirrors the vendored Spawn app (0.7.49, dist/main.js):
resolveDeepLinkDestination turns spawn://<host><path>?<q>#<h> into
new URL(`/${host}${path}${q}${h}`, "https://www.spawn.co") and drops it when the
origin changes. Re-verify on every Spawn update (PLAN 3.2).
"""
import json
import os
import re
import signal
import subprocess
import sys
import time

APP_BASE = "https://www.spawn.co"
# Hosts whose pages the deep link can express. The app treats every *.spawn.co
# and next.spawn.co host as an in-app page, but a deep link always resolves on
# APP_BASE's origin, so only these two map 1:1. Other Spawn hosts stay in the pane.
APP_PAGE_HOSTS = ("spawn.co", "www.spawn.co")
MAX_URL_BYTES = 2048
# Pages the app deliberately opens in a real browser: never bounce them back.
BROWSER_ONLY_PATHS = ("/desktop-links", "/desktop-connect", "/auth", "/authalicious", "/login", "/sign-in", "/sign-up", "/sign-in-please")
# spawn-launch exports this; Spawn's xdg-open children inherit it (its
# sanitizeChildEnv only drops loader and AppImage variables). A Spawn page URL
# carrying it was sent out of the app on purpose, so it goes to the pane.
FROM_APP_ENV = "SPAWN_POINT_FROM_APP"
LOOP_WINDOW_S = 30          # the same page bounced to the app twice in this window -> pane
PENDING_MAX_AGE_S = 900     # a cold-start URL older than this is dropped
FORWARD_TIMEOUT_S = 20      # a forwarding second instance must exit within this
OVERLAY_CAP_S = 120         # keep asking the overlay to open the Wi-Fi page this long
CONNECT_CAP_S = 900         # then launch Spawn anyway (it shows its offline page)

SYSTEMCTL = "/usr/bin/systemctl"
QS = "/usr/bin/qs"
NM_ONLINE = "/usr/bin/nm-online"
BWRAP = "/usr/bin/bwrap"
# The real binary, not the /usr/bin/chromium launcher: that one also reads
# ~/.config/chromium-flags.conf, which the kiosk account can write.
CHROMIUM = "/usr/lib/chromium/chromium"
SHELL_QML = "/usr/local/share/spawn-kiosk/shell.qml"
SPAWN_LAUNCH = "/usr/local/bin/spawn-launch"
SPAWN_BROWSER = "/usr/local/bin/spawn-browser"
SPAWN_EXE = "/opt/spawn/spawn-desktop"
SPAWN_EXES = (SPAWN_EXE, "/opt/spawn/spawn-desktop-bin")
APP_UNIT = "spawn-app.service"
POLICY_DIR = "/usr/local/share/spawn-kiosk/browser/policies"
POLICY_MOUNT = "/etc/chromium/policies"

UNRESERVED = r"A-Za-z0-9._~\-"
SUB_DELIMS = "!$&'()*+,;="
_PCT = r"%[0-9A-Fa-f]{2}"
_HOST_SEG = re.compile(rf"^(?:[{UNRESERVED}{re.escape(SUB_DELIMS)}]|{_PCT})*$")
_PATH = re.compile(rf"^(?:[{UNRESERVED}{re.escape(SUB_DELIMS)}:@/]|{_PCT})*$")
_QUERY = re.compile(rf"^(?:[{UNRESERVED}{re.escape(SUB_DELIMS)}:@/?]|{_PCT})*$")
_SPLIT = re.compile(r"^(?P<scheme>[A-Za-z][A-Za-z0-9+.-]*)://(?P<auth>[^/?#]*)(?P<path>[^?#]*)"
                    r"(?:\?(?P<query>[^#]*))?(?:#(?P<frag>.*))?$", re.S)
_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_DOT_SEG = re.compile(r"^(?:\.|%2e){1,2}$", re.I)
_STORED = re.compile(r"^/(?:cdn|magic)/", re.I)


class Rejected(ValueError):
    pass


# --------------------------------------------------------------------- URLs
def _basic(url):
    """Length and character checks shared by every form."""
    if not isinstance(url, str) or not url:
        raise Rejected("empty")
    if len(url.encode("utf-8", "surrogatepass")) > MAX_URL_BYTES:
        raise Rejected("longer than 2 KiB")
    for ch in url:
        o = ord(ch)
        if o <= 0x20 or o >= 0x7f:
            raise Rejected("whitespace, control or non-ASCII character")
    if "\\" in url:
        raise Rejected("backslash")


def _pct_ok(text):
    for m in re.finditer(r"%(..)?", text):
        hx = m.group(1)
        if hx is None or not re.fullmatch(r"[0-9A-Fa-f]{2}", hx):
            raise Rejected("bad percent escape")
        if int(hx, 16) < 0x20 or int(hx, 16) == 0x7f:
            raise Rejected("encoded control character")


def _pct_decode_unreserved(text):
    return re.sub(r"%([0-9A-Fa-f]{2})",
                  lambda m: chr(int(m.group(1), 16)) if re.fullmatch(f"[{UNRESERVED}]", chr(int(m.group(1), 16))) else m.group(0),
                  text)


def _split(url):
    _basic(url)
    m = _SPLIT.match(url)
    if not m:
        raise Rejected("not scheme://authority form")
    parts = m.groupdict()
    for key in ("path", "query", "frag"):
        if parts[key] is not None:
            _pct_ok(parts[key])
    if parts["frag"] is not None and "#" in parts["frag"]:
        raise Rejected("second fragment")
    if not _PATH.match(parts["path"]):
        raise Rejected("path character outside RFC 3986")
    for key in ("query", "frag"):
        if parts[key] is not None and not _QUERY.match(parts[key]):
            raise Rejected(f"{key} character outside RFC 3986")
    parts["scheme"] = parts["scheme"].lower()
    return parts


def _check_path(path):
    if path and not path.startswith("/"):
        raise Rejected("relative path")
    if "//" in path:
        raise Rejected("empty path segment")
    for seg in path.split("/"):
        if _DOT_SEG.match(seg):
            raise Rejected("dot segment")


def web_host(url):
    """Validate an http(s) URL strictly; return (lowercase host, parts)."""
    parts = _split(url)
    if parts["scheme"] not in ("http", "https"):
        raise Rejected("not http(s)")
    auth = parts["auth"]
    if "@" in auth or ":" in auth or "%" in auth:
        raise Rejected("userinfo, port or encoded host")
    host = auth.lower()
    labels = host.split(".")
    if not host or len(labels) < 2 or not all(_LABEL.match(lab) for lab in labels):
        raise Rejected("not a plain DNS hostname")
    if parts["path"] and not parts["path"].startswith("/"):
        raise Rejected("relative path")
    return host, parts


def is_stored_file(path):
    """The app's isStoredFileUrl, also on the unreserved-decoded form."""
    return bool(_STORED.match(path) or _STORED.match(_pct_decode_unreserved(path)))


def _tail(parts):
    out = ""
    if parts["query"] is not None:
        out += "?" + parts["query"]
    if parts["frag"] is not None:
        out += "#" + parts["frag"]
    return out


def page_to_deep_link(url):
    """https://www.spawn.co/play/abc?x=1 -> spawn://play/abc?x=1, or Rejected."""
    host, parts = web_host(url)
    if host not in APP_PAGE_HOSTS:
        raise Rejected("not a Spawn page host")
    path = parts["path"]
    _check_path(path)
    if is_stored_file(path):
        raise Rejected("stored file (/cdn/, /magic/)")
    body = path[1:] if path.startswith("/") else path
    first, sep, rest = body.partition("/")
    # The first segment becomes the deep link's host: '@' would turn into
    # userinfo and ':' into a port, so encode them (/@user/game stays itself).
    first = first.replace("@", "%40").replace(":", "%3A")
    return validate_deep_link("spawn://" + first + sep + rest + _tail(parts))


def validate_deep_link(url):
    """Canonical spawn:// link whose app destination stays on APP_BASE, or Rejected."""
    deep_link_destination(url)
    parts = _split(url)
    return "spawn://" + parts["auth"] + parts["path"] + _tail(parts)


def deep_link_destination(url):
    """Python mirror of the app's resolveDeepLinkDestination for links this module accepts."""
    parts = _split(url)
    if parts["scheme"] != "spawn":
        raise Rejected("not spawn:")
    if not _HOST_SEG.match(parts["auth"]):
        raise Rejected("deep-link host has userinfo, port or bad characters")
    _pct_ok(parts["auth"])
    if parts["path"] and not parts["path"].startswith("/"):
        raise Rejected("relative path")
    app_path = "/" + parts["auth"] + parts["path"]
    if app_path.startswith("//"):
        raise Rejected("would leave the app origin")
    _check_path(app_path if app_path != "/" else "")
    return APP_BASE + app_path + _tail(parts)


def to_deep_link(url):
    """spawn-open-link input: spawn:// or a convertible Spawn page URL."""
    _basic(url)
    if url[:6].lower() == "spawn:":
        return validate_deep_link(url)
    return page_to_deep_link(url)


def route(url, env):
    """spawn-browser decision: ('app', spawn_url) or ('web', url). Raises Rejected."""
    _basic(url)
    m = re.match(r"^https?://([^/?#]*)", url, re.I)
    if not m:
        raise Rejected("only http(s) URLs")
    if "@" in m.group(1) or not m.group(1):
        raise Rejected("userinfo or empty host")
    try:
        deep = page_to_deep_link(url)
    except Rejected:
        return "web", url
    _, parts = web_host(url)
    if parts["path"].rstrip("/").lower() in BROWSER_ONLY_PATHS or parts["path"].lower().startswith(("/desktop-connect/", "/auth/", "/authalicious/")):
        return "web", url
    if env.get(FROM_APP_ENV) == "1":
        return "web", url
    if not _loop_guard(deep):
        return "web", url
    return "app", deep


# -------------------------------------------------------------------- seam
class System:
    """The only code that acts on the machine. Tests replace SYSTEM."""
    real = True

    def run(self, argv, timeout):
        try:
            p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                               stdin=subprocess.DEVNULL)
            return p.returncode, p.stdout
        except subprocess.TimeoutExpired:
            return 124, ""
        except OSError:
            return 127, ""

    def forward(self, argv, timeout):
        """Run the forwarding second instance; True if it exited in time."""
        try:
            child_env = dict(os.environ)
            runtime = child_env.get('XDG_RUNTIME_DIR')
            if runtime and not child_env.get('DBUS_SESSION_BUS_ADDRESS'):
                child_env['DBUS_SESSION_BUS_ADDRESS'] = 'unix:path=' + runtime + '/bus'
            if not child_env.get('WAYLAND_DISPLAY'):
                rc, text = self.run([SYSTEMCTL, '--user', 'show-environment'], 10)
                if rc == 0:
                    for line in text.splitlines():
                        key, sep, value = line.partition('=')
                        if sep and key in ('WAYLAND_DISPLAY', 'DISPLAY', 'HYPRLAND_INSTANCE_SIGNATURE', 'XDG_CURRENT_DESKTOP'):
                            child_env[key] = value
            p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, start_new_session=True, env=child_env)
        except OSError:
            return False
        try:
            p.wait(timeout=timeout)
            return p.returncode == 0
        except subprocess.TimeoutExpired:
            # It took the single-instance lock itself: an unmanaged Spawn. Kill it.
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except OSError:
                pass
            p.wait()
            return False

    def exe_of(self, pid):
        try:
            return os.readlink(f"/proc/{pid}/exe")
        except OSError:
            return None

    def spawn_main_running(self):
        # A Spawn browser (main) process of this user, inside spawn-app.service
        # or not: Spawn's app.relaunch() lands in its own transient scope.
        for name in os.listdir('/proc'):
            if not name.isdigit(): continue
            try:
                if os.stat('/proc/' + name).st_uid != os.getuid(): continue
                if os.readlink('/proc/' + name + '/exe') not in SPAWN_EXES: continue
                with open('/proc/' + name + '/cmdline', 'rb') as f:
                    if not any(a.startswith(b'--type=') for a in f.read().split(b'\0')): return True
            except OSError: pass
        return False

    def execve(self, path, argv, env):
        os.execve(path, argv, env)

    def prepare_profile(self, profile):
        os.makedirs(profile, mode=0o700, exist_ok=True)
        info = os.lstat(profile)
        if os.path.islink(profile) or not os.path.isdir(profile) or info.st_uid != os.getuid():
            raise Rejected('Sign-in profile is not owned by this user')
        os.chmod(profile, 0o700)

    def launch(self, argv):
        subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)

    def browser_running(self, profile):
        # Exact argv match, same user only. Do not inspect URLs or cookies.
        for name in os.listdir('/proc'):
            if not name.isdigit(): continue
            try:
                if os.stat('/proc/' + name).st_uid != os.getuid(): continue
                with open('/proc/' + name + '/cmdline', 'rb') as f:
                    if ('--user-data-dir=' + profile).encode() in f.read().split(b'\0'): return True
            except OSError: pass
        return False

    def runtime_dir(self):
        d = os.environ.get("XDG_RUNTIME_DIR")
        if not d or not os.path.isabs(d):
            raise SystemExit("spawn-point: XDG_RUNTIME_DIR is not set")
        return os.path.join(d, "spawn-point")

    def now(self):
        return time.time()

    def monotonic(self):
        return time.monotonic()

    def sleep(self, s):
        time.sleep(s)


SYSTEM = System()


def _state_dir():
    d = SYSTEM.runtime_dir()
    os.makedirs(d, mode=0o700, exist_ok=True)
    st = os.lstat(d)
    if not os.path.isdir(d) or os.path.islink(d) or st.st_uid != os.getuid():
        raise SystemExit("spawn-point: runtime state dir is not ours")
    return d


def _write_private(path, data):
    tmp = f"{path}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(data)
    os.replace(tmp, path)


def _loop_guard(deep):
    """False if this page was already bounced to the app within LOOP_WINDOW_S."""
    path = os.path.join(_state_dir(), "forwarded.json")
    now = SYSTEM.now()
    try:
        with open(path) as f:
            seen = {k: v for k, v in json.load(f).items()
                    if isinstance(v, (int, float)) and now - v < LOOP_WINDOW_S}
    except (OSError, ValueError, AttributeError):
        seen = {}
    if deep in seen:
        return False
    seen[deep] = now
    _write_private(path, json.dumps(seen))
    return True


# ------------------------------------------------------------- app handoff
def app_running():
    """True when a Spawn main process holds the single-instance lock: the
    unit's main process, or (after Spawn relaunched itself into its own
    scope, with spawn-launch waiting on it) a Spawn browser process of ours."""
    rc, out = SYSTEM.run([SYSTEMCTL, "--user", "show", "--property=MainPID", "--value", APP_UNIT], 10)
    try:
        pid = int(out.strip()) if rc == 0 else 0
    except ValueError:
        pid = 0
    return (pid > 0 and SYSTEM.exe_of(pid) in SPAWN_EXES) or SYSTEM.spawn_main_running()


def write_pending(deep):
    path = os.path.join(_state_dir(), "pending-url")
    _write_private(path, json.dumps({"url": deep, "at": SYSTEM.now()}))


def take_pending():
    """Consume the cold-start URL: returns a validated spawn:// link or None."""
    path = os.path.join(_state_dir(), "pending-url")
    taken = f"{path}.taking.{os.getpid()}"
    try:
        os.replace(path, taken)
    except OSError:
        return None
    try:
        with open(taken) as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = None
    finally:
        try:
            os.unlink(taken)
        except OSError:
            pass
    if not isinstance(data, dict) or not isinstance(data.get("at"), (int, float)):
        return None
    if not 0 <= SYSTEM.now() - data["at"] <= PENDING_MAX_AGE_S:
        return None
    try:
        return validate_deep_link(data.get("url"))
    except Rejected:
        return None


def deliver(deep):
    """Hand a validated spawn:// link to the app without a second unmanaged copy."""
    if app_running():
        if not SYSTEM.forward([SPAWN_LAUNCH, "--forward", deep], FORWARD_TIMEOUT_S):
            raise Rejected('Spawn did not accept the sign-in link. Try again.')
        try: os.unlink(os.path.join(_state_dir(), 'pending-url'))
        except FileNotFoundError: pass
        return "warm"
    # Cold: spawn-launch picks the link up just before it execs the app.
    write_pending(deep)
    rc, _ = SYSTEM.run([SYSTEMCTL, "--user", "start", "--no-block", APP_UNIT], 30)
    if rc != 0: raise Rejected("Spawn could not start; try again")
    return "cold"


def open_link(url):
    deep = to_deep_link(url)
    how = deliver(deep)
    if url[:6].lower() == "spawn:":
        # A spawn:// link comes from the sign-in pane handing back: close it.
        SYSTEM.run([SPAWN_BROWSER, "--close"], 15)
        account_phase("returned")
    return how


# --------------------------------------------------------- native account UX
ACCOUNT_PHASES = {'idle', 'choose-provider', 'browser', 'returned', 'cancelled', 'forgotten', 'signout-requested'}

def account_phase(phase):
    if phase not in ACCOUNT_PHASES: raise Rejected('Unknown account state')
    _write_private(os.path.join(_state_dir(), 'account.json'), json.dumps({'phase': phase, 'at': SYSTEM.now()}))

def browser_profile(env):
    return os.path.join(env.get('XDG_DATA_HOME') or os.path.join(env.get('HOME', ''), '.local/share'), 'spawn-browser')

def account_status(env):
    try:
        with open(os.path.join(_state_dir(), 'account.json')) as f: state = json.load(f)
    except (OSError, ValueError): state = {}
    phase = state.get('phase', 'idle')
    if phase not in ACCOUNT_PHASES: phase = 'idle'
    opened = SYSTEM.browser_running(browser_profile(env))
    age = SYSTEM.now() - state.get('at', 0) if isinstance(state.get('at'), (int, float)) else 9999
    if phase in ('choose-provider', 'browser') and age > 600: phase = 'idle'
    elif phase == 'browser' and not opened and age > 3: phase = 'cancelled'
    # This is flow status, never a claim that an OAuth code authenticated successfully.
    return {'phase': phase, 'browser_open': opened, 'app_running': app_running()}

def account(action, env):
    if action == 'sign-in':
        # Use the app's own auth-sheet link (the same ?auth=sign-in as its header).
        # Standalone /login bypasses DesktopAppProvider and breaks the desktop OAuth handoff.
        account_phase('choose-provider')
        deliver('spawn://?auth=sign-in')
    elif action == 'sign-out':
        rc, _ = SYSTEM.run([SPAWN_BROWSER, '--forget'], 15)
        if rc: raise Rejected('Could not forget sign-in browser')
        deliver('spawn://signout')
        account_phase('signout-requested')
    elif action in ('cancel', 'forget'):
        prior = account_status(env)
        rc, _ = SYSTEM.run([SPAWN_BROWSER, '--forget' if action == 'forget' else '--close'], 15)
        if rc: raise Rejected('Could not close the sign-in window')
        if action == 'cancel' and (prior['browser_open'] or prior['phase'] in ('choose-provider', 'browser')):
            deliver('spawn://')
        account_phase('forgotten' if action == 'forget' else 'cancelled')
    elif action == 'resume':
        SYSTEM.run(['/usr/bin/hyprctl', 'eval', 'local pane = hl.get_workspace("special:signin"); if pane and not pane.visible then hl.dispatch(hl.dsp.workspace.toggle_special("signin")) end'], 5)
    elif action == 'help':
        # Official, non-authenticated custom-protocol connection check.
        account_phase('browser')
        SYSTEM.launch([SPAWN_BROWSER, 'https://www.spawn.co/desktop-links'])
    elif action != 'status': raise Rejected('Unknown account action')
    return account_status(env)

# ----------------------------------------------------------------- browser
def browser_argv(url, profile, flags):
    """bwrap + Chromium command line. The kiosk browser alone sees the kiosk
    policy dir as /etc/chromium/policies; the admin's Chromium is unaffected."""
    for flag in flags:
        if not re.fullmatch(r"--[a-z0-9-]+(=[A-Za-z0-9_.,:=-]+)?", flag) or flag in (
                "--no-sandbox", "--disable-setuid-sandbox", "--disable-namespace-sandbox") \
                or flag.startswith(("--remote-debugging", "--user-data-dir", "--app")):
            raise Rejected(f"refusing Chromium flag {flag!r}")
    return [BWRAP,
            "--dev-bind", "/", "/",
            "--ro-bind", POLICY_DIR, POLICY_MOUNT,
            "--",
            CHROMIUM,
            f"--user-data-dir={profile}", "--class=spawn-browser",
            "--ozone-platform=wayland", "--no-first-run", "--no-default-browser-check",
            "--hide-crash-restore-bubble",
            # Never touch the session keyring: gnome-keyring would pop a
            # "choose a password for the new keyring" dialog over the kiosk.
            "--password-store=basic",
            *flags,
            f"--app={url}"]


def browse(url, flags, env):
    where, target = route(url, env)
    if where == "app":
        return deliver(target)
    profile = browser_profile(env)
    if not os.path.isabs(profile):
        raise SystemExit("spawn-browser: no absolute profile path")
    SYSTEM.prepare_profile(profile)
    try:
        host, parts = web_host(target)
        if host in ('accounts.google.com', 'accounts.youtube.com', 'fbatattkftnlxclfnuew.supabase.co') or host in APP_PAGE_HOSTS and parts['path'].startswith(('/auth', '/desktop-connect', '/desktop-links', '/login')):
            account_phase('browser')
    except Rejected: pass
    child_env = {k: v for k, v in env.items() if k != FROM_APP_ENV}
    child_env["CHROME_DESKTOP"] = "spawn-browser.desktop"
    argv = browser_argv(target, profile, flags)
    SYSTEM.execve(argv[0], argv, child_env)
    return "browser"


# ---------------------------------------------------------- offline boot
def _overlay(*args):
    rc, out = SYSTEM.run([QS, "-p", SHELL_QML, "ipc", "call", "console", *args], 5)
    return rc, out.strip().lower()


def offline_wait():
    """After spawn-launch's 30 s nm-online wait failed: open Settings > Wi-Fi in
    the overlay (retrying until it answers, bounded), then wait for a connection.
    Returns when connected, when the user closes the menu, or after CONNECT_CAP_S."""
    start = SYSTEM.monotonic()
    opened = False
    while True:
        elapsed = SYSTEM.monotonic() - start
        if elapsed >= CONNECT_CAP_S:
            return "cap"
        if not opened and elapsed < OVERLAY_CAP_S:
            rc, out = _overlay("openPage", "wifi")
            opened = rc == 0 and out == "true"
        elif opened:
            rc, out = _overlay("isOpen")
            if rc == 0 and out == "false":
                return "dismissed"
        rc, _ = SYSTEM.run([NM_ONLINE, "-q", "-t", "2" if not opened else "5"], 30)
        if rc == 0:
            if opened:
                _overlay("close")
            return "connected"
        if not opened:
            SYSTEM.sleep(1)


# ------------------------------------------------------ handler registration
HANDLER_KEY = "x-scheme-handler/spawn"
HANDLER = "spawn-desktop.desktop"


def ensure_handler(path):
    """Keep x-scheme-handler/spawn on spawn-desktop.desktop in the kiosk's
    mimeapps.list. Electron's setAsDefaultProtocolClient rewrites it through
    xdg-mime using CHROME_DESKTOP; this restores it if an update changed that."""
    try:
        with open(path) as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        lines = []
    out, section, done, changed = [], None, False, False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("["):
            if section == "[Default Applications]" and not done:
                out.append(f"{HANDLER_KEY}={HANDLER}")
                done = changed = True
            section = stripped
        elif section == "[Default Applications]" and stripped.split("=", 1)[0].strip() == HANDLER_KEY:
            if done or stripped != f"{HANDLER_KEY}={HANDLER}":
                changed = True
                if done:
                    continue
                line = f"{HANDLER_KEY}={HANDLER}"
            done = True
        out.append(line)
    if not done:
        if section != "[Default Applications]":
            out.append("[Default Applications]")
        out.append(f"{HANDLER_KEY}={HANDLER}")
        changed = True
    if changed:
        _write_private(path, "\n".join(out) + "\n")
    return changed


# --------------------------------------------------------------------- CLI
def main(argv, env=None):
    env = dict(os.environ if env is None else env)
    cmd, args = (argv[0], argv[1:]) if argv else ("", [])
    try:
        if cmd == "account" and len(args) == 1:
            print(json.dumps(account(args[0], env)))
            return 0
        if cmd == "open" and len(args) == 1:
            open_link(args[0])
            return 0
        if cmd == "browse" and args:
            browse(args[0], args[1:], env)
            return 0
        if cmd == "take-pending" and not args:
            deep = take_pending()
            if deep:
                print(deep)
            return 0
        if cmd == "offline-wait" and not args:
            print(offline_wait())
            return 0
        if cmd == "ensure-handler" and not args:
            home = env.get("XDG_CONFIG_HOME") or os.path.join(env.get("HOME", ""), ".config")
            if os.path.isabs(home) and os.path.isdir(home):
                ensure_handler(os.path.join(home, "mimeapps.list"))
            return 0
        if cmd == "check" and len(args) == 1:
            print(to_deep_link(args[0]))
            return 0
    except Rejected as e:
        print(f"spawn-point: rejected link: {e}", file=sys.stderr)
        return 2
    print("usage: spawn_links.py open URL | browse URL [FLAGS] | take-pending | offline-wait | ensure-handler | check URL",
          file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
