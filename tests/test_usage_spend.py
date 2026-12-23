from decimal import Decimal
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
