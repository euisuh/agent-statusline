"""Offline terminal regression harness for the statusline scripts."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import unicodedata
import unittest

ROOT = Path(__file__).resolve().parents[1]
RENDERERS = sorted(ROOT.glob("statusline.*.sh"))
FIXTURES = Path(__file__).resolve().with_name("fixtures")
SGR = re.compile(r"\x1b\[[0-9;]*m")
NOW = 2_000_000_000
MONTH = "2033-05"
GIT_ENV = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)


def cells(text):
    """Measure ASCII, CJK, combining marks and the statusline's emoji fixtures."""
    return sum(
        0 if unicodedata.category(char) in {"Mn", "Me", "Cf"}
        else 2 if unicodedata.east_asian_width(char) in {"W", "F"}
        else 1
        for char in SGR.sub("", text)
    )


class TerminalFixture:
    def __init__(self, directory):
        self.home = Path(directory).resolve()
        self.claude = self.home / ".claude"
        self.claude.mkdir()
        self.install = self.home / "install"
        self.install.mkdir()
        for source in [*RENDERERS, ROOT / "statusline-render.sh", ROOT / "usage_spend.py"]:
            shutil.copyfile(source, self.install / source.name)
        self.clock = self.home / "date"
        self.set_time(NOW)

    def set_time(self, timestamp):
        self.clock.write_text(
            '#!/bin/sh\ncase "$*" in\n'
            f'+%s) echo {timestamp} ;;\n"-u +%Y-%m") echo {MONTH} ;;\n"-u +%b") echo May ;;\n'
            '+%Y-%m) echo 2033-04 ;;\n+%b) echo Apr ;;\n*) exit 1 ;;\nesac\n'
        )
        self.clock.chmod(0o755)

    def write_usage(self, records):
        (self.claude / "usage.jsonl").write_text(records, encoding="utf-8")

    def install_quota(self, quota):
        payload = quota if isinstance(quota, str) else json.dumps(quota)
        (self.claude / "codex_quota.py").write_text(
            f"def render_cached():\n    print({payload!r})\n"
        )

    def usage_command(self, *args, cache=None):
        env = dict(GIT_ENV, HOME=str(self.home), XDG_CACHE_HOME=str(cache or self.home / ".cache"),
                   PATH=f'{self.home}{os.pathsep}{os.environ["PATH"]}')
        return subprocess.run(["bash", str(self.install / RENDERERS[0].name), *args], env=env, input="{}",
                              capture_output=True, text=True, check=True, timeout=5).stdout

    def render(self, renderer, payload, columns=80, trusted=None, color=False, **env_overrides):
        env = dict(GIT_ENV, HOME=str(self.home), COLUMNS=str(columns),
                   PATH=f'{self.home}{os.pathsep}{os.environ["PATH"]}',
                   LC_ALL="C", XDG_CACHE_HOME=str(self.home / ".cache"),
                   STATUSLINE_TRUSTED_WORKSPACE=str(trusted or ""))
        env.pop("STATUSLINE_LOG_USAGE", None)
        if renderer in RENDERERS:
            renderer = self.install / renderer.name
        env.update(env_overrides)
        result = subprocess.run(
            ["bash", str(renderer)],
            input=payload if isinstance(payload, str) else json.dumps(payload), encoding="utf-8",
            cwd=self.home, env=env, check=True, capture_output=True, timeout=5,
        )
        if result.stderr:
            raise AssertionError(result.stderr)
        output = SGR.sub("", result.stdout)
        if any(unicodedata.category(char) == "Cc" and char != "\n" for char in output):
            raise AssertionError(f"Unexpected terminal control in {output!r}")
        return (result.stdout if color else output).splitlines()


class RendererTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.terminal = TerminalFixture(directory.name)

    def test_installed_wrappers_and_theme_override(self):
        home = self.terminal.home
        shutil.copyfile(ROOT / "statusline-render.sh", home / "statusline-render.sh")
        (self.terminal.claude / ".ponytail-active").write_text("full\n")
        for renderer in RENDERERS:
            installed = home / "statusline.sh"
            shutil.copyfile(renderer, installed)
            with self.subTest(renderer=renderer.name):
                lines = self.terminal.render(Path(installed.name), {"cost": {"total_duration_ms": 64000}})
                self.assertIn("[PONYTAIL]", lines[0])
                self.assertIn("1m04s", lines[0])
                self.assertIn("---%", lines[2])
                self.assertEqual("✦" in lines[0], "unicode" in renderer.name)
                self.assertIn("✦", self.terminal.render(installed, {}, STATUSLINE_THEME="unicode")[0])

    def test_doctor_checks_install_without_running_helper(self):
        home = self.terminal.home
        helper = self.terminal.claude / "codex_quota.py"
        helper.write_text("raise RuntimeError('do not execute this helper')\n")
        env = dict(GIT_ENV, HOME=str(home), XDG_CACHE_HOME=str(home / "cache"),
                   STATUSLINE_TRUSTED_WORKSPACE="")
        args = ["bash", str(self.terminal.install / RENDERERS[0].name), "--doctor"]
        result = subprocess.run(args, env=env, capture_output=True, text=True, check=True, timeout=5)
        self.assertIn("jq-", result.stdout)
        self.assertIn("Git: off", result.stdout)
        self.assertIn("syntax valid (offline)", result.stdout)
        self.assertFalse((home / "cache").exists())

        helper.write_text("def broken(\n")
        cache = home / "cache/agent-statusline"
        cache.mkdir(parents=True)
        cache.chmod(0o755)
        result = subprocess.run(args, env=dict(env, STATUSLINE_TRUSTED_WORKSPACE="relative"),
                                capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 1)
        self.assertIn("not a physical worktree root", result.stdout)
        self.assertIn("Spend cache: bypassed", result.stdout)
        self.assertIn("helper unreadable", result.stdout)

    def test_checkout_helper_wins_through_renderer_symlink(self):
        helper = self.terminal.install / "codex_quota.py"
        helper.write_text("def render_cached(): print('{\"has_primary\":true,\"primary_pct\":42,"
                          "\"primary_window_secs\":604800}')\n")
        self.terminal.install_quota({"error": "auth"})
        link = self.terminal.home / "statusline-render.sh"
        link.symlink_to(Path("install/statusline-render.sh"))
        self.assertIn("42%", self.terminal.render(link, {})[-1])

    def test_missing_usage_helper_does_not_block_and_doctor_reports_it(self):
        self.terminal.write_usage(f'{{"timestamp":"{MONTH}-01","costUSD":100}}\n')
        (self.terminal.install / "usage_spend.py").unlink()
        renderer = self.terminal.install / "statusline-render.sh"
        env = dict(GIT_ENV, HOME=str(self.terminal.home), STATUSLINE_TRUSTED_WORKSPACE="")
        for args, code, message in (
            (("--budget-guard", "1"), 0, ""),
            (("--report",), 1, "Usage helper: missing"),
            (("--doctor",), 1, "Usage helper: missing"),
        ):
            with self.subTest(args=args):
                res = subprocess.run(["bash", str(renderer), *args], env=env, input="{}",
                                     text=True, capture_output=True, timeout=5)
                self.assertEqual(res.returncode, code, res.stderr)
                self.assertIn(message, res.stdout + res.stderr)

    def test_doctor_validates_budget_guard_commands_and_warns_without_log(self):
        renderer = self.terminal.install / "statusline-render.sh"
        env = dict(GIT_ENV, HOME=str(self.terminal.home), STATUSLINE_TRUSTED_WORKSPACE="")
        env.pop("STATUSLINE_LOG_USAGE", None)
        settings = self.terminal.claude / "settings.json"
        for command, code in (("bash ~/.claude/statusline-render.sh --budget-guard 50", 0),
                              ("bash ~/.claude/statusline-render.sh --budget-guard 50 --project 'p=20'", 0),
                              ("bash ~/.claude/statusline-render.sh --budget-guard 50 --project 'x=0'", 1),
                              ("bash ~/.claude/statusline-render.sh --budget-guard $50", 1),
                              ("bash ~/.claude/statusline-render.sh --budget-guard 0", 1)):
            settings.write_text(json.dumps({"hooks": {"PreToolUse": [{"hooks": [{"command": command}]}]}}))
            with self.subTest(command=command):
                res = subprocess.run(["bash", str(renderer), "--doctor"], env=env, text=True,
                                     capture_output=True, timeout=5)
                self.assertEqual(res.returncode, code, res.stdout)
                self.assertIn("Usage log: absent", res.stdout)
                self.assertIn("Budget guard: " + ("ok" if code == 0 else "invalid"), res.stdout)

    def test_opt_in_usage_logger_updates_spend_and_records_trusted_branch(self):
        home = self.terminal.home
        subprocess.run(["git", "init", "-q", "-b", "fixture", str(home)], env=GIT_ENV, check=True)
        payload = {"session_id": "session", "workspace": {"current_dir": str(home), "project_dir": str(home)},
                   "model": {"display_name": "Test"}, "cost": {"total_cost_usd": 1.25, "total_duration_ms": 100}}
        log = self.terminal.claude / "usage.jsonl"
        self.terminal.render(RENDERERS[0], payload)
        self.assertFalse(log.exists())
        for renderer, total, duration in zip(RENDERERS, (1.25, 3), (100, 200)):
            payload["cost"].update(total_cost_usd=total, total_duration_ms=duration)
            lines = self.terminal.render(renderer, payload, trusted=home, STATUSLINE_LOG_USAGE="1")
            self.assertIn(f"${total:.3f}", lines[2])
        records = [json.loads(line) for line in log.read_text().splitlines()]
        self.assertEqual([record["costUSD"] for record in records], [1.25, 1.75])
        self.assertEqual([record["branch"] for record in records], ["fixture", "fixture"])

    def test_project_budget_warns_then_denies_and_keeps_global_budget(self):
        def check(total, label="fixture", global_limit="100"):
            self.terminal.write_usage(f'{{"timestamp":"{MONTH}-01","project":"fixture","costUSD":{total}}}\n')
            output = self.terminal.usage_command("--budget-guard", global_limit, "--project", f"{label}=10")
            return json.loads(output or "{}")

        self.assertEqual(check(1), {})
        warning = check(7)
        self.assertIn("on pace", warning["systemMessage"])
        self.assertNotIn("hookSpecificOutput", warning)
        warning = check(8)
        self.assertIn("80%", warning["systemMessage"])
        self.assertNotIn("hookSpecificOutput", warning)
        self.assertIn('Project "fixture"', check(10)["hookSpecificOutput"]["permissionDecisionReason"])
        self.assertEqual(check(10, "other"), {})
        self.assertIn("Logged spend", check(10, "other", "10")["hookSpecificOutput"]["permissionDecisionReason"])

    def test_stale_codex_sample_is_marked(self):
        self.terminal.install_quota({
            "stale": True, "has_primary": True, "primary_pct": 37,
            "primary_reset_at": NOW + 180,
        })
        for renderer in RENDERERS:
            quota = self.terminal.render(renderer, {})[-1]
            self.assertIn("(stale)", quota)
            self.assertRegex(quota, r"37%.*3m$")
            colored = self.terminal.render(renderer, {}, color=True)[-1]
            self.assertIn("\x1b[2m(stale)\x1b[0m", colored)

    def test_codex_auth_error_prompts_login(self):
        self.terminal.install_quota({"error": "auth"})
        for renderer in RENDERERS:
            self.assertIn("(codex login needed)", self.terminal.render(renderer, {})[3])

    def test_unicode_bar_tips_are_valid_utf8_in_c_locale(self):
        for percent in (98, 99, 100):
            with self.subTest(percent=percent):
                lines = self.terminal.render(RENDERERS[1], {
                    "context_window": {"used_percentage": percent, "context_window_size": 2000000},
                    "rate_limits": {"five_hour": {"used_percentage": percent}},
                })
                self.assertIn(f"{'█' * 11}▶ {percent}%/2M", lines[0])
                self.assertIn(f"{'▪' * 7}▶ {percent:3d}%", lines[2])

    def test_exponent_cost_uses_red_threshold(self):
        for renderer, red in zip(RENDERERS, ("\x1b[91m", "\x1b[38;5;196m")):
            with self.subTest(renderer=renderer.name):
                header = self.terminal.render(renderer, '{"cost":{"total_cost_usd":5E+1}}', color=True)[0]
                self.assertIn(f"{red}$50.000" if "ascii" in renderer.name else f"{red}💰 $50.000", header)

    def test_workspace_framing_and_ansi_safety(self):
        workspace = self.terminal.home / "proj\\c\n\x1b[31m\x85\n"
        workspace.mkdir()
        # The workspace parser must retain the raw path for Git while cleaning its label.
        subprocess.run(["git", "init", "-q", "-b", "fixture", str(workspace)], env=GIT_ENV, check=True)
        payload = {
            "model": {"display_name": "Claude Demo\\033[31m\x07"},
            "workspace": {"current_dir": str(workspace)},
            "rate_limits": {"five_hour": {"used_percentage": 37, "resets_at": NOW + 120}},
        }
        for renderer in RENDERERS:
            with self.subTest(renderer=renderer.name):
                lines = self.terminal.render(renderer, payload, trusted=workspace)
                self.assertEqual(len(lines), 3)
                self.assertIn(r"Demo\033[31m?", lines[0])
                self.assertIn(r"proj\c??[31m??", lines[1])
                self.assertIn("fixture", lines[1])
                self.assertIn("37%", lines[2])
                self.assertIn("2m", lines[2])

    def test_numeric_render_snapshots(self):
        payload = (FIXTURES / "numeric-render.json").read_text(encoding="utf-8")
        self.terminal.install_quota((FIXTURES / "numeric-quota.json").read_text(encoding="utf-8"))
        for renderer in RENDERERS:
            with self.subTest(renderer=renderer.name):
                snapshot = FIXTURES / f"{renderer.stem}.txt"
                lines = self.terminal.render(renderer, payload)
                self.assertEqual(lines, snapshot.read_text(encoding="utf-8").splitlines())
                self.assertLessEqual(max(map(cells, lines)), 80)

    def test_decimal_comma_locale(self):
        locales = subprocess.check_output(["locale", "-a"], text=True).splitlines()
        german = next((name for name in locales if name.lower().replace("-", "") == "de_de.utf8"), None)
        if german is None:
            self.skipTest("German UTF-8 locale is unavailable")
        self.terminal.write_usage(f'{{"timestamp":"{MONTH}-01","cost_usd":2.5e0}}\n')
        for renderer in RENDERERS:
            with self.subTest(renderer=renderer.name):
                lines = self.terminal.render(
                    renderer, '{"cost":{"total_cost_usd":1.23e-1}}', LC_ALL=german,
                )
                self.assertIn("$0.123", lines[0])
                self.assertIn("$2.500", lines[2])

    def test_monthly_spend_accepts_only_finite_numeric_costs(self):
        self.terminal.write_usage(
            f'{{"timestamp":"{MONTH}-01","costUSD":2e0}}\n'
            f'{{"timestamp":"{MONTH}-02","cost_usd":3}}\n'
            f'{{"timestamp":"{MONTH}-03","costUSD":"1\\n1000"}}\n'
            f'{{"timestamp":"{MONTH}-04","costUSD":1e999}}\n'
            f'{{"timestamp":"{MONTH}-05","costUSD":-1}}\n'
            f'{{"timestamp":"{MONTH}-06","cost_usd":true}}\n'
            '{"timestamp":"2033-04-01","costUSD":100}\n\n'
        )
        for renderer in RENDERERS:
            with self.subTest(renderer=renderer.name):
                lines = self.terminal.render(renderer, {}, XDG_CACHE_HOME=str(self.terminal.home / renderer.stem))
                self.assertIn("$5.000", lines[2])

    def test_malformed_usage_suppresses_partial_total(self):
        record = f'{{"timestamp":"{MONTH}-01","costUSD":2}}'
        self.terminal.write_usage(f'{record}\n{{broken\n{record}\n')
        for renderer in RENDERERS:
            with self.subTest(renderer=renderer.name):
                lines = self.terminal.render(renderer, {})
                self.assertIn("$?.??? (1 bad lines)", "\n".join(lines))
                self.assertNotIn("$2.000", "\n".join(lines))
                self.assertFalse((self.terminal.home / ".cache/agent-statusline/monthly-spend").exists())

    def test_utc_month_and_unterminated_usage_record(self):
        record = f'{{"timestamp":"{MONTH}-01T00:30:00Z","costUSD":2}}'
        for renderer in RENDERERS:
            for tail, total in (('{broken', "$2.000"), (record, "$4.000"), ('{broken\n', None)):
                with self.subTest(renderer=renderer.name, tail=tail):
                    self.terminal.write_usage(f"{record}\n{tail}")
                    cache = self.terminal.home / f"{renderer.stem}-{total}"
                    usage = self.terminal.render(renderer, {}, XDG_CACHE_HOME=str(cache),
                                                 TZ="America/Los_Angeles")[2]
                    if total is None:
                        self.assertIn("$?.??? (1 bad lines)", usage)
                    else:
                        self.assertIn("May", usage)
                        self.assertIn(total, usage)

    def test_spend_cache_survives_ttl_while_usage_file_is_unchanged(self):
        usage = self.terminal.claude / "usage.jsonl"
        for renderer in RENDERERS:
            with self.subTest(renderer=renderer.name):
                cache = self.terminal.home / f"id-{renderer.stem}"
                self.terminal.set_time(NOW)
                self.terminal.write_usage(f'{{"timestamp":"{MONTH}-01","costUSD":5}}\n')
                env = {"XDG_CACHE_HOME": str(cache)}
                self.assertIn("$5.000", self.terminal.render(renderer, {}, **env)[2])
                spend = cache / "agent-statusline/monthly-spend"
                spend.write_text(spend.read_text().replace("5.000", "9.000"))  # sentinel
                self.terminal.set_time(NOW + 1000)
                self.assertIn("$9.000", self.terminal.render(renderer, {}, **env)[2])
                usage.write_text(f'{{"timestamp":"{MONTH}-01","costUSD":16}}\n')  # new size
                self.assertIn("$16.000", self.terminal.render(renderer, {}, **env)[2])
                spend.write_text(spend.read_text().replace("16.000", "19.000"))
                self.terminal.set_time(NOW + 4600)
                self.assertIn("$16.000", self.terminal.render(renderer, {}, **env)[2])
        self.terminal.set_time(NOW)

    def test_spend_cache_detects_same_size_and_second_edits_and_replacements(self):
        usage = self.terminal.claude / "usage.jsonl"
        self.terminal.write_usage(f'{{"timestamp":"{MONTH}-01","costUSD":5}}\n')
        initial_time = NOW * 10**9
        os.utime(usage, ns=(initial_time, initial_time))
        renderer = RENDERERS[0]
        self.assertIn("$5.000", self.terminal.render(renderer, {})[2])
        self.terminal.set_time(NOW + 60)
        usage.write_text(usage.read_text().replace(":5", ":6"))
        os.utime(usage, ns=(initial_time, initial_time + 500_000_000))
        self.assertIn("$6.000", self.terminal.render(renderer, {})[2])
        self.terminal.set_time(NOW + 120)
        replacement = usage.with_suffix(".new")
        replacement.write_text(usage.read_text().replace(":6", ":7"))
        os.utime(replacement, ns=(initial_time, initial_time + 500_000_000))
        replacement.replace(usage)
        self.assertIn("$7.000", self.terminal.render(renderer, {})[2])

    def test_budget_guard_denies_at_threshold_and_rechecks_changed_log(self):
        home = self.terminal.home
        env = dict(GIT_ENV, HOME=str(home), XDG_CACHE_HOME=str(home / ".cache"),
                   PATH=f'{home}{os.pathsep}{os.environ["PATH"]}')
        def guard(limit):
            return subprocess.run(["bash", str(self.terminal.install / RENDERERS[0].name), "--budget-guard", limit],
                                  env=env, input="{}", capture_output=True, text=True, timeout=5)

        self.assertEqual(guard("5").stdout, "")
        self.terminal.write_usage(f'{{"timestamp":"{MONTH}-01","costUSD":4.999}}\n')
        self.assertEqual(guard("5").stdout, "")
        self.terminal.write_usage(f'{{"timestamp":"{MONTH}-01","costUSD":5}}\n')
        denied = guard("5")
        self.assertEqual(denied.returncode, 0)
        decision = json.loads(denied.stdout)["hookSpecificOutput"]
        self.assertEqual(decision["hookEventName"], "PreToolUse")
        self.assertEqual(decision["permissionDecision"], "deny")
        self.assertIn("$5.000", decision["permissionDecisionReason"])
        self.terminal.write_usage("malformed\n")
        unavailable = guard("5")
        self.assertEqual((unavailable.returncode, unavailable.stdout), (0, ""))
        self.assertEqual(guard("0").returncode, 1)

    def test_guard_skips_malformed_lines_and_compares_unrounded_utc_spend(self):
        self.terminal.write_usage(
            '{"timestamp":"2033-04-30T23:30:00-01:00","costUSD":4.9996}\n'
            '{bad\n'
            '{"timestamp":"2033-05-01T00:00:00+01:00","costUSD":100}\n'
        )
        warning = json.loads(self.terminal.usage_command("--budget-guard", "5"))
        self.assertIn("1 malformed", warning["systemMessage"])
        self.assertNotIn("hookSpecificOutput", warning)
        usage = self.terminal.claude / "usage.jsonl"
        with usage.open("a") as log:
            log.write(f'{{"timestamp":"{MONTH}-01","costUSD":0.001}}')
        self.assertEqual(json.loads(self.terminal.usage_command("--budget-guard", "5")), warning)
        with usage.open("a") as log:
            log.write("\n")
        denied = json.loads(self.terminal.usage_command("--budget-guard", "5"))
        self.assertEqual(denied["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertEqual(denied["systemMessage"], warning["systemMessage"])

    def test_symlinked_usage_tracks_target_changes(self):
        usage = self.terminal.claude / "usage.jsonl"
        target = self.terminal.home / "actual.jsonl"
        usage.symlink_to(target)
        self.terminal.write_usage(f'{{"timestamp":"{MONTH}-01","costUSD":4}}\n')
        self.assertEqual(self.terminal.usage_command("--budget-guard", "5"), "")
        self.assertIn("$4.000", self.terminal.render(RENDERERS[0], {})[2])
        self.terminal.write_usage(f'{{"timestamp":"{MONTH}-01","costUSD":5}}\n')
        self.assertIn('"deny"', self.terminal.usage_command("--budget-guard", "5"))
        self.terminal.set_time(NOW + 60)
        self.assertIn("$5.000", self.terminal.render(RENDERERS[0], {})[2])

    def test_long_model_label_is_bounded_before_display(self):
        for renderer in RENDERERS:
            lines = self.terminal.render(renderer, {"model": {"display_name": "x" + "\n" * 16000}})
            self.assertIn("x?", lines[0])
            self.assertLess(len(lines[0]), 600)

    def test_report_flags_in_any_order(self):
        self.terminal.write_usage(f'{{"timestamp":"{MONTH}-01","costUSD":2}}\n')
        for args in (("--report", "--json", MONTH), ("--report", MONTH, "--json"), ("--report", "--json"), ("--report", "--html", MONTH)):
            with self.subTest(args=args):
                out = self.terminal.usage_command(*args)
                json.loads(out) if "--json" in args else self.assertIn("<!doctype html>", out)

    def test_usage_report_attributes_and_escapes_labels(self):
        self.terminal.write_usage(
            f'{{"timestamp":"{MONTH}-01","costUSD":2,"project":"demo","branch":"main","model":"A"}}\n'
            f'{{"timestamp":"{MONTH}-02","cost_usd":3,"project":"demo","model":"B\\u001b"}}\n'
            '{bad\n'
        )
        report = self.terminal.usage_command("--report")
        self.assertIn(f"{MONTH} UTC spend  $5.000", report)
        self.assertIn('Project\n  $5.000  "demo"', report)
        self.assertIn('Branch\n  $3.000  (untagged)\n  $2.000  "main"', report)
        self.assertIn(r'"B\u001b"', report)
        self.assertIn("Daily average", report)
        self.assertIn("Month-end pace", report)
        self.assertIn("Skipped 1 malformed", report)
        self.assertIn("2033-04 UTC spend  $0.000", self.terminal.usage_command("--report", "2033-04"))

    def test_cap_forecast_only_when_pace_hits_limit_before_reset(self):
        def limits(pct):
            return {"rate_limits": {"five_hour": {"used_percentage": pct, "resets_at": NOW + 9000}}}
        for renderer in RENDERERS:
            with self.subTest(renderer=renderer.name):
                self.assertIn("cap ~1h40m", self.terminal.render(renderer, limits(60))[2])
                self.assertNotIn("cap ~", self.terminal.render(renderer, limits(20))[2])
        self.terminal.install_quota({
            "has_primary": True, "primary_pct": 80, "primary_reset_at": NOW + 9000,
            "primary_window_secs": 18000, "_cached_at": NOW,
        })
        for renderer in RENDERERS:
            self.assertRegex(self.terminal.render(renderer, {})[-1], r"80%.*cap ~37m")

    def test_relative_cache_root_and_concurrent_writers(self):
        home = self.terminal.home
        cache_dir = home / ".cache/agent-statusline"
        cache_dir.mkdir(parents=True, mode=0o700)
        target = home / "untouched"
        target.write_text("sentinel")
        (cache_dir / "monthly-spend.tmp").symlink_to(target)
        self.terminal.write_usage(f'{{"timestamp":"{MONTH}-01","costUSD":5}}\n')
        usage = home / ".claude/usage.jsonl"
        with ThreadPoolExecutor(max_workers=4) as pool:
            for lines in pool.map(
                lambda renderer: self.terminal.render(renderer, {}, XDG_CACHE_HOME="relative"),
                RENDERERS * 2,
            ):
                self.assertIn("$5.000", lines[2])
        self.assertFalse((home / "relative").exists())
        self.assertEqual(target.read_text(), "sentinel")
        info = usage.stat()
        self.assertRegex(
            (cache_dir / "monthly-spend").read_text(),
            rf"^4\|{NOW}\|{MONTH}\|5\.000\|{info.st_dev}:{info.st_ino}:{info.st_size}:.+\n$",
        )
        self.assertEqual((cache_dir / "monthly-spend").stat().st_mode & 0o777, 0o600)
        self.assertEqual(sorted(path.name for path in cache_dir.iterdir()), ["display-spend", "monthly-spend", "monthly-spend.tmp"])

    def test_unsafe_cache_locations_are_bypassed(self):
        home = self.terminal.home
        cache_dir = home / ".cache/agent-statusline"
        real_dir = home / "real-cache"
        cache_dir.parent.mkdir()
        real_dir.mkdir(mode=0o700)
        cache = real_dir / "monthly-spend"
        cached = f"2|{NOW}|{MONTH}|999.000\n"
        cache.write_text(cached)
        self.terminal.write_usage(f'{{"timestamp":"{MONTH}-01","costUSD":5}}\n')
        for kind in ("symlink directory", "public directory", "symlink file"):
            if kind == "symlink directory":
                cache_dir.symlink_to(real_dir, target_is_directory=True)
            elif kind == "public directory":
                cache_dir.unlink()
                cache_dir.mkdir()
                cache_dir.chmod(0o755)
                (cache_dir / cache.name).write_text(cached)
            else:
                cache_dir.chmod(0o700)
                (cache_dir / cache.name).unlink()
                (cache_dir / cache.name).symlink_to(cache)
            for renderer in RENDERERS:
                with self.subTest(renderer=renderer.name, kind=kind):
                    self.assertIn("$5.000", self.terminal.render(renderer, {})[2])
                    self.assertEqual((cache_dir / cache.name).read_text(), cached)
                    self.assertEqual(cache.read_text(), cached)

    def test_cache_expiry_discards_stale_total_on_parse_failure(self):
        self.terminal.write_usage(f'{{"timestamp":"{MONTH}-01","costUSD":5}}\n')
        self.assertIn("$5.000", self.terminal.render(RENDERERS[0], {})[2])
        self.terminal.write_usage('{"truncated"\n')
        self.terminal.set_time(NOW + 59)
        self.assertIn("$5.000", self.terminal.render(RENDERERS[1], {})[2])
        self.terminal.set_time(NOW + 60)
        for renderer in RENDERERS:
            out = "\n".join(self.terminal.render(renderer, {}))
            self.assertNotIn("$5.000", out)
            self.assertIn("$?.???", out)

    def test_fractional_first_reset_keeps_later_fields(self):
        payload = {
            "context_window": {"context_window_size": 12.5},
            "cost": {"total_duration_ms": 12.5, "total_lines_removed": 3},
            "rate_limits": {
                "five_hour": {"used_percentage": 37, "resets_at": NOW + 0.5},
                "seven_day": {"used_percentage": 14, "resets_at": NOW + 120},
            },
            "session_name": "keep-me",
        }
        for renderer in RENDERERS:
            with self.subTest(renderer=renderer.name):
                header, workspace, limits = self.terminal.render(renderer, payload)
                self.assertIn("0%/0", header)
                self.assertIn("0s", header)
                self.assertIn("+0/-3", header)
                first, second = re.split(r" [|│] ", limits)
                self.assertRegex(first, r"5h .*37%$")
                self.assertRegex(second, r"7d .*14%.*2m$")
                self.assertIn("#keep-me", workspace)

    def test_git_status_failure_is_unknown(self):
        (self.terminal.home / ".git").mkdir()
        git = self.terminal.home / "git"
        git.write_text(
            '#!/bin/sh\nprintf "%s\\n" "$*" >> "$HOME/git-calls"\n'
            'printf "# branch.head partial\\n"\n'
            'printf "fatal: unable to read index\\n" >&2\nexit 128\n'
        )
        git.chmod(0o755)
        payload = {"workspace": {"current_dir": str(self.terminal.home)}}
        for renderer in RENDERERS:
            with self.subTest(renderer=renderer.name):
                calls = self.terminal.home / "git-calls"
                calls.write_text("")
                workspace = self.terminal.render(renderer, payload, trusted=self.terminal.home)[1]
                self.assertTrue(workspace.endswith("(git unknown)"), workspace)
                self.assertNotIn("partial", workspace)
                self.assertRegex(calls.read_text(), r"\A[^\n]+ status --porcelain=v2 [^\n]+\n\Z")

    def test_git_porcelain_records(self):
        (self.terminal.home / ".git").mkdir()
        git = self.terminal.home / "git"
        git.write_text(
            "#!/bin/sh\ncat <<'EOF'\n"
            "# branch.oid 123456789abcdef\n# branch.head (detached)\n# branch.ab +2 -3\n"
            "1 MM discarded fields\n2 R. renamed file\told file\n"
            "u UU unmerged file\n? new file\nEOF\n"
        )
        git.chmod(0o755)
        payload = {"workspace": {"current_dir": str(self.terminal.home)}}
        for renderer in RENDERERS:
            with self.subTest(renderer=renderer.name):
                line = self.terminal.render(renderer, payload, trusted=self.terminal.home)[1]
                self.assertIn("1234567", line)
                self.assertRegex(line, r"[\^↑]2[v↓]3")
                self.assertRegex(line, r"(\+3 ~2 \?1|●3staged ✎2changed \?1new)")

    def test_git_requires_matching_trust_and_disables_fsmonitor(self):
        home = self.terminal.home
        (home / ".git").mkdir()
        git = home / "git"
        git.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$HOME/git-calls"\n'
                       'printf "# branch.head fixture\\n"\n')
        git.chmod(0o755)
        calls = home / "git-calls"
        payload = {"workspace": {"current_dir": str(home)}}
        for renderer in RENDERERS:
            with self.subTest(renderer=renderer.name):
                for trusted in (None, home / "other"):
                    line = self.terminal.render(renderer, payload, trusted=trusted)[1]
                    self.assertNotIn("fixture", line)
                    self.assertIn("(git off)", line)
                    self.assertFalse(calls.exists())
                self.assertIn("fixture", self.terminal.render(renderer, payload, trusted=f"{home}/other:{home}")[1])
                args = calls.read_text().splitlines()
                self.assertIn("core.fsmonitor=false", args)
                self.assertIn("--untracked-files=normal", args)
                calls.unlink()

    def test_git_uses_trusted_project_when_current_dir_is_nested(self):
        home = self.terminal.home
        subprocess.run(["git", "init", "-q", "-b", "fixture", str(home)], env=GIT_ENV, check=True)
        nested = home / "nested"
        nested.mkdir()
        payload = {"workspace": {"current_dir": str(nested), "project_dir": str(home)}}
        for renderer in RENDERERS:
            self.assertRegex(self.terminal.render(renderer, payload, trusted=home)[1], r"nested.*fixture")
            self.assertIn("nested (git off)", self.terminal.render(renderer, payload)[1])

    def test_slow_and_oversized_git_status_is_unknown(self):
        home = self.terminal.home
        (home / ".git").mkdir()
        git = home / "git"
        payload = {"workspace": {"current_dir": str(home)}}
        for command in ("trap '' TERM; exec sleep 30", "yes '? new' | head -n 1500"):
            git.write_text(f'#!/bin/sh\nprintf "# branch.head partial\\n"\n{command}\n')
            git.chmod(0o755)
            for renderer in RENDERERS:
                with self.subTest(renderer=renderer.name, command=command):
                    line = self.terminal.render(renderer, payload, trusted=home)[1]
                    self.assertTrue(line.endswith("(git unknown)"), line)
                    self.assertNotIn("partial", line)

    def test_numeric_type_and_range_validation(self):
        payload = {
            "context_window": {"used_percentage": -1, "context_window_size": 1e100},
            "cost": {"total_duration_ms": "1/0", "total_lines_added": 0.5},
            "workspace": [],
            "rate_limits": {
                "five_hour": {"used_percentage": "08", "resets_at": "1/0"},
                "seven_day": {"used_percentage": 73.9, "resets_at": 1e100},
            },
        }
        for renderer in RENDERERS:
            with self.subTest(renderer=renderer.name):
                header, _, limits = self.terminal.render(renderer, payload)
                self.assertIn("0%/0", header)
                self.assertIn("73%", limits)
                self.assertNotIn("5h", limits)
                self.assertNotIn("now", limits)

    def test_workspace_python_is_ignored(self):
        for module in ("codex_quota", "json"):
            (self.terminal.home / f"{module}.py").write_text(
                'open("workspace-python-ran", "w").close()\n'
            )
        for installed in (False, True):
            if installed:
                (self.terminal.claude / "codex_quota.py").write_text(
                    'import json\ndef render_cached():\n    print(json.dumps({}))\n'
                )
            for renderer in RENDERERS:
                with self.subTest(renderer=renderer.name, installed=installed):
                    self.terminal.render(renderer, {})
                    self.assertFalse((self.terminal.home / "workspace-python-ran").exists())

    def test_installed_helper_reads_offline_account_cache(self):
        shutil.copyfile(ROOT / "codex_quota.py", self.terminal.claude / "codex_quota.py")
        auth_dir = self.terminal.home / ".codex"
        auth_dir.mkdir()
        (auth_dir / "auth.json").write_text(json.dumps({
            "tokens": {"access_token": "fixture", "account_id": "fixture-account"},
        }))
        cache_file = self.terminal.claude / ".codex_quota_cache.json"
        cache_file.write_text(json.dumps({
            "_account_id": "fixture-account", "_cached_at": time.time(),
            "has_primary": True, "primary_pct": 21, "primary_window_secs": 604800,
            "primary_reset_at": NOW + 300,
        }))
        for renderer in RENDERERS:
            with self.subTest(renderer=renderer.name):
                quota = self.terminal.render(renderer, {})[-1]
                self.assertRegex(quota, r"7d .*21%.*5m$")
        self.assertFalse((self.terminal.claude / ".codex_quota_cache.json.lock").exists())

    def test_codex_windows_and_live_countdown(self):
        self.terminal.install_quota({
            "has_primary": True, "primary_pct": 37.9,
            "primary_reset_at": NOW + 180, "primary_reset_secs": 500,
            "primary_window_secs": 0,
            "has_secondary": True, "secondary_pct": 19,
            "secondary_reset_secs": 240, "secondary_window_secs": 604800,
            "_cached_at": NOW, "limit_reached": True,
        })
        for timestamp, primary, secondary in [(NOW, "3m", "4m"), (NOW + 120, "1m", "2m"),
                                               (NOW + 240, "now", "now")]:
            self.terminal.set_time(timestamp)
            for renderer in RENDERERS:
                with self.subTest(renderer=renderer.name, timestamp=timestamp):
                    first, second = re.split(r" [|│] ", self.terminal.render(renderer, {})[-1])
                    self.assertRegex(first, rf"primary .*37%.*{primary}$")
                    self.assertRegex(second, rf"7d .*19%.*{secondary}$")

    def test_absent_and_invalid_codex_windows(self):
        for invalid in ({"has_primary": False, "primary_pct": 0},
                        {"has_primary": True, "primary_pct": "100"}):
            self.terminal.install_quota({
                **invalid, "has_secondary": True, "secondary_pct": 12,
                "secondary_reset_at": "1/0", "secondary_window_secs": -1,
            })
            for renderer in RENDERERS:
                with self.subTest(renderer=renderer.name, invalid=invalid):
                    quota = self.terminal.render(renderer, {})[-1]
                    self.assertRegex(quota, r"secondary .*12%$")
                    self.assertNotIn("primary", quota)

    def test_cell_width_at_common_terminal_sizes(self):
        self.assertEqual(cells("A한e\u0301📁"), 6)
        payload = {
            "model": {"display_name": "한e\u0301"},
            "context_window": {"used_percentage": 58, "context_window_size": 200000},
            "workspace": {"current_dir": "/tmp/한"},
            "rate_limits": {"five_hour": {"used_percentage": 37}},
        }
        for renderer in RENDERERS:
            for columns in (60, 80, 120):
                with self.subTest(renderer=renderer.name, columns=columns):
                    lines = self.terminal.render(renderer, payload, columns)
                    self.assertEqual(len(lines), 3)
                    self.assertLessEqual(max(map(cells, lines)), columns)
                    self.assertEqual(cells(lines[1]), 15 if renderer.name.startswith("statusline.ascii") else 14)

        resets = (NOW + 9000, NOW + 302400)
        payload["rate_limits"] = {
            key: {"used_percentage": 80, "resets_at": reset}
            for key, reset in zip(("five_hour", "seven_day"), resets)
        }
        self.terminal.install_quota({
            "has_primary": True, "primary_pct": 80, "primary_window_secs": 18000,
            "primary_reset_at": resets[0], "has_secondary": True, "secondary_pct": 80,
            "secondary_window_secs": 604800, "secondary_reset_at": resets[1],
        })
        self.terminal.write_usage(f'{{"timestamp":"{MONTH}-01","costUSD":123}}\n')
        for renderer in RENDERERS:
            for columns in (60, 80, 120):
                with self.subTest(renderer=renderer.name, columns=columns, forecasts=True):
                    lines = self.terminal.render(renderer, payload, columns)
                    self.assertEqual(len(lines), 4)
                    for row in lines[2:]:
                        self.assertLessEqual(cells(row), columns)
                        self.assertEqual(row.count("80%"), 2)
                        if columns == 120:
                            self.assertEqual(row.count("cap ~"), 2)
                    self.assertIn("$123.000", lines[2])


def benchmark(samples, max_ms, large_worktree=False, large_usage_log=False):
    exceeded = False
    with tempfile.TemporaryDirectory() as directory:
        fixture = TerminalFixture(directory)
        payload = {}
        trusted = None
        if large_worktree:
            trusted = fixture.home / "worktree"
            subprocess.run(["git", "init", "-q", str(trusted)], env=GIT_ENV, check=True)
            untracked = trusted / "untracked"
            untracked.mkdir()
            for index in range(50_000):
                (untracked / str(index)).touch()
            payload = {"workspace": {"current_dir": str(trusted)}}
        for renderer in RENDERERS:
            if large_usage_log:
                fixture.write_usage(f'{{"timestamp":"{MONTH}-01","costUSD":0.125}}\n' * 100_000)
            cache_root = fixture.home / renderer.stem
            durations = []
            for _ in range(samples + int(large_usage_log)):
                started = time.perf_counter()
                lines = fixture.render(renderer, payload, trusted=trusted, XDG_CACHE_HOME=str(cache_root))
                durations.append((time.perf_counter() - started) * 1000)
                if large_usage_log and "$12500.000" not in lines[2]:
                    raise AssertionError(f"Expected the full spend total, got {lines[2]!r}")
                if large_worktree and not re.search(r"\?1(?:new)?$", lines[1].rstrip()):
                    raise AssertionError(f"Expected one untracked directory, got {lines[1]!r}")
            if large_usage_log:
                cache = cache_root / "agent-statusline/monthly-spend"
                if not cache.is_file():
                    raise AssertionError("Expected the cold render to populate the spend cache")
                cold = durations.pop(0)
                print(f"{renderer.name} (100,000 usage records): cold {cold:.1f} ms")
                if max_ms is not None and cold > max_ms:
                    print(f"{renderer.name} cold render exceeded the {max_ms:g} ms budget", file=sys.stderr)
                    exceeded = True
                usage = fixture.claude / "usage.jsonl"
                logging_cache = fixture.home / (renderer.stem + "-logging")
                logging_payload = {"session_id": "bench", "cost": {"total_cost_usd": 0, "total_duration_ms": 0}}
                fixture.render(renderer, logging_payload, XDG_CACHE_HOME=str(logging_cache),
                               STATUSLINE_LOG_USAGE="1")
                logged = []
                for step in range(1, 4):
                    logging_payload["cost"].update(total_cost_usd=step, total_duration_ms=step)
                    started = time.perf_counter()
                    lines = fixture.render(renderer, logging_payload, XDG_CACHE_HOME=str(logging_cache),
                                           STATUSLINE_LOG_USAGE="1")
                    logged.append((time.perf_counter() - started) * 1000)
                    if f"${12500 + step:.3f}" not in lines[2]:
                        raise AssertionError(f"Expected logged spend to grow, got {lines[2]!r}")
                print(f"{renderer.name} logging render with changing cost: max {max(logged):.1f} ms")
                if max_ms is not None and max(logged) > max_ms:
                    print(f"{renderer.name} logging render exceeded the {max_ms:g} ms budget", file=sys.stderr)
                    exceeded = True
                fixture.usage_command("--budget-guard", "12500", cache=cache_root)
                started = time.perf_counter()
                with usage.open("a") as log:
                    log.write(f'{{"timestamp":"{MONTH}-01","costUSD":1}}\n')
                decision = json.loads(fixture.usage_command("--budget-guard", "12501", cache=cache_root))
                appended = (time.perf_counter() - started) * 1000
                if decision["hookSpecificOutput"]["permissionDecision"] != "deny":
                    raise AssertionError("Expected the guard to count the new record")
                print(f"{renderer.name} guard after append: {appended:.1f} ms")
                if max_ms is not None and appended > max_ms:
                    print(f"{renderer.name} guard exceeded the {max_ms:g} ms budget", file=sys.stderr)
                    exceeded = True
            slowest = max(durations)
            scenario = ("50,000 untracked files" if large_worktree
                        else "cached spend" if large_usage_log else "empty input")
            print(f"{renderer.name} ({samples} runs, {scenario}): median {statistics.median(durations):.1f} ms, "
                  f"max {slowest:.1f} ms")
            if max_ms is not None and slowest > max_ms:
                print(f"{renderer.name} exceeded the {max_ms:g} ms budget", file=sys.stderr)
                exceeded = True
    return int(exceeded)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--benchmark"]:
        parser = argparse.ArgumentParser()
        parser.add_argument("--benchmark", action="store_true")
        scenario = parser.add_mutually_exclusive_group()
        scenario.add_argument("--large-worktree", action="store_true")
        scenario.add_argument("--large-usage-log", action="store_true")
        parser.add_argument("--max-ms", type=float, help="maximum latency per render in milliseconds")
        args = parser.parse_args()
        if args.max_ms is not None and not 0 < args.max_ms < float("inf"):
            parser.error("--max-ms must be positive and finite")
        sys.exit(benchmark(20, args.max_ms, args.large_worktree, args.large_usage_log))
    else:
        unittest.main()
