from email.message import Message
import io
import json
from pathlib import Path
import socket
import sys
import time
import tempfile
import unittest
import urllib.request
from urllib.error import HTTPError
from urllib.response import addinfourl
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import codex_quota

ORIGINAL_BUILD_OPENER = urllib.request.build_opener


class CodexQuotaTests(unittest.TestCase):
    def setUp(self):
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.cache_file = Path(temp_dir.name) / "cache.json"
        self.auth_file = Path(temp_dir.name) / "auth.json"
        self.auth_file.write_text(json.dumps({
            "tokens": {"access_token": "t", "account_id": "a"},
        }))
        paths = patch.multiple(
            codex_quota,
            CACHE_FILE=str(self.cache_file),
            AUTH_FILE=str(self.auth_file),
        )
        paths.start()
        self.addCleanup(paths.stop)
        http = patch("codex_quota.urllib.request.build_opener")
        self.opener = http.start()
        self.urlopen = self.opener.return_value.open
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
        self.assertNotIn("fixture-value", output.getvalue())
        self.assertFalse(self.cache_file.exists())

    def test_incomplete_windows_are_unavailable(self):
        for incomplete in ({"reset_at": 123}, {"used_percent": None},
                           {"used_percent": "0"}, {"used_percent": False},
                           {"used_percent": float("inf")}, {"used_percent": -1},
                           ["unexpected"]):
            for window in ("primary", "secondary"):
                with self.subTest(window=window, incomplete=incomplete):
                    windows = dict.fromkeys(("primary", "secondary"), {"used_percent": 0})
                    windows[window] = incomplete
                    self.response.read.return_value = json.dumps({
                        "rate_limit": {f"{key}_window": value for key, value in windows.items()},
                    }).encode()
                    result = codex_quota.fetch_quota()
                    self.assertFalse(result[f"has_{window}"])
                    other = "secondary" if window == "primary" else "primary"
                    self.assertTrue(result[f"has_{other}"])
                    self.assertEqual(result[f"{other}_pct"], 0)

    def test_redirect_is_rejected_before_target_request(self):
        class SimulatedHTTPS(urllib.request.HTTPSHandler):
            def https_open(self, request):
                requests.append(request)
                headers = Message()
                headers["Location"] = "https://other.invalid/usage"
                response = addinfourl(io.BytesIO(), headers, request.full_url, 302)
                response.msg = "Found"
                return response

        requests = []
        opener = ORIGINAL_BUILD_OPENER(
            codex_quota.NoRedirect(), SimulatedHTTPS(), urllib.request.ProxyHandler({})
        )
        self.opener.return_value = opener
        with self.assertRaises(HTTPError) as error:
            codex_quota.fetch_quota()
        self.addCleanup(error.exception.close)
        self.assertEqual(error.exception.code, 302)
        self.assertEqual([request.full_url for request in requests], [codex_quota.API_URL])

    def test_malformed_authorization_is_sanitized(self):
        token = "fixture-value"
        self.auth_file.write_text(json.dumps({
            "tokens": {"access_token": token + "\r\n", "account_id": "a"},
        }))
        self.assert_failure(ValueError)
        self.urlopen.assert_not_called()

    def test_transport_error_is_sanitized(self):
        self.urlopen.side_effect = ValueError("header contained fixture-value")
        self.assert_failure(ValueError)

    def test_cache_requires_matching_account_and_nonnegative_age(self):
        now = time.time()
        for account, timestamp, expected in [
            ("a", now - 1, True),
            ("b", now - 1, False),
            ("a", now + 60, False),
            ("a", now - 600, False),
        ]:
            with self.subTest(account=account, timestamp=timestamp):
                self.cache_file.write_text(json.dumps({
                    "_account_id": account, "_cached_at": timestamp,
                }))
                self.assertEqual(codex_quota.load_cache("a") is not None, expected)

    def test_failure_backoff_skips_next_refresh(self):
        self.urlopen.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            codex_quota.quota(background=False)
        with patch.object(codex_quota.subprocess, "Popen") as worker:
            self.assertIsNone(codex_quota.quota(background=True))
        worker.assert_not_called()
        self.urlopen.assert_called_once()

    def test_auth_failure_is_reported_until_retry_and_success_clears_it(self):
        for code in (401, 403):
            with self.subTest(code=code):
                start = 1000
                self.urlopen.side_effect = HTTPError(codex_quota.API_URL, code, "auth", {}, io.BytesIO())
                with patch.object(codex_quota.time, "time", return_value=start):
                    self.assertEqual(codex_quota.refresh(("t", "a")), {"error": "auth"})
                with patch.object(codex_quota.time, "time", return_value=start + 899), \
                     patch.object(codex_quota.subprocess, "Popen") as worker, \
                     patch("sys.stdout", new_callable=io.StringIO) as output:
                    codex_quota.render_cached()
                    self.assertEqual(json.loads(output.getvalue()), {"error": "auth"})
                    worker.assert_not_called()

                self.urlopen.side_effect = None
                self.response.read.return_value = json.dumps({
                    "rate_limit": {"primary_window": {"used_percent": 10, "reset_after_seconds": 1}},
                }).encode()
                with patch.object(codex_quota.time, "time", return_value=start + 900):
                    self.assertEqual(codex_quota.quota(background=False)["primary_pct"], 10)
                    self.assertFalse(self.cache_file.with_suffix(".json.retry").exists())
                with patch.object(codex_quota.time, "time", return_value=start + 901), \
                     patch.object(codex_quota.subprocess, "Popen") as worker:
                    self.assertIsNone(codex_quota.quota(background=True))
                    worker.assert_called_once()
                self.cache_file.unlink()

    def test_relogin_to_same_account_retries_immediately(self):
        self.urlopen.side_effect = HTTPError(codex_quota.API_URL, 401, "auth", {}, io.BytesIO())
        self.assertEqual(codex_quota.quota(background=False), {"error": "auth"})
        self.auth_file.write_text(json.dumps({
            "tokens": {"access_token": "replacement", "account_id": "a"},
        }))
        self.urlopen.side_effect = None
        self.response.read.return_value = b'{"rate_limit":{"primary_window":{"used_percent":12}}}'
        self.assertEqual(codex_quota.quota(background=False)["primary_pct"], 12)
        self.assertEqual(self.urlopen.call_count, 2)

    def test_expired_response_preserves_cache_and_backoff(self):
        sample = {"_cached_at": 600, "_account_id": "a", "primary_pct": 37,
                  "has_primary": True, "primary_reset_at": 1500}
        self.cache_file.write_text(json.dumps(sample))
        self.response.read.return_value = (
            b'{"rate_limit":{"primary_window":{"used_percent":12,"reset_at":1000}}}'
        )
        with patch.object(codex_quota.time, "time", return_value=1000):
            with self.assertRaisesRegex(ValueError, "already expired"):
                codex_quota.quota(background=False)
            self.assertEqual(codex_quota.quota(background=True)["primary_pct"], 37)
        self.assertEqual(json.loads(self.cache_file.read_text()), sample)
        self.urlopen.assert_called_once()

    def test_stale_sample_prints_during_refresh_and_backoff(self):
        sample = {
            "_account_id": "a", "_cached_at": 600,
            "has_primary": True, "primary_pct": 37, "primary_reset_at": 1500,
        }
        self.cache_file.write_text(json.dumps(sample))
        with patch.object(codex_quota.time, "time", return_value=1000), \
             patch.object(codex_quota.subprocess, "Popen") as worker, \
             patch("sys.stdout", new_callable=io.StringIO) as output:
            codex_quota.main(background=True)
            worker.assert_called_once()
            printed = json.loads(output.getvalue())
            self.assertEqual(printed["primary_pct"], 37)
            self.assertIs(printed["stale"], True)
            self.assertNotIn("_account_id", printed)

            self.response.read.return_value = b"{}"
            with self.assertRaisesRegex(ValueError, "no valid windows"):
                codex_quota.refresh(("t", "a"))
            self.assertEqual(json.loads(self.cache_file.read_text()), sample)
            self.assertIs(codex_quota.quota(background=True)["stale"], True)
            worker.assert_called_once()

    def test_absolute_and_relative_reset_boundaries(self):
        for fields in ({"primary_reset_at": 1100, "primary_reset_secs": 900},
                       {"primary_reset_secs": 100}):
            self.cache_file.write_text(json.dumps({
                "_account_id": "a", "_cached_at": 1000.5,
                "has_primary": True, "primary_pct": 100,
                "has_secondary": True, "secondary_pct": 20, "secondary_reset_at": 1400,
                **fields,
            }))
            for timestamp, available in ((1099.99, True), (1100, False), (1101, False)):
                with self.subTest(fields=fields, timestamp=timestamp), \
                     patch.object(codex_quota.time, "time", return_value=timestamp):
                    for max_age in (codex_quota.CACHE_TTL, codex_quota.MAX_CACHE_AGE):
                        sample = codex_quota.load_cache("a", max_age=max_age)
                        self.assertEqual(sample is not None, available)

    def test_stale_age_limit(self):
        self.cache_file.write_text(json.dumps({
            "_account_id": "a", "_cached_at": 1000,
            "has_primary": True, "primary_pct": 37,
        }))
        with patch.object(codex_quota.time, "time", return_value=4600):
            self.assertIsNone(codex_quota.load_cache("a", max_age=codex_quota.MAX_CACHE_AGE))

    def test_background_refresh_hands_off_lock_and_detaches_io(self):
        import fcntl
        import os

        inherited = []

        def launch(args, **kwargs):
            self.assertEqual(args[1], "-I")
            self.assertTrue(kwargs["start_new_session"])
            for stream in ("stdin", "stdout", "stderr"):
                self.assertEqual(kwargs[stream], codex_quota.subprocess.DEVNULL)
            inherited.append(os.dup(kwargs["pass_fds"][0]))
            self.addCleanup(os.close, inherited[-1])

        with patch.object(codex_quota.subprocess, "Popen", side_effect=launch) as worker:
            self.assertIsNone(codex_quota.quota(background=True))
            self.assertIsNone(codex_quota.quota(background=True))
            worker.assert_called_once()
            fcntl.flock(inherited[0], fcntl.LOCK_UN)
        self.urlopen.assert_not_called()

    def test_real_worker_holds_lock_until_exit(self):
        import fcntl
        import http.server
        import subprocess
        import threading

        body = json.dumps({"rate_limit": {"primary_window": {
            "used_percent": 55, "reset_after_seconds": 3000,
            "reset_at": 4102444800, "limit_window_seconds": 18000}}}).encode()
        hits = []

        class Slow(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                hits.append(1)
                time.sleep(1)
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Slow)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}/"
        # Run the real worker file with test paths/URL swapped in; keeps -I, pass_fds and alarm.
        runner = (
            "import re,sys;src=open(sys.argv[1]).read();"
            "src=re.sub(r'^(CACHE_FILE|AUTH_FILE|API_URL) = .*$',"
            "lambda m:m.group(1)+' = '+repr(sys.argv[{'CACHE_FILE':2,'AUTH_FILE':3,'API_URL':4}[m.group(1)]]),"
            "src,flags=re.M);sys.argv=[sys.argv[1],'--refresh-worker'];"
            "exec(compile(src,'codex_quota.py','exec'),{'__name__':'__main__','__file__':'codex_quota.py'})"
        )
        started = []
        real_popen = subprocess.Popen

        def launch(args, **kwargs):
            argv = [args[0], "-I", "-c", runner, args[2],
                    str(self.cache_file), str(self.auth_file), url]
            started.append(real_popen(argv, **kwargs))
            return started[-1]

        self.cache_file.write_text(json.dumps({
            "_account_id": "a", "_cached_at": time.time() - 400,
            "has_primary": True, "primary_pct": 10,
            "primary_reset_at": 4102444800}))
        with patch.object(codex_quota.subprocess, "Popen", side_effect=launch):
            first = codex_quota.quota(background=True)
            second = codex_quota.quota(background=True)
        self.assertEqual((first["primary_pct"], second["primary_pct"]), (10, 10))
        self.assertEqual(len(started), 1)
        self.assertEqual(started[0].wait(timeout=15), 0)
        self.assertEqual(len(hits), 1)
        with open(str(self.cache_file) + ".lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.assertEqual(codex_quota.quota(background=True)["primary_pct"], 55)

    def test_failed_atomic_replace_preserves_cache(self):
        self.cache_file.write_text("original")
        with patch.object(codex_quota.os, "replace", side_effect=OSError):
            with self.assertRaises(OSError):
                codex_quota.write_cache(self.cache_file, {})
        self.assertEqual(self.cache_file.read_text(), "original")
        self.assertEqual(sorted(path.name for path in self.cache_file.parent.iterdir()),
                         ["auth.json", "cache.json"])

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
