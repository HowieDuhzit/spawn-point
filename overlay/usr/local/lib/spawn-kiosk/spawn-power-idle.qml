// Idle blanking and suspend for the Spawn Point kiosk session (spawn-idle.service).
// A separate Quickshell instance from the overlay; it draws nothing.
//
// Timers come from `spawn-power get` (~/.config/spawn-point/power.json, 0 = never).
// Hyprland's ext-idle-notify reports inactivity; Wayland idle inhibitors (video
// playback, for example) hold both timers off. Every action goes through
// powerCommand, the single seam tests/system_test.py swaps for a recorder.
import QtQuick
import Quickshell
import Quickshell.Io
import Quickshell.Wayland

ShellRoot {
    id: root
    // The only way to the power actions (DPMS off/on, suspend).
    readonly property var powerCommand: ["/usr/local/lib/spawn-kiosk/spawn-power"]
    property bool loaded: false
    property int blankMin: 0
    property int sleepMin: 0
    property bool blanked: false
    // Dropping and re-creating the idle notifications restarts their timers.
    property bool armed: true
    property var queue: []
    property real lastTick: Date.now()

    function act(action: string): void {
        if (action === "blank") root.blanked = true;
        if (action === "wake") { if (!root.blanked) return; root.blanked = false; }
        root.queue = root.queue.concat([action]);
        root.drain();
    }
    function drain(): void {
        if (actor.running || root.queue.length === 0) return;
        actor.command = root.powerCommand.concat(["action", root.queue[0]]);
        root.queue = root.queue.slice(1);
        actor.running = true;
    }
    // Activity Hyprland cannot see (a controller in game mode), or a resume
    // without input (power button): wake the screen and restart both timers.
    function activity(): void {
        root.act("wake");
        root.armed = false;
        Qt.callLater(() => root.armed = true);
    }
    function apply(text: string): void {
        try {
            const data = JSON.parse(text);
            root.blankMin = Math.max(0, Math.floor(Number(data.blank_min) || 0));
            root.sleepMin = Math.max(0, Math.floor(Number(data.sleep_min) || 0));
            root.loaded = true;
        } catch (e) {
            console.warn("spawn-idle: unreadable power settings: " + e);
        }
    }

    Process {
        id: reader
        running: true
        command: root.powerCommand.concat(["get"])
        stdout: StdioCollector { waitForEnd: true; onStreamFinished: root.apply(text) }
    }
    Process {
        id: actor
        onExited: Qt.callLater(root.drain)
    }

    IdleMonitor {
        id: blankMonitor
        enabled: root.loaded && root.armed && root.blankMin > 0
        timeout: Math.max(1, root.blankMin) * 60
        respectInhibitors: true
        onIsIdleChanged: root.act(isIdle ? "blank" : "wake")
    }
    IdleMonitor {
        id: sleepMonitor
        enabled: root.loaded && root.armed && root.sleepMin > 0
        timeout: Math.max(1, root.sleepMin) * 60
        respectInhibitors: true
        onIsIdleChanged: if (isIdle) root.act("suspend")
    }

    // Qt timers run on the monotonic clock, which stops during suspend; the
    // wall clock does not. A large jump between ticks means the machine resumed.
    Timer {
        interval: 5000; running: true; repeat: true
        onTriggered: {
            const now = Date.now();
            if (now - root.lastTick > 30000) root.activity();
            root.lastTick = now;
        }
    }

    // The gamepad broker reports controller activity in game mode, where the
    // controller is not grabbed and Hyprland sees no input ("activity" line).
    Socket {
        id: broker
        path: (Quickshell.env("XDG_RUNTIME_DIR") || "/run/user/0") + "/spawn-point/controller.sock"
        parser: SplitParser { onRead: data => { if (String(data).trim() === "activity") root.activity(); } }
    }
    Timer { interval: 5000; running: !broker.connected; repeat: true; onTriggered: broker.connected = true }

    IpcHandler {
        target: "spawn-idle"
        function state(): string {
            return JSON.stringify({ loaded: root.loaded, blank_min: root.blankMin, sleep_min: root.sleepMin,
                                    blanked: root.blanked, blank_idle: blankMonitor.isIdle,
                                    sleep_idle: sleepMonitor.isIdle });
        }
        function poke(): void { root.activity(); }
    }
}
