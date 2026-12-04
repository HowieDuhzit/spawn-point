import QtQuick
import QtQuick.Layouts
import Quickshell
import Quickshell.Io
import Quickshell.Wayland
import Quickshell.Bluetooth
import Quickshell.Networking
import Quickshell.Services.Pipewire

ShellRoot {
    id: root
    FontLoader { id: pixel; source: "fonts/GeistPixel-Square.ttf" }
    FontLoader { id: reading; source: "fonts/InstrumentSans.ttf" }
    property bool opened: false
    property int selected: 0
    property string pending: ""
    property string errorText: ""
    property string statusText: ""
    // Pages: main, settings, wifi, wifi-net, password, bluetooth, bt-device,
    // audio, controller, controller-games, display, power, system, reset,
    // reset-confirm, account, about. Back pops one level; back on main closes.
    property var stack: ["main"]
    readonly property string page: stack[stack.length - 1]
    property var focusNet: null
    property var focusDevice: null
    property var joinTarget: null
    property var pairTarget: null
    property string password: ""
    property bool showPassword: false
    property int oskRow: 1
    property int oskCol: 0
    property string oskLayer: "lower"
    property string addresses: ""
    // Controller state, reported by the gamepad broker over the socket below.
    // mouseMode: "1" mouse, "0" native or game, "-" no virtual mouse (no /dev/uinput).
    property string mouseMode: "-"
    // Leaving mouse mode means native mode (Spawn's pages read the controller)
    // rather than plain game mode.
    property bool nativePref: false
    readonly property string padMode: mouseMode === "1" ? "mouse" : nativePref ? "native" : "game"
    readonly property var padModes: ({ mouse: "pointer", native: "native", game: "game" })
    property bool modeTipShown: false
    property real pointerSpeed: 1.0
    property bool keyboardOpen: false
    property string toastText: ""
    property bool rumble: true
    property bool autoMode: true
    property bool modeChosenAutomatically: false
    // name -> { percent (-1 unknown), charging, seen (ms) }
    property var batteries: ({})
    // name -> controller family ("padinfo" from the broker): native-mode help per kind.
    property var padFamilies: ({})
    readonly property var nativeHelp: ({
        xbox: "xbox  A press · B back · Y search · LB / RB page · RT / LT scroll · elite paddles back, search, page",
        playstation: "playstation  ✕ press · ○ back · △ search · L1 / R1 page · touchpad: swipe to move, two fingers scroll, click to press · hold L2 and tilt to point · the light bar shows the mode",
        switch: "switch  A press · B back · X search · L / R page · hold ZL and tilt to point · a single joy-con: SR press, SL back",
        steam: "steam controller  left pad moves · right pad scrolls (flick it) · grips back, search, page · hold LT and tilt to point · quick access opens quick settings",
        generic: "other controllers  d-pad / left stick move · bottom button press · right button back · top button search"
    })
    property double clock: Date.now()
    property var profiles: []
    property bool profilesLoaded: false
    property string activeProfile: "none"
    property string profileMode: "auto"
    property bool quickOpen: false
    // Input-method daemon (spawn-ime): ready means text can be committed into
    // the focused field; imeOpened means the keyboard opened for a field.
    property bool imeReady: false
    property bool imeOpened: false
    property int quickSelected: 0

    // ---- seams ---------------------------------------------------------------
    // Every action that changes the system goes through exactly one of these.
    // tests/menu_smoke.py swaps each for a recorder and refuses to run if any
    // real path is left in its fixture. Don't add a second way to these.
    // The only way to the power actions (reboot, poweroff).
    readonly property var powerCommand: ["/usr/bin/systemctl"]
    // The only way to start a root helper unit; polkit allows only allowedUnits.
    // Built on powerCommand, so the service manager path stays a single literal here.
    readonly property var unitCommand: root.powerCommand.concat(["start"])
    // Display modes: list, apply, revert.
    readonly property var displayHelper: ["/usr/local/lib/spawn-kiosk/spawn-display"]
    // Blank and sleep timers: get, set.
    readonly property var powerHelper: ["/usr/local/lib/spawn-kiosk/spawn-power"]
    readonly property var microphoneHelper: ["/usr/local/lib/spawn-kiosk/spawn-microphone"]
    readonly property var voiceHelper: ["/usr/local/lib/spawn-kiosk/spawn-voice-switch"]
    // Spoken notices, menu reading and the speaking voice.
    readonly property var speakHelper: ["/usr/local/lib/spawn-kiosk/spawn-speak-switch"]
    readonly property var accountHelper: ["/usr/local/bin/spawn-account"]
    property var accountState: ({ phase: "idle", browser_open: false })
    function refreshAccount(): void { if (!accountPoll.running) accountPoll.running = true; }
    function accountAction(action: string): void {
        if (accountJob.running) return;
        accountJob.command = root.accountHelper.concat([action]);
        accountJob.running = true;
        if (action !== "forget") opened = false;
    }

    // Where the root helpers write their status JSON (read only).
    readonly property string statusDir: "/run/spawn-point"
    readonly property int displayConfirmSeconds: 15
    readonly property var allowedUnits: ["spawn-update-check.service", "spawn-update-apply.service", "spawn-voice-setup.service", "spawn-speak-setup.service",
        "spawn-diagnostics.service", "spawn-factory-reset@keep-wifi.service", "spawn-factory-reset@full.service",
        "spawn-update-set@download-on.service", "spawn-update-set@download-off.service", "spawn-update-set@install-on.service",
        "spawn-update-set@install-off.service", "spawn-update-set@restart-on.service", "spawn-update-set@restart-off.service",
        "spawn-update-set@channel-main.service", "spawn-update-set@channel-dev.service"]
    // The automatic download / install / restart choices (root-owned, read only).
    readonly property string updatePrefsPath: "/var/lib/spawn-point/update-prefs.json"
    // Output volume: the only writer of the sink's volume and mute.
    function setVolume(node, value: real, unmute: bool): void {
        node.audio.volume = value;
        if (unmute) node.audio.muted = false;
    }

    // Keyboard focus must land on the scene every time the menu opens, not
    // only on the first map of the layer surface.
    onOpenedChanged: {
        refreshAccount();
        if (opened) { scene.forceActiveFocus(); setQuick(false); }
        else { stopScanning(); stack = ["main"]; savedSelection = []; }
        // Menu reading starts over each time the menu opens.
        lastSpoken = "";
    }
    onPageChanged: {
        selected = firstSelectable(); pending = ""; errorText = "";
        if (page === "wifi" || page === "bluetooth") startScanning(); else stopScanning();
        if (page === "about") ipLookup.running = true;
        if (page === "display" && displayCountdown === 0) refreshDisplays();
        if (page === "power") refreshPower();
        if (page === "updates" || page === "system" || page === "reset" || page === "reset-confirm") reloadStatus();
        if (page === "controller-games") { profilesLoaded = false; brokerSend("profiles?"); }
    }
    onRowsChanged: if (!selectable(rows[selected])) selected = firstSelectable()
    onQuickRowsChanged: if (!selectable(quickRows[quickSelected])) quickSelected = firstSelectableIn(quickRows)
    onQuickOpenChanged: brokerSend("quick " + (quickOpen ? "1" : "0"))

    function toggle(): void {
        opened = !opened; selected = 0; pending = ""; errorText = ""; statusText = "";
    }
    // Going back lands on the row that was opened, not the top of the page.
    property var savedSelection: []
    function push(name: string): void {
        savedSelection = savedSelection.concat([selected]);
        stack = stack.concat([name]);
        // onPageChanged can run before rows re-evaluates; pick from the new rows.
        selected = firstSelectable();
    }
    function pop(): void {
        if (stack.length <= 1) { opened = false; return; }
        const back = savedSelection[savedSelection.length - 1] || 0;
        savedSelection = savedSelection.slice(0, -1);
        stack = stack.slice(0, -1);
        selected = selectable(rows[back]) ? back : firstSelectable();
    }
    // Settings pages reachable straight from IPC (openPage), in menu order.
    readonly property var settingsPages: ["wifi", "bluetooth", "audio", "controller", "display", "power", "updates", "system", "account", "about"]
    function openPage(name: string): bool {
        const i = settingsPages.indexOf(name);
        if (i < 0) return false;
        setQuick(false);
        pending = ""; errorText = ""; statusText = "";
        savedSelection = [1, i];
        stack = ["main", "settings", name];
        selected = firstSelectable();
        opened = true;
        return true;
    }
    function showToast(text: string): void {
        showQuietToast(text);
        speak(text, "notice");
    }
    // A toast that is never spoken, for things Spawn itself would hear.
    function showQuietToast(text: string): void {
        toastText = text; toastTimer.restart();
        if (opened) statusText = text;
    }

    // ---- live system state ------------------------------------------------
    readonly property var wifiDevice: {
        const devices = Networking.devices ? Networking.devices.values : [];
        for (const d of devices) if (d.type === DeviceType.Wifi) return d;
        return null;
    }
    readonly property var wiredDevice: {
        const devices = Networking.devices ? Networking.devices.values : [];
        for (const d of devices) if (d.type === DeviceType.Wired && d.connected) return d;
        return null;
    }
    readonly property var wifiNetworks: {
        const nets = wifiDevice && wifiDevice.networks ? wifiDevice.networks.values.slice() : [];
        nets.sort((a, b) => (b.connected - a.connected) || (b.known - a.known) || (b.signalStrength - a.signalStrength));
        return nets;
    }
    readonly property var connectedNet: {
        for (const n of wifiNetworks) if (n.connected) return n;
        return null;
    }
    readonly property var adapter: Bluetooth.defaultAdapter
    readonly property var btDevices: {
        const list = adapter && adapter.devices ? adapter.devices.values.slice() : [];
        list.sort((a, b) => (b.connected - a.connected) || (b.paired - a.paired) || a.name.localeCompare(b.name));
        return list;
    }
    readonly property var audioNodes: Pipewire.nodes ? Pipewire.nodes.values : []
    readonly property var sinks: audioNodes.filter(n => n && n.isSink && !n.isStream && n.audio)
    readonly property var sources: audioNodes.filter(n => n && !n.isSink && !n.isStream && n.audio)
    readonly property var sink: Pipewire.defaultAudioSink
    readonly property var source: Pipewire.defaultAudioSource
    PwObjectTracker { objects: root.sinks.concat(root.sources) }

    function securedNet(n): bool { return n.security !== WifiSecurityType.Open && n.security !== WifiSecurityType.Owe; }
    function supportedNet(n): bool {
        return [WifiSecurityType.Open, WifiSecurityType.Owe, WifiSecurityType.WpaPsk,
                WifiSecurityType.Wpa2Psk, WifiSecurityType.Sae].indexOf(n.security) >= 0;
    }
    function signal(strength: real): string {
        return strength >= 0.75 ? "strong" : strength >= 0.5 ? "good" : strength >= 0.25 ? "fair" : "weak";
    }
    function sameNode(a, b): bool { return !!a && !!b && a.id === b.id; }
    function nodeName(n): string { return n ? (n.description || n.nickname || n.name) : "none"; }
    function percent(v: real): string { return Math.round(v * 100) + "%"; }
    function wifiStatus(): string {
        return !Networking.wifiEnabled ? "off" : connectedNet ? connectedNet.name : wiredDevice ? "using ethernet" : "not connected";
    }

    // Scanning runs only while its page is open. The smoke test stubs these.
    function startScanning(): void {
        if (page === "wifi" && wifiDevice) wifiDevice.scannerEnabled = true;
        if (page === "bluetooth" && adapter && adapter.enabled) adapter.discovering = true;
    }
    function stopScanning(): void {
        if (wifiDevice && wifiDevice.scannerEnabled) wifiDevice.scannerEnabled = false;
        if (adapter && adapter.discovering) adapter.discovering = false;
    }

    // ---- controller battery and game profiles -------------------------------
    // A controller that stops reporting (the broker repeats every 60 s) drops out.
    readonly property var batteryList: Object.keys(batteries).map(name => Object.assign({ name: name }, batteries[name]))
        .filter(b => clock - b.seen < 150000).sort((a, b) => a.name.localeCompare(b.name))
    Timer { interval: 30000; running: true; repeat: true; onTriggered: root.clock = Date.now() }
    function batteryText(b): string {
        return (b.percent < 0 ? "level unknown" : b.percent + "%") + (b.charging ? " · charging" : "");
    }
    function profileName(id: string): string {
        if (id === "none" || id === "") return "no key mapping";
        for (const p of profiles) if (p.id === id || p.name === id) return p.name || p.id;
        return id;
    }
    function isActiveProfile(p): bool { return activeProfile === p.id || activeProfile === p.name; }

    // ---- display modes ----------------------------------------------------------
    property var displays: []
    property bool displayLoaded: false
    property string displayError: ""
    property var displayDraft: null
    property int displayCountdown: 0
    readonly property var scaleOptions: [1, 1.25, 1.5, 1.75, 2, 2.5, 3]
    function truthy(v): bool { return v === true || v === 1 || v === "1" || v === "on" || v === "true"; }
    function rateText(v): string {
        const n = parseFloat(String(v));
        return isNaN(n) ? "" : String(Math.round(n * 100) / 100);
    }
    function parseMode(m) {
        if (typeof m === "string") {
            const x = /^\s*(\d+)x(\d+)(?:@([\d.]+))?/.exec(m);
            return x ? { res: x[1] + "x" + x[2], rate: x[3] ? rateText(x[3]) : "" } : null;
        }
        if (m && m.width && m.height) return { res: m.width + "x" + m.height, rate: rateText(m.refreshRate ?? m.refresh ?? m.rate ?? "") };
        if (m && m.mode) return parseMode(m.mode);
        return null;
    }
    // Accepts the helper's {monitors:[…]} or a bare list, with modes as
    // "WxH@Hz" strings or {width,height,refreshRate} (Hyprland's monitor JSON).
    function parseMonitor(m) {
        if (!m || !(m.name || m.output)) return null;
        const cur = m.current && typeof m.current === "object" ? m.current : {};
        const current = parseMode(typeof m.current === "string" ? m.current : m.current && (m.current.width || m.current.mode) ? m.current : m.mode ?? (m.width ? m : null));
        const seen = {}, modes = [];
        for (const raw of (m.modes || m.availableModes || []).concat(current ? [current.res + "@" + current.rate] : [])) {
            const mode = parseMode(raw);
            if (!mode || !mode.rate || seen[mode.res + "@" + mode.rate]) continue;
            seen[mode.res + "@" + mode.rate] = true; modes.push(mode);
        }
        const area = s => s.split("x").reduce((a, b) => a * b, 1);
        modes.sort((a, b) => (area(b.res) - area(a.res)) || (parseFloat(b.rate) - parseFloat(a.rate)));
        return { name: m.name || m.output, description: m.description || [m.make, m.model].filter(s => s).join(" "),
                 modes: modes, current: current, scale: Number(m.scale ?? cur.scale ?? 1) || 1, vrr: truthy(m.vrr ?? cur.vrr) };
    }
    function displayMonitor() {
        if (!displayDraft) return null;
        for (const d of displays) if (d.name === displayDraft.output) return d;
        return null;
    }
    function draftFor(d) {
        const mode = d.current || d.modes[0] || { res: "", rate: "" };
        return { output: d.name, res: mode.res, rate: mode.rate, scale: d.scale, vrr: d.vrr };
    }
    function ratesFor(d, res: string) { return d ? d.modes.filter(m => m.res === res).map(m => m.rate) : []; }
    function displayChanged(): bool {
        const d = displayMonitor();
        if (!d || !d.current) return !!d;
        const x = displayDraft;
        return x.res !== d.current.res || x.rate !== d.current.rate || x.scale !== d.scale || x.vrr !== d.vrr;
    }
    function modeText(res: string, rate: string): string { return res.replace("x", " × ") + (rate ? " at " + rate + " Hz" : ""); }
    function refreshDisplays(): void {
        displayError = "";
        displayList.command = root.displayHelper.concat(["list"]);
        displayList.running = true;
    }
    function setDraft(field: string, value): void {
        const d = displayMonitor();
        if (field === "output") {
            for (const m of displays) if (m.name === value) displayDraft = draftFor(m);
            return;
        }
        const next = Object.assign({}, displayDraft);
        next[field] = value;
        if (field === "res") {
            const rates = ratesFor(d, value);
            if (rates.indexOf(next.rate) < 0) next.rate = rates[0] || "";
        }
        displayDraft = next;
    }
    function applyDisplay(): void {
        if (!displayChanged()) { statusText = "nothing to change."; return; }
        const x = displayDraft;
        runDisplay(["apply", x.output, x.res + "@" + x.rate, String(x.scale), x.vrr ? "1" : "0"], "apply");
    }
    function revertDisplay(): void {
        displayCountdown = 0;
        runDisplay(["revert"], "revert");
    }
    function keepDisplay(): void {
        displayCountdown = 0; statusText = "display kept."; refreshDisplays();
    }
    function runDisplay(args, kind: string): void {
        if (displayJob.running) { errorText = "still changing the display."; return; }
        errorText = ""; statusText = kind === "apply" ? "switching the display…" : "switching back…";
        displayJob.kind = kind;
        displayJob.command = root.displayHelper.concat(args);
        displayJob.running = true;
    }
    Timer {
        interval: 1000; repeat: true; running: root.displayCountdown > 0
        onTriggered: { root.displayCountdown -= 1; if (root.displayCountdown <= 0) root.revertDisplay(); }
    }
    Process {
        id: displayList
        stdout: StdioCollector {
            onStreamFinished: {
                try {
                    const j = JSON.parse(this.text);
                    root.displays = (Array.isArray(j) ? j : j.monitors || []).map(m => root.parseMonitor(m)).filter(m => m);
                    const keep = root.displayDraft && root.displays.some(m => m.name === root.displayDraft.output);
                    const pick = keep ? root.displays.find(m => m.name === root.displayDraft.output) : root.displays[0];
                    root.displayDraft = pick ? root.draftFor(pick) : null;
                    root.displayLoaded = true;
                } catch (e) { root.displayError = "couldn't read the display list."; }
            }
        }
        onExited: (code, status) => { if (code !== 0) root.displayError = "couldn't read the display list."; }
    }
    Process {
        id: displayJob
        property string kind: ""
        stderr: StdioCollector { id: displayJobErr }
        onExited: (code, status) => {
            if (displayJob.kind === "apply") {
                if (code === 0) { root.statusText = ""; root.displayCountdown = root.displayConfirmSeconds; root.selected = root.firstSelectable(); }
                else { root.statusText = ""; root.errorText = "that display mode didn't work. nothing changed."; root.refreshDisplays(); }
            } else {
                root.statusText = code === 0 ? "switched back." : "";
                if (code !== 0) root.errorText = "couldn't switch the display back. restart the console if the picture is wrong.";
                root.refreshDisplays();
            }
        }
    }

    // ---- blank and sleep timers -------------------------------------------------
    property var powerDraft: null
    property string powerError: ""
    property bool powerDirty: false
    readonly property var blankOptions: [1, 2, 5, 10, 15, 30, 60, 0]
    readonly property var sleepOptions: [5, 10, 15, 30, 60, 120, 0]
    function minutesText(v: int): string { return v === 0 ? "never" : v < 60 ? v + " min" : (v / 60) + (v === 60 ? " hour" : " hours"); }
    function withValue(options, v) { return options.indexOf(v) >= 0 ? options : options.concat([v]).sort((a, b) => (a || 1e9) - (b || 1e9)); }
    function refreshPower(): void {
        powerError = "";
        powerGet.command = root.powerHelper.concat(["get"]);
        powerGet.running = true;
    }
    function setPowerField(field: string, value: int): void {
        const next = Object.assign({}, powerDraft || { blank: 10, sleep: 30 });
        next[field] = value;
        powerDraft = next; powerDirty = true; powerSave.restart();
    }
    Timer {
        id: powerSave; interval: 600
        onTriggered: {
            if (powerSet.running || !root.powerDraft) return;
            root.powerDirty = false;
            powerSet.command = root.powerHelper.concat(["set", String(root.powerDraft.blank), String(root.powerDraft.sleep)]);
            powerSet.running = true;
        }
    }
    Process {
        id: powerGet
        stdout: StdioCollector {
            onStreamFinished: {
                try {
                    const j = JSON.parse(this.text);
                    const blank = Number(j.blank_minutes ?? j.blank ?? j.blankMinutes), sleep = Number(j.sleep_minutes ?? j.sleep ?? j.sleepMinutes);
                    if (isNaN(blank) || isNaN(sleep)) throw new Error("bad");
                    if (!root.powerDirty) root.powerDraft = { blank: blank, sleep: sleep };
                } catch (e) { root.powerError = "couldn't read the current timers."; }
            }
        }
        onExited: (code, status) => { if (code !== 0) root.powerError = "couldn't read the current timers."; }
    }
    Process {
        id: powerSet
        onExited: (code, status) => {
            if (code === 0) root.statusText = "saved.";
            else { root.statusText = ""; root.errorText = "couldn't save the timers."; }
            if (root.powerDirty) powerSave.restart();
        }
    }

    // ---- root helper units and their status files -----------------------------
    function readJson(view) {
        try { const t = view.text(); return t && t.trim() ? JSON.parse(t) : null; } catch (e) { return null; }
    }
    readonly property var updateStatus: readJson(updateFile)
    readonly property var diagnosticsStatus: readJson(diagnosticsFile)
    readonly property var resetStatus: readJson(resetFile)
    function busyState(s): bool { return !!s && ["checking", "running", "applying", "installing", "downloading", "starting",
                                                  "staging", "updating-system", "verifying", "rolling-back", "rebooting"].indexOf(s.state) >= 0; }
    function failedState(s): bool { return !!s && ["failed", "error"].indexOf(s.state) >= 0; }
    readonly property bool updateAvailable: {
        const u = updateStatus;
        if (!u || busyState(u)) return false;
        const spawn = u.spawn || {}, point = u.point || {}, system = u.system || {};
        return (!!spawn.available && spawn.available !== spawn.current) || (!!point.available && point.available !== point.current)
            || Number(system.pending || 0) > 0;
    }
    // One line for the main menu: what is waiting.
    function updateHeadline(): string {
        const u = updateStatus || {}, spawn = u.spawn || {}, point = u.point || {}, system = u.system || {};
        const parts = [];
        if (spawn.available && spawn.available !== spawn.current) parts.push("spawn");
        if (point.available && point.available !== point.current) parts.push("spawn point");
        if (Number(system.pending || 0) > 0) parts.push("system");
        return parts.join(" · ");
    }
    readonly property var updatePrefs: readJson(updatePrefsFile)
    // The menu's choice, else what the updater last reported (update.conf),
    // else the defaults: download and install on, restart off.
    function autoUpdate(name: string): bool {
        const chosen = updatePrefs || {}, reported = (updateStatus || {}).auto || {};
        const value = typeof chosen[name] === "boolean" ? chosen[name] : reported[name];
        return typeof value === "boolean" ? value : name !== "restart";
    }
    // Developer setting: the Spawn Point branch followed (main or dev).
    function updateBranch(): string {
        const chosen = (updatePrefs || {}).channel || ((updateStatus || {}).point || {}).channel;
        return chosen === "dev" ? "dev" : "main";
    }
    function autoSummary(): string {
        return (autoUpdate("download") ? "the console checks every few hours and downloads what it finds. "
                                       : "the console checks every few hours; updates download when you install them. ")
            + (autoUpdate("install") ? "it installs them by itself on sunday mornings" : "it installs only when you choose install updates")
            + (autoUpdate("restart") ? " and restarts by itself when an update needs it. " : ". ")
            + "if it doesn't start after an update, it rolls back by itself.";
    }
    readonly property bool updateNeedsRestart: !!updateStatus && !!(updateStatus.system || {}).rebootRequired && !busyState(updateStatus)
    // Over Spawn, without opening anything: the console found or finished updates.
    onUpdateAvailableChanged: if (updateAvailable) showToast((autoUpdate("download") ? "updates ready" : "updates available") + " · press guide to install")

    // ---- voice prompts ("Hey Savi", spawn-voice) ----------------------------
    // On while ~/.config/spawn-point/voice-on exists (spawn-voice-switch);
    // spawn-voice.service only starts then. The daemon reports its latest event in voice.json. A console
    // missing the packages or model gets them from spawn-voice-setup.service.
    property bool voiceOn: false
    property string voiceWake: ""  // wake-word id; "" is the default
    readonly property var wakeWords: readJson(wakeWordsFile) || { default: "", wake_words: [] }
    readonly property string voiceWakeId: voiceWake || wakeWords.default
    function voiceSay(): string {
        const w = wakeWords.wake_words.find(x => x.id === voiceWakeId);
        return w ? w.say : "hey savi";
    }
    function setVoiceWake(id: string): void {
        voiceWake = id;
        voiceWakeJob.command = root.voiceHelper.concat(["wake", id]);
        voiceWakeJob.running = true;
    }
    property bool voiceSetupStarted: false
    readonly property var voiceStatus: readJson(voiceFile)
    readonly property var voiceSetup: readJson(voiceSetupFile)
    function voiceDetail(): string {
        const v = voiceStatus || {}, s = voiceSetup || {};
        if (!voiceOn) return "off · the microphone is only used for voice while this is on";
        if (s.state === "working") return s.message || "setting up voice prompts…";
        if (s.state === "failed" && v.code === "setup") return s.message || "voice setup failed. try again.";
        if (v.event === "holding") return "talking to spawn…";
        if (v.event === "listening" || v.event === "released" || v.event === "wake") return "listening for \"" + voiceSay() + "\"";
        if (v.event === "error" && v.code === "mic") return "no microphone. pick one under microphone above.";
        if (v.event === "error" && v.code === "setup") return "setting up voice prompts…";
        if (v.event === "error") return v.message || "voice prompts hit a problem";
        return "starting…";
    }
    function setVoice(on: bool): void {
        voiceOn = on; voiceSetupStarted = false;
        voiceJob.command = root.voiceHelper.concat([on ? "on" : "off"]);
        voiceJob.running = true;
    }
    // Each event the daemon writes carries its time, so every new one lands here.
    onVoiceStatusChanged: {
        const v = voiceStatus || {};
        // Quiet: anything said now would go to Spawn with the player's words.
        if (v.event === "holding") showQuietToast("listening · talk to spawn");
        if (voiceOn && v.event === "error" && v.code === "window") showToast("spawn isn't open · voice prompts need it");
        if (voiceOn && v.event === "error" && v.code === "mic") showToast("voice prompts: no microphone");
        // Packages or model missing: fetch them once per switch-on.
        if (voiceOn && v.event === "error" && v.code === "setup" && !voiceSetupStarted)
            voiceSetupStarted = startUnit("spawn-voice-setup.service", "setting up voice prompts…");
    }
    onVoiceSetupChanged: if (voiceOn && voiceSetupStarted && voiceSetup && voiceSetup.state === "ready") { setVoice(true); speak("voice prompts are ready", "notice"); }

    // ---- speech (tiny-voca, spawn-speak) -------------------------------------
    // Spoken notices and menu reading, each on while its flag exists in
    // ~/.config/spawn-point (spawn-speak-switch); spawn-speak.service runs while
    // either is on and takes one JSON line per utterance on speak.sock. A
    // console missing node or the model gets them from spawn-speak-setup.service.
    property bool speakNotices: false
    property bool speakMenu: false
    property string speakVoice: "M2"
    readonly property bool speechOn: speakNotices || speakMenu
    property bool speechSetupStarted: false
    readonly property var speakStatus: readJson(speakFile)
    readonly property var speechSetup: readJson(speechSetupFile)
    readonly property var speakVoices: ({ M2: "male", F2: "female" })
    // What the screen shows, as it should sound.
    function spoken(text: string): string {
        return String(text).replace(/ · /g, ". ").replace(/[‹›●○…]/g, " ").replace(/↔/g, " or ").replace(/L3 \+ R3/g, "both sticks")
            .replace(/(\d)×/g, "$1 times").replace(/\s+/g, " ").trim();
    }
    function speak(text: string, kind: string): void {
        if (!(kind === "menu" ? speakMenu : speakNotices) || !speakLink.connected) return;
        const line = spoken(text);
        if (!line) return;
        speakLink.write(JSON.stringify({ text: line, kind: kind, voice: speakVoice }) + "\n"); speakLink.flush();
    }
    function setSpeak(kind: string, on: bool): void {
        if (kind === "menu") speakMenu = on; else speakNotices = on;
        speechSetupStarted = false;
        speakJob.command = root.speakHelper.concat([kind, on ? "on" : "off"]);
        speakJob.running = true;
    }
    function setSpeakVoice(voice: string): void {
        speakVoice = voice;
        speakVoiceJob.command = root.speakHelper.concat(["voice", voice]);
        speakVoiceJob.running = true;
    }
    function speechDetail(): string {
        const v = speakStatus || {}, s = speechSetup || {};
        if (!speechOn) return "";
        if (s.state === "working") return s.message || "setting up speech…";
        if (s.state === "failed" && v.code === "setup") return s.message || "speech setup failed. try again.";
        if (v.event === "error" && v.code === "setup") return "setting up speech…";
        if (v.event === "error") return v.message || "speech hit a problem";
        if (!speakLink.connected) return "starting…";
        return "";
    }
    onSpeakStatusChanged: {
        const v = speakStatus || {};
        if (speechOn && v.event === "error" && v.code === "setup" && !speechSetupStarted)
            speechSetupStarted = startUnit("spawn-speak-setup.service", "setting up speech…");
    }
    onSpeechSetupChanged: if (speechOn && speechSetupStarted && speechSetup && speechSetup.state === "ready") { setSpeak("notices", speakNotices); }
    // Menu reading: the focused row, a moment after focus settles, and again
    // when what it says changes (a toggle flipped, a slider moved).
    property string lastSpoken: ""
    function rowSpeech(row): string {
        if (!row || !selectable(row)) return "";
        const armed = !!pending && pending === row.key;
        let value = "";
        if (row.kind === "toggle") value = row.value ? "on" : "off";
        else if (row.kind === "slider") value = row.display || percent(row.value || 0);
        else if (row.kind === "cycle") value = row.display || String(row.value);
        else if (row.kind === "choice") value = row.value ? "selected" : "";
        return [armed ? "press again to confirm" : "", row.label, value, row.detail || ""].filter(x => x).join(", ");
    }
    readonly property string focusSpeech: !speakMenu ? "" : quickOpen ? rowSpeech(quickRows[quickSelected]) : opened ? rowSpeech(rows[selected]) : ""
    onFocusSpeechChanged: menuSpeakTimer.restart()
    onErrorTextChanged: if (errorText) speak(errorText, "menu")
    Timer {
        id: menuSpeakTimer; interval: 140
        onTriggered: if (root.focusSpeech && root.focusSpeech !== root.lastSpoken) { root.lastSpoken = root.focusSpeech; root.speak(root.focusSpeech, "menu"); }
    }
    onUpdateNeedsRestartChanged: if (updateNeedsRestart) showToast("updates installed · press guide to restart")
    function updateSummary(): string {
        const u = updateStatus;
        if (!u) return "not checked yet.";
        const spawn = u.spawn || {}, point = u.point || {}, system = u.system || {};
        const lines = [];
        const version = (part, name) => part.current ? name + "  " + part.current + (part.available && part.available !== part.current ? "  →  " + part.available : "  (latest)") : "";
        if (spawn.current) lines.push(version(spawn, "spawn"));
        if (point.current || point.available) lines.push(version(point, "spawn point" + (point.installed_channel === "dev" ? " (dev)" : "")));
        if (system.pending !== undefined && system.pending !== null) lines.push("system  " + (Number(system.pending) > 0 ? system.pending + " updates waiting" : "up to date"));
        if (busyState(u) && u.message) lines.push(u.message + "…");
        if (updateNeedsRestart) lines.push("restart the console to finish updating.");
        if (failedState(u)) lines.push("the last " + (u.action || "update") + " failed" + (u.error ? ": " + u.error : "."));
        return lines.join("\n") || "not checked yet.";
    }
    function stateText(s): string {
        if (!s || !s.state) return "";
        return ({ checking: "checking…", running: "working…", applying: "installing…", installing: "installing…", downloading: "downloading…",
                  staging: "unpacking…", "updating-system": "installing…", verifying: "verifying…", "rolling-back": "rolling back…", idle: "",
                  starting: "starting…", available: "updates ready", current: "up to date", "up-to-date": "up to date", none: "up to date",
                  done: "done", failed: "failed", error: "failed" })[s.state] ?? s.state;
    }
    function diagnosticsSummary(): string {
        const d = diagnosticsStatus;
        if (!d) return "bundles logs and system details, without passwords or tokens.";
        if (busyState(d)) return "collecting logs…";
        if (failedState(d)) return "couldn't save diagnostics" + (d.error ? ": " + d.error : ".");
        if (!d.path) return "bundles logs and system details, without passwords or tokens.";
        return truthy(d.usb) ? "saved to the usb stick:\n" + d.path : "saved on the console:\n" + d.path + "\nplug in a usb stick and save again to copy it off.";
    }
    function reloadStatus(): void { updateFile.reload(); updatePrefsFile.reload(); diagnosticsFile.reload(); resetFile.reload(); }
    function startUnit(unit: string, status: string): bool {
        if (allowedUnits.indexOf(unit) < 0) return false;
        if (unitJob.running) { errorText = "still working on the last request."; return false; }
        errorText = ""; statusText = status;
        unitJob.unit = unit;
        unitJob.command = root.unitCommand.concat([unit]);
        unitJob.running = true;
        return true;
    }
    Process {
        id: unitJob
        property string unit: ""
        onExited: (code, status) => {
            if (code !== 0) { root.statusText = ""; root.errorText = "that didn't start. try again in a moment."; }
            else if (unitJob.unit.indexOf("spawn-factory-reset@") !== 0) root.statusText = "";
            root.reloadStatus();
        }
    }
    // Files may not exist yet; poll while a status page is open or a job runs.
    Timer {
        interval: 1500; repeat: true
        running: unitJob.running || (root.opened && ["system", "reset", "reset-confirm"].indexOf(root.page) >= 0)
        onTriggered: root.reloadStatus()
    }
    FileView { id: updateFile; path: root.statusDir + "/update.json"; watchChanges: true; printErrors: false; onFileChanged: reload() }
    FileView { id: updatePrefsFile; path: root.updatePrefsPath; watchChanges: true; printErrors: false; onFileChanged: reload() }
    // The updater writes update.json by atomic replace, and the file does not
    // exist until its first check; a file watch alone missed the background
    // check on a real console. Re-reading it is cheap, and an unchanged file
    // changes nothing (no repeated notices).
    Timer { interval: 5000; repeat: true; running: true; onTriggered: updateFile.reload() }
    FileView { id: voiceFile; path: (Quickshell.env("XDG_RUNTIME_DIR") || "/run/user/0") + "/spawn-point/voice.json"; watchChanges: true; printErrors: false; onFileChanged: reload() }
    FileView { id: voiceSetupFile; path: root.statusDir + "/voice-setup.json"; watchChanges: true; printErrors: false; onFileChanged: reload() }
    // Both are replaced atomically (see update.json above).
    Timer { interval: 2000; repeat: true; running: root.voiceOn; onTriggered: { voiceFile.reload(); voiceSetupFile.reload(); } }
    Process {
        id: voiceJob
        onExited: (code, status) => { if (code !== 0 && root.voiceOn) root.errorText = "voice prompts didn't start. try again."; }
    }
    Process {
        id: voiceWakeJob
        onExited: (code, status) => { if (code !== 0) root.errorText = "couldn't change the wake word. try again."; }
    }
    Socket {
        id: speakLink
        path: (Quickshell.env("XDG_RUNTIME_DIR") || "/run/user/0") + "/spawn-point/speak.sock"
        // A fresh daemon has said nothing yet: read the focused row again.
        onConnectedChanged: if (connected) { root.lastSpoken = ""; menuSpeakTimer.restart(); }
    }
    // The daemon starts after the switch and can restart; keep reconnecting while speech is on.
    Timer { interval: 1000; running: root.speechOn && !speakLink.connected; repeat: true; triggeredOnStart: true; onTriggered: speakLink.connected = true }
    FileView { id: speakFile; path: (Quickshell.env("XDG_RUNTIME_DIR") || "/run/user/0") + "/spawn-point/speak.json"; watchChanges: true; printErrors: false; onFileChanged: reload() }
    FileView { id: speechSetupFile; path: root.statusDir + "/speech-setup.json"; watchChanges: true; printErrors: false; onFileChanged: reload() }
    Timer { interval: 2000; repeat: true; running: root.speechOn; onTriggered: { speakFile.reload(); speechSetupFile.reload(); } }
    Process {
        id: speakJob
        onExited: (code, status) => { if (code !== 0 && root.speechOn) root.errorText = "speech didn't start. try again."; }
    }
    Process {
        id: speakVoiceJob
        onExited: (code, status) => { if (code !== 0) root.errorText = "couldn't change the voice. try again."; }
    }
    Process {
        id: speakProbe
        stdout: StdioCollector { onStreamFinished: {
            try { const st = JSON.parse(this.text); root.speakNotices = st.notices === true; root.speakMenu = st.menu === true; root.speakVoice = st.voice === "F2" ? "F2" : "M2"; } catch (e) { }
        } }
        Component.onCompleted: { speakProbe.command = root.speakHelper.concat(["state"]); speakProbe.running = true; }
    }
    FileView { id: wakeWordsFile; path: "/usr/local/share/spawn-kiosk/voice/wake-words.json"; blockLoading: true; printErrors: false }
    Process {
        id: voiceProbe
        stdout: StdioCollector { onStreamFinished: {
            try { const st = JSON.parse(this.text); root.voiceOn = st.on === true; root.voiceWake = st.wake || ""; } catch (e) { }
        } }
        Component.onCompleted: { voiceProbe.command = root.voiceHelper.concat(["state"]); voiceProbe.running = true; }
    }
    FileView { id: diagnosticsFile; path: root.statusDir + "/diagnostics.json"; watchChanges: true; printErrors: false; onFileChanged: reload() }
    FileView { id: resetFile; path: root.statusDir + "/factory-reset.json"; watchChanges: true; printErrors: false; onFileChanged: reload() }
    property bool resetKeepWifi: true

    // ---- rows for the current page ----------------------------------------
    // kind: nav (opens or acts), toggle, slider, choice, cycle (← → picks a
    // value), info, section, danger.
    readonly property var rows: {
        const r = [];
        if (page === "main") {
            r.push({ key: "resume", label: "return to game", kind: "nav" });
            r.push({ key: "home", label: "home", kind: "nav", detail: "spawn's games" });
            if (accountState.browser_open) r.push({ key: "account-cancel", label: "cancel sign-in", kind: "nav", detail: "select button" });
            if (updateNeedsRestart) r.push({ key: "update-restart", label: "restart to finish updating", kind: "danger" });
            else if (updateAvailable) r.push({ key: "update-apply", label: "install updates", kind: "nav", detail: updateHeadline() });
            r.push({ key: "settings", label: "settings", kind: "nav" });
            if (broker.connected) r.push(padModeRow("L3 + R3"));
            r.push({ key: "reboot", label: "restart system", kind: "danger" });
            r.push({ key: "poweroff", label: "shut down system", kind: "danger" });
        } else if (page === "settings") {
            r.push({ key: "wifi", label: "wi-fi", kind: "nav", detail: wifiStatus() });
            r.push({ key: "bluetooth", label: "bluetooth", kind: "nav",
                     detail: !adapter ? "no adapter" : !adapter.enabled ? "off"
                           : btDevices.filter(d => d.connected).length + " connected" });
            r.push({ key: "audio", label: "audio", kind: "nav",
                     detail: sink && sink.audio ? (sink.audio.muted ? "muted" : percent(sink.audio.volume)) + " · " + nodeName(sink) : "no output" });
            const low = batteryList.filter(b => b.percent >= 0).sort((a, b) => a.percent - b.percent)[0];
            r.push({ key: "controller", label: "controller", kind: "nav",
                     detail: (broker.connected ? padModes[padMode] + " mode" : "menu only") + (low ? " · " + low.percent + "%" : "") });
            const mon = displays[0];
            r.push({ key: "display", label: "display", kind: "nav",
                     detail: mon && mon.current ? mon.current.res.replace("x", "×") + " · " + mon.current.rate + " Hz" : "resolution and refresh rate" });
            r.push({ key: "power", label: "sleep and power", kind: "nav",
                     detail: powerDraft ? "screen off " + minutesText(powerDraft.blank) : "screen off and sleep timers" });
            r.push({ key: "updates", label: "updates", kind: "nav",
                     detail: busyState(updateStatus) ? stateText(updateStatus) : updateNeedsRestart ? "restart to finish"
                           : updateAvailable ? "updates ready" : "spawn, spawn point, system" });
            r.push({ key: "system", label: "system", kind: "nav", detail: "diagnostics, reset" });
            r.push({ key: "account", label: "spawn account", kind: "nav", detail: "sign in for spawn" });
            r.push({ key: "about", label: "about this console", kind: "nav" });
        } else if (page === "wifi") {
            r.push({ key: "wifi-power", label: "wi-fi", kind: "toggle", value: Networking.wifiEnabled,
                     detail: !Networking.wifiHardwareEnabled ? "blocked by a hardware switch" : "" });
            if (Networking.wifiEnabled) {
                if (!wifiDevice) r.push({ kind: "info", label: "no wi-fi adapter found" + (wiredDevice ? ". ethernet is connected." : "") });
                else if (wifiNetworks.length === 0) r.push({ kind: "info", label: "scanning for networks…" });
                for (const n of wifiNetworks) {
                    const state = n.state === ConnectionState.Connecting ? "connecting…"
                                : n.connected ? "connected" : n.known ? "saved" : !supportedNet(n) ? "not supported" : "";
                    r.push({ key: "net", net: n, kind: supportedNet(n) || n.known ? "nav" : "info",
                             label: n.name, detail: [signal(n.signalStrength), securedNet(n) ? "locked" : "open", state].filter(s => s).join("  ") });
                }
            }
        } else if (page === "wifi-net" && focusNet) {
            r.push({ kind: "info", label: focusNet.connected ? "connected to this network" : "saved network" });
            r.push({ key: focusNet.connected ? "net-disconnect" : "net-connect", label: focusNet.connected ? "disconnect" : "connect", kind: "nav" });
            r.push({ key: "net-forget", label: "forget this network", kind: "danger" });
        } else if (page === "bluetooth") {
            r.push({ key: "bt-power", label: "bluetooth", kind: "toggle", value: !!adapter && adapter.enabled,
                     detail: !adapter ? "no adapter found" : "" });
            if (adapter && adapter.enabled) {
                r.push({ kind: "info", label: adapter.discovering ? "searching. put your device in pairing mode." : "starting search…" });
                for (const d of btDevices) {
                    const state = d.pairing || d.state === BluetoothDeviceState.Connecting ? "connecting…"
                                : d.connected ? "connected" : d.paired ? "paired" : "new";
                    r.push({ key: "device", device: d, kind: "nav", label: d.name || d.address,
                             detail: state + (d.batteryAvailable ? "  battery " + percent(d.battery) : "") });
                }
            }
        } else if (page === "bt-device" && focusDevice) {
            r.push({ key: focusDevice.connected ? "bt-disconnect" : "bt-connect", label: focusDevice.connected ? "disconnect" : "connect", kind: "nav" });
            r.push({ key: "bt-forget", label: "forget this device", kind: "danger" });
        } else if (page === "audio") {
            r.push({ kind: "section", label: "output" });
            if (sink && sink.audio) {
                r.push({ key: "out-volume", label: "volume", kind: "slider", value: sink.audio.volume });
                r.push({ key: "out-mute", label: "mute", kind: "toggle", value: sink.audio.muted });
            } else r.push({ kind: "info", label: "no output device" });
            for (const n of sinks) r.push({ key: "sink", node: n, label: nodeName(n), kind: "choice", value: sameNode(sink, n) });
            r.push({ kind: "section", label: "microphone" });
            if (source && source.audio) {
                r.push({ key: "in-volume", label: "mic volume", kind: "slider", value: source.audio.volume });
                r.push({ key: "in-mute", label: "mute mic", kind: "toggle", value: source.audio.muted });
            } else r.push({ kind: "info", label: "no microphone" });
            for (const n of sources) r.push({ key: "source", node: n, label: nodeName(n), kind: "choice", value: sameNode(source, n) });
            r.push({ key: "mic-record", label: "record microphone test", kind: "nav", detail: "4 seconds · speak after selecting" });
            r.push({ key: "mic-play", label: "play test through selected output", kind: "nav" });
            r.push({ key: "mic-clear", label: "delete test recording", kind: "nav" });
            r.push({ kind: "section", label: "voice" });
            r.push({ key: "voice", label: "voice prompts", kind: "toggle", value: voiceOn, detail: "say \"" + voiceSay() + "\", then talk" });
            if (wakeWords.wake_words.length)
                r.push({ key: "voice-wake", label: "wake word", kind: "cycle", options: wakeWords.wake_words.map(w => w.id),
                         value: voiceWakeId, display: "\"" + voiceSay() + "\"" });
            r.push({ kind: "info", label: voiceDetail() });
            r.push({ kind: "section", label: "speech" });
            r.push({ key: "speak-notices", label: "spoken notices", kind: "toggle", value: speakNotices, detail: "reads notices out loud" });
            r.push({ key: "speak-menu", label: "read menus aloud", kind: "toggle", value: speakMenu, detail: "says each item as you move" });
            r.push({ key: "speak-voice", label: "speaking voice", kind: "cycle", options: ["M2", "F2"], value: speakVoice, display: speakVoices[speakVoice] });
            if (speechDetail()) r.push({ kind: "info", label: speechDetail() });

        } else if (page === "controller") {
            if (!broker.connected) r.push({ kind: "info", label: "the controller service isn't running. the controller still drives this menu." });
            else {
                r.push(padModeRow(modeChosenAutomatically ? "auto · L3 + R3" : "L3 + R3 switches"));
                if (mouseMode === "-") r.push({ kind: "info", label: "the controller can't act as a mouse on this system (no virtual input device). it still drives this menu, spawn and games." });
                else {
                    r.push({ key: "automode", label: "switch automatically", kind: "toggle", value: autoMode, detail: "for gamepad games" });
                    r.push({ key: "speed", label: "pointer speed", kind: "slider", value: (pointerSpeed - 0.25) / 2.75,
                             display: pointerSpeed.toFixed(2) + "×" });
                    r.push({ key: "keyboard", label: "on-screen keyboard", kind: "nav", detail: "Y in mouse mode" });
                    r.push({ key: "controller-games", label: "game controls", kind: "nav",
                             detail: profileName(activeProfile) + (profileMode === "auto" ? " · auto" : " · pinned") });
                }
                r.push({ key: "rumble", label: "rumble on menu moves", kind: "toggle", value: rumble, detail: "if supported" });
            }
            if (batteryList.length) {
                r.push({ kind: "section", label: "battery" });
                for (const b of batteryList) r.push({ kind: "info", label: b.name + "  " + batteryText(b) });
            }
            r.push({ kind: "section", label: "pointer mode" });
            r.push({ kind: "info", label: "left stick points · right stick scrolls · RT faster · LT finer\nA click (hold to drag) · X right click · B escape · Y keyboard\nd-pad arrow keys · start enter · LB / RB shift-tab / tab · select cancels a sign-in" });
            r.push({ kind: "section", label: "keyboard" });
            r.push({ kind: "info", label: "d-pad / stick move · A type · B delete · X space · Y close · start enter · LB shift · RB symbols" });
            r.push({ kind: "section", label: "native mode" });
            r.push({ kind: "info", label: "spawn reads the controller itself. d-pad / left stick move between buttons · A press · B back or close · Y search · LB / RB a screen up / down · right stick scrolls. in a game, the game has the controller and select opens spawn's own menu. guide opens this menu; hold it for quick settings." });
            for (const fam of ["xbox", "playstation", "switch", "steam", "generic"])
                if (Object.values(padFamilies).indexOf(fam) >= 0) r.push({ kind: "info", label: nativeHelp[fam] });
            r.push({ kind: "section", label: "game mode" });
            r.push({ kind: "info", label: "the controller goes straight to the game. with switch automatically on, game mode starts when a game reads the controller and ends when it stops. tap guide for quick settings; hold guide, or select + start, for this menu." });
        } else if (page === "controller-games") {
            r.push({ kind: "info", label: "now  " + profileName(activeProfile) + (profileMode === "auto" ? ", chosen by game" : ", pinned") });
            r.push({ key: "profile-auto", label: "choose by game", kind: "choice", value: profileMode === "auto", detail: "uses the window title" });
            r.push({ key: "profile-none", label: "no key mapping", kind: "choice", value: profileMode !== "auto" && activeProfile === "none" });
            if (!profilesLoaded) r.push({ kind: "info", label: "loading profiles…" });
            else if (!profiles.length) r.push({ kind: "info", label: "no game profiles installed." });
            for (const p of profiles)
                r.push({ key: "profile", profile: p, label: p.name || p.id, kind: "choice", value: profileMode !== "auto" && isActiveProfile(p),
                         detail: p.match === null || p.match === undefined ? "pinned only" : Array.isArray(p.match) ? p.match.join(", ") : String(p.match) });
            r.push({ kind: "section", label: "editing" });
            r.push({ kind: "info", label: "profiles live in ~/.config/spawn-point/profiles as json. a pinned profile stays until you choose again." });
        } else if (page === "display") {
            const d = displayMonitor();
            if (displayCountdown > 0) {
                r.push({ kind: "info", label: "switching back in " + displayCountdown + " s unless you keep it." });
                r.push({ key: "display-keep", label: "keep this display", kind: "nav" });
                r.push({ key: "display-revert", label: "switch back now", kind: "nav" });
            } else if (displayError) r.push({ kind: "info", label: displayError });
            else if (!displayLoaded) r.push({ kind: "info", label: "reading displays…" });
            else if (!d) r.push({ kind: "info", label: "no display found." });
            else {
                const x = displayDraft;
                if (displays.length > 1)
                    r.push({ key: "display-output", label: "screen", kind: "cycle", field: "output", options: displays.map(m => m.name), value: x.output, display: x.output });
                r.push({ kind: "section", label: d.name + (d.description ? "  " + d.description : "") });
                const resList = d.modes.map(m => m.res).filter((s, i, a) => a.indexOf(s) === i);
                r.push({ key: "display-res", label: "resolution", kind: "cycle", field: "res", options: resList, value: x.res, display: x.res.replace("x", " × ") });
                r.push({ key: "display-rate", label: "refresh rate", kind: "cycle", field: "rate", options: ratesFor(d, x.res), value: x.rate, display: x.rate + " Hz" });
                r.push({ key: "display-scale", label: "scale", kind: "cycle", field: "scale", options: withValue(scaleOptions, x.scale), value: x.scale, display: x.scale + "×" });
                r.push({ key: "display-vrr", label: "variable refresh rate", kind: "toggle", value: x.vrr, detail: "for screens with freesync / g-sync" });
                r.push({ key: "display-apply", label: "apply", kind: "nav", detail: displayChanged() ? "keep it within " + displayConfirmSeconds + " s" : "no changes" });
                if (d.current) r.push({ kind: "info", label: "now  " + modeText(d.current.res, d.current.rate) + " · scale " + d.scale + "× · variable refresh " + (d.vrr ? "on" : "off") });
            }
        } else if (page === "power") {
            if (powerError) r.push({ kind: "info", label: powerError });
            const p = powerDraft;
            if (p) {
                r.push({ key: "power-blank", label: "turn the screen off after", kind: "cycle", field: "blank", options: withValue(blankOptions, p.blank), value: p.blank, display: minutesText(p.blank) });
                r.push({ key: "power-sleep", label: "sleep after", kind: "cycle", field: "sleep", options: withValue(sleepOptions, p.sleep), value: p.sleep, display: minutesText(p.sleep) });
            } else if (!powerError) r.push({ kind: "info", label: "reading timers…" });
            r.push({ kind: "info", label: "times count from the last controller, keyboard or mouse input. any button or the power button wakes the console." });
        } else if (page === "updates") {
            r.push({ kind: "info", label: updateSummary() });
            r.push({ key: "update-check", label: "check for updates", kind: "nav", detail: stateText(updateStatus) });
            if (updateAvailable) r.push({ key: "update-apply", label: "install updates", kind: "nav",
                                          detail: autoUpdate("restart") ? "the console restarts if needed" : "spawn restarts by itself" });
            if (updateNeedsRestart) r.push({ key: "update-restart", label: "restart to finish", kind: "danger" });
            r.push({ kind: "section", label: "automatic updates" });
            r.push({ key: "auto-download", label: "auto download", kind: "toggle", value: autoUpdate("download"),
                     detail: autoUpdate("download") ? "in the background" : "when you install" });
            r.push({ key: "auto-install", label: "auto install", kind: "toggle", value: autoUpdate("install"),
                     detail: autoUpdate("install") ? "sunday mornings" : "only from this menu" });
            r.push({ key: "auto-restart", label: "auto restart", kind: "toggle", value: autoUpdate("restart"),
                     detail: autoUpdate("restart") ? "after installing" : "waits for you" });
            r.push({ kind: "info", label: autoSummary() });
            r.push({ kind: "section", label: "developer" });
            r.push({ key: "update-branch", label: "update branch", kind: "nav", detail: updateBranch() === "dev" ? "dev · test builds" : "main" });
            r.push({ kind: "info", label: updateBranch() === "dev"
                ? "this console follows the dev branch: test builds that can break things. switching back to main offers its release here."
                : "the dev branch gets test builds before they're released. switching offers its latest build here." });
        } else if (page === "system") {
            r.push({ key: "updates", label: "updates", kind: "nav", detail: updateAvailable ? "updates ready" : "" });
            r.push({ kind: "section", label: "diagnostics" });
            r.push({ kind: "info", label: diagnosticsSummary() });
            r.push({ key: "diagnostics", label: "save diagnostics", kind: "nav", detail: busyState(diagnosticsStatus) ? "working…" : "" });
            r.push({ kind: "section", label: "reset" });
            r.push({ key: "reset-console", label: "reset console", kind: "danger", detail: "back to how it was after install" });
        } else if (page === "reset") {
            r.push({ kind: "info", label: "this puts the console back to how it was right after install. settings, saved games on the console and sign-ins made since then are erased." });
            r.push({ key: "reset-keep", label: "keep wi-fi networks", kind: "nav", detail: "recommended" });
            r.push({ key: "reset-full", label: "erase wi-fi networks too", kind: "nav" });
        } else if (page === "reset-confirm") {
            r.push({ kind: "info", label: resetKeepWifi ? "wi-fi networks are kept. everything else since install is erased."
                                                         : "everything since install is erased, wi-fi networks included." });
            if (failedState(resetStatus)) r.push({ kind: "info", label: "the last reset didn't run" + (resetStatus.error ? ": " + resetStatus.error : ".") });
            r.push({ key: "reset-go", label: "erase and restart", kind: "danger" });
            r.push({ key: "reset-cancel", label: "cancel", kind: "nav" });
        } else if (page === "account") {
            r.push({ kind: "info", label: accountState.browser_open ? "finish signing in below. spawn opens again when you return." : "keep your games and continue across devices. your account stays in spawn." });
            r.push({ key: accountState.browser_open ? "account-resume" : "account-signin", label: accountState.browser_open ? "continue sign-in" : "sign in to spawn", kind: "nav", detail: accountState.browser_open ? "return to the sign-in window" : "choose google or another method in spawn" });
            if (accountState.browser_open) r.push({ key: "account-cancel", label: "cancel sign-in", kind: "nav" });
            r.push({ key: "account-help", label: "having trouble signing in?", kind: "nav" });
            r.push({ key: "account-signout", label: "sign out of spawn", kind: "danger", detail: "also forgets browser sign-in on this console" });
        } else if (page === "account-help") {
            r.push({ kind: "info", label: "choose google in spawn, finish in the secure browser, then return to your game. your password is entered only on google’s page." });
            r.push({ key: "account-check", label: "check return to spawn", kind: "nav" });
            r.push({ key: "account-signin", label: "try signing in again", kind: "nav" });
            r.push({ key: "account-forget", label: "forget browser sign-in", kind: "danger", detail: "clears the sign-in browser. your spawn games stay here." });
        } else if (page === "about") {
            r.push({ kind: "info", label: "name  " + hostnameFile.text().trim() });
            r.push({ kind: "info", label: "network  " + (connectedNet ? connectedNet.name : wiredDevice ? "ethernet" : "offline") + (addresses ? "  " + addresses : "") });
            const version = (spawnDesktop.text().match(/^X-AppImage-Version=(.*)$/m) || [null, "unknown"])[1];
            r.push({ kind: "info", label: "spawn  " + version });
            const release = (() => { try { return JSON.parse(pointRelease.text()).version; } catch (e) { return ""; } })();
            r.push({ kind: "info", label: "spawn point " + (release ? release + ", " : "") + "powered by omarchy" });
        }
        return r;
    }
    function selectable(row): bool { return !!row && row.kind !== "info" && row.kind !== "section"; }
    function firstSelectableIn(l): int {
        for (let i = 0; i < l.length; i++) if (selectable(l[i])) return i;
        return 0;
    }
    function firstSelectable(): int { return firstSelectableIn(rows); }
    function move(step: int): void {
        let i = selected;
        for (let tries = 0; tries < rows.length; tries++) {
            i = (i + step + rows.length) % rows.length;
            if (selectable(rows[i])) { selected = i; return; }
        }
    }
    // Danger rows act on the second accept; any movement disarms them.
    function confirmed(key: string): bool {
        if (pending === key) { pending = ""; return true; }
        pending = key; return false;
    }

    function activate(row): void {
        if (!selectable(row)) return;
        errorText = "";
        if (row.kind === "cycle") { cycle(row, 1); return; }
        switch (row.key) {
        case "resume": opened = false; return;
        case "home": opened = false; openHome(); return;
        case "settings": case "wifi": case "bluetooth": case "audio": case "account": case "about": case "controller":
        case "display": case "power": case "updates": case "system": case "controller-games":
            push(row.key); return;
        case "automode": autoMode = !autoMode; brokerSend("automode " + (autoMode ? "1" : "0")); return;
        case "rumble": rumble = !rumble; brokerSend("rumble " + (rumble ? "1" : "0")); return;
        case "profile-auto": profileMode = "auto"; brokerSend("profile auto"); return;
        case "profile-none": profileMode = "pinned"; activeProfile = "none"; brokerSend("profile none"); return;
        case "profile": profileMode = "pinned"; activeProfile = row.profile.id; brokerSend("profile " + row.profile.id); return;
        case "speed": adjust(row, 1); return;
        case "keyboard": opened = false; setKeyboard(true); return;
        case "reboot": case "poweroff":
            if (!confirmed(row.key)) return;
            power.command = root.powerCommand.concat([row.key]); power.running = true; return;
        case "update-restart":
            if (!confirmed(row.key)) return;
            power.command = root.powerCommand.concat(["reboot"]); power.running = true; return;
        case "display-vrr": setDraft("vrr", !displayDraft.vrr); return;
        case "display-apply": applyDisplay(); return;
        case "display-keep": keepDisplay(); return;
        case "display-revert": revertDisplay(); return;
        case "update-check": startUnit("spawn-update-check.service", "checking for updates…"); return;
        case "update-branch": {
            if (!confirmed("update-branch")) return;
            const next = updateBranch() === "dev" ? "main" : "dev";
            startUnit("spawn-update-set@channel-" + next + ".service", "switching to " + next + ". checking for updates…");
            return;
        }
        case "auto-download": case "auto-install": case "auto-restart": {
            const name = row.key.slice(5);
            startUnit("spawn-update-set@" + name + "-" + (autoUpdate(name) ? "off" : "on") + ".service", "saving…");
            return;
        }
        case "update-apply":
            if (!confirmed("update-apply")) return;
            startUnit("spawn-update-apply.service", autoUpdate("restart") ? "installing updates. the console restarts by itself if an update needs it."
                                                                         : "installing updates. spawn restarts by itself; the menu says when the console needs a restart."); return;
        case "diagnostics": startUnit("spawn-diagnostics.service", "saving diagnostics…"); return;
        case "reset-console": if (confirmed("reset-console")) push("reset"); return;
        case "reset-keep": case "reset-full": resetKeepWifi = row.key === "reset-keep"; push("reset-confirm"); return;
        case "reset-cancel": pop(); pop(); return;
        case "reset-go":
            if (!confirmed("reset-go")) return;
            startUnit("spawn-factory-reset@" + (resetKeepWifi ? "keep-wifi" : "full") + ".service", "resetting. the console restarts by itself…"); return;
        case "wifi-power": Networking.wifiEnabled = !Networking.wifiEnabled; return;
        case "net": {
            const n = row.net;
            if (n.connected || n.known) { focusNet = n; push("wifi-net"); }
            else if (!supportedNet(n)) return;
            else if (securedNet(n)) { focusNet = n; password = ""; showPassword = false; oskRow = 1; oskCol = 0; oskLayer = "lower"; push("password"); }
            else join(n, "");
            return;
        }
        case "net-connect": join(focusNet, ""); pop(); return;
        case "net-disconnect": focusNet.disconnect(); pop(); return;
        case "net-forget": if (confirmed("net-forget")) { focusNet.forget(); pop(); } return;
        case "bt-power": if (adapter) adapter.enabled = !adapter.enabled; return;
        case "device": {
            const d = row.device;
            if (d.paired || d.trusted) { focusDevice = d; push("bt-device"); }
            else { pairTarget = d; statusText = "pairing with " + (d.name || d.address) + "…"; d.pair(); }
            return;
        }
        case "bt-connect": focusDevice.connect(); pop(); return;
        case "bt-disconnect": focusDevice.disconnect(); pop(); return;
        case "bt-forget": if (confirmed("bt-forget")) { focusDevice.forget(); pop(); } return;
        case "out-mute": sink.audio.muted = !sink.audio.muted; return;
        case "in-mute": source.audio.muted = !source.audio.muted; return;
        case "sink": Pipewire.preferredDefaultAudioSink = row.node; return;
        case "source": Pipewire.preferredDefaultAudioSource = row.node; return;
        case "out-volume": case "in-volume": adjust(row, 1); return;
        case "voice": setVoice(!voiceOn); return;
        case "speak-notices": setSpeak("notices", !speakNotices); return;
        case "speak-menu": setSpeak("menu", !speakMenu); return;
        case "mic-record": case "mic-play": case "mic-clear":
            if (micTest.running) return;
            statusText = row.key === "mic-record" ? "recording for four seconds. speak now…" : row.key === "mic-play" ? "playing through your selected output…" : "deleting sample…";
            micTest.command = root.microphoneHelper.concat([row.key === "mic-record" ? "record" : row.key === "mic-play" ? "play" : "clear"]);
            micTest.running = true; return;

        case "account-signin": accountAction("sign-in"); return;
        case "account-resume": accountAction("resume"); return;
        case "account-cancel": accountAction("cancel"); return;
        case "account-help": refreshAccount(); push("account-help"); return;
        case "account-check": accountAction("help"); return;
        case "account-signout":
            if (!confirmed("account-signout")) return;
            accountAction("sign-out"); return;
        case "account-forget":
            if (!confirmed("account-forget")) return;
            accountAction("forget"); statusText = "browser sign-in forgotten. spawn keeps your games."; return;
        }
    }
    // Pointer, native or game: L3 + R3 cycles them in the same order.
    function padModeRow(detail: string): var {
        return { key: "pad-mode", label: "controller", kind: "cycle", detail: detail,
                 options: mouseMode === "-" ? ["native", "game"] : ["mouse", "native", "game"],
                 value: padMode, display: padModes[padMode] };
    }
    function cycle(row, dir: int): void {
        const opts = row.options || [];
        if (!opts.length) return;
        const i = opts.indexOf(row.value);
        const next = opts[i < 0 ? 0 : (i + dir + opts.length) % opts.length];
        if (row.key === "pad-mode") { brokerSend("mode " + next); return; }
        if (row.key === "voice-wake") setVoiceWake(next);
        else if (row.key === "speak-voice") setSpeakVoice(next);
        else if (row.key.indexOf("power-") === 0) setPowerField(row.field, next);
        else setDraft(row.field, next);
    }
    function adjust(row, dir: int): void {
        if (!row) return;
        const node = row.key === "out-volume" || row.key === "q-volume" ? sink : row.key === "in-volume" ? source : null;
        if (node && node.audio) {
            setVolume(node, Math.max(0, Math.min(1, Math.round((node.audio.volume + dir * 0.05) * 20) / 20)), dir > 0);
        } else if (row.key === "speed") {
            brokerSend("speed " + Math.max(0.25, Math.min(3, pointerSpeed + dir * 0.25)).toFixed(2));
        } else if (row.kind === "cycle") cycle(row, dir);
        else if (row.kind === "toggle" && ((dir > 0) !== row.value)) activate(row);
    }

    // ---- quick panel (hold Guide) -------------------------------------------------
    readonly property var quickRows: {
        const r = [];
        if (sink && sink.audio) r.push({ key: "q-volume", label: "volume", kind: "slider", value: sink.audio.muted ? 0 : sink.audio.volume });
        else r.push({ kind: "info", label: "volume  no audio output" });
        r.push({ key: "q-home", label: "home", kind: "nav", detail: "spawn's games" });
        if (updateNeedsRestart) r.push({ key: "q-updates", label: "restart to finish updating", kind: "nav" });
        else if (updateAvailable) r.push({ key: "q-updates", label: "updates ready", kind: "nav", detail: updateHeadline() });
        r.push({ key: "q-wifi", label: "wi-fi", kind: "nav", detail: wifiStatus() });
        if (!batteryList.length) r.push({ kind: "info", label: "controller battery  not reported" });
        for (const b of batteryList) r.push({ kind: "info", label: b.name + "  " + batteryText(b) });
        if (broker.connected) r.push(padModeRow(modeChosenAutomatically ? "auto · L3 + R3" : "L3 + R3"));
        else r.push({ kind: "info", label: "controller  menu only" });
        r.push({ key: "q-menu", label: "open full menu", kind: "nav" });
        return r;
    }
    function setQuick(open: bool): void {
        if (open && opened) { brokerSend("quick 0"); return; }
        if (open && !quickOpen) quickSelected = firstSelectableIn(quickRows);
        quickOpen = open;
    }
    function quickInput(action: string): void {
        if (action === "toggle") { setQuick(!quickOpen); return; }
        if (!quickOpen) return;
        const row = quickRows[quickSelected];
        if (action === "close" || action === "back") setQuick(false);
        else if (action === "up" || action === "down") {
            const step = action === "up" ? -1 : 1;
            let i = quickSelected;
            for (let tries = 0; tries < quickRows.length; tries++) {
                i = (i + step + quickRows.length) % quickRows.length;
                if (selectable(quickRows[i])) { quickSelected = i; return; }
            }
        }
        else if (action === "left" || action === "right") adjust(row, action === "left" ? -1 : 1);
        else if (action === "accept") quickActivate(row);
    }
    function quickActivate(row): void {
        if (!selectable(row)) return;
        if (row.key === "q-wifi") openPage("wifi");
        else if (row.key === "q-updates") openPage("updates");
        else if (row.key === "q-menu") { setQuick(false); if (!opened) toggle(); }
        else if (row.key === "q-home") { setQuick(false); openHome(); }
        else if (row.key === "q-volume") adjust(row, 1);
        else activate(row);
    }

    // ---- gamepad broker link and the on-screen keyboard -----------------------
    function brokerSend(line: string): void {
        if (!broker.connected) return;
        broker.write(line + "\n"); broker.flush();
    }
    function onBrokerLine(line: string): void {
        const space = line.indexOf(" ");
        const verb = space < 0 ? line : line.slice(0, space), arg = space < 0 ? "" : line.slice(space + 1);
        const fields = arg.split("\t");
        if (verb === "state") {
            const mouse = /mouse=(\S+)/.exec(arg), speed = /speed=(\S+)/.exec(arg);
            const rumbleField = /rumble=([01])/.exec(arg), autoField = /automode=([01])/.exec(arg);
            const nativeField = /native=([01])/.exec(arg);
            if (mouse) {
                // Once per session, the first time the broker reports a mode:
                // say how to switch, since the combo is otherwise invisible.
                if (mouseMode === "-" && mouse[1] !== "-" && !modeTipShown) {
                    modeTipShown = true;
                    showToast("tip: click both sticks (L3 + R3) to switch pointer, native and game controls");
                }
                mouseMode = mouse[1];
            }
            if (speed) pointerSpeed = parseFloat(speed[1]);
            if (rumbleField) rumble = rumbleField[1] === "1";
            if (autoField) autoMode = autoField[1] === "1";
            if (nativeField) nativePref = nativeField[1] === "1";
        } else if (verb === "toast") showToast(arg);
        else if (verb === "select") {
            // Controller Select tap: cancels an open sign-in from anywhere.
            if (root.accountState.browser_open === true) { accountAction("cancel"); showToast("sign-in cancelled"); }
        }
        else if (verb === "osk") keyboardAction(arg);
        else if (verb === "quick") quickInput(arg);
        else if (verb === "battery" && fields.length >= 2) {
            const next = Object.assign({}, batteries);
            const pct = parseInt(fields[1]);
            next[fields[0]] = { percent: isNaN(pct) ? -1 : pct, charging: fields[2] === "1", seen: Date.now() };
            batteries = next; clock = Date.now();
        } else if (verb === "padinfo" && fields.length >= 2) {
            const next = Object.assign({}, padFamilies);
            next[fields[0]] = fields[1];
            padFamilies = next;
        } else if (verb === "lowbattery" && fields.length >= 2) {
            showToast(fields[0] + " battery low · " + fields[1] + "%. charge it soon.");
        } else if (verb === "profile") {
            activeProfile = fields[0] || "none";
            profileMode = fields[1] === "pinned" ? "pinned" : "auto";
        } else if (verb === "profiles") {
            try { const list = JSON.parse(arg); profiles = Array.isArray(list) ? list.filter(p => p && p.id) : []; }
            catch (e) { profiles = []; }
            profilesLoaded = true;
        } else if (verb === "gamemode") {
            // gamemode <auto|manual>\t<0|1>: who chose the mode, and 1 for game mode.
            modeChosenAutomatically = fields[0] === "auto";
            if (mouseMode !== "-" && (fields[1] === "0" || fields[1] === "1")) mouseMode = fields[1] === "1" ? "0" : "1";
        }
    }
    Socket {
        id: broker
        path: (Quickshell.env("XDG_RUNTIME_DIR") || "/run/user/0") + "/spawn-point/controller.sock"
        parser: SplitParser { onRead: data => root.onBrokerLine(data) }
        onConnectedChanged: if (connected) {
            root.brokerSend("hello"); root.brokerSend("osk " + (root.keyboardOpen ? "1" : "0"));
            root.brokerSend("quick " + (root.quickOpen ? "1" : "0"));
        }
    }
    // The broker can start after the overlay, or restart; keep reconnecting.
    Timer { interval: 2000; running: !broker.connected; repeat: true; triggeredOnStart: true; onTriggered: broker.connected = true }
    Timer { id: toastTimer; interval: 3200; onTriggered: root.toastText = "" }

    property int kbRow: 1
    property int kbCol: 0
    property string kbLayer: "lower"
    readonly property var kbRows: {
        const letters = ["1234567890", "qwertyuiop", "asdfghjkl", "zxcvbnm"];
        const symbols = ["1234567890", "!@#$%^&*()", "-_=+[]{};:", "'\",.<>/?\\|`~"];
        const chars = (kbLayer === "symbols" ? symbols : letters).map(r => Array.from(kbLayer === "upper" ? r.toUpperCase() : r));
        chars[3] = ["shift"].concat(chars[3]).concat(["delete"]);
        return chars.concat([[kbLayer === "symbols" ? "abc" : "#+=", "left", "space", "right", "enter", "hide"]]);
    }
    function setKeyboard(open: bool): void {
        keyboardOpen = open; imeOpened = false;
        if (open) { kbRow = 1; kbCol = 0; kbLayer = "lower"; }
        brokerSend("osk " + (open ? "1" : "0"));
    }
    // A key from the on-screen keyboard: into the focused field through the
    // input method when it's ready, otherwise as a key on the broker's virtual keyboard.
    readonly property var imeKeys: ["backspace", "enter", "space", "tab", "esc", "left", "right", "up", "down"]
    function sendKey(key: string): void {
        if (imeLink.connected && imeReady && (imeKeys.indexOf(key) >= 0 || Array.from(key).length === 1)) {
            imeLink.write("ime " + (imeKeys.indexOf(key) >= 0 ? "key " : "commit ") + key + "\n"); imeLink.flush();
        } else brokerSend("key " + key);
    }
    function onImeLine(line: string): void {
        const parts = line.split(" ");
        if (parts[0] !== "ime") return;
        if (parts[1] === "ready") imeReady = parts[2] === "1";
        else if (parts[1] === "show") {
            // The menu holds keyboard focus, so a field can't really be focused under it.
            if (opened) return;
            if (!keyboardOpen) { setKeyboard(true); imeOpened = true; }
            const digits = ["number", "digits", "phone", "pin"].indexOf(parts[2]) >= 0;
            kbLayer = digits ? "symbols" : "lower";
            kbRow = digits ? 0 : 1; kbCol = 0;
        } else if (parts[1] === "hide") {
            // A keyboard opened by hand (Y) stays open.
            if (imeOpened && keyboardOpen) setKeyboard(false);
            imeOpened = false;
        }
    }
    Socket {
        id: imeLink
        path: (Quickshell.env("XDG_RUNTIME_DIR") || "/run/user/0") + "/spawn-point/ime.sock"
        parser: SplitParser { onRead: data => root.onImeLine(data) }
        onConnectedChanged: {
            if (connected) { write("ime hello\n"); flush(); }
            else root.imeReady = false;
        }
    }
    Timer { interval: 2000; running: !imeLink.connected; repeat: true; triggeredOnStart: true; onTriggered: imeLink.connected = true }
    function kbMove(dr: int, dc: int): void {
        kbRow = (kbRow + dr + kbRows.length) % kbRows.length;
        const width = kbRows[kbRow].length;
        kbCol = dr !== 0 ? Math.min(kbCol, width - 1) : (kbCol + dc + width) % width;
    }
    function kbPress(key: string): void {
        if (key === "shift") kbLayer = kbLayer === "upper" ? "lower" : "upper";
        else if (key === "#+=") kbLayer = "symbols";
        else if (key === "abc") kbLayer = "lower";
        else if (key === "hide") setKeyboard(false);
        else {
            sendKey(key === "delete" ? "backspace" : key);
            // One capital, like a phone keyboard; shift again for the next.
            if (kbLayer === "upper" && key.length === 1) kbLayer = "lower";
        }
    }
    function keyboardAction(action: string): void {
        if (action === "toggle") { setKeyboard(!keyboardOpen); return; }
        if (!keyboardOpen) return;
        if (action === "close") setKeyboard(false);
        else if (action === "up") kbMove(-1, 0);
        else if (action === "down") kbMove(1, 0);
        else if (action === "left") kbMove(0, -1);
        else if (action === "right") kbMove(0, 1);
        else if (action === "press") kbPress(kbRows[kbRow][kbCol]);
        else if (action === "backspace") sendKey("backspace");
        else if (action === "space") sendKey("space");
        else if (action === "enter") sendKey("enter");
        else if (action === "shift") kbPress("shift");
        else if (action === "symbols") kbPress(kbLayer === "symbols" ? "abc" : "#+=");
    }
    function join(net, psk: string): void {
        joinTarget = net;
        statusText = "joining " + net.name + "…";
        if (psk) net.connectWithPsk(psk); else net.connect();
    }
    Connections {
        target: root.joinTarget
        function onConnectedChanged() {
            if (root.joinTarget && root.joinTarget.connected) { root.statusText = "connected to " + root.joinTarget.name; root.joinTarget = null; }
        }
        function onConnectionFailed(reason) {
            root.statusText = "";
            root.errorText = "couldn't join " + root.joinTarget.name + (reason === ConnectionFailReason.NoSecrets || reason === ConnectionFailReason.WifiAuthTimeout ? ". check the password." : ".");
            root.joinTarget = null;
        }
    }
    // A newly paired device is trusted (so it reconnects on its own) and connected.
    Connections {
        target: root.pairTarget
        function onPairedChanged() {
            const d = root.pairTarget;
            if (!d || !d.paired) return;
            d.trusted = true; d.connect();
            root.statusText = "paired with " + (d.name || d.address); root.pairTarget = null;
        }
        function onPairingChanged() {
            const d = root.pairTarget;
            if (d && !d.pairing && !d.paired) { root.statusText = ""; root.errorText = "pairing failed. try again in pairing mode."; root.pairTarget = null; }
        }
    }

    // ---- on-screen keyboard for Wi-Fi passwords ---------------------------
    readonly property var oskRows: {
        const letters = ["1234567890", "qwertyuiop", "asdfghjkl", "zxcvbnm"];
        const symbols = ["1234567890", "!@#$%^&*()", "-_=+[]{};:", "'\",.<>/?\\|`~"];
        const base = oskLayer === "symbols" ? symbols : letters;
        const chars = base.map(s => Array.from(oskLayer === "upper" ? s.toUpperCase() : s));
        return chars.concat([["shift", oskLayer === "symbols" ? "abc" : "#+=", "space", "delete", showPassword ? "hide" : "show", "join"]]);
    }
    function oskMove(dr: int, dc: int): void {
        oskRow = (oskRow + dr + oskRows.length) % oskRows.length;
        const width = oskRows[oskRow].length;
        oskCol = dr !== 0 ? Math.min(oskCol, width - 1) : (oskCol + dc + width) % width;
    }
    function oskPress(key: string): void {
        errorText = "";
        if (key === "shift") oskLayer = oskLayer === "upper" ? "lower" : "upper";
        else if (key === "#+=") oskLayer = "symbols";
        else if (key === "abc") oskLayer = "lower";
        else if (key === "space") typeText(" ");
        else if (key === "delete") password = password.slice(0, -1);
        else if (key === "show" || key === "hide") showPassword = !showPassword;
        else if (key === "join") submitPassword();
        else typeText(key);
    }
    function typeText(text: string): void { if (password.length < 64) password += text; }
    function submitPassword(): void {
        if (!(password.length >= 8 && password.length <= 63) && !/^[0-9A-Fa-f]{64}$/.test(password)) {
            errorText = "wi-fi passwords are 8 to 63 characters."; return;
        }
        const net = focusNet, psk = password;
        password = ""; pop();
        join(net, psk);
    }

    function input(key: string): void {
        if (!opened) return;
        if (page === "password") {
            if (key === "back") { password = ""; pop(); }
            else if (key === "up") oskMove(-1, 0);
            else if (key === "down") oskMove(1, 0);
            else if (key === "left") oskMove(0, -1);
            else if (key === "right") oskMove(0, 1);
            else if (key === "accept") oskPress(oskRows[oskRow][oskCol]);
            return;
        }
        // While a new display mode waits for confirmation, back means "switch back".
        if (key === "back" && page === "display" && displayCountdown > 0) { revertDisplay(); return; }
        if (key === "back") { if (pending) pending = ""; else pop(); }
        else if (key === "up") { pending = ""; move(-1); }
        else if (key === "down") { pending = ""; move(1); }
        else if (key === "left" || key === "right") { pending = ""; adjust(rows[selected], key === "left" ? -1 : 1); }
        else if (key === "accept") activate(rows[selected]);
    }
    // ---- native home (dev branch) --------------------------------------------
    // Spawn's games drawn by the console itself: the shelves of spawn.co's own
    // home page, top and new, read through Spawn (spawn-pad/data.js answers on
    // spawn-data.sock with Spawn's session; nothing here signs in or keeps
    // tokens). Picking a game shows its page in Spawn, which runs it. Every
    // failure falls back to Spawn's own website: B closes the home screen.
    readonly property bool homeAtStart: true
    property bool homeOpen: homeAtStart
    property string homeTab: "home"
    readonly property var homeTabs: ["home", "top", "new"]
    property var homeRows: []          // [{ label, cards: [card] }]
    property int homeRow: 0            // -1: the tab bar
    property var homeCols: []
    property string homeState: "waiting"   // waiting | loading | ready | error
    property string homeError: ""
    property var livePlayers: ({})
    property var dataWaiting: ({})
    property int dataSeq: 0
    readonly property var homeLinks: [
        { link: true, name: "library", href: "/library", note: "games you liked and played" },
        { link: true, name: "search", href: "/?search=1", note: "find a game or a maker" },
        { link: true, name: "make a game", href: "/create", note: "spawn's maker" },
        { link: true, name: "the website", href: "", note: "spawn as it is, with native controls" }
    ]
    readonly property var homeCard: {
        const row = homeRows[homeRow];
        return row ? row.cards[Math.min(homeCols[homeRow] || 0, row.cards.length - 1)] || null : null;
    }
    function gameCard(game): var {
        if (!game || typeof game !== "object") return null;
        const g = game.games || {}, maker = game.profiles || {}, copy = game.box_copy || {};
        if (!g.name || !g.adventure_name || !maker.username) return null;
        return { appId: String(game.app_id || ""), name: String(g.name), maker: String(maker.username),
                 art: String(game.custom_thumbnail_url || game.og_image_url || ""),
                 href: "/@" + encodeURIComponent(maker.username) + "/" + encodeURIComponent(g.adventure_name),
                 headline: String(copy.headline || ""), blurb: String(copy.blurb || g.description || ""),
                 genres: (Array.isArray(game.genre_tags) ? game.genre_tags : []).slice(0, 3).map(String),
                 plays: Number(game.play_count) || 0, likes: Number(game.like_count) || 0 };
    }
    function cardsOf(list): var { return (Array.isArray(list) ? list : []).map(c => gameCard(c && c.game)).filter(c => c); }
    function dataGet(path: string, done): void {
        if (!spawnData.connected) { done(0, null); return; }
        const id = "q" + (++dataSeq);
        const waiting = Object.assign({}, dataWaiting); waiting[id] = done; dataWaiting = waiting;
        spawnData.write("get " + id + " " + path + "\n"); spawnData.flush();
    }
    function onDataLine(line: string): void {
        const first = line.indexOf(" "), second = line.indexOf(" ", first + 1);
        const id = line.slice(0, first), done = dataWaiting[id];
        if (!done) return;
        const waiting = Object.assign({}, dataWaiting); delete waiting[id]; dataWaiting = waiting;
        if (second < 0) { done(line.slice(first + 1) === "ok" ? 200 : 0, null); return; }
        let body = null;
        try { body = JSON.parse(line.slice(second + 1)); } catch (e) { }
        done(parseInt(line.slice(first + 1, second)) || 0, body);
    }
    function loadHome(): void {
        if (!spawnData.connected) { homeState = "waiting"; return; }
        homeState = "loading"; homeError = "";
        const tab = homeTab;
        const finish = (rows) => {
            if (tab !== homeTab) return;
            if (tab === "home") rows.push({ label: "more", cards: homeLinks });
            if (rows.length === 0 || (tab !== "home" && rows.every(r => !r.cards.length))) { homeState = "error"; homeError = "spawn didn't send any games."; return; }
            homeRows = rows; homeCols = rows.map(() => 0); homeRow = 0; homeState = "ready";
            loadPlayers();
        };
        if (tab === "home") dataGet("/api/discovery/home/rows?surface=desktop", (status, body) => {
            if (status !== 200 || !body || !Array.isArray(body.rows)) { homeState = "error"; homeError = "couldn't reach spawn's games."; return; }
            finish(body.rows.map(r => ({ label: String(r.label || ""), cards: cardsOf(r.cards) })).filter(r => r.cards.length));
        });
        else dataGet("/api/discovery/tab?filter=" + tab + "&offset=0&surface=desktop", (status, body) => {
            const cards = status === 200 && body && body.view ? cardsOf(body.view.cards) : null;
            if (!cards) { homeState = "error"; homeError = "couldn't reach spawn's games."; return; }
            const rows = [];
            for (let i = 0; i < cards.length; i += 8) rows.push({ label: i === 0 ? String(body.view.headerMeta || tab) : "", cards: cards.slice(i, i + 8) });
            finish(rows);
        });
    }
    function loadPlayers(): void {
        const ids = [];
        for (const row of homeRows) for (const c of row.cards) if (c.appId && ids.indexOf(c.appId) < 0 && ids.length < 60) ids.push(c.appId);
        if (!ids.length) return;
        dataGet("/api/games/live?ids=" + ids.join(","), (status, body) => {
            if (status === 200 && body && body.counts && typeof body.counts === "object") livePlayers = body.counts;
        });
    }
    function openHome(): void {
        homeOpen = true;
        if (homeState !== "ready") loadHome();
    }
    function homeGo(card): void {
        if (!card) return;
        if (card.link && !card.href) { homeOpen = false; return; }
        if (!spawnData.connected) { homeError = "spawn isn't running yet."; return; }
        const id = "o" + (++dataSeq), path = card.href;
        const waiting = Object.assign({}, dataWaiting);
        waiting[id] = (status) => { if (status !== 200) { homeOpen = true; homeError = "couldn't open " + card.name + "."; } };
        dataWaiting = waiting;
        spawnData.write("open " + id + " " + path + "\n"); spawnData.flush();
        homeOpen = false;
    }
    function homeInput(key: string): void {
        homeError = homeState === "error" ? homeError : "";
        if (key === "back") { homeOpen = false; return; }
        if (homeRow < 0) {
            const i = homeTabs.indexOf(homeTab);
            if (key === "left" || key === "right") {
                const next = homeTabs[(i + (key === "left" ? -1 : 1) + homeTabs.length) % homeTabs.length];
                if (next !== homeTab) { homeTab = next; homeRows = []; loadHome(); }
            } else if (key === "down" || key === "accept") { if (homeRows.length) homeRow = 0; }
            return;
        }
        if (homeState !== "ready") { if (key === "up") homeRow = -1; else if (key === "accept") loadHome(); return; }
        const row = homeRows[homeRow];
        if (key === "up") homeRow = homeRow - 1;
        else if (key === "down") homeRow = Math.min(homeRows.length - 1, homeRow + 1);
        else if (key === "left" || key === "right") {
            const cols = homeCols.slice();
            cols[homeRow] = Math.max(0, Math.min(row.cards.length - 1, (cols[homeRow] || 0) + (key === "left" ? -1 : 1)));
            homeCols = cols;
        } else if (key === "accept") homeGo(homeCard);
    }
    Socket {
        id: spawnData
        path: (Quickshell.env("XDG_RUNTIME_DIR") || "/run/user/0") + "/spawn-point/spawn-data.sock"
        parser: SplitParser { onRead: data => root.onDataLine(data) }
        onConnectedChanged: {
            if (connected && root.homeState !== "ready") root.loadHome();
            if (!connected) { for (const id in root.dataWaiting) root.dataWaiting[id](0, null); root.dataWaiting = {}; }
        }
    }
    // Spawn starts after the shell, and restarts with each update: keep reconnecting.
    Timer { interval: 2000; running: !spawnData.connected; repeat: true; triggeredOnStart: true; onTriggered: spawnData.connected = true }

    IpcHandler {
        target: "console"
        // Both report whether the menu is open afterwards, so the gamepad
        // broker knows when to grab and release controllers.
        // The native home screen holds the controller like the menu does.
        function toggle(): bool { root.toggle(); return root.opened || root.homeOpen; }
        function input(key: string): bool { if (root.opened) root.input(key); else if (root.homeOpen) root.homeInput(key); return root.opened || root.homeOpen; }
        function open(): bool { if (!root.opened) root.toggle(); return root.opened; }
        function close(): bool { if (root.opened) root.toggle(); return root.opened; }
        function isOpen(): bool { return root.opened || root.homeOpen; }
        function home(): bool { root.opened = false; root.openHome(); return root.homeOpen; }
        function isHomeOpen(): bool { return root.homeOpen; }
        function homeDump(): string { return root.homeState + "|" + root.homeTab + "|" + root.homeRow + "|" + (root.homeCard ? root.homeCard.name : "") + "|"
                                           + root.homeRows.map(r => r.label + ":" + r.cards.map(c => c.name).join(",")).join(";") + "|" + root.homeError; }
        function page(): string { return root.page; }
        // Opens main > settings > name; false for an unknown page.
        function openPage(name: string): bool { return root.openPage(name); }
        function notify(text: string): void { root.showToast(text); }
        function isQuickOpen(): bool { return root.quickOpen; }
    }
    Process {
        id: power
        stderr: StdioCollector { onStreamFinished: root.errorText = this.text }
        onExited: (code, status) => {
            if (code !== 0) { root.pending = ""; root.errorText = "Power request failed. Try again."; }
        }
    }
    Process {
        id: micTest
        stdout: StdioCollector { onStreamFinished: {
            try {
                const result = JSON.parse(this.text);
                root.statusText = result.status === "recorded" ? (result.signal_detected ? "microphone signal detected. select play test to listen." : "no microphone signal detected. check input selection, mute and headset.") : result.status === "played" ? "test played. did you hear it on the selected headset?" : result.status === "cleared" ? "test recording deleted." : "microphone test failed. check the selected input.";
            } catch (e) { root.statusText = "microphone test failed."; }
        } }
    }
    Timer {
        interval: 1500; repeat: true
        running: (root.opened && (root.page === "account" || root.page === "account-help")) || root.accountState.phase === "browser" || root.accountState.phase === "choose-provider"
        onTriggered: root.refreshAccount()
    }
    FileView {
        path: (Quickshell.env("XDG_RUNTIME_DIR") || "/run/user/0") + "/spawn-point/account.json"
        watchChanges: true; printErrors: false
        onFileChanged: { reload(); root.refreshAccount(); }
    }
    Process {
        id: accountPoll
        command: root.accountHelper.concat(["status"])
        stdout: StdioCollector { onStreamFinished: {
            try { root.accountState = JSON.parse(this.text); } catch (e) {}
        } }
    }
    Process {
        id: accountJob
        stdout: StdioCollector { onStreamFinished: {
            try { root.accountState = JSON.parse(this.text); } catch (e) {}
        } }
        onExited: (code, status) => {
            if (code !== 0) { root.errorText = "couldn’t open sign-in. check your connection and try again."; root.opened = true; }
            root.refreshAccount();
        }
    }
    Process {
        id: ipLookup
        command: ["/usr/bin/ip", "-4", "-brief", "address", "show", "scope", "global"]
        stdout: StdioCollector {
            // Real interfaces only; container and VM bridges are noise here.
            onStreamFinished: root.addresses = this.text.split("\n").map(l => l.trim().split(/\s+/))
                .filter(f => f[0] && !/^(lo|docker|br-|virbr|veth)/.test(f[0]))
                .map(f => (f[2] || "").split("/")[0]).filter(a => a).join(", ")
        }
    }
    FileView { id: hostnameFile; path: "/etc/hostname"; blockLoading: true }
    FileView { id: spawnDesktop; path: "/opt/spawn/spawn-desktop.desktop"; blockLoading: true }
    FileView { id: pointRelease; path: "/usr/local/share/spawn-kiosk/ota/release.json"; blockLoading: true; printErrors: false }

    readonly property var titles: ({
        "account-help": ["sign-in help", "a clear way back to spawn."],
        main: ["console menu", "take a break. we’ll be right here."],
        settings: ["settings", "wi-fi, sound, controllers, display and your account."],
        wifi: ["wi-fi", "choose a network to join."],
        "wifi-net": [focusNet ? focusNet.name : "network", "manage this network."],
        password: [focusNet ? focusNet.name : "password", "enter the wi-fi password."],
        bluetooth: ["bluetooth", "controllers, headsets and speakers."],
        "bt-device": [focusDevice ? (focusDevice.name || focusDevice.address) : "device", "manage this device."],
        audio: ["audio", "left / right changes volume."],
        account: ["spawn account", "sign in so spawn knows who you are."],
        about: ["about", "this console."],
        controller: ["controller", "use it as a mouse for spawn, or hand it to the game."],
        "controller-games": ["game controls", "key maps for games that only read the keyboard."],
        display: displayCountdown > 0 ? ["keep this display?", "if the picture is wrong, wait and it switches back."]
                                      : ["display", "left / right picks a value, then apply."],
        power: ["sleep and power", "left / right changes a timer. it saves by itself."],
        updates: ["updates", "spawn, spawn point and system updates."],
        system: ["system", "diagnostics and reset."],
        reset: ["reset console", "choose what to keep."],
        "reset-confirm": ["reset console", "last step. this can't be undone."]
    })
    readonly property var pendingTitles: ({
        reboot: "ready to restart?", poweroff: "ready to shut down?", "reset-console": "reset this console?",
        "reset-go": "erase and restart?", "update-apply": "install updates now?", "update-restart": "restart to finish updating?",
        "update-branch": "switch update branch?"
    })

    // One row of a menu list. The quick panel's ListView sets quick: true.
    property Component menuRow: Rectangle {
        id: row
        required property int index
        required property var modelData
        readonly property bool inQuick: !!ListView.view && ListView.view.quick === true
        readonly property bool current: (inQuick ? root.quickSelected : root.selected) === index && root.selectable(modelData)
        readonly property bool armed: !inQuick && !!root.pending && root.pending === modelData.key
        readonly property bool plain: modelData.kind === "info" || modelData.kind === "section"
        width: ListView.view ? ListView.view.width : 0
        implicitHeight: modelData.kind === "section" ? 30 : plain ? Math.max(inQuick ? 34 : 40, infoText.implicitHeight + 16) : inQuick ? 50 : 58
        radius: 5
        border.width: plain ? 0 : 1
        border.color: current ? "#1d96a0" : "#252526"
        color: plain ? "transparent" : current ? "#183134" : "#131314"
        Behavior on color { ColorAnimation { duration: 110 } }
        Text {
            id: infoText
            visible: row.plain
            anchors { left: parent.left; right: parent.right; verticalCenter: parent.verticalCenter; leftMargin: 4; rightMargin: 4 }
            text: row.modelData.label
            color: row.modelData.kind === "section" ? "#ffd9a0" : "#a3a3a6"
            font.family: row.modelData.kind === "section" ? pixel.name : reading.name
            font.pixelSize: 15
            wrapMode: Text.Wrap
        }
        Text {
            visible: !row.plain
            anchors { left: parent.left; leftMargin: 20; right: trailing.left; rightMargin: 12; verticalCenter: parent.verticalCenter }
            text: (row.armed ? "confirm · " : "") + row.modelData.label
            color: row.current ? "#ffffff" : row.modelData.kind === "danger" && row.armed ? "#ffaaaa" : "#d4d4d5"
            font.family: pixel.name; font.pixelSize: row.inQuick ? 16 : 18; elide: Text.ElideRight
        }
        Item {
            id: trailing
            visible: !row.plain
            anchors { right: parent.right; rightMargin: 18; verticalCenter: parent.verticalCenter }
            width: Math.min(parent.width * 0.55, trailingRow.implicitWidth); height: parent.height
            RowLayout {
                id: trailingRow
                anchors { right: parent.right; verticalCenter: parent.verticalCenter }
                spacing: 10
                Text {
                    visible: !!row.modelData.detail
                    text: row.modelData.detail || ""
                    color: "#8d8d91"; font.family: reading.name; font.pixelSize: 14
                    elide: Text.ElideLeft; Layout.maximumWidth: row.width * 0.5
                }
                // Slider: a bar and its percentage.
                Rectangle {
                    visible: row.modelData.kind === "slider"
                    implicitWidth: row.inQuick ? 120 : 150; implicitHeight: 8; radius: 4; color: "#252526"
                    Rectangle { width: parent.width * Math.max(0, Math.min(1, row.modelData.value || 0)); height: parent.height; radius: 4; color: row.current ? "#1d96a0" : "#5d5d61" }
                }
                Text {
                    visible: row.modelData.kind === "slider"
                    text: row.modelData.display || root.percent(row.modelData.value || 0); color: "#d4d4d5"; font.family: pixel.name; font.pixelSize: 15
                    Layout.preferredWidth: 46; horizontalAlignment: Text.AlignRight
                }
                // Cycle: the value between arrows; left / right steps through.
                Text {
                    visible: row.modelData.kind === "cycle"
                    text: "‹  " + (row.modelData.display || String(row.modelData.value)) + "  ›"
                    color: row.current ? "#ffffff" : "#d4d4d5"; font.family: pixel.name; font.pixelSize: 16
                }
                Text {
                    visible: row.modelData.kind === "toggle" || row.modelData.kind === "choice"
                    text: row.modelData.kind === "choice" ? (row.modelData.value ? "●" : "○") : (row.modelData.value ? "on" : "off")
                    color: row.modelData.value ? "#1d96a0" : "#8d8d91"; font.family: pixel.name; font.pixelSize: 16
                }
                Text {
                    visible: row.modelData.kind === "nav" && (row.inQuick || root.page !== "main")
                    text: "›"; color: "#8d8d91"; font.family: pixel.name; font.pixelSize: 18
                }
            }
        }
        MouseArea {
            anchors.fill: parent; hoverEnabled: true; enabled: root.selectable(row.modelData)
            onEntered: {
                if (row.inQuick) root.quickSelected = row.index;
                else if (root.selected !== row.index) { root.selected = row.index; root.pending = ""; }
            }
            onClicked: mouse => {
                if (row.inQuick) root.quickSelected = row.index; else root.selected = row.index;
                if (row.modelData.kind === "slider" || row.modelData.kind === "cycle") root.adjust(row.modelData, mouse.x > width / 2 ? 1 : -1);
                else if (row.inQuick) root.quickActivate(row.modelData);
                else root.activate(row.modelData);
            }
        }
    }

    // The on-screen keyboard: docked at the bottom, never takes keyboard focus,
    // so what it types reaches the focused app through the broker.
    PanelWindow {
        id: keyboardPanel
        visible: root.keyboardOpen
        anchors { bottom: true; left: true; right: true }
        implicitHeight: 318
        color: "transparent"
        exclusionMode: ExclusionMode.Ignore
        WlrLayershell.layer: WlrLayer.Overlay
        WlrLayershell.namespace: "spawn-keyboard"
        WlrLayershell.keyboardFocus: WlrKeyboardFocus.None
        Rectangle {
            id: keyboardSurface
            anchors { fill: parent; leftMargin: Math.max(16, (parent.width - 1100) / 2); rightMargin: Math.max(16, (parent.width - 1100) / 2); bottomMargin: 16 }
            color: "#f0070708"; radius: 10; border.color: "#303031"
            ColumnLayout {
                anchors { fill: parent; margins: 16 }
                spacing: 7
                Repeater {
                    model: root.kbRows
                    RowLayout {
                        id: kbLine
                        required property int index
                        required property var modelData
                        Layout.fillWidth: true; spacing: 7
                        Repeater {
                            model: kbLine.modelData
                            Rectangle {
                                id: kbKey
                                required property int index
                                required property string modelData
                                readonly property bool current: root.kbRow === kbLine.index && root.kbCol === index
                                readonly property bool lit: (modelData === "shift" && root.kbLayer === "upper") || (modelData === "#+=" && root.kbLayer === "symbols")
                                Layout.fillWidth: true; Layout.fillHeight: true
                                Layout.preferredWidth: modelData === "space" ? 4 : modelData.length > 1 ? 1.6 : 1
                                radius: 5
                                color: current ? "#183134" : lit ? "#1f2a2b" : "#131314"
                                border.color: current ? "#1d96a0" : "#252526"
                                Text {
                                    anchors.centerIn: parent
                                    text: ({ left: "←", right: "→", delete: "⌫", enter: "enter", space: "space", hide: "hide" })[kbKey.modelData] || kbKey.modelData
                                    color: kbKey.current ? "#ffffff" : "#d4d4d5"; font.family: pixel.name; font.pixelSize: kbKey.modelData.length > 1 ? 15 : 20
                                }
                                MouseArea { anchors.fill: parent; onClicked: { root.kbRow = kbLine.index; root.kbCol = kbKey.index; root.kbPress(kbKey.modelData); } }
                            }
                        }
                    }
                }
                Text { text: "A type · B delete · X space · Y close · start enter · LB shift · RB symbols"; color: "#8d8d91"; font.family: pixel.name; font.pixelSize: 12 }
            }
        }
    }
    PanelWindow {
        id: toast
        visible: root.toastText !== "" && !root.opened
        anchors { top: true }
        margins.top: 28
        implicitWidth: toastLabel.implicitWidth + 44; implicitHeight: 44
        color: "transparent"
        exclusionMode: ExclusionMode.Ignore
        WlrLayershell.layer: WlrLayer.Overlay
        WlrLayershell.namespace: "spawn-toast"
        WlrLayershell.keyboardFocus: WlrKeyboardFocus.None
        Rectangle {
            id: toastSurface
            anchors.fill: parent; radius: 22; color: "#f0070708"; border.color: "#1d96a0"
            Text { id: toastLabel; anchors.centerIn: parent; text: root.toastText; color: "#f3f5f6"; font.family: pixel.name; font.pixelSize: 15 }
        }
    }
    // Quick settings: a compact panel over the game, driven only by the broker
    // ("quick ACTION" lines), so it never takes keyboard focus from the game.
    PanelWindow {
        id: quickPanel
        visible: root.quickOpen
        anchors { top: true; right: true }
        margins.top: 28
        margins.right: 28
        implicitWidth: 440; implicitHeight: quickContent.implicitHeight + 48
        color: "transparent"
        exclusionMode: ExclusionMode.Ignore
        WlrLayershell.layer: WlrLayer.Overlay
        WlrLayershell.namespace: "spawn-quick"
        WlrLayershell.keyboardFocus: WlrKeyboardFocus.None
        Rectangle {
            id: quickSurface
            anchors.fill: parent; color: "#f0070708"; radius: 10; border.color: "#303031"
            ColumnLayout {
                id: quickContent
                anchors { left: parent.left; right: parent.right; top: parent.top; margins: 24 }
                spacing: 10
                RowLayout {
                    spacing: 10
                    Image { source: "spawn-logo-1.svg"; sourceSize.width: 19; sourceSize.height: 22; smooth: false; Layout.preferredWidth: 19; Layout.preferredHeight: 22 }
                    Text { text: "quick settings"; color: "#f3f5f6"; font.family: pixel.name; font.pixelSize: 22 }
                }
                ListView {
                    property bool quick: true
                    Layout.fillWidth: true
                    Layout.preferredHeight: contentHeight
                    interactive: false; spacing: 6
                    model: root.quickRows
                    currentIndex: root.quickSelected
                    delegate: root.menuRow
                }
                Text { text: "↑ ↓ choose    ← → adjust    A select    B close"; color: "#8d8d91"; font.family: pixel.name; font.pixelSize: 12; Layout.topMargin: 4 }
            }
        }
    }
    // A native system header frames the real external browser; it never collects credentials.
    PanelWindow {
        id: signInHeader
        property bool shown: root.accountState.browser_open === true && !root.opened
        visible: shown || headerFade.running
        anchors { top: true; left: true; right: true }
        implicitHeight: 60
        color: "transparent"
        exclusionMode: ExclusionMode.Ignore
        WlrLayershell.layer: WlrLayer.Overlay
        WlrLayershell.namespace: "spawn-signin-header"
        WlrLayershell.keyboardFocus: WlrKeyboardFocus.None
        Rectangle {
            anchors.fill: parent; color: "#070708"; opacity: signInHeader.shown ? 1 : 0
            Behavior on opacity { NumberAnimation { id: headerFade; duration: 160 } }
            RowLayout {
                anchors.fill: parent; anchors.leftMargin: 24; anchors.rightMargin: 24; spacing: 12
                Image { source: "spawn-logo-1.svg"; sourceSize.width: 22; sourceSize.height: 26; Layout.preferredWidth: 22; Layout.preferredHeight: 26 }
                Text { text: "sign in to spawn"; color: "#fafafa"; font.family: pixel.name; font.pixelSize: 18 }
                Text { text: "finish below. return straight to spawn."; color: "#b6b6b8"; font.family: reading.name; font.pixelSize: 14; Layout.fillWidth: true; elide: Text.ElideRight }
                Rectangle {
                    implicitWidth: 230; implicitHeight: 38; radius: 5; color: "#131314"; border.color: "#1d96a0"
                    Text { anchors.centerIn: parent; text: "cancel · select button"; color: "#fafafa"; font.family: pixel.name; font.pixelSize: 12 }
                    MouseArea { anchors.fill: parent; onClicked: root.accountAction("cancel") }
                }
            }
        }
    }
    // The native home screen: under the menu, over Spawn.
    PanelWindow {
        id: homeWindow
        visible: root.homeOpen || homeFade.running
        anchors { top: true; bottom: true; left: true; right: true }
        color: "transparent"
        exclusionMode: ExclusionMode.Ignore
        WlrLayershell.layer: WlrLayer.Top
        WlrLayershell.namespace: "spawn-home"
        WlrLayershell.keyboardFocus: root.homeOpen && !root.opened ? WlrKeyboardFocus.Exclusive : WlrKeyboardFocus.None
        Rectangle {
            id: homeScene
            anchors.fill: parent
            color: "#070708"
            opacity: root.homeOpen ? 1 : 0
            Behavior on opacity { NumberAnimation { id: homeFade; duration: 180 } }
            focus: root.homeOpen && !root.opened
            Keys.onPressed: event => {
                const key = ({ [Qt.Key_Up]: "up", [Qt.Key_Down]: "down", [Qt.Key_Left]: "left", [Qt.Key_Right]: "right",
                               [Qt.Key_Return]: "accept", [Qt.Key_Enter]: "accept", [Qt.Key_Space]: "accept", [Qt.Key_Escape]: "back" })[event.key];
                if (key) { root.homeInput(key); event.accepted = true; }
            }
            // Backdrop: the chosen game's art, dimmed.
            Image {
                anchors.fill: parent
                source: root.homeCard && !root.homeCard.link ? root.homeCard.art : ""
                fillMode: Image.PreserveAspectCrop; asynchronous: true; opacity: 0.18
                sourceSize.width: 960
            }
            ColumnLayout {
                anchors { fill: parent; leftMargin: 72; rightMargin: 72; topMargin: 48; bottomMargin: 36 }
                spacing: 20
                RowLayout {
                    spacing: 28
                    Image { source: "spawn-logo-1.svg"; sourceSize.width: 30; sourceSize.height: 35; smooth: false; Layout.preferredWidth: 30; Layout.preferredHeight: 35 }
                    Repeater {
                        model: root.homeTabs
                        Text {
                            required property string modelData
                            readonly property bool chosen: root.homeTab === modelData
                            text: modelData
                            color: chosen ? (root.homeRow < 0 ? "#1d96a0" : "#f3f5f6") : "#8d8d91"
                            font.family: pixel.name; font.pixelSize: 26; font.underline: chosen && root.homeRow < 0
                        }
                    }
                    Item { Layout.fillWidth: true }
                    Text { text: Qt.formatTime(new Date(root.clock), "h:mm"); color: "#8d8d91"; font.family: pixel.name; font.pixelSize: 22 }
                }
                // The chosen game.
                ColumnLayout {
                    // Layouts fill by default; this one keeps its size so the shelves get the rest.
                    Layout.fillWidth: true; Layout.fillHeight: false
                    Layout.preferredHeight: 210; Layout.maximumHeight: 210
                    spacing: 8
                    Text {
                        text: root.homeState === "ready" ? (root.homeCard ? root.homeCard.name : "")
                            : root.homeState === "error" ? "spawn's games aren't loading" : root.homeState === "loading" ? "loading…" : "waiting for spawn…"
                        color: "#f3f5f6"; font.family: pixel.name; font.pixelSize: 44; elide: Text.ElideRight; Layout.fillWidth: true
                    }
                    Text {
                        visible: text !== ""
                        text: !root.homeCard || root.homeState !== "ready" ? (root.homeState === "error" ? root.homeError + " press A to try again, or B for the website." : "")
                            : root.homeCard.link ? root.homeCard.note
                            : "@" + root.homeCard.maker + (root.homeCard.genres.length ? "  ·  " + root.homeCard.genres.join(" · ") : "")
                              + (root.livePlayers[root.homeCard.appId] ? "  ·  " + root.livePlayers[root.homeCard.appId] + " playing now" : "")
                        color: "#1d96a0"; font.family: pixel.name; font.pixelSize: 18
                    }
                    Text {
                        visible: !!root.homeCard && !root.homeCard.link && root.homeState === "ready"
                        text: root.homeCard ? (root.homeCard.headline ? root.homeCard.headline.toLowerCase() + "\n" : "") + root.homeCard.blurb : ""
                        color: "#d4d4d5"; font.family: reading.name; font.pixelSize: 18; wrapMode: Text.WordWrap
                        maximumLineCount: 4; elide: Text.ElideRight; Layout.fillWidth: true; Layout.maximumWidth: 1000
                    }
                    Text {
                        visible: root.homeError !== "" && root.homeState === "ready"
                        text: root.homeError; color: "#e06c75"; font.family: pixel.name; font.pixelSize: 16
                    }
                    Item { Layout.fillHeight: true }
                }
                // Shelves.
                ListView {
                    id: shelves
                    Layout.fillWidth: true; Layout.fillHeight: true
                    clip: true; interactive: false; spacing: 18
                    model: root.homeRows
                    currentIndex: Math.max(0, root.homeRow)
                    highlightRangeMode: ListView.ApplyRange; preferredHighlightBegin: 0; preferredHighlightEnd: 290
                    highlightMoveDuration: 160
                    delegate: ColumnLayout {
                        id: shelf
                        required property int index
                        required property var modelData
                        width: shelves.width
                        spacing: 8
                        Text { visible: text !== ""; text: shelf.modelData.label; color: shelf.index === root.homeRow ? "#f3f5f6" : "#8d8d91"; font.family: pixel.name; font.pixelSize: 18 }
                        ListView {
                            id: cards
                            Layout.fillWidth: true; Layout.preferredHeight: 236
                            orientation: ListView.Horizontal; clip: false; interactive: false; spacing: 16
                            model: shelf.modelData.cards
                            currentIndex: root.homeCols[shelf.index] || 0
                            highlightRangeMode: ListView.ApplyRange; preferredHighlightBegin: 0; preferredHighlightEnd: width - 200
                            highlightMoveDuration: 160
                            delegate: Rectangle {
                                id: tile
                                required property int index
                                required property var modelData
                                readonly property bool current: shelf.index === root.homeRow && index === (root.homeCols[shelf.index] || 0)
                                width: 184; height: 230; radius: 8
                                color: "#131314"; border.width: current ? 3 : 1; border.color: current ? "#1d96a0" : "#252526"
                                scale: current ? 1.04 : 1
                                Behavior on scale { NumberAnimation { duration: 120 } }
                                Image {
                                    id: art
                                    anchors { fill: parent; margins: 3 }
                                    source: tile.modelData.art || ""
                                    fillMode: Image.PreserveAspectFit; asynchronous: true; cache: true
                                    sourceSize.width: 368
                                }
                                // Text when there's no art, or it can't be shown (no WebP plugin).
                                Text {
                                    visible: art.status !== Image.Ready
                                    anchors { fill: parent; margins: 14 }
                                    text: tile.modelData.name; color: "#f3f5f6"; wrapMode: Text.WordWrap
                                    verticalAlignment: Text.AlignBottom; font.family: pixel.name; font.pixelSize: tile.modelData.link ? 22 : 17
                                }
                                MouseArea {
                                    anchors.fill: parent
                                    onClicked: { root.homeRow = shelf.index; const cols = root.homeCols.slice(); cols[shelf.index] = tile.index; root.homeCols = cols; root.homeGo(tile.modelData); }
                                }
                            }
                        }
                    }
                }
                Text {
                    text: "↑ ↓ shelves    ← → games    A play    B the website    guide menu"
                    color: "#8d8d91"; font.family: pixel.name; font.pixelSize: 13
                }
            }
        }
    }
    PanelWindow {
        id: panel
        visible: root.opened || fade.running
        anchors { top: true; bottom: true; left: true; right: true }
        color: "transparent"
        exclusionMode: ExclusionMode.Ignore
        WlrLayershell.layer: WlrLayer.Overlay
        WlrLayershell.namespace: "spawn-console"
        WlrLayershell.keyboardFocus: root.opened ? WlrKeyboardFocus.Exclusive : WlrKeyboardFocus.None
        Item {
            id: scene
            anchors.fill: parent
            opacity: root.opened ? 1 : 0
            Behavior on opacity { NumberAnimation { id: fade; duration: 180; easing.type: Easing.OutCubic } }
            focus: root.opened
            Keys.onPressed: event => {
                event.accepted = true;
                if (event.isAutoRepeat && (event.key === Qt.Key_Return || event.key === Qt.Key_Space) && root.page !== "password") return;
                if (event.key === Qt.Key_Escape) root.input("back");
                else if (event.key === Qt.Key_Up || event.key === Qt.Key_Backtab) root.input("up");
                else if (event.key === Qt.Key_Down || event.key === Qt.Key_Tab) root.input("down");
                else if (event.key === Qt.Key_Left) root.input("left");
                else if (event.key === Qt.Key_Right) root.input("right");
                else if (root.page === "password") {
                    // A physical keyboard types straight into the password.
                    if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter) root.submitPassword();
                    else if (event.key === Qt.Key_Backspace) root.password = root.password.slice(0, -1);
                    else if (event.text.length === 1 && event.text >= " ") root.typeText(event.text);
                }
                else if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter || event.key === Qt.Key_Space) root.input("accept");
            }
            Rectangle { anchors.fill: parent; color: "#d9070708" }
            Rectangle {
                width: Math.min(560, parent.width - 48)
                height: Math.min(content.implicitHeight + 72, parent.height - 48)
                anchors.verticalCenter: parent.verticalCenter
                anchors.right: parent.right
                anchors.rightMargin: Math.max(24, parent.width * 0.07) + (1 - scene.opacity) * -40
                color: "#070708"; radius: 10; border.color: "#303031"
                clip: true
                ColumnLayout {
                    id: content
                    anchors { left: parent.left; right: parent.right; top: parent.top; margins: 36 }
                    spacing: 14
                    RowLayout {
                        spacing: 14
                        Image { source: "spawn-logo-1.svg"; sourceSize.width: 38; sourceSize.height: 44; smooth: false; Layout.preferredWidth: 38; Layout.preferredHeight: 44 }
                        Text { text: "spawn point"; color: "#fafafa"; font.family: pixel.name; font.pixelSize: 34; font.letterSpacing: 2 }
                        Item { Layout.fillWidth: true }
                    }
                    Text { text: "powered by omarchy"; color: "#8d8d91"; font.family: pixel.name; font.pixelSize: 13; Layout.topMargin: -6 }
                    Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: "#202021"; Layout.topMargin: 12; Layout.bottomMargin: 12 }
                    Text {
                        text: root.pendingTitles[root.pending] || (root.titles[root.page] || [root.page])[0]
                        color: "#f3f5f6"; font.family: pixel.name; font.pixelSize: 28; Layout.bottomMargin: 6
                        elide: Text.ElideRight; Layout.fillWidth: true
                    }
                    Text {
                        text: root.pending ? "Select again to confirm." + (["reboot", "poweroff", "reset-go", "update-restart"].indexOf(root.pending) >= 0 ? " Your session will end." : "") : (root.titles[root.page] || ["", ""])[1]
                        color: "#b6b6b8"; font.family: reading.name; font.pixelSize: 16; Layout.bottomMargin: 12
                    }
                    ListView {
                        id: list
                        visible: root.page !== "password"
                        Layout.fillWidth: true
                        Layout.preferredHeight: Math.min(contentHeight, Math.max(180, scene.height - 430))
                        clip: true; spacing: 8; interactive: contentHeight > height  // wheel and drag reach help text below the last row
                        model: root.rows
                        currentIndex: root.selected
                        onCurrentIndexChanged: positionViewAtIndex(currentIndex, ListView.Contain)
                        delegate: root.menuRow
                    }
                    // Password entry: the field, then a D-pad friendly keyboard.
                    ColumnLayout {
                        visible: root.page === "password"
                        Layout.fillWidth: true
                        spacing: 8
                        Rectangle {
                            Layout.fillWidth: true; implicitHeight: 52; radius: 5; color: "#131314"; border.color: "#1d96a0"
                            Text {
                                anchors { left: parent.left; leftMargin: 18; right: parent.right; rightMargin: 18; verticalCenter: parent.verticalCenter }
                                text: (root.showPassword ? root.password : "•".repeat(root.password.length)) + "▏"
                                color: "#ffffff"; font.family: pixel.name; font.pixelSize: 20; elide: Text.ElideLeft
                            }
                        }
                        Repeater {
                            model: root.oskRows
                            RowLayout {
                                id: keyRow
                                required property int index
                                required property var modelData
                                Layout.fillWidth: true; spacing: 6
                                Repeater {
                                    model: keyRow.modelData
                                    Rectangle {
                                        id: key
                                        required property int index
                                        required property string modelData
                                        readonly property bool current: root.oskRow === keyRow.index && root.oskCol === index
                                        Layout.fillWidth: true
                                        Layout.preferredWidth: modelData === "space" ? 3 : modelData.length > 1 ? 2 : 1
                                        implicitHeight: 40; radius: 4
                                        color: current ? "#183134" : "#131314"; border.color: current ? "#1d96a0" : "#252526"
                                        Text { anchors.centerIn: parent; text: key.modelData; color: key.current ? "#ffffff" : "#d4d4d5"; font.family: pixel.name; font.pixelSize: key.modelData.length > 1 ? 13 : 17 }
                                        MouseArea { anchors.fill: parent; onClicked: { root.oskRow = keyRow.index; root.oskCol = key.index; root.oskPress(key.modelData); } }
                                    }
                                }
                            }
                        }
                    }
                    Text { visible: root.statusText !== "" && root.errorText === ""; text: root.statusText; color: "#9fd8dc"; font.family: reading.name; font.pixelSize: 14; wrapMode: Text.Wrap; Layout.fillWidth: true }
                    Text { visible: root.errorText !== ""; text: root.errorText; color: "#ffaaaa"; wrapMode: Text.Wrap; Layout.fillWidth: true }
                    Text {
                        text: root.page === "password" ? "d-pad / arrows move    A types    enter joins    B / esc back"
                            : root.page === "main" ? "↑ ↓ / stick choose    A / enter select    B / esc back"
                            : "↑ ↓ choose    ← → adjust    A / enter select    B / esc back"
                        color: "#8d8d91"; font.family: pixel.name; font.pixelSize: 12; Layout.topMargin: 12
                    }
                }
            }
        }
    }
}
