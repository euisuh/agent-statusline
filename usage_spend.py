"""Read local JSONL spend for the statusline, budget hook, and terminal report."""
import calendar
import fcntl
import hashlib
from collections import defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import stat
import sys
import tempfile


def utc_month(timestamp):
    if not isinstance(timestamp, str):
        raise ValueError("Expected a timestamp")
    if len(timestamp) == 10:
        return date.fromisoformat(timestamp).isoformat()[:7]
    if timestamp.endswith("Z"):
        timestamp = timestamp[:-1] + "+00:00"
    value = datetime.fromisoformat(timestamp)
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc)
    return value.date().isoformat()[:7]


def record_cost(record):
    for key in ("costUSD", "cost_usd"):
        value = record.get(key)
        if type(value) is int:
            value = Decimal(value)
        if isinstance(value, Decimal) and 0 <= value <= Decimal("1.7976931348623157e308"):
            return value
    return Decimal(0)


def scan(log, size, offset, month, consume, include_partial=False):
    """Process a fixed byte range and return its last complete line offset."""
    log.seek(offset)
    malformed = 0
    while offset < size:
        line = log.readline(size - offset)
        if not line:
            break
        complete = line.endswith(b"\n")
        if not complete and not include_partial:
            break
        if line.strip():
            try:
                record = json.loads(line, parse_float=Decimal)
                if not isinstance(record, dict):
                    raise ValueError("Expected an object")
            except (ValueError, ArithmeticError, RecursionError):
                malformed += int(complete)
            else:
                try:
                    record_month = utc_month(record.get("timestamp"))
                except (ValueError, OverflowError):
                    record_month = None
                if record_month == month:
                    consume(record, record_cost(record))
        if not complete:
            break
        offset += len(line)
    return offset, malformed


def open_log(path):
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    log = os.fdopen(fd, "rb")
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        log.close()
        raise OSError("Usage log must be a regular file")
    return log


def identity(info):
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def read_checkpoint(path, month, now):
    if path is None:
        return None
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)) as file:
            if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                return None
            data = json.load(file)
        mark, offset, cost, bad, count, started, cached_month = data
        subtotal = Decimal(cost)
        if (cached_month == month and 0 <= now - started < 3600
                and len(mark) == 5 and all(type(value) is int for value in mark)
                and type(offset) is int and 0 <= offset <= mark[2]
                and type(bad) is int and bad >= 0 and type(count) is int and count >= 0
                and subtotal.is_finite() and subtotal >= 0):
            return mark, offset, subtotal, bad, count, started
    except (OSError, ValueError, TypeError, ArithmeticError, RecursionError):
        pass
    return None


def write_checkpoint(path, data):
    if path is None:
        return
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as file:
            try:
                json.dump(data, file)
                file.close()
                os.replace(file.name, path)
            finally:
                Path(file.name).unlink(missing_ok=True)
    except OSError:
        pass


