from decimal import Decimal
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import usage_spend


class BudgetRaceTests(unittest.TestCase):
    def test_concurrent_append_retries_from_checkpoint_and_keeps_denial(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / "cache"
            path = Path(directory) / "usage.jsonl"
            record = b'{"timestamp":"2033-05-01","costUSD":1}\n'
            path.write_bytes(record)
            scan = usage_spend.scan

            def append_after_scan(*args):
                result = scan(*args)
                with path.open("ab") as log:
                    log.write(record)
                return result

            with patch.object(usage_spend, "scan", side_effect=append_after_scan) as scanner:
                decision = usage_spend.guard(path, cache, "2033-05", 100, Decimal(2))
                self.assertEqual([call.args[2] for call in scanner.call_args_list], [0, len(record)])
                self.assertIn("$2.000", decision["hookSpecificOutput"]["permissionDecisionReason"])

    def test_same_inode_rewrite_and_growth_invalidates_checkpoint(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / "cache"
            path = Path(directory) / "usage.jsonl"
            path.write_text('{"timestamp":"2033-05-01","costUSD":0}\n')
            inode = path.stat().st_ino
            self.assertFalse(usage_spend.guard(path, cache, "2033-05", 100, Decimal(5)))
            with path.open("r+b") as log:
                log.write(b'{"timestamp":"2033-05-01","costUSD":10}\n{}\n')
            self.assertEqual(path.stat().st_ino, inode)
            self.assertIn("$10.000", usage_spend.guard(path, cache, "2033-05", 100, Decimal(5))
                          ["hookSpecificOutput"]["permissionDecisionReason"])

    def test_oversized_line_is_skipped_and_scanning_resumes(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / "cache"
            path = Path(directory) / "usage.jsonl"
            path.write_bytes(b"x" * (2 * usage_spend.MAX_RECORD) + b"\n"
                             b'{"timestamp":"2033-05-01","costUSD":10}\n')
            result = usage_spend.guard(path, cache, "2033-05", 100, Decimal(5))
            self.assertIn("1 malformed", result["systemMessage"])
            self.assertEqual(result["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_replacement_shrink_and_month_rollover_reset_checkpoint(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / "cache"
            path = Path(directory) / "usage.jsonl"
            record = '{"timestamp":"2033-05-01","costUSD":5}\n'

            def guard(month="2033-05"):
                return usage_spend.guard(path, cache, month, 100, Decimal(5))

            path.write_text(record)
            self.assertTrue(guard())
            self.assertFalse(guard("2033-06"))
            self.assertTrue(guard())
            path.write_text("")
            self.assertFalse(guard())
            replacement = path.with_suffix(".new")
            replacement.write_text(record)
            replacement.replace(path)
            self.assertTrue(guard())


class LoggerTests(unittest.TestCase):
    def test_logs_cost_deltas_per_session_and_feeds_the_guard(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / "cache"
            path = Path(directory) / "usage.jsonl"

            def log(session, cost, now=1_900_000_000):
                payload = json.dumps({"session_id": session, "cost": {"total_cost_usd": cost},
                                      "workspace": {"project_dir": "/x/proj"}, "model": {"display_name": "M"}})
                usage_spend.log_usage(path, cache, now, "main", payload)

            for session, cost in (("a", 1.5), ("a", 1.5), ("a", 4), ("b", 1), ("a", 0.5)):
                log(session, cost)
            log("a", "bad")
            log("", 3)
            records = [json.loads(line) for line in path.read_text().splitlines()]
            self.assertEqual([(r["session_id"], r["costUSD"]) for r in records],
                             [("a", 1.5), ("a", 2.5), ("b", 1.0), ("a", 0.5)])
            self.assertEqual(records[0]["project"], "proj")
            self.assertEqual(records[0]["branch"], "main")
            self.assertEqual(records[0]["model"], "M")
            self.assertEqual(records[0]["timestamp"], "2030-03-17T17:46:40Z")
            self.assertTrue(usage_spend.guard(path, cache, "2030-03", 100, Decimal(5)))
            self.assertFalse(usage_spend.guard(path, cache, "2030-03", 100, Decimal(6)))


    def test_stale_snapshot_is_ignored_and_decimal_cost_is_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / "cache"
            path = Path(directory) / "usage.jsonl"
            for cost, duration in (("1.999999999999999999", 20), ("1", 10),
                                   ("1.999999999999999999", 20)):
                payload = ('{"session_id":"a","workspace":{"git_worktree":"feature"},'
                           f'"cost":{{"total_cost_usd":{cost},"total_duration_ms":{duration}}}}}')
                usage_spend.log_usage(path, cache, 1_900_000_000, "", payload)
            records = path.read_text().splitlines()
            self.assertEqual(len(records), 1)
            self.assertEqual(json.loads(records[0], parse_float=Decimal)["costUSD"],
                             Decimal("1.999999999999999999"))
            self.assertEqual(json.loads(records[0])["branch"], "feature")
            self.assertFalse(usage_spend.guard(path, cache, "2030-03", 100, Decimal(2)))

    def test_incomplete_tail_and_short_write_leave_delta_retryable(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / "cache"
            path = Path(directory) / "usage.jsonl"
            original = b'{"timestamp":"2030-03-17","costUSD":1}'
            payload = '{"session_id":"a","cost":{"total_cost_usd":2}}'
            path.write_bytes(original + b"\n")
            write = os.write
            with patch.object(os, "write", side_effect=lambda fd, line: write(fd, line[:4])):
                with self.assertRaises(OSError):
                    usage_spend.log_usage(path, cache, 1_900_000_000, "", payload)
            self.assertEqual(path.read_bytes(), original + b"\n")
            expired = cache / "logged-old"
            expired.touch()
            os.utime(expired, (1, 1))
            usage_spend.log_usage(path, cache, 1_900_000_000, "", payload)
            self.assertFalse(expired.exists())
            self.assertEqual([json.loads(line)["costUSD"] for line in path.read_text().splitlines()], [1, 2])


    def test_unterminated_tail_is_repaired_and_counted_malformed(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / "cache"
            path = Path(directory) / "usage.jsonl"
            path.write_bytes(b'{"partial')
            usage_spend.log_usage(path, cache, 1_900_000_000, "",
                                  '{"session_id":"a","cost":{"total_cost_usd":9}}')
            lines = path.read_bytes().split(b"\n")
            self.assertEqual((lines[0], json.loads(lines[1])["costUSD"], lines[2]), (b'{"partial', 9, b""))
            found = usage_spend.totals(path, cache, "2030-03", 100, name="display-spend", tail=True)
            self.assertEqual(found[2], 1)

    def test_resumed_session_counter_reset_is_logged(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / "cache"
            path = Path(directory) / "usage.jsonl"
            for cost, duration in ((5, 100000), (6, 200000), (1, 5000), (2, 9000), (3, 150000)):
                usage_spend.log_usage(path, cache, 1_900_000_000, "", json.dumps(
                    {"session_id": "a", "cost": {"total_cost_usd": cost, "total_duration_ms": duration}}))
            self.assertEqual(sum(json.loads(line)["costUSD"] for line in path.read_text().splitlines()), 9)

    def test_moderate_cost_drop_is_not_logged_again(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / "cache"
            path = Path(directory) / "usage.jsonl"
            for cost, duration in ((10, 1000), (8, 1200)):
                usage_spend.log_usage(path, cache, 1_900_000_000, "", json.dumps(
                    {"session_id": "a", "cost": {"total_cost_usd": cost, "total_duration_ms": duration}}))
            self.assertEqual(sum(json.loads(line)["costUSD"] for line in path.read_text().splitlines()), 10)

    def test_old_bad_line_does_not_blank_later_month(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / "cache"
            path = Path(directory) / "usage.jsonl"
            path.write_text('{"timestamp":"2030-01-02","costUSD":1}\n{bad\n{"timestamp":"2030-12-02","costUSD":4}\n')
            dec = usage_spend.totals(path, cache, "2030-12", 100, name="display-spend", tail=True)
            self.assertEqual((dec[0], dec[2]), (4, 0))
            jan = usage_spend.totals(path, cache, "2030-01", 100, name="display-spend-jan", tail=True)
            self.assertEqual(jan[2], 1)

    def test_html_report_escapes_labels(self):
        out = usage_spend.html_report({"month": "2030-03", "total": "5", "skipped": 0, "month_end_pace": None,
                                       "project": [{"label": "<script>", "cost": "5"}], "branch": [], "model": []})
        self.assertIn("&lt;script&gt;", out)
        self.assertNotIn("<script>", out)

    def test_odd_fraction_digits_are_priced(self):
        for stamp in ("2030-03-01T00:00:00.12Z", "2030-03-01T00:00:00.1234567Z"):
            self.assertEqual(usage_spend.utc_month(stamp), "2030-03")

    def test_guard_args_use_budget_rules(self):
        for args, ok in ((["50"], True), (["50", "--project", "x=20"], True),
                         (["50", "--project", "x=0"], False), (["50", "--project", "x=1234567890123"], False),
                         (["$50"], False), (["50", "foo"], False)):
            with self.subTest(args=args):
                try:
                    usage_spend.parse_guard_args(args)
                except ValueError:
                    self.assertFalse(ok)
                else:
                    self.assertTrue(ok)

    def test_interruption_after_append_does_not_repeat_delta(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / "cache"
            path = Path(directory) / "usage.jsonl"
            payload = '{"session_id":"a","cost":{"total_cost_usd":2,"total_duration_ms":20}}'
            write = os.write

            def interrupt_after_write(fd, line):
                write(fd, line)
                raise KeyboardInterrupt

            with patch.object(os, "write", side_effect=interrupt_after_write):
                with self.assertRaises(KeyboardInterrupt):
                    usage_spend.log_usage(path, cache, 1_900_000_000, "", payload)
            usage_spend.log_usage(path, cache, 1_900_000_000, "", payload)
            self.assertEqual([json.loads(line)["costUSD"] for line in path.read_text().splitlines()], [2])


class TimestampAndDisplayTests(unittest.TestCase):
    def test_priced_records_with_bad_or_missing_timestamp_are_counted_malformed(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / "cache"
            path = Path(directory) / "usage.jsonl"
            path.write_text('{"timestamp":"garbage","costUSD":99}\n{"costUSD":5}\n'
                            '{"timestamp":"garbage"}\n{"timestamp":"2030-03-01","costUSD":1}\n')
            found = usage_spend.totals(path, cache, "2030-03", 100, name="display-spend", tail=True)
            self.assertEqual((found[0], found[2]), (1, 2))  # display hides spend when bad > 0
            decision = usage_spend.guard(path, cache, "2030-03", 100, Decimal(50))
            self.assertIn("skipped 2 malformed", decision["systemMessage"])

    def test_display_is_incremental_counts_partial_tail_and_hides_on_malformed(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / "cache"
            path = Path(directory) / "usage.jsonl"
            path.write_text('{"timestamp":"2030-03-01","costUSD":1}\n{"timestamp":"2030-03-01","costUSD":2}')
            self.assertEqual(usage_spend.totals(path, cache, "2030-03", 100, name="display-spend",
                                                tail=True)[0], 3)
            with path.open("a") as log:
                log.write('\n{"timestamp":"2030-03-02","costUSD":4}\n')
            scan = usage_spend.scan
            with patch.object(usage_spend, "scan", side_effect=scan) as scanner:
                found = usage_spend.totals(path, cache, "2030-03", 100, name="display-spend", tail=True)
                self.assertEqual(found[0], 7)
                self.assertEqual(scanner.call_args_list[0].args[2], len(b'{"timestamp":"2030-03-01","costUSD":1}\n'))  # resumed past the first record

    def test_report_json(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "usage.jsonl"
            path.write_text('{"timestamp":"2030-03-01","costUSD":2,"project":"p"}\n')
            from datetime import date
            from io import StringIO
            from contextlib import redirect_stdout
            out = StringIO()
            with redirect_stdout(out):
                usage_spend.report(path, "2030-03", date(2030, 3, 2), True)
            data = json.loads(out.getvalue())
            self.assertEqual((data["total"], data["project"]), ("2", [{"label": "p", "cost": "2"}]))


class ByPrTests(unittest.TestCase):
    def test_report_groups_cost_by_pr(self):
        from contextlib import redirect_stdout
        from datetime import date
        from io import StringIO
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "usage.jsonl"
            path.write_text('{"timestamp":"2030-03-01","costUSD":2,"branch":"a","session_id":"s1","project":"mine"}\n'
                            '{"timestamp":"2030-03-01","costUSD":3,"branch":"a","session_id":"s2","project":"mine"}\n'
                            '{"timestamp":"2030-03-01","costUSD":9,"branch":"none","session_id":"s3","project":"mine"}\n'
                            '{"timestamp":"2030-03-01","costUSD":40,"branch":"a","session_id":"s4","project":"other"}\n')
            out = StringIO()
            with patch.object(usage_spend, "pr_numbers", return_value={"a": 7}), \
                    patch.object(usage_spend, "repo_projects", return_value={"mine"}), redirect_stdout(out):
                usage_spend.report(path, "2030-03", date(2030, 3, 2), True, True)
            self.assertEqual(json.loads(out.getvalue())["pull_requests"],
                             [{"number": 7, "cost": "5", "sessions": 2}])

    def test_by_pr_with_html_is_rejected(self):
        with patch.object(sys, "argv", ["usage_spend.py", "--report", "/dev/null", "2030-03", "0", "--by-pr", "--html"]):
            self.assertEqual(usage_spend.main(), 1)

    def test_reused_branch_maps_to_newest_pr(self):
        out = '[{"number":9,"headRefName":"x"},{"number":3,"headRefName":"x"}]'
        with patch.object(usage_spend.subprocess, "run") as run:
            run.return_value.stdout = out
            self.assertEqual(usage_spend.pr_numbers(), {"x": 9})


class StateAndCheckpointTests(unittest.TestCase):
    def test_damaged_session_state_is_reset_and_logging_resumes(self):
        with tempfile.TemporaryDirectory() as directory:
            log, state = Path(directory) / "usage.jsonl", Path(directory) / "state"
            payload = '{"session_id":"s","cost":{"total_cost_usd":2,"total_duration_ms":10}}'
            usage_spend.log_usage(log, state, 100, "b", payload)
            (entry,) = state.iterdir()
            entry.write_text('["not-a-number", "x"]')
            payload = payload.replace(':2,', ':3,').replace(':10}', ':20}')
            usage_spend.log_usage(log, state, 200, "b", payload)
            self.assertEqual(len(log.read_text().splitlines()), 2)
            self.assertEqual(json.loads(entry.read_text()), ["3", 20])

    def test_checkpoint_survives_an_hour_and_hashes_once(self):
        with tempfile.TemporaryDirectory() as directory:
            cache, path = Path(directory) / "cache", Path(directory) / "usage.jsonl"
            path.write_text('{"timestamp":"2033-05-01","costUSD":1}\n')
            usage_spend.totals(path, cache, "2033-05", 100)
            with path.open("a") as log:
                log.write('{"timestamp":"2033-05-01","costUSD":2}\n')
            with patch.object(usage_spend, "scan", wraps=usage_spend.scan) as scanner:
                found = usage_spend.totals(path, cache, "2033-05", 100 + 7200)
            self.assertEqual(found[0], 3)
            self.assertEqual(scanner.call_args_list[0].args[2], len('{"timestamp":"2033-05-01","costUSD":1}\n'))
