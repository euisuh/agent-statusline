from decimal import Decimal
import json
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
