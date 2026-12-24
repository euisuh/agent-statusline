# agent-statusline

Small reference repo for a Claude Code statusline that is readable, fixed-width,
and easy to restore later. It includes two themes:

- Unicode symbols with ANSI colors
- ASCII symbols with ANSI colors and aligned rows

This repo is meant to be copied into your own `~/.claude` setup, or used as a
reference if you want to build your own statusline from scratch.

## What’s Here

- `statusline-render.sh` - shared renderer and theme definitions
- `statusline.ascii-current.sh` - ASCII entry point
- `statusline.fancy-unicode.sh` - Unicode entry point
- `usage_spend.py` - shared usage reader for monthly spend, the budget guard, and reports
- `codex_quota.py` - optional script that fetches Codex rate limit quota (LINE4)
- `settings.example.json` - sanitized Claude settings example

## What It Shows

The statusline is designed to keep the visible characters stable across refreshes.
That avoids the common Claude statusline problem where Unicode width and long
labels cause the percentage or quota text to render inconsistently.

The ASCII theme uses:

- ASCII symbols for bars and labels
- ANSI color for emphasis
- fixed-width bars like `[#######-----]`
- aligned quota rows for Claude and Codex
- reset timers stay visible when a quota bucket is fully used
- a refresh interval so the line updates during a session

## Preview

`statusline.ascii-current.sh`

```text
[CAVEMAN:ULTRA] | Sonnet 4.6 | [#######-----]  58%/200k | $0.123 | 12m04s
[/] agent-statusline @ chore/save-statusline-backup | .
(C) 5h [###-----]  37% -> 13h19m | 7d [#-------]  14% ->   5d4h
</> 5h [######--]  72% ->  1h38m | 7d [###-----]  37% ->  2d13h
```

![Colored ASCII statusline preview](assets/statusline-ascii.svg)

`statusline.fancy-unicode.sh`

```text
[CAVEMAN:ULTRA] │ ✦ Sonnet 4.6 │ ███████░░░░░ 58%/200k │ 💰 $0.123 │ ⌛ 12m04s
📁 agent-statusline on ⎇ chore/save-statusline-backup ✔ clean
✨ 5h ▪▪▪·····  37% resets 13h19m │ 7d ▪·······  14% resets   5d4h
🧠 5h ▪▪▪▪▪▪··  72% resets  1h38m │ 7d ▪▪▪·····  37% resets  2d13h
```

![Colored Unicode statusline preview](assets/statusline-fancy-unicode.svg)

## Requirements

`bash` and `jq`. Spend features and the optional Codex helper need Python 3.8 or newer.

## Try it without Claude

The script reads the JSON Claude Code sends on stdin. Run it by hand:

```sh
echo '{"model":{"display_name":"Sonnet 4.6"},"context_window":{"used_percentage":58,"context_window_size":200000},"cost":{"total_cost_usd":0.123,"total_duration_ms":724000},"workspace":{"current_dir":"/tmp"},"rate_limits":{"five_hour":{"used_percentage":37,"resets_at":1999999999}}}' | bash statusline.ascii-current.sh
```

Output (ANSI colors stripped; the reset timer depends on the current time):

```text
Sonnet 4.6 | [#######-----]  58%/200k | $0.123 | 12m04s
[/] tmp (no git)
(C) 5h [###-----]  37% -> ...
```

## Tests

Run the same checks as CI from the repo root.

```sh
bash tests/test.sh
python3 -m unittest discover -s tests -p 'test_*.py'
shellcheck -S warning statusline-render.sh statusline.*.sh tests/test.sh
python3 -m py_compile codex_quota.py usage_spend.py
```

The terminal regression harness in `tests/test_renderers.py` runs both variants
with an isolated home, a fixed clock, and offline quota fixtures. It checks
terminal controls, workspace paths, countdowns, Git status failures, and
display-cell budgets at 60, 80, and 120 columns for the sample fixture.
`tests/fixtures/` contains raw JSON inputs and ANSI-stripped snapshots for both
layouts. Keep decimal and exponent spellings in the JSON fixtures to exercise
jq's number handling. The width estimator covers the fixture characters. Widths
can vary by terminal for other emoji sequences and ambiguous-width characters.
CI runs these checks on Linux and macOS.

Run `python3 tests/test_renderers.py --benchmark` to measure median and maximum
latency over 20 empty-input renders per variant. Add `--max-ms 500` to fail if
any render exceeds 500 ms. Use `--large-worktree` to include Git status in a
temporary repository with 50,000 untracked files in one directory. CI allows
1,000 ms per render for this scenario. Use `--large-usage-log` to time a cold
render and 20 cached renders per variant against 100,000 usage records. It also
times a budget check after appending one record and verifies the new denial.
`--max-ms` applies to all timed calls, with a 1,000 ms budget in CI.
All benchmarks run offline.

## Git status

