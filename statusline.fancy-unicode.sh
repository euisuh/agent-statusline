#!/bin/bash
# ✨ Fancy Claude Code Status Line
# Install: chmod +x ~/.claude/statusline.sh
# Settings: { "statusLine": { "type": "command", "command": "~/.claude/statusline.sh", "padding": 0, "refreshInterval": 60 } }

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

# ── Colors ──────────────────────────────────────────────
RESET=$'\033[0m'
BOLD=$'\033[1m'
DIM=$'\033[2m'

# Foregrounds
WHITE=$'\033[97m'
GRAY=$'\033[90m'
MAGENTA=$'\033[95m'
# Spectrum (blue→cyan→teal→green→lime→yellow→gold→orange→scarlet→red)
BLUE=$'\033[38;5;27m'
CYAN=$'\033[38;5;33m'
SKY=$'\033[38;5;39m'
TEAL=$'\033[38;5;44m'
GREEN=$'\033[38;5;82m'
LIME=$'\033[38;5;118m'
YELLOW=$'\033[38;5;226m'
GOLD=$'\033[38;5;214m'
ORANGE=$'\033[38;5;208m'
SCARLET=$'\033[38;5;202m'
RED=$'\033[38;5;196m'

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
      ((try .rate_limits.seven_day.resets_at catch null) | positive)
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

# ── Derived Values ───────────────────────────────────────
# Format cost
COST_FMT=$(LC_ALL=C awk -v cost="$COST" 'BEGIN { printf "%.3f", cost }')

# Format duration
DURATION_SEC=$(( DURATION_MS / 1000 ))
if [ "$DURATION_SEC" -ge 3600 ]; then
  DURATION_FMT="$(( DURATION_SEC / 3600 ))h$(( (DURATION_SEC % 3600) / 60 ))m"
elif [ "$DURATION_SEC" -ge 60 ]; then
  DURATION_FMT="$(( DURATION_SEC / 60 ))m$(( DURATION_SEC % 60 ))s"
else
  DURATION_FMT="${DURATION_SEC}s"
fi

# Context window size in k
if [ "$CTX_SIZE" -ge 1000000 ]; then
  CTX_SIZE_FMT="1M"
elif [ "$CTX_SIZE" -ge 1000 ]; then
  CTX_SIZE_FMT="$(( CTX_SIZE / 1000 ))k"
else
  CTX_SIZE_FMT="${CTX_SIZE}"
fi

# Context bar (12 chars wide)
BAR_WIDTH=12
FILLED=$(( (CTX_PCT * BAR_WIDTH + 50) / 100 ))
[ "$FILLED" -gt "$BAR_WIDTH" ] && FILLED="$BAR_WIDTH"
[ "$FILLED" -lt 0 ] && FILLED=0
EMPTY=$(( BAR_WIDTH - FILLED ))
BAR_FILLED=""
BAR_EMPTY=""
if [ "$CTX_PCT" -ge 98 ]; then
  i=0; while [ "$i" -lt $(( BAR_WIDTH - 1 )) ]; do BAR_FILLED+="█"; i=$(( i + 1 )); done
  BAR_FILLED+="▶"
else
  i=0; while [ "$i" -lt "$FILLED" ]; do BAR_FILLED+="█"; i=$(( i + 1 )); done
  i=0; while [ "$i" -lt "$EMPTY" ]; do BAR_EMPTY+="░"; i=$(( i + 1 )); done
fi

# Context color based on usage, five stages from plenty left to nearly full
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

# Cost color
COST_INT=$(echo "$COST" | cut -d. -f1)
if [ "$COST_INT" -ge 5 ]; then
  COST_COLOR="$RED"
elif [ "$COST_INT" -ge 1 ]; then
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

