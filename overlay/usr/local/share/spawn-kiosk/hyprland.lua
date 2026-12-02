-- Standalone kiosk config. Deliberately loads no Omarchy desktop defaults.
hl.config({
  general = { gaps_in = 0, gaps_out = 0, border_size = 0,
              resize_on_border = false, layout = "dwindle" },
  decoration = { rounding = 0, shadow = { enabled = false }, blur = { enabled = false } },
  animations = { enabled = false },
  ecosystem = { no_update_news = true },
  input = { kb_layout = "us", follow_mouse = 0 },
  misc = { disable_hyprland_logo = true, disable_splash_rendering = true,
           background_color = "rgb(080a0c)" },
  binds = { allow_workspace_cycles = false },
})
hl.monitor({ output = "", mode = "preferred", position = "auto", scale = 1 })
-- Settings > Display: spawn-display writes the kiosk-owned file below. It is
-- read as data, never executed: only lines of the exact generated form count,
-- each value is checked again here, and any failure leaves the preferred mode.
local MONITOR_FILE = "/home/spawn/.config/spawn-point/monitor.lua"
local MONITOR_LINE = '^hl%.monitor%({ output = "([%w][%w%._%-]*)", mode = "([^"]+)", position = "auto", scale = ([%d%.]+), vrr = ([01]) }%)$'
local MONITOR_SCALES = { ["1"] = 1, ["1.25"] = 1.25, ["1.5"] = 1.5, ["2"] = 2 }
local function valid_mode(mode)
  local w, h, hz = mode:match("^([1-9]%d*)x([1-9]%d*)@([%d%.]+)$")
  if not w or #w < 2 or #w > 5 or #h < 2 or #h > 5 then return false end
  return hz:match("^[1-9]%d?%d?$") ~= nil or hz:match("^[1-9]%d?%d?%.%d%d?%d?$") ~= nil
end
local function load_monitor_settings()
  local file = io.open(MONITOR_FILE, "r")
  if not file then return end
  local entries, count = {}, 0
  for raw in file:lines() do
    count = count + 1
    if count > 64 then break end
    local line = raw:match("^%s*(.-)%s*$")
    local output, mode, scale, vrr = line:match(MONITOR_LINE)
    if output and #output <= 32 and valid_mode(mode) and MONITOR_SCALES[scale] then
      entries[#entries + 1] = { output = output, mode = mode, position = "auto",
                                scale = MONITOR_SCALES[scale], vrr = tonumber(vrr) }
    end
  end
  file:close()
  for _, entry in ipairs(entries) do hl.monitor(entry) end
end
pcall(load_monitor_settings)
-- Idle blanking (spawn-idle.service) turns DPMS off; any key or pointer motion,
-- including the controller's virtual mouse and keyboard, turns it back on.
hl.config({ misc = { key_press_enables_dpms = true, mouse_move_enables_dpms = true } })
-- The payload's desktop file supplies its real WM_CLASS; prepare.py substitutes it.
hl.window_rule({ match = { class = "@SPAWN_CLASS@" }, float = true,
  fullscreen_state = "2 2", border_size = 0, rounding = 0, no_shadow = true,
  suppress_event = "fullscreen maximize", workspace = "1" })
-- Enforce after mapping and whenever the application changes fullscreen state.
-- A static initial rule alone does not lock later Chromium window requests.
local function keep_spawn_fullscreen(window)
  if (window.class == "Spawn" or window.class == "spawn-desktop") and (window.fullscreen or 0) ~= 2 then
    hl.timer(function()
      if window.class == "Spawn" or window.class == "spawn-desktop" then
        hl.dispatch(hl.dsp.window.fullscreen({ mode = "fullscreen", action = "set", window = window }))
      end
    end, { type = "oneshot", timeout = 1 })
  end
