#!/bin/bash

cache_root="${XDG_CACHE_HOME:-}"
[[ "$cache_root" = /* ]] || cache_root="$HOME/.cache"
cache_dir="$cache_root/agent-statusline"
renderer=${BASH_SOURCE[0]}
for (( links=0; links<40; links++ )); do
  [[ -L "$renderer" ]] || break
  target=$(readlink "$renderer") || break
  case "$target" in
    /*) renderer=$target ;;
    *) renderer="$(dirname -- "$renderer")/$target" ;;
  esac
done
renderer_dir=$(CDPATH='' cd -- "$(dirname -- "$renderer")" && pwd -P)
USAGE_HELPER="$renderer_dir/usage_spend.py"
USAGE_FILE="$HOME/.claude/usage.jsonl"
CODEX_HELPER="$renderer_dir/codex_quota.py"
[[ -f "$CODEX_HELPER" ]] || CODEX_HELPER="$HOME/.claude/codex_quota.py"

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

  if [[ ! -f "$USAGE_HELPER" || ! -r "$USAGE_HELPER" ]]; then
    echo 'Usage helper: missing or unreadable next to renderer'
    status=1
  fi

  if [[ ! -e "$USAGE_FILE" && "${STATUSLINE_LOG_USAGE:-}" != 1 ]]; then
    echo 'Usage log: absent and STATUSLINE_LOG_USAGE unset (--budget-guard has nothing to enforce)'
  fi
  if [[ -s "$USAGE_FILE" && -n "$(tail -c1 "$USAGE_FILE" | tr -d '\n')" ]]; then
    echo 'Usage log: last line is unterminated; the next logged record will repair it as a malformed line'
  fi
  settings="$HOME/.claude/settings.json"
  if [[ -f "$settings" ]] && command -v jq >/dev/null; then
    guard_project_re='^([^[:space:]]+)[[:space:]]+--project[[:space:]]+(.+)$'
    while IFS= read -r guard_cmd; do
      guard_args=${guard_cmd#*--budget-guard}
      guard_args=${guard_args#"${guard_args%%[![:space:]]*}"}
      guard_args=${guard_args%"${guard_args##*[![:space:]]}"}
      guard_check=("$guard_args")
      if [[ "$guard_args" =~ $guard_project_re ]]; then
        guard_project=${BASH_REMATCH[2]}
        guard_project=${guard_project#[\"\']}
        guard_project=${guard_project%[\"\']}
        guard_check=("${BASH_REMATCH[1]}" --project "$guard_project")
      fi
      # The helper owns the rules, so doctor cannot drift from what the guard accepts.
      if ! command -v python3 >/dev/null 2>&1; then
        echo "Budget guard: python3 not found; the guard allows every tool call"
        status=1
      elif [[ -f "$USAGE_HELPER" ]] && python3 -I "$USAGE_HELPER" --check-guard-args "${guard_check[@]}" 2>/dev/null; then
        echo "Budget guard: ok ($guard_args)"
      else
        echo "Budget guard: invalid arguments in settings.json ($guard_args); a bad command allows every tool call"
        status=1
      fi
    done < <(jq -r '[.hooks.PreToolUse[]?.hooks[]?.command? | strings | select(contains("--budget-guard"))][]' "$settings" 2>/dev/null)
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

NOW_EPOCH=$(date +%s)
[[ "$NOW_EPOCH" =~ ^(0|[1-9][0-9]{0,14})$ ]] || NOW_EPOCH=0

# ── Monthly spend from ~/.claude/usage.jsonl ─────────────
sum_monthly_spend() {
  local dir=$cache_dir
  [[ "$dir" = /* ]] || dir=/nonexistent
  python3 -I "$USAGE_HELPER" display "$USAGE_FILE" "$THIS_MONTH" "$dir" "$NOW_EPOCH"
}

usage_identity() {
  stat -L -c '%d:%i:%s:%y:%z' "$USAGE_FILE" 2>/dev/null ||
    stat -L -f '%d:%i:%z:%.9Fm:%.9Fc' "$USAGE_FILE" 2>/dev/null
}

monthly_spend() (
  local mode total temp version stamp month cost ident current
  current=$(usage_identity)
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
     [[ "$version" = 4 && "$month" = "$THIS_MONTH" &&
        "$stamp" =~ ^(0|[1-9][0-9]{0,14})$ && "$cost" =~ ^[0-9]+[.][0-9]{3}$ ]] &&
     (( stamp <= NOW_EPOCH )) &&
     { ( [[ "${STATUSLINE_LOG_USAGE:-}" != 1 ]] && (( NOW_EPOCH - stamp < 60 )) ) ||
       { (( NOW_EPOCH - stamp < 3600 )) && [[ -n "$current" && "$ident" = "$current" ]]; }; }; then
    printf '%s' "$cost"
    return
  fi

  total=$(sum_monthly_spend) || return 1
  if [[ ! "$total" =~ ^[0-9]+[.][0-9]{3}$ || -z "$current" || "$current" != "$(usage_identity)" ]]; then
    printf '%s' "$total"
    return
  fi
  if [[ ! -e monthly-spend || -f monthly-spend ]] && [[ ! -L monthly-spend ]] &&
     temp=$(mktemp ./monthly-spend.XXXXXXXX); then
    if ! printf '4|%s|%s|%s|%s\n' "$NOW_EPOCH" "$THIS_MONTH" "$total" "$current" > "$temp" ||
       ! mv -f -- "$temp" monthly-spend; then
      rm -f -- "$temp"
    fi
  fi
  printf '%s' "$total"
)


if [[ "${1:-}" = --budget-guard ]]; then
  if [[ $# != 2 && ( $# != 4 || "$3" != --project ) ]]; then
    echo 'Usage: --budget-guard POSITIVE_USD_LIMIT [--project NAME=POSITIVE_USD_LIMIT]' >&2
    exit 1
  fi
  [[ -f "$USAGE_HELPER" && -r "$USAGE_HELPER" ]] || exit 0
  THIS_MONTH=$(date -u +%Y-%m)
  shift
  # Python exit 2 (including a raced helper removal) must never block a tool.
  python3 -I "$USAGE_HELPER" --budget-guard "$USAGE_FILE" "$THIS_MONTH" "$cache_dir" "$NOW_EPOCH" "$@" || exit 1
  exit 0
fi

if [[ "${1:-}" = --report ]]; then
  shift
  report_flags=()
  report_month=()
  for arg in "$@"; do
    case $arg in
      --json|--by-pr|--html) report_flags+=("$arg") ;;
      *) report_month+=("$arg") ;;
    esac
  done
  set -- ${report_month[@]+"${report_month[@]}"}
  if [[ $# -gt 1 || ( $# = 1 && ! "$1" =~ ^[0-9]{4}-(0[1-9]|1[0-2])$ ) ]]; then
    echo 'Usage: --report [YYYY-MM] [--by-pr] [--json] [--html]' >&2
    exit 1
  fi
  if [[ ! -f "$USAGE_HELPER" || ! -r "$USAGE_HELPER" ]]; then
    echo 'Usage helper: missing or unreadable next to renderer' >&2
    exit 1
  fi
  python3 -I "$USAGE_HELPER" --report "$USAGE_FILE" "${1:-$(date -u +%Y-%m)}" "$NOW_EPOCH" "${report_flags[@]}" || exit 1
  exit 0
fi

input=$(cat)

display_text() {
  printf '%s' "$1" | jq -Rsj '.[0:512] | gsub("[\\p{Cc}\u2028-\u202e\u2066-\u2069]"; "?")'
}

read_flag() {
  [ -f "$1" ] || return 0
  display_text "$(head -n1 "$1" 2>/dev/null | tr -d '[:space:]' | tr '[:lower:]' '[:upper:]')"
}

CAVEMAN_MODE=$(read_flag "$HOME/.claude/.caveman-active")
PONYTAIL_MODE=$(read_flag "$HOME/.claude/.ponytail-active")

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
      if type == "string" then .[0:512] | gsub("[\\p{Cc}\u2028-\u202e\u2066-\u2069]"; "?")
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
  CTX_SIZE_FMT="$(( CTX_SIZE / 1000000 ))M"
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
  BAR_FILLED="${BAR_FILLED%"$CONTEXT_FILL"}$BAR_TIP"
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
GIT_WORKSPACE="$PROJECT_DIR"
if [ -n "$CWD" ] && [ -e "$CWD/.git" ]; then
  GIT_WORKSPACE="$CWD"
fi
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

# Opt-in built-in usage logger; leave unset if another tool already writes the log.
if [ "${STATUSLINE_LOG_USAGE:-}" = 1 ]; then
  printf '%s' "$input" | python3 -I "$USAGE_HELPER" log "$USAGE_FILE" "$cache_dir" "$NOW_EPOCH" "$GIT_BRANCH" >/dev/null 2>&1 || true
fi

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
quota_columns=${COLUMNS:-80}
[[ "$quota_columns" =~ ^[1-9][0-9]{0,5}$ ]] || quota_columns=80

# Quota rows use fixed glyphs, with three double-cell icons in the Unicode theme.
quota_fits() {
  local LC_ALL=C visible="$1" sgr=$'\033''\[[0-9;]*m'
  while [[ "$visible" =~ $sgr ]]; do
    visible=${visible/"${BASH_REMATCH[0]}"/}
  done
  visible=${visible//✨/xx}
  visible=${visible//🧠/xx}
  visible=${visible//💳/xx}
  visible=${visible//│/x}
  visible=${visible//▪/x}
  visible=${visible//·/x}
  visible=${visible//▶/x}
  (( ${#visible} <= quota_columns ))
}

quota_row() {
  local prefix="$1" left="$2" right="$3" spend=""
  [[ -z "$right" ]] || right="$SEP$right"
  if [[ -n "$6" ]] && quota_fits "$prefix$left$right$6"; then spend="$6"; fi
  if [[ -n "$4" ]] && quota_fits "$prefix$left$4$right$spend"; then left+="$4"; fi
  if [[ -n "$5" ]] && quota_fits "$prefix$left$right$5$spend"; then right+="$5"; fi
  if [[ -n "$7" && "$left" = *"$4" ]] && quota_fits "$prefix$left$7$right$spend"; then left+="$7"; fi
  if [[ -n "$8" && "$right" = *"$5" ]] && quota_fits "$prefix$left$right$8$spend"; then right+="$8"; fi
  printf '%s' "$prefix$left$right$spend"
}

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
    bar="${bar%"$QUOTA_FILL"}$BAR_TIP"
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

quota_window() {
  local label="$1" percent="$2" color bar
  color=$(rl_color_timed "$percent" "$3" "$4")
  bar=$(rl_bar "$percent")
  printf '%s' "${GRAY}${label} ${RESET}${color}${BAR_OPEN}${bar}${BAR_CLOSE} $(fmt_pct "$percent")${RESET}"
}

quota_reset() {
  printf '%s' " ${GRAY}${RESET_LABEL}${RESET} ${CYAN}$(fmt_reset "$1")${RESET}"
}

claude_windows=() claude_resets=() claude_caps=()
for window in 18000 604800; do
  if [[ "$window" = 18000 ]]; then
    label=5h pct="$RL5H_PCT" reset_at="$RL5H_RESET"
  else
    label=7d pct="$RL7D_PCT" reset_at="$RL7D_RESET"
  fi
  [[ -n "$pct" ]] || continue
  claude_windows+=("$(quota_window "$label" "$pct" "$reset_at" "$window")")
  if [[ -n "$reset_at" ]]; then
    claude_resets+=("$(quota_reset "$reset_at")")
    claude_caps+=("$(fmt_cap "$pct" "$reset_at" "$window")")
  else
    claude_resets+=("") claude_caps+=("")
  fi
done

if [[ ${#claude_windows[@]} = 0 ]]; then
  placeholder="${RESET}${GRAY}${BAR_OPEN}$(rl_bar 0)${BAR_CLOSE} ---%${RESET}"
  claude_windows=("${GRAY}5h $placeholder" "${GRAY}7d $placeholder")
  reset_placeholder=" ${GRAY}${RESET_LABEL}${RESET} ${CYAN}    --${RESET}"
  claude_resets=("$reset_placeholder" "$reset_placeholder")
fi

MONTHLY_FIELD=""
if [ -f "$USAGE_FILE" ]; then
  THIS_MONTH=$(date -u +%Y-%m)
  MONTHLY_COST=$(monthly_spend 2>/dev/null)
  if [[ "$MONTHLY_COST" =~ ^\?\.\?\?\?:([0-9]+)$ ]]; then
    MONTHLY_FIELD="${SEP}${GRAY}$(LC_ALL=C date -u +%b) ${RESET}${RED}${MONTH_ICON}\$?.??? (${BASH_REMATCH[1]} bad lines)${RESET}"
  elif [[ "$MONTHLY_COST" =~ ^[0-9]+[.][0-9]{3}$ ]] && [ "$MONTHLY_COST" != "0.000" ]; then
    MONTHLY_INT="${MONTHLY_COST%%.*}"
    if   [[ ${#MONTHLY_INT} -gt 2 || "$MONTHLY_INT" -ge 50 ]]; then MONTHLY_COLOR="$RED"
    elif [[ "$MONTHLY_INT" -ge 20 ]]; then MONTHLY_COLOR="$YELLOW"
    else MONTHLY_COLOR="$GREEN"; fi
    MONTHLY_FIELD="${SEP}${GRAY}$(LC_ALL=C date -u +%b) ${RESET}${MONTHLY_COLOR}${MONTH_ICON}\$${MONTHLY_COST}${RESET}"
  fi
fi

LINE3=$(quota_row "${CLAUDE_ICON} " "${claude_windows[0]}" "${claude_windows[1]:-}" \
  "${claude_resets[0]:-}" "${claude_resets[1]:-}" "$MONTHLY_FIELD" "${claude_caps[0]:-}" "${claude_caps[1]:-}")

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
  codex_windows=() codex_resets=() codex_caps=()
  codex_prefix="${CODEX_ICON} "
  while IFS='|' read -r label pct reset_at window freshness; do
    if [[ "$label" = login ]]; then
      LINE4="${codex_prefix}${DIM}(codex login needed)${RESET}"
      break
    fi
    if [[ ${#codex_windows[@]} = 0 && "$freshness" = stale ]]; then
      codex_prefix+="${DIM}(stale)${RESET} "
    fi
    codex_windows+=("$(quota_window "$label" "$pct" "$reset_at" "$window")")
    if [ "$reset_at" -gt 0 ]; then
      codex_resets+=("$(quota_reset "$reset_at")")
      codex_caps+=("$(fmt_cap "$pct" "$reset_at" "$window")")
    else
      codex_resets+=("") codex_caps+=("")
    fi
  done < <(jq -r '
    def uint(max):
      if type == "number" and . >= 0 and . <= max and . == floor then floor else 0 end;
    if .error == "auth" then "login"
    else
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
    end
  ' <<< "$CODEX_QUOTA" 2>/dev/null)
  if [[ ${#codex_windows[@]} -gt 0 ]]; then
    LINE4=$(quota_row "$codex_prefix" "${codex_windows[0]}" "${codex_windows[1]:-}" \
      "${codex_resets[0]}" "${codex_resets[1]:-}" "" "${codex_caps[0]}" "${codex_caps[1]:-}")
  fi
fi

# ── Output ────────────────────────────────────────────────
printf '%s\n' "$LINE1" "$LINE2"
[ -z "$LINE3" ] || printf '%s\n' "$LINE3"
[ -z "$LINE4" ] || printf '%s\n' "$LINE4"
