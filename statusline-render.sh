#!/bin/bash

cache_root="${XDG_CACHE_HOME:-}"
[[ "$cache_root" = /* ]] || cache_root="$HOME/.cache"
cache_dir="$cache_root/agent-statusline"
CODEX_HELPER="$HOME/.claude/codex_quota.py"

cache_mode() {
  stat -c '%a:%u' "$1" 2>/dev/null || stat -f '%Lp:%u' "$1"
}

if [ "${1:-}" = --doctor ]; then
  status=0
  if jq -ne '1 | isfinite' >/dev/null 2>&1; then
    jq --version
  else
    echo 'jq: missing or unsupported'
    status=1
  fi

  if [ -z "${STATUSLINE_TRUSTED_WORKSPACE:-}" ]; then
    echo 'Git: off (no trusted workspace configured)'
  else
    git_version=$(git --version 2>/dev/null)
    timer=$(command -v gtimeout || command -v timeout)
    if [[ "$git_version" =~ ^git\ version\ ([0-9]+)\.([0-9]+) ]] &&
       (( BASH_REMATCH[1] > 2 || (BASH_REMATCH[1] == 2 && BASH_REMATCH[2] >= 36) )) &&
       "$timer" -k 0.1s 0.25s true 2>/dev/null; then
      printf '%s with timeout\n' "$git_version"
    else
      echo 'Git: requires Git 2.36+ and timeout with fractional seconds and -k'
      status=1
    fi
    remaining="$STATUSLINE_TRUSTED_WORKSPACE:"
    while [ -n "$remaining" ]; do
      workspace=${remaining%%:*}
      remaining=${remaining#*:}
      physical=$(CDPATH='' cd -P -- "$workspace" 2>/dev/null && printf '%s.' "$PWD")
      if [[ "$workspace" != /* || "$physical" != "$workspace." ]] ||
         ! { [ -d "$workspace/.git" ] || [ -f "$workspace/.git" ]; }; then
        echo 'Git: a trust entry is not a physical worktree root'
        status=1
      fi
    done
  fi

  if [[ -L "$cache_dir" ]] ||
     { [[ -e "$cache_dir" ]] && [[ ! -d "$cache_dir" || $(cache_mode "$cache_dir") != "700:$EUID" ]]; }; then
    echo 'Spend cache: bypassed (requires an owner-only directory)'
    status=1
  elif [[ -d "$cache_dir" ]]; then
    echo 'Spend cache: ready'
  else
    echo 'Spend cache: created on first use'
  fi

  if [ ! -f "$CODEX_HELPER" ]; then
    echo 'Codex: optional helper absent'
  elif python3 -I -c '
import sys

path = sys.argv[1]
with open(path, "rb") as helper:
    compile(helper.read(), path, "exec")
' "$CODEX_HELPER" 2>/dev/null; then
    echo 'Codex: helper readable and syntax valid (offline)'
  else
    echo 'Codex: helper unreadable, invalid, or Python 3 unavailable'
    status=1
  fi
  exit "$status"
fi

input=$(cat)
NOW_EPOCH=$(date +%s)
[[ "$NOW_EPOCH" =~ ^(0|[1-9][0-9]{0,14})$ ]] || NOW_EPOCH=0

display_text() {
  printf '%s' "$1" | jq -Rsj 'gsub("[\\p{Cc}\u2028-\u202e\u2066-\u2069]"; "?")'
}

# ── Caveman State ────────────────────────────────────────
CAVEMAN_FLAG="$HOME/.claude/.caveman-active"
CAVEMAN_MODE=""
if [ -f "$CAVEMAN_FLAG" ]; then
  CAVEMAN_MODE=$(tr -d '[:space:]' < "$CAVEMAN_FLAG" 2>/dev/null | tr '[:lower:]' '[:upper:]')
  CAVEMAN_MODE=$(display_text "$CAVEMAN_MODE")
fi

# ── Ponytail State ───────────────────────────────────────
PONYTAIL_FLAG="$HOME/.claude/.ponytail-active"
PONYTAIL_MODE=""
if [ -f "$PONYTAIL_FLAG" ]; then
  PONYTAIL_MODE=$(head -n1 "$PONYTAIL_FLAG" 2>/dev/null | tr -d '[:space:]' | tr '[:lower:]' '[:upper:]')
  PONYTAIL_MODE=$(display_text "$PONYTAIL_MODE")
fi

# Theme colors and glyphs.
RESET=$'\033[0m'
DIM=$'\033[2m'
GRAY=$'\033[90m'
MAGENTA=$'\033[95m'
ORANGE=$'\033[38;5;208m'
LIME=$'\033[38;5;118m'
PONYTAIL_COLOR=$'\033[38;5;108m'

BOLD=""
BLUE=$'\033[94m' CYAN=$'\033[96m' TEAL=$'\033[38;5;36m'
GREEN=$'\033[92m' YELLOW=$'\033[93m' GOLD=$'\033[38;5;220m'
RED=$'\033[91m' PINK=$'\033[38;5;198m'
SEPARATOR='|' FOLDER_ICON='[/]' BRANCH_JOIN='@' BRANCH_ICON=''
MODEL_ICON='' COST_ICON='' TIME_ICON='' MONTH_ICON=''
CLAUDE_ICON="${ORANGE}(C)${RESET}" CODEX_ICON="${TEAL}</>${RESET}"
CONTEXT_FILL='#' CONTEXT_EMPTY='-' QUOTA_FILL='#' QUOTA_EMPTY='-'
BAR_OPEN='[' BAR_CLOSE=']' BAR_TIP='' RESET_LABEL='->'
AHEAD_ICON='^' BEHIND_ICON='v' CLEAN_LABEL='.'
STAGED_ICON='+' CHANGED_ICON='~' STAGED_SUFFIX='' CHANGED_SUFFIX='' NEW_SUFFIX=''
BADGE_COLOR="$ORANGE"

if [ "${STATUSLINE_THEME:-ascii}" = unicode ]; then
  BOLD=$'\033[1m'
  BLUE=$'\033[38;5;27m' CYAN=$'\033[38;5;33m' TEAL=$'\033[38;5;44m'
  GREEN=$'\033[38;5;82m' YELLOW=$'\033[38;5;226m' GOLD=$'\033[38;5;214m'
  RED=$'\033[38;5;196m' PINK=$'\033[38;5;202m'
  SEPARATOR='│' FOLDER_ICON='📁' BRANCH_JOIN='on' BRANCH_ICON='⎇ '
  MODEL_ICON='✦ ' COST_ICON='💰 ' TIME_ICON='⌛ ' MONTH_ICON='💳 '
  CLAUDE_ICON="${BOLD}${MAGENTA}✨${RESET}" CODEX_ICON='🧠'
  CONTEXT_FILL='█' CONTEXT_EMPTY='░' QUOTA_FILL='▪' QUOTA_EMPTY='·'
  BAR_OPEN='' BAR_CLOSE='' BAR_TIP='▶' RESET_LABEL='resets'
  AHEAD_ICON='↑' BEHIND_ICON='↓' CLEAN_LABEL='✔ clean'
  STAGED_ICON='●' CHANGED_ICON='✎' STAGED_SUFFIX='staged' CHANGED_SUFFIX='changed' NEW_SUFFIX='new'
  BADGE_COLOR="$YELLOW"
fi

QUOTA_COLORS=("$BLUE" "$CYAN" "$TEAL" "$GREEN" "$LIME" "$YELLOW" "$GOLD" "$ORANGE" "$MAGENTA" "$PINK" "$RED")
if [ "${STATUSLINE_THEME:-ascii}" = unicode ]; then
  QUOTA_COLORS=("$BLUE" "$CYAN" $'\033[38;5;39m' "$TEAL" "$GREEN" "$LIME" "$YELLOW" "$GOLD" "$ORANGE" "$PINK" "$RED")
fi

# NUL framing preserves workspace paths, including embedded or trailing newlines.
FIELDS=()
while IFS= read -r -d '' field; do FIELDS+=("$field"); done < <(
  jq -sj '
    def number(max): if type == "number" and . >= 0 and . <= max then . else null end;
    def uint: number(999999999999999) | if . != null and . == floor then floor else null end;
    def positive: uint | if . != null and . > 0 then . else "" end;
    def pct: if type == "number" then floor else . end;
    def text(default):
      if type == "string" then gsub("[\\p{Cc}\u2028-\u202e\u2066-\u2069]"; "?")
      else default end;
    def path: if type == "string" and (index("\u0000") == null) then . else "" end;
    .[0] | [
      ((try .model.display_name catch null) | text("unknown")),
      ((try .context_window.used_percentage catch null) | number(100) // 0 | floor),
      ((try .context_window.context_window_size catch null) | uint // 0),
      ((try .cost.total_cost_usd catch null) | number(999999999999999) // 0),
      ((try .cost.total_duration_ms catch null) | uint // 0),
      ((try .cost.total_lines_added catch null) | uint // 0),
      ((try .cost.total_lines_removed catch null) | uint // 0),
      ((try .workspace.current_dir catch null) | path),
      ((try .workspace.project_dir catch null) | path),
      ((try .workspace.git_worktree catch null) | text("")),
      ((try .rate_limits.five_hour.used_percentage catch null) | number(100) // "" | pct),
      ((try .rate_limits.five_hour.resets_at catch null) | positive),
      ((try .rate_limits.seven_day.used_percentage catch null) | number(100) // "" | pct),
      ((try .rate_limits.seven_day.resets_at catch null) | positive),
      ((try .session_name catch null) | text(""))
    ][] | tostring, "\u0000"
  ' <<< "$input" 2>/dev/null
)
MODEL="${FIELDS[0]:-unknown}"
CTX_PCT="${FIELDS[1]:-0}"
CTX_SIZE="${FIELDS[2]:-0}"
COST="${FIELDS[3]:-0}"
DURATION_MS="${FIELDS[4]:-0}"
LINES_ADD="${FIELDS[5]:-0}"
LINES_DEL="${FIELDS[6]:-0}"
CWD="${FIELDS[7]:-}"
PROJECT_DIR="${FIELDS[8]:-}"
WORKTREE="${FIELDS[9]:-}"
RL5H_PCT="${FIELDS[10]:-}"
RL5H_RESET="${FIELDS[11]:-}"
RL7D_PCT="${FIELDS[12]:-}"
RL7D_RESET="${FIELDS[13]:-}"
SESSION_NAME="${FIELDS[14]:-}"

# ── Derived Values ───────────────────────────────────────
COST_FMT=$(LC_ALL=C awk -v cost="$COST" 'BEGIN { printf "%.3f", cost }')

DURATION_SEC=$(( DURATION_MS / 1000 ))
if [ "$DURATION_SEC" -ge 3600 ]; then
  DURATION_FMT=$(printf "%dh%02dm" "$(( DURATION_SEC / 3600 ))" "$(( (DURATION_SEC % 3600) / 60 ))")
elif [ "$DURATION_SEC" -ge 60 ]; then
  DURATION_FMT=$(printf "%dm%02ds" "$(( DURATION_SEC / 60 ))" "$(( DURATION_SEC % 60 ))")
else
  DURATION_FMT="${DURATION_SEC}s"
fi

if [ "$CTX_SIZE" -ge 1000000 ]; then
  CTX_SIZE_FMT="1M"
elif [ "$CTX_SIZE" -ge 1000 ]; then
  CTX_SIZE_FMT="$(( CTX_SIZE / 1000 ))k"
else
  CTX_SIZE_FMT="${CTX_SIZE}"
fi

BAR_WIDTH=12
FILLED=$(( (CTX_PCT * BAR_WIDTH + 50) / 100 ))
[ "$FILLED" -gt "$BAR_WIDTH" ] && FILLED="$BAR_WIDTH"
[ "$FILLED" -lt 0 ] && FILLED=0
EMPTY=$(( BAR_WIDTH - FILLED ))
BAR_FILLED=""
BAR_EMPTY=""
i=0
while [ "$i" -lt "$FILLED" ]; do BAR_FILLED+="$CONTEXT_FILL"; i=$(( i + 1 )); done
i=0
while [ "$i" -lt "$EMPTY" ]; do BAR_EMPTY+="$CONTEXT_EMPTY"; i=$(( i + 1 )); done

if [ -n "$BAR_TIP" ] && [ "$CTX_PCT" -ge 98 ]; then
  BAR_FILLED="${BAR_FILLED%?}$BAR_TIP"
fi

if [ "$CTX_PCT" -lt 25 ]; then
  CTX_COLOR="$CYAN"
elif [ "$CTX_PCT" -lt 50 ]; then
  CTX_COLOR="$GREEN"
elif [ "$CTX_PCT" -lt 70 ]; then
  CTX_COLOR="$YELLOW"
elif [ "$CTX_PCT" -lt 85 ]; then
  CTX_COLOR="$MAGENTA"
else
  CTX_COLOR="$RED"
fi

COST_INT="${COST_FMT%%.*}"
if [ "${COST_INT:-0}" -ge 5 ] 2>/dev/null; then
  COST_COLOR="$RED"
elif [ "${COST_INT:-0}" -ge 1 ] 2>/dev/null; then
  COST_COLOR="$YELLOW"
else
  COST_COLOR="$GREEN"
fi

# ── Git Info ─────────────────────────────────────────────
GIT_WORKSPACE="${CWD:-$PROJECT_DIR}"
GIT_BRANCH=""
GIT_STAGED=0
GIT_UNSTAGED=0
GIT_UNTRACKED=0
GIT_AHEAD=0
GIT_BEHIND=0
GIT_STATE=none

if [ -d "$GIT_WORKSPACE" ] && { [ -d "$GIT_WORKSPACE/.git" ] || [ -f "$GIT_WORKSPACE/.git" ]; }; then
  GIT_STATE=off
fi
# The sentinel preserves trailing newlines in the physical workspace path.
physical_workspace=$(CDPATH='' cd -P -- "$GIT_WORKSPACE" 2>/dev/null && printf '%s.' "$PWD")
physical_workspace=${physical_workspace%.}
if [ "$GIT_STATE" = off ] &&
   [[ ":${STATUSLINE_TRUSTED_WORKSPACE:-}:" = *":$physical_workspace:"* ]] &&
   [[ -n "$physical_workspace" && "$physical_workspace" != *:* ]] &&
   { [ -d "$physical_workspace/.git" ] || [ -f "$physical_workspace/.git" ]; }; then
  if GIT_STATUS=$(
    set -o pipefail
    unset GIT_DIR GIT_WORK_TREE GIT_COMMON_DIR GIT_INDEX_FILE
    GIT_TIMEOUT=$(command -v gtimeout || command -v timeout) || exit 1
    LC_ALL=C "$GIT_TIMEOUT" -k 0.1s 0.25s git -C "$physical_workspace" \
      --no-optional-locks -c core.fsmonitor=false status \
      --porcelain=v2 --branch --ahead-behind --untracked-files=normal 2>&1 |
      awk 'NR > 1000 {exit 1} {print}'
  ) 2>/dev/null; then
    GIT_STATE=ok
    GIT_OID=""
    while IFS= read -r line; do
      case "$line" in
        "# branch.oid "*) GIT_OID="${line#'# branch.oid '}" ;;
        "# branch.head "*) GIT_BRANCH="${line#'# branch.head '}" ;;
        "# branch.ab "*)
          if [[ "${line#'# branch.ab '}" =~ ^\+([0-9]+)[[:space:]]-([0-9]+)$ ]]; then
            GIT_AHEAD="${BASH_REMATCH[1]}"
            GIT_BEHIND="${BASH_REMATCH[2]}"
          fi
          ;;
        "1 "*|"2 "*|"u "*)
          [ "${line:2:1}" != "." ] && GIT_STAGED=$(( GIT_STAGED + 1 ))
          [ "${line:3:1}" != "." ] && GIT_UNSTAGED=$(( GIT_UNSTAGED + 1 ))
          ;;
        "? "*) GIT_UNTRACKED=$(( GIT_UNTRACKED + 1 )) ;;
      esac
    done <<< "$GIT_STATUS"
    [ "$GIT_BRANCH" = "(detached)" ] && GIT_BRANCH="${GIT_OID:0:7}"
  else
    case "$GIT_STATUS" in
      "fatal: not a git repository (or any of the parent directories): .git" | \
      "fatal: not a git repository (or any parent up to mount point "*) ;;
      *) GIT_STATE=unknown ;;
    esac
  fi
fi

# ── Model short name ─────────────────────────────────────
MODEL_SHORT="${MODEL#Claude }"
MODEL_SHORT="${MODEL_SHORT#claude-}"

# ── Folder name ──────────────────────────────────────────
FOLDER="${CWD##*/}"
[ -z "$FOLDER" ] && FOLDER="${PROJECT_DIR##*/}"
FOLDER=$(display_text "$FOLDER")
GIT_BRANCH=$(display_text "$GIT_BRANCH")

# ── Line 1: Model · Context · Cost · Time ────────────────
SEP="${GRAY} ${SEPARATOR} ${RESET}"
CTX_PCT_FMT=$(printf "%3d%%" "$CTX_PCT")

[ -z "$BAR_TIP" ] || CTX_PCT_FMT="$CTX_PCT%"

LINE1=""
if [ -n "$CAVEMAN_MODE" ]; then
  if [ "$CAVEMAN_MODE" = "FULL" ]; then
    LINE1+="${BOLD}${BADGE_COLOR}[CAVEMAN]${RESET}"
  else
    LINE1+="${BOLD}${BADGE_COLOR}[CAVEMAN:${CAVEMAN_MODE}]${RESET}"
  fi
  LINE1+="$SEP"
fi
if [ -n "$PONYTAIL_MODE" ]; then
  if [ "$PONYTAIL_MODE" = "FULL" ]; then
    LINE1+="${BOLD}${PONYTAIL_COLOR}[PONYTAIL]${RESET}"
  else
    LINE1+="${BOLD}${PONYTAIL_COLOR}[PONYTAIL:${PONYTAIL_MODE}]${RESET}"
  fi
  LINE1+="$SEP"
fi
LINE1+="${BOLD}${MAGENTA}${MODEL_ICON}${MODEL_SHORT}${RESET}"
LINE1+="$SEP"
LINE1+="${CTX_COLOR}${BOLD}${BAR_OPEN}${BAR_FILLED}${BAR_EMPTY}${BAR_CLOSE} ${CTX_PCT_FMT}${RESET}${GRAY}/${CTX_SIZE_FMT}${RESET}"
LINE1+="$SEP"
LINE1+="${COST_COLOR}${COST_ICON}\$${COST_FMT}${RESET}"
LINE1+="$SEP"
LINE1+="${GRAY}${TIME_ICON}${DURATION_FMT}${RESET}"

if [ "$LINES_ADD" -gt 0 ] || [ "$LINES_DEL" -gt 0 ]; then
  LINE1+="$SEP"
  LINE1+="${GREEN}+${LINES_ADD}${RESET}${GRAY}/${RESET}${RED}-${LINES_DEL}${RESET}"
fi

# ── Line 2: Git ───────────────────────────────────────────
LINE2=""
if [ "$GIT_STATE" = ok ]; then
  LINE2+="${BOLD}${BLUE}${FOLDER_ICON} ${FOLDER}${RESET}"
  LINE2+=" ${GRAY}${BRANCH_JOIN}${RESET} "

  if [ -n "$WORKTREE" ]; then
    LINE2+="${CYAN}${BRANCH_ICON}${GIT_BRANCH}${RESET}${GRAY}[wt:${WORKTREE}]${RESET}"
  else
    LINE2+="${CYAN}${BRANCH_ICON}${GIT_BRANCH}${RESET}"
  fi

  if [ "$GIT_AHEAD" -gt 0 ] && [ "$GIT_BEHIND" -gt 0 ]; then
    LINE2+=" ${YELLOW}${AHEAD_ICON}${GIT_AHEAD}${BEHIND_ICON}${GIT_BEHIND}${RESET}"
  elif [ "$GIT_AHEAD" -gt 0 ]; then
    LINE2+=" ${GREEN}${AHEAD_ICON}${GIT_AHEAD}${RESET}"
  elif [ "$GIT_BEHIND" -gt 0 ]; then
    LINE2+=" ${RED}${BEHIND_ICON}${GIT_BEHIND}${RESET}"
  fi

  LINE2+="$SEP"

  GIT_PARTS=""
  [ "$GIT_STAGED" -gt 0 ]    && GIT_PARTS+="${GREEN}${STAGED_ICON}${GIT_STAGED}${STAGED_SUFFIX}${RESET} "
  [ "$GIT_UNSTAGED" -gt 0 ]  && GIT_PARTS+="${YELLOW}${CHANGED_ICON}${GIT_UNSTAGED}${CHANGED_SUFFIX}${RESET} "
  [ "$GIT_UNTRACKED" -gt 0 ] && GIT_PARTS+="${GRAY}?${GIT_UNTRACKED}${NEW_SUFFIX}${RESET} "

  if [ -n "$GIT_PARTS" ]; then
    LINE2+="$GIT_PARTS"
  else
    LINE2+="${GREEN}${CLEAN_LABEL}${RESET}"
  fi
else
  GIT_LABEL="no git"
  [ "$GIT_STATE" = off ] && GIT_LABEL="git off"
  [ "$GIT_STATE" = unknown ] && GIT_LABEL="git unknown"
  LINE2+="${BOLD}${BLUE}${FOLDER_ICON} ${FOLDER}${RESET}${GRAY} (${GIT_LABEL})${RESET}"
fi

[ -n "$SESSION_NAME" ] && LINE2+="${SEP}${GRAY}#${SESSION_NAME}${RESET}"

# ── Line 3: Usage / Rate Limits ──────────────────────────
LINE3=""

fmt_reset() {
  local reset_at="$1"
  [[ "$reset_at" =~ ^[1-9][0-9]{0,15}$ ]] || return
  local secs=$(( reset_at - NOW_EPOCH ))
  [ "$secs" -le 0 ] && printf "%6s" "now" && return
  local d=$(( secs / 86400 ))
  local h=$(( (secs % 86400) / 3600 ))
  local m=$(( (secs % 3600) / 60 ))
  if   [ "$d" -gt 0 ]; then printf "%6s" "${d}d${h}h"
  elif [ "$h" -gt 0 ]; then printf "%6s" "${h}h${m}m"
  else printf "%6s" "${m}m"; fi
}

# " cap ~38m" when the pace so far would hit 100% before the window resets.
fmt_cap() {
  local pct="$1" reset_at="${2:-0}" window="${3:-0}"
  [ "$window" -gt 0 ] && [ "$pct" -ge 10 ] && [ "$reset_at" -gt "$NOW_EPOCH" ] || return 0
  local remaining=$(( reset_at - NOW_EPOCH ))
  local elapsed=$(( window - remaining ))
  [ "$elapsed" -ge $(( window / 10 )) ] || return 0
  local eta=$(( elapsed * (100 - pct) / pct ))
  [ "$pct" -lt 100 ] && [ "$eta" -lt "$remaining" ] || return 0
  printf ' %scap ~%s%s' "$GRAY" "$(fmt_reset $(( NOW_EPOCH + eta )) | tr -d ' ')" "$RESET"
}

rl_bar() {
  local pct_int="$1"
  local filled=$(( (pct_int * 8 + 50) / 100 ))
  [ "$filled" -gt 8 ] && filled=8
  [ "$filled" -lt 0 ] && filled=0
  local empty=$(( 8 - filled ))
  local bar=""
  local i=0
  while [ "$i" -lt "$filled" ]; do bar+="$QUOTA_FILL"; i=$(( i + 1 )); done
  i=0
  while [ "$i" -lt "$empty" ]; do bar+="$QUOTA_EMPTY"; i=$(( i + 1 )); done
  if [ -n "$BAR_TIP" ] && [ "$pct_int" -ge 98 ]; then
    bar="${bar%?}$BAR_TIP"
  fi
  echo "$bar"
}

rl_color() {
  local pct_int="$1"
  if   [ "$pct_int" -ge 98 ]; then echo "${QUOTA_COLORS[10]}"
  elif [ "$pct_int" -ge 90 ]; then echo "${QUOTA_COLORS[9]}"
  elif [ "$pct_int" -ge 80 ]; then echo "${QUOTA_COLORS[8]}"
  elif [ "$pct_int" -ge 70 ]; then echo "${QUOTA_COLORS[7]}"
  elif [ "$pct_int" -ge 60 ]; then echo "${QUOTA_COLORS[6]}"
  elif [ "$pct_int" -ge 50 ]; then echo "${QUOTA_COLORS[5]}"
  elif [ "$pct_int" -ge 40 ]; then echo "${QUOTA_COLORS[4]}"
  elif [ "$pct_int" -ge 30 ]; then echo "${QUOTA_COLORS[3]}"
  elif [ "$pct_int" -ge 20 ]; then echo "${QUOTA_COLORS[2]}"
  elif [ "$pct_int" -ge 10 ]; then echo "${QUOTA_COLORS[1]}"
  else echo "${QUOTA_COLORS[0]}"; fi
}

rl_color_timed() {
  local usage_int="$1"
  local reset_at="${2:-0}"
  local window="${3:-0}"
  if [ "$reset_at" -gt "$NOW_EPOCH" ] && [ "$window" -gt 0 ]; then
    local elapsed=$(( window - (reset_at - NOW_EPOCH) ))
    [ "$elapsed" -lt 0 ] && elapsed=0
    local time_pct=$(( elapsed * 100 / window ))
    local delta=$(( usage_int - time_pct ))
    if   [ "$delta" -gt 40 ]; then echo "${QUOTA_COLORS[10]}"
    elif [ "$delta" -gt 30 ]; then echo "${QUOTA_COLORS[9]}"
    elif [ "$delta" -gt 22 ]; then echo "${QUOTA_COLORS[8]}"
    elif [ "$delta" -gt 15 ]; then echo "${QUOTA_COLORS[7]}"
    elif [ "$delta" -gt 8 ]; then echo "${QUOTA_COLORS[6]}"
    elif [ "$delta" -gt 2 ]; then echo "${QUOTA_COLORS[5]}"
    elif [ "$delta" -gt -4 ]; then echo "${QUOTA_COLORS[4]}"
    elif [ "$delta" -gt -10 ]; then echo "${QUOTA_COLORS[3]}"
    elif [ "$delta" -gt -18 ]; then echo "${QUOTA_COLORS[2]}"
    elif [ "$delta" -gt -28 ]; then echo "${QUOTA_COLORS[1]}"
    else echo "${QUOTA_COLORS[0]}"; fi
  else
    rl_color "$1"
  fi
}

fmt_pct() {
  printf "%3d%%" "$1"
}

if [ -n "$RL5H_PCT" ]; then
  RL5H_COLOR=$(rl_color_timed "$RL5H_PCT" "$RL5H_RESET" 18000)
  RL5H_BAR=$(rl_bar "$RL5H_PCT")
  RL5H_RESET_FMT=""
  [ -n "$RL5H_RESET" ] && RL5H_RESET_FMT=" ${GRAY}${RESET_LABEL}${RESET} ${CYAN}$(fmt_reset "$RL5H_RESET")${RESET}$(fmt_cap "$RL5H_PCT" "$RL5H_RESET" 18000)"
  LINE3+="${GRAY}5h ${RESET}${RL5H_COLOR}${BAR_OPEN}${RL5H_BAR}${BAR_CLOSE} $(fmt_pct "$RL5H_PCT")${RESET}${RL5H_RESET_FMT}"
fi

if [ -n "$RL7D_PCT" ]; then
  RL7D_COLOR=$(rl_color_timed "$RL7D_PCT" "$RL7D_RESET" 604800)
  RL7D_BAR=$(rl_bar "$RL7D_PCT")
  RL7D_RESET_FMT=""
  [ -n "$RL7D_RESET" ] && RL7D_RESET_FMT=" ${GRAY}${RESET_LABEL}${RESET} ${CYAN}$(fmt_reset "$RL7D_RESET")${RESET}$(fmt_cap "$RL7D_PCT" "$RL7D_RESET" 604800)"
  [ -n "$LINE3" ] && LINE3+="$SEP"
  LINE3+="${GRAY}7d ${RESET}${RL7D_COLOR}${BAR_OPEN}${RL7D_BAR}${BAR_CLOSE} $(fmt_pct "$RL7D_PCT")${RESET}${RL7D_RESET_FMT}"
fi

if [ -z "$LINE3" ]; then
  LINE3+="${GRAY}5h ${RESET}${GRAY}${BAR_OPEN}$(rl_bar 0)${BAR_CLOSE} ---%${RESET} ${GRAY}${RESET_LABEL}${RESET} ${CYAN}    --${RESET}"
  LINE3+="$SEP"
  LINE3+="${GRAY}7d ${RESET}${GRAY}${BAR_OPEN}$(rl_bar 0)${BAR_CLOSE} ---%${RESET} ${GRAY}${RESET_LABEL}${RESET} ${CYAN}    --${RESET}"
fi

# ── Monthly spend from ~/.claude/usage.jsonl ─────────────
sum_monthly_spend() {
  local total last_byte complete_lines=-1
  last_byte=$(tail -c 1 "$USAGE_FILE" | od -An -tu1) || return 1
  if [[ -n "$last_byte" && ! "$last_byte" =~ ^[[:space:]]*10$ ]]; then
    complete_lines=$(wc -l < "$USAGE_FILE") || return 1
  fi
  total=$(jq -nRe --arg month "$THIS_MONTH" --argjson complete "$((complete_lines))" '
    def valid_cost: type == "number" and isfinite and (isnan | not) and . >= 0;
    def parse($line; $partial):
      try ($line | fromjson) catch
        (if $partial or ($line | test("^\\s*$")) then {} else error(.) end);
    def records:
      if $complete < 0 then inputs | parse(.; false)
      else foreach inputs as $line (0; . + 1; parse($line; . == $complete + 1))
      end;
    reduce records as $record (0;
      if ($record | type) != "object" then error("Expected a usage record")
        elif ($record.timestamp | type == "string" and startswith($month)) then
          . + ($record | if .costUSD | valid_cost then .costUSD
                         elif .cost_usd | valid_cost then .cost_usd else 0 end)
        else . end)
    | select(valid_cost)
  ' "$USAGE_FILE" 2>/dev/null) || return 1
  LC_ALL=C awk -v cost="$total" 'BEGIN { printf "%.3f", cost }'
}

monthly_spend() (
  local mode total temp version stamp month cost ident current
  current=$(stat -c '%s:%Y' "$USAGE_FILE" 2>/dev/null || stat -f '%z:%m' "$USAGE_FILE" 2>/dev/null)
  if [[ "$cache_dir" != /* ]] ||
     ! (umask 077; mkdir -p -- "$cache_dir") ||
     [[ -L "$cache_dir" ]] ||
     ! cd -P -- "$cache_dir"; then
    sum_monthly_spend
    return
  fi

  # Check the directory after cd and keep cache operations relative to it.
  mode=$(cache_mode .)
  if [[ "$mode" != "700:$EUID" ]]; then
    sum_monthly_spend
    return
  fi

  if [[ -f monthly-spend && ! -L monthly-spend ]] &&
     IFS='|' read -r version stamp month cost ident < monthly-spend &&
     [[ "$version" = 3 && "$month" = "$THIS_MONTH" &&
        "$stamp" =~ ^(0|[1-9][0-9]{0,14})$ && "$cost" =~ ^[0-9]+[.][0-9]{3}$ ]] &&
     (( stamp <= NOW_EPOCH )) &&
     # Unchanged file (size+mtime) keeps the total; otherwise recompute after 60s.
     { (( NOW_EPOCH - stamp < 60 )) || [[ -n "$current" && "$ident" = "$current" ]]; }; then
    printf '%s' "$cost"
    return
  fi

  total=$(sum_monthly_spend) || return 1
  if [[ ! -e monthly-spend || -f monthly-spend ]] && [[ ! -L monthly-spend ]] &&
     temp=$(mktemp ./monthly-spend.XXXXXXXX); then
    if ! printf '3|%s|%s|%s|%s\n' "$NOW_EPOCH" "$THIS_MONTH" "$total" "$current" > "$temp" ||
       ! mv -f -- "$temp" monthly-spend; then
      rm -f -- "$temp"
    fi
  fi
  printf '%s' "$total"
)

USAGE_FILE="$HOME/.claude/usage.jsonl"
if [ -f "$USAGE_FILE" ]; then
  THIS_MONTH=$(date -u +%Y-%m)
  MONTHLY_COST=$(monthly_spend 2>/dev/null)
  if [[ "$MONTHLY_COST" =~ ^[0-9]+[.][0-9]{3}$ ]] && [ "$MONTHLY_COST" != "0.000" ]; then
    MONTHLY_INT="${MONTHLY_COST%%.*}"
    if   [[ ${#MONTHLY_INT} -gt 2 || "$MONTHLY_INT" -ge 50 ]]; then MONTHLY_COLOR="$RED"
    elif [[ "$MONTHLY_INT" -ge 20 ]]; then MONTHLY_COLOR="$YELLOW"
    else MONTHLY_COLOR="$GREEN"; fi
    [ -n "$LINE3" ] && LINE3+="$SEP"
    LINE3+="${GRAY}$(date -u +%b) ${RESET}${MONTHLY_COLOR}${MONTH_ICON}\$${MONTHLY_COST}${RESET}"
  fi
fi

[ -n "$LINE3" ] && LINE3="${CLAUDE_ICON} ${LINE3}"

# ── Line 4: Codex Quota ───────────────────────────────────
LINE4=""
if [ -f "$CODEX_HELPER" ]; then
  CODEX_QUOTA=$(python3 -I -c '
import runpy
import sys

render = runpy.run_path(sys.argv[1]).get("render_cached")
if render is not None:
    render()
' "$CODEX_HELPER" 2>/dev/null)
  while IFS='|' read -r label pct reset_at window freshness; do
    if [ -n "$LINE4" ]; then
      LINE4+="$SEP"
    else
      LINE4+="${CODEX_ICON} "
      [ "$freshness" != stale ] || LINE4+="${DIM}(stale)${RESET} "
    fi
    color=$(rl_color_timed "$pct" "$reset_at" "$window")
    bar=$(rl_bar "$pct")
    LINE4+="${GRAY}${label} ${RESET}${color}${BAR_OPEN}${bar}${BAR_CLOSE} $(fmt_pct "$pct")${RESET}"
    if [ "$reset_at" -gt 0 ]; then
      LINE4+=" ${GRAY}${RESET_LABEL}${RESET} ${CYAN}$(fmt_reset "$reset_at")${RESET}$(fmt_cap "$pct" "$reset_at" "$window")"
    fi
  done < <(jq -r '
    def uint(max):
      if type == "number" and . >= 0 and . <= max and . == floor then floor else 0 end;
    . as $quota
    | ("primary", "secondary") as $key
    | select($quota["has_" + $key] == true)
    | ($quota[$key + "_pct"] | select(type == "number" and . >= 0 and . <= 100) | floor) as $pct
    | ($quota[$key + "_window_secs"] | uint(999999999)) as $window
    | ($quota[$key + "_reset_at"] | uint(999999999999999)) as $reset
    | ($quota._cached_at | if type == "number" then floor else 0 end | uint(999999999999999)) as $sample
    | ($quota[$key + "_reset_secs"] | uint(999999999)) as $relative
    | [
        (if $window == 18000 then "5h" elif $window == 604800 then "7d" else $key end),
        $pct,
        (if $reset > 0 then $reset elif $sample > 0 and $relative > 0 then $sample + $relative else 0 end),
        $window,
        (if $quota.stale == true then "stale" else "fresh" end)
      ] | join("|")
  ' <<< "$CODEX_QUOTA" 2>/dev/null)
fi

# ── Output ────────────────────────────────────────────────
printf '%s\n' "$LINE1" "$LINE2"
[ -z "$LINE3" ] || printf '%s\n' "$LINE3"
[ -z "$LINE4" ] || printf '%s\n' "$LINE4"