if [ -n "${STATUSLINE_TRUSTED_WORKSPACE:-}" ] && [ -d "$GIT_WORKSPACE" ] &&
   (CDPATH= cd -P -- "$GIT_WORKSPACE" >/dev/null 2>&1 &&
    [ "$PWD" = "$STATUSLINE_TRUSTED_WORKSPACE" ] && { [ -d .git ] || [ -f .git ]; }); then
  if GIT_STATUS=$(
    set -o pipefail
    unset GIT_DIR GIT_WORK_TREE GIT_COMMON_DIR GIT_INDEX_FILE
    GIT_TIMEOUT=$(command -v gtimeout || command -v timeout) || exit 1
    LC_ALL=C "$GIT_TIMEOUT" -k 0.1s 0.25s git -C "$STATUSLINE_TRUSTED_WORKSPACE" \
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
# Strip redundant prefixes for cleaner display
MODEL_SHORT=$(printf '%s\n' "$MODEL" | sed 's/Claude //I' | sed 's/claude-//I')

# ── Folder name ──────────────────────────────────────────
FOLDER="${CWD##*/}"
[ -z "$FOLDER" ] && FOLDER="${PROJECT_DIR##*/}"
FOLDER=$(display_text "$FOLDER")
GIT_BRANCH=$(display_text "$GIT_BRANCH")

# ── Line 1: Model · Context · Cost · Time ────────────────
SEP="${GRAY} │ ${RESET}"

LINE1=""
if [ -n "$CAVEMAN_MODE" ]; then
  if [ "$CAVEMAN_MODE" = "FULL" ]; then
    LINE1+="${BOLD}${YELLOW}[CAVEMAN]${RESET}"
  else
    LINE1+="${BOLD}${YELLOW}[CAVEMAN:${CAVEMAN_MODE}]${RESET}"
  fi
  LINE1+="$SEP"
fi
LINE1+="${BOLD}${MAGENTA}✦ ${MODEL_SHORT}${RESET}"
LINE1+="$SEP"
LINE1+="${CTX_COLOR}${BOLD}${BAR_FILLED}${BAR_EMPTY}${RESET} ${CTX_COLOR}${CTX_PCT}%${RESET}${GRAY}/${CTX_SIZE_FMT}${RESET}"
LINE1+="$SEP"
LINE1+="${COST_COLOR}💰 \$${COST_FMT}${RESET}"
LINE1+="$SEP"
LINE1+="${GRAY}⌛ ${DURATION_FMT}${RESET}"

# Lines changed (only show if non-zero)
if [ "$LINES_ADD" -gt 0 ] || [ "$LINES_DEL" -gt 0 ]; then
  LINE1+="$SEP"
  LINE1+="${GREEN}+${LINES_ADD}${RESET}${GRAY}/${RESET}${RED}-${LINES_DEL}${RESET}"
fi

# ── Line 2: Git ───────────────────────────────────────────
LINE2=""
if [ "$GIT_STATE" = ok ]; then
  # Folder + branch
  LINE2+="${BOLD}${BLUE}📁 ${FOLDER}${RESET}"
  LINE2+=" ${GRAY}on${RESET} "
  
  # Worktree indicator
  if [ -n "$WORKTREE" ]; then
    LINE2+="${CYAN}⎇ ${GIT_BRANCH}${RESET}${GRAY}[wt:${WORKTREE}]${RESET}"
  else
    LINE2+="${CYAN}⎇ ${GIT_BRANCH}${RESET}"
  fi

  # Ahead/behind
  if [ "$GIT_AHEAD" -gt 0 ] && [ "$GIT_BEHIND" -gt 0 ]; then
    LINE2+=" ${YELLOW}↑${GIT_AHEAD}↓${GIT_BEHIND}${RESET}"
  elif [ "$GIT_AHEAD" -gt 0 ]; then
    LINE2+=" ${GREEN}↑${GIT_AHEAD}${RESET}"
  elif [ "$GIT_BEHIND" -gt 0 ]; then
    LINE2+=" ${RED}↓${GIT_BEHIND}${RESET}"
  fi

  LINE2+="$SEP"

  # Staged / unstaged / untracked — only non-zero
  GIT_PARTS=""
  [ "$GIT_STAGED" -gt 0 ]   && GIT_PARTS+="${GREEN}●${GIT_STAGED}staged${RESET} "
  [ "$GIT_UNSTAGED" -gt 0 ] && GIT_PARTS+="${YELLOW}✎${GIT_UNSTAGED}changed${RESET} "
  [ "$GIT_UNTRACKED" -gt 0 ]&& GIT_PARTS+="${GRAY}?${GIT_UNTRACKED}new${RESET} "

  if [ -n "$GIT_PARTS" ]; then
    LINE2+="$GIT_PARTS"
  else
    LINE2+="${GREEN}✔ clean${RESET}"
  fi
else
  # No git — just show folder
  GIT_LABEL="no git"
  [ "$GIT_STATE" = unknown ] && GIT_LABEL="git unknown"
  LINE2+="${BOLD}${BLUE}📁 ${FOLDER}${RESET}${GRAY} (${GIT_LABEL})${RESET}"
fi

# ── Line 3: Usage / Rate Limits ─────────────────────────
LINE3=""

# Helper: format seconds until reset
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

# Helper: rate limit bar (8 chars)
rl_bar() {
  local pct_int="$1"
  local filled=$(( (pct_int * 8 + 50) / 100 ))
  [ "$filled" -gt 8 ] && filled=8
  [ "$filled" -lt 0 ] && filled=0
  local empty=$(( 8 - filled ))
  local bar=""
  local i=0
  if [ "$pct_int" -ge 98 ]; then
    while [ "$i" -lt 7 ]; do bar+="▪"; i=$(( i + 1 )); done
    bar+="▶"
  else
    while [ "$i" -lt "$filled" ]; do bar+="▪"; i=$(( i + 1 )); done
    i=0
    while [ "$i" -lt "$empty" ]; do bar+="·"; i=$(( i + 1 )); done
  fi
  echo "$bar"
}

# Helper: color for rate limit (simple threshold fallback)
rl_color() {
  local pct_int="$1"
  if   [ "$pct_int" -ge 98 ]; then echo "$RED"
  elif [ "$pct_int" -ge 90 ]; then echo "$SCARLET"
  elif [ "$pct_int" -ge 80 ]; then echo "$ORANGE"
  elif [ "$pct_int" -ge 70 ]; then echo "$GOLD"
  elif [ "$pct_int" -ge 60 ]; then echo "$YELLOW"
  elif [ "$pct_int" -ge 50 ]; then echo "$LIME"
  elif [ "$pct_int" -ge 40 ]; then echo "$GREEN"
  elif [ "$pct_int" -ge 30 ]; then echo "$TEAL"
  elif [ "$pct_int" -ge 20 ]; then echo "$SKY"
  elif [ "$pct_int" -ge 10 ]; then echo "$CYAN"
  else echo "$BLUE"; fi
}

# Helper: time-paced color — cool=under, yellow=on/near, warm=over schedule
# Args: usage_pct reset_at_epoch window_secs
rl_color_timed() {
  local usage_int="$1"
  local reset_at="${2:-0}"
  local window="${3:-0}"
  if [ "$reset_at" -gt "$NOW_EPOCH" ] && [ "$window" -gt 0 ]; then
    local elapsed=$(( window - (reset_at - NOW_EPOCH) ))
    [ "$elapsed" -lt 0 ] && elapsed=0
    local time_pct=$(( elapsed * 100 / window ))
    local delta=$(( usage_int - time_pct ))
    if   [ "$delta" -gt 40 ]; then echo "$RED"
    elif [ "$delta" -gt 30 ]; then echo "$SCARLET"
    elif [ "$delta" -gt 22 ]; then echo "$ORANGE"
    elif [ "$delta" -gt 15 ]; then echo "$GOLD"
    elif [ "$delta" -gt 8 ]; then echo "$YELLOW"
    elif [ "$delta" -gt 2 ]; then echo "$LIME"
    elif [ "$delta" -gt -4 ]; then echo "$GREEN"
    elif [ "$delta" -gt -10 ]; then echo "$TEAL"
    elif [ "$delta" -gt -18 ]; then echo "$SKY"
    elif [ "$delta" -gt -28 ]; then echo "$CYAN"
    else echo "$BLUE"; fi
  else
    rl_color "$1"
  fi
}

# ── Helper: safe integer pct + fixed 3-char format ───────
fmt_pct() {
  printf "%3d%%" "$1"
}

if [ -n "$RL5H_PCT" ]; then
  RL5H_COLOR=$(rl_color_timed "$RL5H_PCT" "$RL5H_RESET" 18000)
  RL5H_BAR=$(rl_bar "$RL5H_PCT")
  RL5H_RESET_FMT=""
  [ -n "$RL5H_RESET" ] && RL5H_RESET_FMT=" ${GRAY}resets ${RESET}${CYAN}$(fmt_reset "$RL5H_RESET")${RESET}"
  LINE3+="${GRAY}5h ${RESET}${RL5H_COLOR}${RL5H_BAR} $(fmt_pct "$RL5H_PCT")${RESET}${RL5H_RESET_FMT}"
fi

# ── 7-day rate limit ──────────────────────────────────────
if [ -n "$RL7D_PCT" ]; then
  RL7D_COLOR=$(rl_color_timed "$RL7D_PCT" "$RL7D_RESET" 604800)
  RL7D_BAR=$(rl_bar "$RL7D_PCT")
  RL7D_RESET_FMT=""
  [ -n "$RL7D_RESET" ] && RL7D_RESET_FMT=" ${GRAY}resets ${RESET}${CYAN}$(fmt_reset "$RL7D_RESET")${RESET}"
  [ -n "$LINE3" ] && LINE3+="$SEP"
  LINE3+="${GRAY}7d ${RESET}${RL7D_COLOR}${RL7D_BAR} $(fmt_pct "$RL7D_PCT")${RESET}${RL7D_RESET_FMT}"
fi

# ── Monthly spend from ~/.claude/usage.jsonl ─────────────
sum_monthly_spend() {
  local total
  total=$(jq -nRe --arg month "$THIS_MONTH" '
    def valid_cost: type == "number" and isfinite and (isnan | not) and . >= 0;
    reduce inputs as $line (0;
      (try ($line | fromjson) catch
        . as $error | if ($line | test("^\\s*$")) then {} else error($error) end) as $record
      | if ($record | type) != "object" then error("Expected a usage record")
        elif ($record.timestamp | type == "string" and startswith($month)) then
          . + ($record | if .costUSD | valid_cost then .costUSD
                         elif .cost_usd | valid_cost then .cost_usd else 0 end)
        else . end)
    | select(valid_cost)
  ' "$USAGE_FILE" 2>/dev/null) || return 1
  LC_ALL=C awk -v cost="$total" 'BEGIN { printf "%.3f", cost }'
}

monthly_spend() (
  local cache_root="${XDG_CACHE_HOME:-}" cache_dir mode total temp version stamp month cost
  [[ "$cache_root" = /* ]] || cache_root="$HOME/.cache"
  cache_dir="$cache_root/agent-statusline"
  if [[ "$cache_dir" != /* ]] ||
     ! (umask 077; mkdir -p -- "$cache_dir") ||
     [[ -L "$cache_dir" ]] ||
     ! cd -P -- "$cache_dir"; then
    sum_monthly_spend
    return
  fi

  # Check the directory after cd and keep cache operations relative to it.
  mode=$(stat -c '%a:%u' . 2>/dev/null || stat -f '%Lp:%u' .)
  if [[ "$mode" != "700:$EUID" ]]; then
    sum_monthly_spend
    return
  fi

  if [[ -f monthly-spend && ! -L monthly-spend ]] &&
     IFS='|' read -r version stamp month cost < monthly-spend &&
     [[ "$version" = 2 && "$month" = "$THIS_MONTH" &&
        "$stamp" =~ ^(0|[1-9][0-9]{0,14})$ && "$cost" =~ ^[0-9]+[.][0-9]{3}$ ]] &&
     (( stamp <= NOW_EPOCH && NOW_EPOCH - stamp < 60 )); then
    printf '%s' "$cost"
    return
  fi

  total=$(sum_monthly_spend) || return 1
  if [[ ! -e monthly-spend || -f monthly-spend ]] && [[ ! -L monthly-spend ]] &&
     temp=$(mktemp ./monthly-spend.XXXXXXXX); then
    if ! printf '2|%s|%s|%s\n' "$NOW_EPOCH" "$THIS_MONTH" "$total" > "$temp" ||
       ! mv -f -- "$temp" monthly-spend; then
      rm -f -- "$temp"
    fi
  fi
  printf '%s' "$total"
)

USAGE_FILE="$HOME/.claude/usage.jsonl"
if [ -f "$USAGE_FILE" ]; then
  THIS_MONTH=$(date +%Y-%m)
  MONTHLY_COST=$(monthly_spend 2>/dev/null)
  if [[ "$MONTHLY_COST" =~ ^[0-9]+[.][0-9]{3}$ ]] && [ "$MONTHLY_COST" != "0.000" ]; then
    MONTHLY_INT="${MONTHLY_COST%%.*}"
    if   [[ ${#MONTHLY_INT} -gt 2 || "$MONTHLY_INT" -ge 50 ]]; then MONTHLY_COLOR="$RED"
    elif [[ "$MONTHLY_INT" -ge 20 ]]; then MONTHLY_COLOR="$YELLOW"
    else MONTHLY_COLOR="$GREEN"; fi
    [ -n "$LINE3" ] && LINE3+="$SEP"
    LINE3+="${GRAY}$(date +%b) ${RESET}${MONTHLY_COLOR}💳 \$${MONTHLY_COST}${RESET}"
  fi
fi

# ✨ = 2 cells, 🧠 = 2 cells — both get 1 trailing space like line 2's folder icon
[ -n "$LINE3" ] && LINE3="${BOLD}${MAGENTA}✨${RESET} ${LINE3}"

# ── Line 4: Codex Quota ───────────────────────────────────
LINE4=""
CODEX_HELPER="$HOME/.claude/codex_quota.py"
if [ -f "$CODEX_HELPER" ]; then
  CODEX_QUOTA=$(python3 -I -c '
import runpy
import sys

render = runpy.run_path(sys.argv[1]).get("render_cached")
if render is not None:
    render()
' "$CODEX_HELPER" 2>/dev/null)
  while IFS='|' read -r label pct reset_at window; do
    if [ -n "$LINE4" ]; then
      LINE4+="$SEP"
    else
      LINE4+="🧠 "
    fi
    color=$(rl_color_timed "$pct" "$reset_at" "$window")
    bar=$(rl_bar "$pct")
    LINE4+="${GRAY}${label} ${RESET}${color}${bar} $(fmt_pct "$pct")${RESET}"
    if [ "$reset_at" -gt 0 ]; then
      LINE4+=" ${GRAY}resets ${RESET}${CYAN}$(fmt_reset "$reset_at")${RESET}"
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
        $window
      ] | join("|")
  ' <<< "$CODEX_QUOTA" 2>/dev/null)
fi

# ── Output ────────────────────────────────────────────────
printf '%s\n' "$LINE1" "$LINE2"
[ -z "$LINE3" ] || printf '%s\n' "$LINE3"
[ -z "$LINE4" ] || printf '%s\n' "$LINE4"