Git inspection is off by default. To enable it for a trusted repository, set
`STATUSLINE_TRUSTED_WORKSPACE` in the environment that launches Claude Code.
Use the physical path to the worktree root, as printed by `pwd -P` there.

```sh
STATUSLINE_TRUSTED_WORKSPACE=/absolute/path/to/trusted/repo claude
```

List multiple physical roots with a colon between them. Use paths without colons.
A worktree root outside the list shows `git off`. Both themes inspect Git only
when the workspace resolves to a listed root. From a subdirectory of the
project, the statusline keeps the current folder name and checks the project
root for Git status.
This requires Git 2.36 or newer and a `timeout` or `gtimeout` command with
fractional seconds and `-k` support. Git runs with filesystem monitors disabled.
An untracked directory counts as one entry. If Git fails, exceeds 250 ms, or
returns more than 1,000 status lines, the renderer shows `git unknown`.

## Install

Copy the shared renderer, usage helper, and entry point for your preferred theme
into the same directory. Keep the existing Claude command when updating
an installation.

```sh
cp statusline-render.sh usage_spend.py ~/.claude/
cp statusline.ascii-current.sh ~/.claude/statusline.sh
chmod +x ~/.claude/statusline.sh
```

Use `statusline.fancy-unicode.sh` in the second command to default to Unicode.
Set `STATUSLINE_THEME=ascii` or `STATUSLINE_THEME=unicode` in Claude's
environment to override the entry point's default.

Run the offline diagnostics after installing:

```sh
bash ~/.claude/statusline.sh --doctor
```

The command checks jq, Git and timeout when Git trust is configured, the
trusted paths, the spend cache directory, and the optional Codex helper's
syntax. It exits with status 1 for setup errors. It reads no credentials and
makes no network requests.

## Claude Config

Use this in your Claude settings:

```json
{
  "statusLine": {
    "type": "command",
    "command": "bash ~/.claude/statusline.sh",
    "refreshInterval": 60
  }
}
```

The refresh interval matters because Claude may not provide rate-limit fields on
the first frame of a session.

## Refresh Interval

`refreshInterval` controls how often Claude reruns the statusline command. The
value is in seconds.

```json
{
  "statusLine": {
    "type": "command",
    "command": "bash ~/.claude/statusline.sh",
    "refreshInterval": 60
  }
}
```

Recommended values:

- `1` - live updates, useful if you watch reset timers closely; highest CPU cost
- `30` - more responsive, but runs the script more often
- `60` - good default for quota, cost, and git state
- `120` - quieter if you only need occasional updates

Both variants read monthly spend from `~/.claude/usage.jsonl`. If nothing else
writes that file, set `STATUSLINE_LOG_USAGE=1` in the statusline command's
environment. Each render appends the change in `cost.total_cost_usd` per
`session_id` with the available project, branch, and model tags. The project
tag is the project directory's basename. The branch tag uses trusted Git
inspection, then Claude Code's linked-worktree name when available.
Leave logging unset if another tool writes the file to avoid double-counting.

