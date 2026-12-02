# Spawn Point Wi-Fi step, sourced by the configurator after the keyboard step.
#
# The live ISO runs iwd + systemd-networkd (Arch releng); the installed system
# runs NetworkManager. This step joins a network on the live system, proves it
# reaches the internet, and records the choice in $SPAWN_WIFI_FILE. The install
# orchestrator turns that record into a NetworkManager profile on the target,
# so the console comes up online on first boot. Skipping writes nothing.
#
# Scanning reads iwd's D-Bus objects with busctl --json and jq instead of
# scraping iwctl's colored table, so network names with spaces survive intact.
# Connecting uses iwctl, iwd's own supported CLI.

SPAWN_WIFI_FILE="${SPAWN_WIFI_FILE:-/root/spawn-wifi.json}"
SPAWN_WIFI_CHECK_URL="${SPAWN_WIFI_CHECK_URL:-https://www.spawn.co/}"

spawn_iwd_objects() {
  busctl --json=short call net.connman.iwd / org.freedesktop.DBus.ObjectManager GetManagedObjects 2>/dev/null
}

# "station_path<TAB>interface_name" for each Wi-Fi station iwd manages.
spawn_wifi_stations() {
  spawn_iwd_objects | jq -r '
    .data[0] | to_entries[]
    | select(.value["net.connman.iwd.Station"] and .value["net.connman.iwd.Device"])
    | "\(.key)\t\(.value["net.connman.iwd.Device"].Name.data)"' 2>/dev/null
}

