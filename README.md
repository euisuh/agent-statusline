# agent-statusline

Small reference repo for a Claude Code statusline that is readable, fixed-width,
and easy to restore later. It includes two versions:

- the original Unicode-heavy statusline
- the newer ASCII-first version with ANSI color and aligned rows

This repo is meant to be copied into your own `~/.claude` setup, or used as a
reference if you want to build your own statusline from scratch.

## What’s Here

- `statusline.ascii-current.sh` - current fixed-width ASCII statusline
- `statusline.fancy-unicode.sh` - original Unicode statusline backup
- `codex_quota.py` - optional script that fetches Codex rate limit quota (LINE4)
- `settings.example.json` - sanitized Claude settings example

## What It Shows

The statusline is designed to keep the visible characters stable across refreshes.
That avoids the common Claude statusline problem where Unicode width and long
labels cause the percentage or quota text to render inconsistently.

The current version uses:

- ASCII-only visible text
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

`bash` and `jq`. `codex_quota.py` needs Python 3 and is optional.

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
shellcheck -S error statusline.*.sh tests/test.sh
python3 -m py_compile codex_quota.py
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
render and 20 cached renders per variant against 100,000 usage records.
For this scenario, `--max-ms` applies to cached renders, with a 1,000 ms
budget in CI. All benchmarks run offline.

## Git status

Git inspection is off by default. To enable it for a trusted repository, set
`STATUSLINE_TRUSTED_WORKSPACE` in the environment that launches Claude Code.
Use the physical path to the worktree root, as printed by `pwd -P` there.

```sh
STATUSLINE_TRUSTED_WORKSPACE=/absolute/path/to/trusted/repo claude
```

Both variants inspect Git only when the workspace resolves to that exact root.
This requires Git 2.36 or newer and a `timeout` or `gtimeout` command with
fractional seconds and `-k` support. Git runs with filesystem monitors disabled.
An untracked directory counts as one entry. If Git fails, exceeds 250 ms, or
returns more than 1,000 status lines, the renderer shows `git unknown`.

## Install

Copy the script you want into `~/.claude/statusline.sh` and make it executable.

```sh
cp statusline.ascii-current.sh ~/.claude/statusline.sh
chmod +x ~/.claude/statusline.sh
```

If you want the older Unicode version instead:

```sh
cp statusline.fancy-unicode.sh ~/.claude/statusline.sh
chmod +x ~/.claude/statusline.sh
```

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

Both variants read monthly spend from `~/.claude/usage.jsonl`. They sum
finite, nonnegative numeric costs for the current month and hide monthly spend
when a scan encounters malformed JSON. Dollar amounts use a decimal point
regardless of locale.

Both variants share a monthly spend cache for up to 60 seconds. An absolute
`XDG_CACHE_HOME` sets its base directory, with `~/.cache` as the fallback.
The renderers compute spend directly if the `agent-statusline` cache
directory is unavailable, is a symlink, or lacks owner-only permissions.

The ASCII statusline renders placeholder quota rows when Claude has not provided
rate-limit data yet. After the next refresh, those placeholders are replaced
when Claude includes the data.

## Codex Quota (LINE4)

The fourth row shows Codex rate limit usage and reset timers. It is optional —
if the script is missing or errors, LINE4 is simply not rendered.

```text
</> 5h [######--]  72% ->  1h38m | 7d [###-----]  37% ->  2d13h
```

### Setup

Copy or update the helper in `~/.claude/` alongside either statusline variant:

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

The helper queries `https://chatgpt.com/backend-api/codex/usage` and rejects
redirects. The statusline uses a quota sample for up to five minutes and
calculates countdowns from reset timestamps on each render. On a cache miss,
one background worker has up to ten seconds to refresh the sample. A failed
attempt backs off for one minute from the start of the attempt. Cache entries
are matched to the signed-in account.

LINE4 appears on the next render after a successful refresh. It stays hidden
while quota data is unavailable or the installed helper predates background
refresh support. Only available quota windows are shown.
Each window needs a numeric usage percentage between 0 and 100.

## Restore

To switch back later, replace `~/.claude/statusline.sh` with the backup you want:

```sh
cp statusline.fancy-unicode.sh ~/.claude/statusline.sh
chmod +x ~/.claude/statusline.sh
```

or:

```sh
cp statusline.ascii-current.sh ~/.claude/statusline.sh
chmod +x ~/.claude/statusline.sh
```

## Customization

The ASCII version is intentionally conservative. If you want to tweak it:

- change the visible symbols in `statusline.ascii-current.sh`
- reorder the rows in the script
- adjust the bar width or padding
- change the ANSI colors near the top of the file

Keep the visible characters fixed-width if you care about stable rendering.

## Notes

- This repo does not contain secrets.
- The settings example is sanitized and does not include personal hooks or paths.
- The statusline command assumes Claude can execute `bash ~/.claude/statusline.sh`.

## License

MIT, see [LICENSE](LICENSE).
