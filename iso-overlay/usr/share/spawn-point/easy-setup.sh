# Spawn Point easy install, sourced by the configurator after all of its own
# functions are defined and before its main flow runs. Redefining the upstream
# screens here turns the install into: language -> Wi-Fi (skipped on Ethernet)
# -> drive (picked for you when there is only one) -> one "erase this drive?"
# confirm. Every remaining screen is a list or a yes/no, so a controller
# drives the whole install; nothing has to be typed.
#
# Answered for the owner instead of asked:
# - keyboard: the language's default layout (the console types on its own
#   on-screen keyboard anyway);
# - time zone: Omarchy's network lookup, else the language's default, else UTC;
# - account: the maintenance user "admin" with a random password nobody sees.
#   target.d/05-admin-locked.sh locks it on the installed system: the kiosk,
#   updates and factory reset never need it;
# - hostname: SpawnPoint;
# - layout: the whole drive, unencrypted. A console has to boot without a
#   passphrase prompt, and the encryption toggle needed Ctrl+C.

# Upstream's language screen offers "Press Ctrl+C to prepare this machine for
# another owner": not something a Spawn Point owner needs, and not reachable
# from a controller. Drop the line; everything else translates as before.
eval "$(declare -f t | sed '1s/^t /spawn_upstream_t /')"
t() {
  [[ ${1:-} == keyboard.anotherOwner ]] && return 0
  spawn_upstream_t "$@"
}

keyboard_form() {
  local wanted=${OMARCHY_FORM_KEYBOARD_DEFAULT:-English (US)} selection
  selection=$(printf '%s\n' "$OMARCHY_KEYBOARD_LAYOUTS" | awk -F'|' -v c="$wanted" '$1 == c { print; exit }')
  [[ -n $selection ]] || selection=$(printf '%s\n' "$OMARCHY_KEYBOARD_LAYOUTS" | awk -F'|' '$1 == "English (US)" { print; exit }')
  IFS='|' read -r keyboard_label keyboard keyboard_input_method keyboard_xkb_layout <<<"$selection"
  keyboard=${keyboard:-us}
  keyboard_input_method=${keyboard_input_method:-none}
  keyboard_xkb_layout=${keyboard_xkb_layout:-}
  if [[ $(tty 2>/dev/null) == /dev/tty* ]]; then
    loadkeys "$keyboard" 2>/dev/null || true
  fi
}

spawn_detect_timezone() {
  local guess=${OMARCHY_FORM_TIMEZONE_DEFAULT:-}
  [[ -n $guess ]] || guess=$(curl -fsS --max-time 5 https://geo.omarchy.org/ 2>/dev/null | jq -r '.timezone // empty' 2>/dev/null) || guess=""
  [[ -n $guess ]] || guess=${OMARCHY_FORM_TIMEZONE_FALLBACK:-}
  if [[ -n $guess ]] && timedatectl list-timezones 2>/dev/null | grep -qxF -- "$guess"; then
    timezone=$guess
  else
    timezone=UTC
  fi
}

user_step() {
  spawn_detect_timezone
  username=admin
  password=$(head -c 64 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 40)
  password_hash=$(printf '%s' "$password" | openssl passwd -6 -stdin)
  hostname=$OMARCHY_HOSTNAME_DEFAULT
}

# The first time, a machine with exactly one installable drive skips the
# picker; the confirm that follows names that drive. "Change it" there opens
# the full picker.
eval "$(declare -f disk_form | sed '1s/^disk_form/spawn_upstream_disk_form/')"
disk_form() {
  if [[ -z ${spawn_disk_offered:-} ]]; then
    spawn_disk_offered=1
    local boot_source exclude_disk candidates
    boot_source=$(findmnt -no SOURCE /run/archiso/bootmnt 2>/dev/null || true)
    exclude_disk=$(get_root_disk "$boot_source")
    candidates=$(install_disk_candidates "$exclude_disk")
    if [[ $(grep -c . <<<"$candidates") == 1 ]]; then
      disk=$(head -n1 <<<"$candidates")
      return 0
    fi
  fi
  spawn_upstream_disk_form
}

select_installation() {
  while true; do
    clear_logo
    echo
    say "$(t overwrite.warning)"
    echo
    say --foreground 8 "$(get_disk_info "$disk")"
    echo
    if gum confirm --affirmative "$(t install.yes)" --negative "$(t common.change)" "$(t overwrite.prompt "$disk")"; then
      install_target="full_disk"
      encrypt_installation=false
      return 0
    fi
    spawn_disk_offered=1
    disk_form
  done
}