# Reads GetOrderedNetworks then GetManagedObjects JSON on stdin (slurped) and
# prints "label<TAB>network_path" rows, strongest first. Enterprise (802.1X) and
# WEP networks are left out; this step only handles open and personal networks.
spawn_wifi_rows_from_json() {
  jq -rs '
    (.[0].data[0]) as $ordered | (.[1].data[0]) as $objects
    | $ordered[]
    | . as [$path, $signal]
    | ($objects[$path]["net.connman.iwd.Network"] // empty) as $net
    | select($net.Type.data == "open" or $net.Type.data == "psk")
    | ($signal / 100) as $dbm
    | (if $dbm >= -60 then 4 elif $dbm >= -67 then 3 elif $dbm >= -75 then 2 else 1 end) as $bars
    | ($net.Name.data | gsub("[[:cntrl:]]"; "?")) as $name
    | "\("█" * $bars)\("░" * (4 - $bars))  \($name)\(if $net.Type.data == "open" then "  (open)" else "" end)\(if $net.Connected.data then "  [connected]" else "" end)\t\($path)"'
}

spawn_wifi_scan() {
  local station=$1 waited=0
  busctl call net.connman.iwd "$station" net.connman.iwd.Station Scan >/dev/null 2>&1 || true
  # A scan takes a few seconds; iwd reports Scanning=false once results are in.
  while (( waited < 100 )); do
    sleep 0.1
    (( waited += 1 ))
    (( waited < 10 )) && continue
    [[ $(busctl get-property net.connman.iwd "$station" net.connman.iwd.Station Scanning 2>/dev/null) == "b false" ]] && break
  done
}

spawn_wifi_rows() {
  local station=$1
  { busctl --json=short call net.connman.iwd "$station" net.connman.iwd.Station GetOrderedNetworks 2>/dev/null
    spawn_iwd_objects; } | spawn_wifi_rows_from_json 2>/dev/null
}

spawn_wifi_prop() {
  local path=$1 key=$2
  spawn_iwd_objects | jq -r --arg path "$path" --arg key "$key" \
    '.data[0][$path]["net.connman.iwd.Network"][$key].data // empty' 2>/dev/null
}

spawn_wifi_state() {
  busctl get-property net.connman.iwd "$1" net.connman.iwd.Station State 2>/dev/null | sed -E 's/^s "(.*)"$/\1/'
}

spawn_wired_online() {
  local dev
  while read -r dev; do
    [[ -n $dev && ! -d /sys/class/net/$dev/wireless ]] && return 0
  done < <(ip -o route show default 2>/dev/null | sed -nE 's/.* dev ([^ ]+).*/\1/p')
  return 1
}

# Returns 0 once associated and holding an IPv4 address, 1 otherwise.
spawn_wifi_wait_connected() {
  local station=$1 iface=$2 waited=0
  while (( waited < 40 )); do
    [[ $(spawn_wifi_state "$station") == connected ]] && break
    sleep 0.5
    (( waited += 1 ))
  done
  [[ $(spawn_wifi_state "$station") == connected ]] || return 1
  # releng's 20-wlan.network runs DHCP through systemd-networkd.
  waited=0
  while (( waited < 40 )); do
    ip -4 -o addr show dev "$iface" scope global 2>/dev/null | grep -q inet && return 0
    sleep 0.5
    (( waited += 1 ))
  done
  return 1
}

spawn_wifi_internet() {
  curl -fsS --max-time 8 -o /dev/null "$SPAWN_WIFI_CHECK_URL" 2>/dev/null ||
    curl -fsS --max-time 8 -o /dev/null http://ping.archlinux.org/nm-check.txt 2>/dev/null
}

spawn_wifi_record() {
  local ssid=$1 passphrase=$2 security=$3 hidden=$4
  ( umask 077
    jq -n --arg ssid "$ssid" --arg passphrase "$passphrase" --arg security "$security" \
      --argjson hidden "$hidden" '{ssid: $ssid, passphrase: $passphrase, security: $security, hidden: $hidden}' \
      >"$SPAWN_WIFI_FILE" )
}

# Returns 0 when connected and recorded, 1 when the user backed out.
spawn_wifi_join() {
  local station=$1 iface=$2 ssid=$3 security=$4 hidden=$5
  local passphrase="" status

  if [[ $security == psk ]]; then
    while true; do
      passphrase=$(gum input --password --prompt.foreground="#1d96a0" --prompt "Wi-Fi password> " \
        --placeholder "Password for $ssid (Esc to go back)") && status=0 || status=$?
      ((status == 0)) || return 1
      if (( ${#passphrase} >= 8 && ${#passphrase} <= 63 )) || [[ $passphrase =~ ^[0-9A-Fa-f]{64}$ ]]; then
        break
      fi
      notice "Wi-Fi passwords are 8 to 63 characters." 2
    done
  fi

  local args=(--dont-ask) connected=true
  [[ -n $passphrase ]] && args=(--passphrase "$passphrase" --dont-ask)
  step "Connecting to $ssid..."
  if [[ $hidden == true ]]; then
    iwctl "${args[@]}" station "$iface" connect-hidden "$ssid" >/dev/null 2>&1 && status=0 || status=$?
  else
    iwctl "${args[@]}" station "$iface" connect "$ssid" "$security" >/dev/null 2>&1 && status=0 || status=$?
  fi
  # A rejected password fails iwctl at once; don't wait out the timeout for it.
  if ((status != 0)) && [[ $(spawn_wifi_state "$station") != connected ]]; then
    connected=false
  elif ! spawn_wifi_wait_connected "$station" "$iface"; then
    connected=false
  fi

  if ! $connected; then
    iwctl station "$iface" disconnect >/dev/null 2>&1 || true
    step "Couldn't connect to $ssid."
    say --foreground 8 "Check the password and that the network is in range."
    echo
    gum confirm --affirmative "Try again" --negative "Back" "Try $ssid again?" &&
      spawn_wifi_join "$station" "$iface" "$ssid" "$security" "$hidden"
    return $?
  fi

  if ! spawn_wifi_internet; then
    step "Connected to $ssid, but the internet isn't reachable."
    say --foreground 8 "Spawn needs internet. A captive portal or offline router can cause this."
    echo
    if ! gum confirm --affirmative "Use it anyway" --negative "Pick another" "Keep this network?"; then
      iwctl station "$iface" disconnect >/dev/null 2>&1 || true
      return 1
    fi
  fi

  spawn_wifi_record "$ssid" "$passphrase" "$security" "$hidden"
  notice "Connected to $ssid. Spawn Point will join it on every boot." 2
  return 0
}

spawn_wifi_step() {
  local stations station iface choice status rows ssid security wired
  rm -f "$SPAWN_WIFI_FILE"

  rfkill unblock wlan >/dev/null 2>&1 || true
  stations=$(spawn_wifi_stations)
  if [[ -z $stations ]]; then
    # A powered-off radio has a Device but no Station; power it and look again.
    spawn_iwd_objects | jq -r '.data[0] | to_entries[] | select(.value["net.connman.iwd.Device"]) | .key' 2>/dev/null |
      while read -r station; do
        busctl set-property net.connman.iwd "$station" net.connman.iwd.Device Powered b true >/dev/null 2>&1 || true
      done
    sleep 1
    stations=$(spawn_wifi_stations)
  fi

  if [[ -z $stations ]]; then
    if spawn_wired_online; then
      notice "No Wi-Fi adapter found. Using the wired connection." 2
    else
      notice "No Wi-Fi adapter found. Plug in Ethernet so Spawn can reach the internet." 3
    fi
    return 0
  fi
  IFS=$'\t' read -r station iface <<<"$(head -n1 <<<"$stations")"

  while true; do
    wired=false
    spawn_wired_online && wired=true

    step "Connect to Wi-Fi"
    if $wired; then
      say --foreground 8 "A wired connection is already online. You can skip this step."
    else
      say --foreground 8 "Spawn needs internet on first boot. Choose your network or skip if you'll use Ethernet."
    fi
    echo
    say "Scanning for networks on $iface..."
    spawn_wifi_scan "$station"
    rows=$(spawn_wifi_rows "$station")

    step "Connect to Wi-Fi"
    if $wired; then
      say --foreground 8 "A wired connection is already online. You can skip this step."
    else
      say --foreground 8 "Spawn needs internet on first boot. Choose your network or skip if you'll use Ethernet."
    fi
    echo

    choice=$(
      {
        if $wired; then printf '%s\t%s\n' "Skip, I'm using Ethernet" skip; fi
        [[ -n $rows ]] && printf '%s\n' "$rows"
        printf '%s\t%s\n' "Rescan" rescan "Hidden network..." hidden
        $wired || printf '%s\t%s\n' "Skip, I'm using Ethernet" skip
      } | gum choose --height 12 --label-delimiter $'\t' --header "Wi-Fi networks"
    ) && status=0 || status=$?

    if ((status != 0)); then
      # Esc goes back to the keyboard step, like the rest of the wizard.
      ((status == OMARCHY_FORM_BACK)) || continue
      keyboard_form
      $defer_provisioning && return 0
      continue
    fi

    case $choice in
      skip)
        return 0
        ;;
      rescan|"")
        continue
        ;;
      hidden)
        ssid=$(gum input --prompt.foreground="#1d96a0" --prompt "Network name> " --placeholder "Exact name of the hidden network") || continue
        [[ -n $ssid ]] || continue
        gum confirm --affirmative "Password" --negative "Open" "Does $ssid use a password?" && security=psk || security=open
        spawn_wifi_join "$station" "$iface" "$ssid" "$security" true && return 0
        ;;
      *)
        ssid=$(spawn_wifi_prop "$choice" Name)
        security=$(spawn_wifi_prop "$choice" Type)
        [[ -n $ssid ]] || continue
        spawn_wifi_join "$station" "$iface" "$ssid" "$security" false && return 0
        ;;
    esac
  done
}