def guard(path, cache_dir, month, now, limit):
    checkpoint_path = None
    try:
        cache_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = cache_dir.lstat()
        if stat.S_ISDIR(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o700 and info.st_uid == os.geteuid():
            checkpoint_path = cache_dir / "budget-spend"
    except OSError:
        pass
    checkpoint = read_checkpoint(checkpoint_path, month, now)
    result = {}
    for _ in range(3):
        with open_log(path) as log:
            before = identity(os.fstat(log.fileno()))
            if checkpoint and (checkpoint[0] == before
                               or (checkpoint[0][:2] == before[:2] and checkpoint[0][2] < before[2])):
                _, offset, subtotal, bad, count, started = checkpoint
            else:
                offset, subtotal, bad, count, started = 0, Decimal(0), 0, 0, now

            def add(_record, cost):
                nonlocal subtotal, count
                subtotal += cost
                count += 1

            if not checkpoint or checkpoint[0] != before:
                offset, malformed = scan(log, before[2], offset, month, add)
                bad += malformed

        after = identity(path.stat())
        stable = before == after
        grew = before[:2] == after[:2] and before[2] < after[2]
        if stable or grew:
            checkpoint = before, offset, subtotal, bad, count, started
            if stable or subtotal >= limit:
                write_checkpoint(checkpoint_path, [before, offset, str(subtotal), bad, count, started, month])
                break
        else:
            checkpoint = None
    else:
        return deny("Usage log changed during budget checks. Retry the tool call.")

    if subtotal >= limit:
        result = deny(f"Logged spend for {month} (UTC) is ${subtotal:.3f}, reaching the ${limit} budget.")
    if bad and count:
        result["systemMessage"] = f"Budget guard skipped {bad} malformed usage log line(s)."
    return result


def deny(reason):
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": reason}}


def report(path, month, today):
    first = date.fromisoformat(month + "-01")
    groups = {field: defaultdict(Decimal) for field in ("project", "branch", "model")}
    total = Decimal(0)

    def add(record, cost):
        nonlocal total
        total += cost
        for field, amounts in groups.items():
            label = record.get(field)
            amounts[label[:160] if isinstance(label, str) and label else None] += cost

    with open_log(path) as log:
        _, bad = scan(log, os.fstat(log.fileno()).st_size, 0, month, add)
    days = calendar.monthrange(first.year, first.month)[1]
    elapsed = today.day if today.strftime("%Y-%m") == month else days if today >= first else 0
    print(f"{month} UTC spend  ${total:.3f}")
    if elapsed:
        print(f"Daily average    ${total / elapsed:.3f}")
        if elapsed < days:
            print(f"Month-end pace   ${total * days / elapsed:.3f}")
    for field, amounts in groups.items():
        if amounts:
            print(field.capitalize())
            for label, cost in sorted(amounts.items(), key=lambda item: (-item[1], item[0] or "")):
                print(f"  ${cost:.3f}  {json.dumps(label) if label is not None else '(untagged)'}")
    if bad:
        print(f"Skipped {bad} malformed usage log line(s).")


def log_usage(path, state_dir, now, branch, payload):
    """Append the session's cost delta since the last render as one JSONL record."""
    data = json.loads(payload, parse_float=Decimal)
    session = data.get("session_id")
    cost = (data.get("cost") or {}).get("total_cost_usd")
    if not isinstance(session, str) or not session or isinstance(cost, bool) \
            or not isinstance(cost, (int, Decimal)) or not 0 <= cost <= 10**12:
        return
    state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = state_dir.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
        return
    state = state_dir / ("logged-" + hashlib.sha256(session.encode()).hexdigest()[:32])
    fd = os.open(state, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+") as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        try:
            last = Decimal(file.read().strip() or 0)
        except ArithmeticError:
            last = Decimal(0)
        # A counter that went down means a new or resumed session: count from zero.
        delta = Decimal(cost) - (last if last <= cost else 0)
        if delta > 0:
            record = {"timestamp": datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                      "costUSD": float(delta), "session_id": session}
            for field, value in (("project", (data.get("workspace") or {}).get("project_dir")),
                                 ("branch", branch), ("model", (data.get("model") or {}).get("display_name"))):
                if isinstance(value, str) and value:
                    record[field] = os.path.basename(value.rstrip("/")) if field == "project" else value[:160]
            line = (json.dumps(record) + "\n").encode()
            append = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            try:
                os.write(append, line)
            finally:
                os.close(append)
        file.seek(0)
        file.truncate()
        file.write(str(cost))


def main():
    if sys.argv[1] == "log":
        try:
            log_usage(Path(sys.argv[2]), Path(sys.argv[3]), int(sys.argv[4]), sys.argv[5], sys.stdin.read())
        except (OSError, ValueError, ArithmeticError, RecursionError, AttributeError):
            pass
        return 0
    mode, filename, month, *args = sys.argv[1:]
    path = Path(filename)
    try:
        if mode == "display":
            total = Decimal(0)

            def add(_record, cost):
                nonlocal total
                total += cost

            with open_log(path) as log:
                _, bad = scan(log, os.fstat(log.fileno()).st_size, 0, month, add, include_partial=True)
            if bad:
                return 1
            print(f"{total:.3f}")
        elif mode == "--budget-guard":
            cache_dir, now, limit = args
            result = guard(path, Path(cache_dir), month, int(now), Decimal(limit))
            if result:
                print(json.dumps(result))
        else:
            report(path, month, datetime.fromtimestamp(int(args[0]), timezone.utc).date())
    except (OSError, ValueError, OverflowError):
        if mode == "--budget-guard":
            return 0
        if mode == "--report":
            print("Cannot report spend. Check the usage log and YYYY-MM month.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
