#!/usr/bin/env python3
"""Read Codex quota and refresh the local cache outside the statusline."""
import fcntl
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

CACHE_FILE = os.path.expanduser("~/.claude/.codex_quota_cache.json")
CACHE_TTL = 300
MAX_CACHE_AGE = 3600
RETRY_DELAY = 60
AUTH_RETRY_DELAY = 900
AUTH_FILE = os.path.expanduser("~/.codex/auth.json")
API_URL = "https://chatgpt.com/backend-api/codex/usage"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def read_credentials():
    with open(AUTH_FILE) as file:
        tokens = json.load(file)["tokens"]
    credentials = tokens["access_token"], tokens["account_id"]
    if not all(isinstance(value, str) and re.fullmatch(r"[!-~]+", value)
               for value in credentials):
        raise ValueError("Invalid Codex credentials")
    return credentials


def load_cache(account_id, path=None, max_age=CACHE_TTL):
    try:
        with open(path or CACHE_FILE) as file:
            data = json.load(file)
        timestamp = data.get("_cached_at")
        now = time.time()
        if (data.get("_account_id") == account_id
                and type(timestamp) in (int, float)
                and 0 <= now - timestamp < max_age):
            if sample_expired(data, now, timestamp):
                return None
            if path is None and now - timestamp >= CACHE_TTL:
                data["stale"] = True
            return data
    except (AttributeError, OSError, ValueError, OverflowError):
        pass
    return None


def valid_reset(value, maximum):
    return type(value) in (int, float) and 0 < value <= maximum and int(value) == value


def sample_expired(data, now, timestamp):
    for key in ("primary", "secondary"):
        if data.get(f"has_{key}") is not True:
            continue
        reset = data.get(f"{key}_reset_at")
        relative = data.get(f"{key}_reset_secs")
        if valid_reset(reset, 999999999999999):
            if now >= reset:
                return True
        elif valid_reset(relative, 999999999) and now >= int(timestamp) + relative:
            return True
    return False


def token_fingerprint(token):
    return hashlib.sha256(token.encode()).hexdigest()[:16]


def write_cache(path, data):
    file = tempfile.NamedTemporaryFile(mode="w", dir=os.path.dirname(path), delete=False)
    try:
        with file:
            json.dump(data, file)
        os.replace(file.name, path)
    finally:
        if os.path.exists(file.name):
            os.unlink(file.name)


def available_window(window):
    if isinstance(window, dict):
        percent = window.get("used_percent")
        if type(percent) in (int, float) and 0 <= percent <= 100:
            return window
    return {}


def fetch_quota(credentials=None):
    token, account_id = credentials or read_credentials()

    headers = {
        "Authorization": f"Bearer {token}",
        "ChatGPT-Account-Id": account_id,
        "OAI-Product-Sku": "codex",
        "Content-Type": "application/json",
        "User-Agent": "agent-statusline/1",
        "Accept": "application/json",
    }
    req = urllib.request.Request(API_URL, headers=headers)
    with urllib.request.build_opener(NoRedirect()).open(req, timeout=8) as response:
        raw = json.loads(response.read(1024 * 1024))

    sampled_at = time.time()
    rl = raw.get("rate_limit") if isinstance(raw, dict) else None
    if not isinstance(rl, dict):
        raise ValueError("Codex quota response has no valid windows")
    pw = available_window(rl.get("primary_window"))
    sw = available_window(rl.get("secondary_window"))
    if not (pw or sw):
        raise ValueError("Codex quota response has no valid windows")

    result = {
        "_cached_at": sampled_at,
        "_account_id": account_id,
        "primary_pct": pw.get("used_percent", 0),
        "primary_reset_secs": pw.get("reset_after_seconds", 0),
        "primary_reset_at": pw.get("reset_at", 0),
        "primary_window_secs": pw.get("limit_window_seconds", 0),
        "has_primary": bool(pw),
        "secondary_pct": sw.get("used_percent", 0),
        "secondary_reset_secs": sw.get("reset_after_seconds", 0),
        "secondary_reset_at": sw.get("reset_at", 0),
        "secondary_window_secs": sw.get("limit_window_seconds", 0),
        "has_secondary": bool(sw),
        "limit_reached": rl.get("limit_reached", False),
        "plan_type": raw.get("plan_type", "unknown"),
    }

    if sample_expired(result, sampled_at, sampled_at):
        raise ValueError("Codex quota response already expired")
    write_cache(CACHE_FILE, result)
    return result


def refresh(credentials):
    retry_path = CACHE_FILE + ".retry"
    retry = {
        "_account_id": credentials[1],
        "_cached_at": time.time(),
    }
    write_cache(retry_path, retry)
    try:
        result = fetch_quota(credentials)
    except urllib.error.HTTPError as error:
        if error.code not in (401, 403):
            raise
        error.close()
        write_cache(retry_path, {**retry, "error": "auth",
                                 "_token_fingerprint": token_fingerprint(credentials[0])})
        return {"error": "auth"}
    os.unlink(retry_path)
    return result


def quota(background):
    credentials = read_credentials()
    account_id = credentials[1]
    max_age = MAX_CACHE_AGE if background else CACHE_TTL
    cached = load_cache(account_id, max_age=max_age)
    if cached is not None and not cached.get("stale"):
        return cached

    with open(CACHE_FILE + ".lock", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return cached
        cached = load_cache(account_id, max_age=max_age)
        if cached is not None and not cached.get("stale"):
            return cached
        retry = load_cache(account_id, CACHE_FILE + ".retry", AUTH_RETRY_DELAY)
        if retry is not None:
            if retry.get("error") == "auth":
                if retry.get("_token_fingerprint") == token_fingerprint(credentials[0]):
                    return {"error": "auth"}
            elif time.time() - retry["_cached_at"] < RETRY_DELAY:
                return cached
        if not background:
            return refresh(credentials)
        # The worker inherits the lock and releases it on exit.
        fd = lock.fileno()
        try:
            subprocess.Popen(
                [sys.executable, "-I", os.path.abspath(__file__), "--refresh-worker"],
                pass_fds=(fd,), start_new_session=True,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        except OSError:
            if cached is None:
                raise
    return cached


def main(background=False):
    try:
        data = quota(background)
        if data is not None:
            print(json.dumps({key: value for key, value in data.items()
                              if key != "_account_id"}))
            return
        if background:
            return
    except Exception:
        pass
    print(json.dumps({"error": "Codex quota unavailable"}))
    sys.exit(1)


def render_cached():
    main(background=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["--refresh-worker"]:
        signal.alarm(10)
        try:
            refresh(read_credentials())
        except Exception:
            sys.exit(1)
    else:
        main(background=sys.argv[1:] == ["--cached"])
