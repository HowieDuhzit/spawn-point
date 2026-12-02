# The icon uses half-block glyphs, scaled to the terminal's actual cell aspect
# ratio so its proportions survive. No graphics protocol is needed. The mask is
# the Spawn mark from spawn-logo-1.svg (19 x 22): '#' is the body, '*' the
# spark. The whole mark shows dim, then fills with color from the bottom up as
# the install progresses.
ICON_COLS=19
ICON_ROWS=22
ICON_MASK=(
  "              *    "
  "              *    "
  "             ***   "
  "            *****  "
  "    ##    *********"
  "  ####      *****  "
  " #####       ***   "
  " #####        *    "
  "######        *    "
  "######             "
  "######   ##        "
  "######   ####      "
  " #####   #####     "
  " #####   #####     "
  "  ####   ######    "
  "    ##   ######    "
  "         ######    "
  "         ######    "
  "         #####     "
  "         #####     "
  "         ####      "
  "         ##        "
)
ICON_WIDTH=19
ICON_HEIGHT=11
CELL_WIDTH=8
CELL_HEIGHT=16
ICON_LEFT=1
ICON_STEPS=0
ICON_DRAWN=0
DISPLAY_PM=0
ICON_FRAME=""
declare -a ICON_ORDER=() ICON_TRACE=() ICON_FILL=()

build_icon() {
  local scale="$1" x y glyph
  ICON_WIDTH=$(( (ICON_COLS * scale * CELL_HEIGHT + CELL_WIDTH) / (2 * CELL_WIDTH) ))
  ICON_HEIGHT=$(((ICON_ROWS * scale + 1) / 2))
  ICON_ORDER=() ICON_TRACE=() ICON_FILL=()
  ICON_DRAWN=0
  for ((y=ICON_ROWS * scale - 1; y>=0; y--)); do
    for ((x=0; x<ICON_WIDTH; x++)); do
      glyph=${ICON_MASK[y / scale]:x * ICON_COLS / ICON_WIDTH:1}
      case $glyph in
        "#") ICON_FILL[y * ICON_WIDTH + x]=97 ;;
        "*") ICON_FILL[y * ICON_WIDTH + x]=33 ;;
        *) continue ;;
      esac
      ICON_ORDER+=("$((y * ICON_WIDTH + x))")
      ICON_TRACE[y * ICON_WIDTH + x]=${#ICON_ORDER[@]}
    done
  done
  ICON_STEPS=${#ICON_ORDER[@]}
}

# Append one cell with independently colored upper/lower pixels: dim until the
# fill reaches a pixel, then its own color.
icon_cell() {
  local pixel="$1" drawn="$2" solid="$3" upper=0 lower=0 step
  step=${ICON_TRACE[pixel]:-0}
  if (( step > 0 )); then
    upper=90
    (( solid || step <= drawn )) && upper=${ICON_FILL[pixel]}
  fi
  step=${ICON_TRACE[pixel + ICON_WIDTH]:-0}
  if (( step > 0 )); then
    lower=90
    (( solid || step <= drawn )) && lower=${ICON_FILL[pixel + ICON_WIDTH]}
  fi
  if (( upper == 0 && lower == 0 )); then
    ICON_FRAME+="${RESET} "
  elif (( upper == lower )); then
    ICON_FRAME+="${CSI}${upper};49m█"
  elif (( lower == 0 )); then
    ICON_FRAME+="${CSI}${upper};49m▀"
  elif (( upper == 0 )); then
    ICON_FRAME+="${CSI}${lower};49m▄"
  else
    ICON_FRAME+="${CSI}${upper};$((lower + 10))m▀"
  fi
}