The spend row, guard, and report sum finite, nonnegative numeric costs for
the current UTC month. ISO timestamps with offsets are converted to UTC.
Date-only values and timestamps without an offset are interpreted as UTC.
A malformed final line without a newline is treated as an append in
progress. Other malformed records, including records over 1 MiB and
records with a cost but a missing or unparseable timestamp, replace
the monthly total of the month they belong to (the nearest valid record's month) with `$?.??? (N bad lines)` on the next scan. Dollar amounts use a decimal point regardless
of locale.

If the log ends without a newline, the built-in logger writes one before its
next record, so the fragment becomes one counted malformed line and logging
continues. It uses Claude's elapsed session duration to discard out-of-order
snapshots. When both duration and cost fall below half of the stored values
(a resumed session reusing its `session_id`), it treats them as a counter
reset and logs the new spend. A smaller cost drop with rising duration only
lowers the stored baseline and logs nothing. Older payloads without duration retain the
counter-reset behavior. Session state expires after 30 days of
inactivity. An interruption after saving state can omit one delta.

Both variants share a monthly spend cache. The renderer checks the log's
device, inode, size, and modification and change timestamps after the first
60 seconds, or immediately when built-in logging is enabled. It rescans the
log at least hourly while rendering. An absolute `XDG_CACHE_HOME` sets its base
directory, with `~/.cache` as the fallback. The renderers compute spend
directly if the `agent-statusline` cache directory is unavailable, is a symlink,
or lacks owner-only permissions.

Quota rows (Claude 5h/7d and Codex windows with a known length) append
`cap ~38m` when the pace since the window opened would reach 100% before the
reset. It needs at least 10% usage and 10% of the window elapsed, and is a
linear projection. Quota rows use 80 columns by default or the exported
`COLUMNS` value. Usage stays visible first, followed by monthly spend, reset
timers, and forecasts as space permits.

Both themes render placeholder quota rows when Claude has not provided
rate-limit data yet. After the next refresh, those placeholders are replaced
when Claude includes the data.

### Monthly budget guard

Merge this example into Claude Code settings to deny matching tool
calls once logged monthly spend reaches $50. Adjust the dollar limit and
matcher for your workflow. [Claude Code hook settings](https://code.claude.com/docs/en/hooks)

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Bash|Edit|Write",
        "hooks": [
          {
            "type": "command",
            "command": "bash ~/.claude/statusline-render.sh --budget-guard 50"
          }
        ]
      }
    ]
  }
}
```

The guard compares unrounded spend with the limit. After its first scan, it
verifies the saved log prefix before parsing newly appended records. It waits
for a newline before counting a record and rescans after a prefix edit,
rotation, truncation, UTC month rollover, or an hour. If a writer changes the file during a check,
the guard retries, keeps a denial confirmed by the scanned records, and asks
you to retry the tool call if the log remains unstable.

`--doctor` checks the `--budget-guard` commands in `~/.claude/settings.json`
(a mistyped limit such as `$50` exits 1, which Claude Code treats as
non-blocking, so the guard would allow every call) and warns when no usage
log exists and `STATUSLINE_LOG_USAGE` is unset. It validates guard
arguments with the same helper the guard uses, and flags an unterminated log.

A missing or unreadable log or usage helper leaves the decision to Claude Code. The guard
skips malformed complete lines and reports their count through
`systemMessage` when it has usable records for the month. Its coverage
depends on how promptly your usage logger records cost.

Set a tighter budget for one project by using this command in that project's
hook settings:

```sh
bash ~/.claude/statusline-render.sh --budget-guard 50 --project 'my-project=20'
```

Use the exact project label from `--report`. The project budget covers only
records with that label. Every matching tool call in the configured hook is
checked against both limits. In this mode, the guard returns a non-blocking
warning if either total reaches 80% or is projected to exceed its limit by
the end of the UTC month. A budget denial starts at 100%.

### Spend report

```sh
bash ~/.claude/statusline.sh --report
bash ~/.claude/statusline.sh --report 2033-05
```

The offline report shows logged spend, the daily average, and the projected
month-end spend at the current pace. It defaults to the current UTC month.
Usage log writers can attach string fields named `project`, `branch`, and
`model` to each record for spend breakdowns. Existing records count toward
the totals and appear under **(untagged)** where a field is absent. The
report skips malformed complete lines and shows their count.
Add `--html` (`--report --html > spend.html`) for a self-contained offline page with the
same totals, pace and breakdowns; labels are HTML-escaped.

Add `--by-pr` (`--report 2033-05 --by-pr`) to match logged branches to pull
requests with `gh pr list` and print cost and session count per PR. Branches
with no PR are omitted; it needs `gh` signed in. Only records whose `project` matches this
repo (main checkout or any worktree directory name) count, so same-named branches in other
projects are not charged to its PRs. `--by-pr` cannot be combined with `--html`.

Add `--json` (`--report 2033-05 --json`) for machine-readable output with
totals, pace, and per-project, branch, and model breakdowns.

## Codex Quota (LINE4)

The fourth row shows Codex rate limit usage and reset timers. It is optional —
if the script is missing or errors, LINE4 is simply not rendered.

```text
</> 5h [######--]  72% ->  1h38m | 7d [###-----]  37% ->  2d13h
```

### Setup

The renderer first looks for the helper beside its resolved script path,
then in `~/.claude/`. For a standard install, copy or update it with:

```sh
cp codex_quota.py ~/.claude/codex_quota.py
```

The script reads credentials from `~/.codex/auth.json`. That file must exist
with this shape:

```json
{
  "tokens": {
    "access_token": "your-openai-access-token",
    "account_id": "your-account-id"
  }
}
```

The helper queries the unofficial `https://chatgpt.com/backend-api/codex/usage`
endpoint and rejects redirects. A sample is fresh for five minutes and expires
at the earliest known reset. A background worker has up to ten seconds to
refresh it. HTTP 401 or 403 shows `(codex login needed)` and delays refresh
for up to 15 minutes from the failed attempt. Signing in with a new token
clears that delay. Other failures, including already-expired quota samples,
back off for one minute. During ordinary refresh or backoff, a sample under one hour old stays
visible with a dim `(stale)` marker until its earliest known reset. Countdown
text updates on each render. Cache entries are matched to the signed-in account.

LINE4 appears on the next render after a successful refresh. It stays hidden
while quota data is unavailable or the installed helper predates background
refresh support. Only available quota windows are shown.
Each window needs a numeric usage percentage between 0 and 100.

## Customization

Edit glyphs and colors in the theme block of `statusline-render.sh`. The layout,
bar widths, and quota logic are shared by both themes.

## Notes

- This repo does not contain secrets.
- The settings example is sanitized and does not include personal hooks or paths.
- The statusline command assumes Claude can execute `bash ~/.claude/statusline.sh`.

## License

MIT, see [LICENSE](LICENSE).