end
hl.on("window.open", keep_spawn_fullscreen)
hl.on("window.class", keep_spawn_fullscreen)
hl.on("window.fullscreen", keep_spawn_fullscreen)
for _, window in ipairs(hl.get_windows()) do keep_spawn_fullscreen(window) end
-- The kiosk browser (spawn-browser: Google sign-in and links out of Spawn)
-- opens as a modal pane over Spawn: a special workspace, which Hyprland draws
-- above the current one (fullscreen Spawn included) and dims what is behind.
-- Spawn keeps its fullscreen state and workspace; the pane goes away with the
-- last browser window. Chromium's Wayland app_id varies with --app, so match
-- every Chromium form; nothing else runs Chromium here.
local SIGNIN = "special:signin"
local function is_browser(window)
  local class = window and window.class or ""
  return class == "spawn-browser" or class:match("^[Cc]hromium") ~= nil or class:match("^chrome%-") ~= nil
end
hl.config({
  decoration = { dim_special = 0.65 },
  general = { col = { active_border = "rgb(1d96a0)", inactive_border = "rgb(303031)" } },
})
hl.window_rule({ match = { class = "^(spawn-browser|[Cc]hromium.*|chrome-.*)$" },
  workspace = SIGNIN, border_size = 2, rounding = 10 })
-- Size the pane from the monitor: at most 1100 x 860 logical pixels, and never
-- more than 86% of the screen, centered by the workspace's outer gaps.
local pane_rule = nil
local function fit_pane()
  local monitor = hl.get_active_monitor()
  if not monitor or not monitor.scale or monitor.scale <= 0 then return end
  local width, height = monitor.width, monitor.height
  if monitor.transform % 2 == 1 then width, height = height, width end
  width, height = width / monitor.scale, height / monitor.scale
  local wide = math.min(1100, math.floor(width * 0.86))
  local tall = math.min(860, math.floor(height * 0.86))
  local side, top = math.floor((width - wide) / 2), math.floor((height - tall) / 2)
  local key = side .. "x" .. top
  if pane_rule == key then return end
  pane_rule = key
  hl.workspace_rule({ workspace = SIGNIN, gaps_in = 0,
    gaps_out = { top = top, right = side, bottom = top, left = side } })
end
fit_pane()
hl.on("monitor.layout_changed", fit_pane)
hl.on("monitor.added", fit_pane)
-- Authentication is a focused, transient system surface above the game.
hl.on("window.open", function(window)
  if not is_browser(window) then return end
  hl.timer(function()
    local pane = hl.get_workspace(SIGNIN)
    if pane and not pane.visible then hl.dispatch(hl.dsp.workspace.toggle_special("signin")) end
  end, { type = "oneshot", timeout = 50 })
end)
hl.bind("SUPER + BackSpace", hl.dsp.exec_cmd("/usr/local/bin/spawn-account cancel"),
  { dont_inhibit = true, description = "Cancel Spawn sign-in" })

-- window.destroy fires once the window has left hl.get_windows(). Hyprland
-- normally drops an emptied special workspace itself; this makes sure.
hl.on("window.destroy", function()
  for _, window in ipairs(hl.get_windows()) do
    if is_browser(window) then return end
  end
  local pane = hl.get_workspace(SIGNIN)
  if pane and pane.visible then hl.dispatch(hl.dsp.workspace.toggle_special("signin")) end
end)
-- No terminal, launcher, workspace, move, resize, close, or exit bindings.
-- dont_inhibit: fullscreen Chromium games may take the keyboard-shortcuts
-- inhibitor (Keyboard Lock), which would otherwise swallow the menu key.
hl.bind("SUPER + Escape", hl.dsp.exec_cmd("/usr/local/bin/spawn-console-toggle"),
  { dont_inhibit = true, description = "Spawn Point menu" })
-- Swallow VT switching inside the unauthenticated session.
for i = 1, 12 do hl.bind("CTRL + ALT + F" .. i, function() end, { dont_inhibit = true }) end
hl.on("hyprland.start", function()
  hl.exec_cmd("/usr/local/bin/spawn-kiosk-start")
end)
