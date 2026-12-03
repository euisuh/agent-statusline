import io
import json
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import codex_quota


class CodexQuotaTests(unittest.TestCase):
    def setUp(self):
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.cache_file = Path(temp_dir.name) / "cache.json"
        auth_file = Path(temp_dir.name) / "auth.json"
        auth_file.write_text(json.dumps({
            "tokens": {"access_token": "t", "account_id": "a"},
        }))
        paths = patch.multiple(
            codex_quota,
            CACHE_FILE=str(self.cache_file),
            AUTH_FILE=str(auth_file),
        )
        paths.start()
        self.addCleanup(paths.stop)
        http = patch("codex_quota.urllib.request.urlopen")
        self.urlopen = http.start()
        self.addCleanup(http.stop)
        self.response = self.urlopen.return_value.__enter__.return_value

    def test_success_writes_cache(self):
        self.response.read.return_value = json.dumps({
            "rate_limit": {
                "primary_window": {
                    "used_percent": 37,
                    "reset_after_seconds": 120,
                    "reset_at": 1999999999,
                    "limit_window_seconds": 18000,
                },
                "secondary_window": {
                    "used_percent": 14,
                    "reset_after_seconds": 3600,
                    "reset_at": 2000003599,
                    "limit_window_seconds": 604800,
                },
                "limit_reached": False,
            },
            "plan_type": "pro",
        }).encode()

        result = codex_quota.fetch_quota()

        self.assertEqual(result["primary_pct"], 37)
        self.assertTrue(result["has_primary"])
        self.assertEqual(result["secondary_pct"], 14)
        self.assertTrue(result["has_secondary"])
        self.assertEqual(result["plan_type"], "pro")
        self.assertEqual(json.loads(self.cache_file.read_text()), result)
        self.urlopen.assert_called_once()

    def test_null_secondary_window(self):
        self.response.read.return_value = json.dumps({
            "rate_limit": {
                "primary_window": {"used_percent": 37},
                "secondary_window": None,
            },
            "plan_type": "pro",
        }).encode()

        result = codex_quota.fetch_quota()

        self.assertFalse(result["has_secondary"])
        self.assertEqual(result["secondary_pct"], 0)

    def assert_failure(self, exception_type):
        with self.assertRaises(exception_type):
            codex_quota.fetch_quota()
        with patch("sys.stdout", new_callable=io.StringIO) as output:
            with self.assertRaises(SystemExit) as exit_result:
                codex_quota.main()
        self.assertEqual(exit_result.exception.code, 1)
        error = json.loads(output.getvalue())
        self.assertEqual(set(error), {"error"})
        self.assertIsInstance(error["error"], str)
        self.assertTrue(error["error"])
        self.assertFalse(self.cache_file.exists())

    def test_timeouts(self):
        for exception_type in (TimeoutError, socket.timeout):
            with self.subTest(exception_type=exception_type):
                self.urlopen.side_effect = exception_type("timed out")
                self.assert_failure(exception_type)

    def test_malformed_json(self):
        self.response.read.return_value = b"not json"
        self.assert_failure(json.JSONDecodeError)


if __name__ == "__main__":
    unittest.main()
