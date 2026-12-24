"""Read local JSONL spend for the statusline, budget hook, and terminal report."""
import calendar
import fcntl
import hashlib
import html
from collections import defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal
import json
import os
import re
from pathlib import Path
import stat
import subprocess
import sys
import re
import tempfile
import time


MAX_RECORD = 1024 * 1024


def utc_month(timestamp):
    if not isinstance(timestamp, str):
        raise ValueError("Expected a timestamp")
    if len(timestamp) == 10:
        return date.fromisoformat(timestamp).isoformat()[:7]
    if timestamp.endswith("Z"):
        timestamp = timestamp[:-1] + "+00:00"
    # Python 3.8-3.10 fromisoformat only accepts 3 or 6 fractional digits.
    timestamp = re.sub(r"\.(\d{1,6})\d*", lambda m: "." + m.group(1).ljust(6, "0"), timestamp, count=1)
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
    # A bad line has no month of its own: charge it to the nearest valid record's month,
    # so an old bad line cannot blank later months. Unresolved ones count (conservative).
    pending = 0
    last_month = None

    def bad(count):
        nonlocal pending, malformed
        if last_month is None:
            pending += count
        elif last_month == month:
            malformed += count

    while offset < size:
        line = log.readline(min(size - offset, MAX_RECORD + 1))
        if not line:
            break
        if len(line) > MAX_RECORD:
            end = offset + len(line)
            while not line.endswith(b"\n") and end < size:
                line = log.readline(min(size - end, MAX_RECORD))
                if not line:
                    break
                end += len(line)
            if not line.endswith(b"\n"):
                break
            offset = end
            bad(1)
            continue
        complete = line.endswith(b"\n")
        if not complete and not include_partial:
            break
        if line.strip():
            try:
                record = json.loads(line, parse_float=Decimal)
                if not isinstance(record, dict):
                    raise ValueError("Expected an object")
            except (ValueError, ArithmeticError, RecursionError):
                bad(int(complete))
            else:
                try:
                    record_month = utc_month(record.get("timestamp"))
                except (ValueError, OverflowError):
                    # A priced record with an unusable timestamp must not vanish silently.
                    record_month = None
                    bad(int(complete and record_cost(record) > 0))
                if record_month is not None:
                    last_month = record_month
                    malformed += pending * (record_month == month)
                    pending = 0
                if record_month == month:
                    consume(record, record_cost(record))
        if not complete:
            break
        offset += len(line)
    return offset, malformed + pending


def open_log(path):
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    log = os.fdopen(fd, "rb")
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        log.close()
        raise OSError("Usage log must be a regular file")
    return log


def identity(info):
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def hash_range(log, digest, start, end):
    """Feed bytes [start, end) into a hashlib object and return it."""
    log.seek(start)
    size = end - start
    while size:
        chunk = log.read(min(size, MAX_RECORD))
        if not chunk:
            raise OSError("Usage log shrank during scan")
        digest.update(chunk)
        size -= len(chunk)
    return digest


def prefix_digest(log, size):
    return hash_range(log, hashlib.sha256(), 0, size).hexdigest()


def read_checkpoint(path, month, now, project):
    if path is None:
        return None
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)) as file:
            if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                return None
            data = json.load(file)
        mark, offset, cost, bad, count, started, cached_month, label, project_cost, digest = data
        subtotal = Decimal(cost)
        project_total = Decimal(project_cost)
        if (label == project and cached_month == month
                and len(mark) == 5 and all(type(value) is int for value in mark)
                and type(offset) is int and 0 <= offset <= mark[2]
                and type(bad) is int and bad >= 0 and type(count) is int and count >= 0
                and subtotal.is_finite() and 0 <= project_total <= subtotal
                and isinstance(digest, str) and len(digest) == 64):
            return mark, offset, subtotal, bad, count, started, project_total, digest
    except (OSError, ValueError, TypeError, ArithmeticError, RecursionError):
        pass
    return None


def write_json(path, data, durable=False):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as file:
        try:
            json.dump(data, file)
            if durable:
                file.flush()
                os.fsync(file.fileno())
            file.close()
            os.replace(file.name, path)
        finally:
            Path(file.name).unlink(missing_ok=True)


def totals(path, cache_dir, month, now, project=None, stop=None, name="budget-spend", tail=False):
    """Incremental month total via an append-only checkpoint, or None if the log kept changing."""
    checkpoint_path = None
    try:
        cache_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = cache_dir.lstat()
        if stat.S_ISDIR(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o700 and info.st_uid == os.geteuid():
            checkpoint_path = cache_dir / name
    except OSError:
        pass
    checkpoint = read_checkpoint(checkpoint_path, month, now, project)
    for _ in range(3):
        with open_log(path) as log:
            before = identity(os.fstat(log.fileno()))
            unchanged = checkpoint and checkpoint[0] == before
            try:
                # One hashing pass: verify the old prefix, then keep hashing the appended bytes.
                running = None
                if checkpoint and not unchanged and checkpoint[0][:2] == before[:2] \
                        and checkpoint[0][2] < before[2]:
                    running = hash_range(log, hashlib.sha256(), 0, checkpoint[0][2])
                append_only = running is not None and running.hexdigest() == checkpoint[-1]
                if unchanged or append_only:
                    _, offset, subtotal, bad, count, started, project_total, digest = checkpoint
                else:
                    offset, bad, count, started = 0, 0, 0, now
                    subtotal = project_total = Decimal(0)

                def add(record, cost):
                    nonlocal subtotal, count, project_total
                    subtotal += cost
                    count += 1
                    label = record.get("project")
                    if project is not None and isinstance(label, str) and label[:160] == project:
                        project_total += cost

                if not unchanged:
                    digest = (hash_range(log, running, checkpoint[0][2], before[2]) if append_only
                              else hash_range(log, hashlib.sha256(), 0, before[2])).hexdigest()
                    offset, malformed = scan(log, before[2], offset, month, add)
                    bad += malformed

                extra = [Decimal(0)]
                if tail and offset < before[2]:
                    # Count an unterminated last record for display, but never checkpoint it.
                    scan(log, before[2], offset, month,
                         lambda _record, cost: extra.__setitem__(0, extra[0] + cost), include_partial=True)

                after = identity(path.stat())
                stable = before == after
                grew = (before[:2] == after[:2] and before[2] < after[2]
                        and prefix_digest(log, before[2]) == digest)
            except OSError:
                checkpoint = None
                continue

        if stable or grew:
            checkpoint = before, offset, subtotal, bad, count, started, project_total, digest
            if stable or (stop and stop(subtotal, project_total)):
                if checkpoint_path is not None:
                    try:
                        write_json(checkpoint_path, [before, offset, str(subtotal), bad, count,
                                                     started, month, project, str(project_total), digest])
                    except OSError:
                        pass
                return subtotal + extra[0], project_total, bad, count
        else:
            checkpoint = None
    return None


def guard(path, cache_dir, month, now, limit, project=None, project_limit=None):
    found = totals(path, cache_dir, month, now, project,
                   lambda total, project_total: total >= limit
                   or (project is not None and project_total >= project_limit))
    if found is None:
        return deny("Usage log changed during budget checks. Retry the tool call.")
    subtotal, project_total, bad, count = found

    result = {}
    warnings = []
    budgets = [("Logged spend", subtotal, limit)]
    if project is not None:
        budgets.append((f"Project {json.dumps(project)} spend", project_total, project_limit))
        days, elapsed = month_days(month, datetime.fromtimestamp(now, timezone.utc).date())
    for label, total, budget in budgets:
        if total >= budget:
            result = deny(f"{label} for {month} (UTC) is ${total:.3f}, reaching the ${budget} budget.")
            break
        if project is not None:
            if total >= budget * Decimal("0.8"):
                warnings.append(f"{label} reached 80% of its ${budget} budget (${total:.3f}).")
            elif 0 < elapsed < days and total * days > budget * elapsed:
                warnings.append(f"{label} is on pace to exceed its ${budget} budget "
                                f"(${total * days / elapsed:.3f} projected).")
    if bad and count:
        warnings.append(f"Budget guard skipped {bad} malformed usage log line(s).")
    if warnings:
        result["systemMessage"] = " ".join(warnings)
    return result


def deny(reason):
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": reason}}


def month_days(month, today):
    first = date.fromisoformat(month + "-01")
    days = calendar.monthrange(first.year, first.month)[1]
    elapsed = today.day if today.strftime("%Y-%m") == month else days if today >= first else 0
    return days, elapsed


def pr_numbers():
    """Map branch name to PR number using gh; empty when gh is missing or fails."""
    try:
        out = subprocess.run(["gh", "pr", "list", "--state", "all", "--limit", "500",
                              "--json", "number,headRefName"],
                             capture_output=True, text=True, timeout=20, check=True).stdout
        numbers = {}
        for pr in reversed(json.loads(out)):  # gh lists newest first; a reused branch keeps its newest PR
            numbers[pr["headRefName"]] = pr["number"]
        return numbers
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return {}


def repo_projects():
    """Logged project labels that belong to the current repo: main checkout and worktree basenames."""
    try:
        out = subprocess.run(["git", "worktree", "list", "--porcelain"], capture_output=True,
                             text=True, timeout=10, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return set()
    return {os.path.basename(line[9:].rstrip("/")) for line in out.splitlines()
            if line.startswith("worktree ")}


def html_report(data):
    esc = html.escape
    rows = "".join(
        f"<h2>{esc(field.capitalize())}</h2><table>" + "".join(
            f"<tr><td>{esc(r['label'] or '(untagged)')}</td><td class=n>${Decimal(r['cost']):.3f}</td></tr>"
            for r in data[field]) + "</table>" for field in ("project", "branch", "model") if data[field])
    pace = f"<p>Month-end pace ${Decimal(data['month_end_pace']):.3f}</p>" if data["month_end_pace"] else ""
    skipped = f"<p>Skipped {data['skipped']} malformed line(s).</p>" if data["skipped"] else ""
    return ("<!doctype html><meta charset=utf-8><title>Spend " + esc(data["month"]) + "</title>"
            "<style>body{font:16px system-ui;max-width:40em;margin:2em auto;padding:0 1em}"
            "td{padding:.2em 1em .2em 0}.n{text-align:right;font-variant-numeric:tabular-nums}</style>"
            f"<h1>{esc(data['month'])} UTC spend ${Decimal(data['total']):.3f}</h1>{pace}{rows}{skipped}")


def report(path, month, today, as_json=False, by_pr=False, as_html=False):
    groups = {field: defaultdict(Decimal) for field in ("project", "branch", "model")}
    total = Decimal(0)
    pr_cost = defaultdict(Decimal)
    pr_sessions = defaultdict(set)
    mine = repo_projects() if by_pr else set()
    if by_pr and not mine:
        print("Warning: not in a git repo; --by-pr cannot filter by project.", file=sys.stderr)

    def add(record, cost):
        nonlocal total
        total += cost
        branch, label = record.get("branch"), record.get("project")
        # Same branch names recur across projects: count only this repo's records.
        if (by_pr and isinstance(branch, str)
                and (not mine or (isinstance(label, str) and label[:160] in mine))):
            pr_cost[branch[:160]] += cost
            pr_sessions[branch[:160]].add(record.get("session_id"))
        for field, amounts in groups.items():
            label = record.get(field)
            amounts[label[:160] if isinstance(label, str) and label else None] += cost

    with open_log(path) as log:
        _, bad = scan(log, os.fstat(log.fileno()).st_size, 0, month, add)
    days, elapsed = month_days(month, today)
    if by_pr:
        numbers = pr_numbers()
        prs = defaultdict(lambda: [Decimal(0), set()])
        for branch, cost in pr_cost.items():
            if branch in numbers:
                prs[numbers[branch]][0] += cost
                prs[numbers[branch]][1] |= pr_sessions[branch]
        rows = sorted(prs.items(), key=lambda item: (-item[1][0], item[0]))
        if as_json:
            print(json.dumps({"month": month, "pull_requests": [
                {"number": n, "cost": str(c), "sessions": len(ids)} for n, (c, ids) in rows]}))
        else:
            print(f"{month} UTC spend per pull request")
            for number, (cost, ids) in rows:
                print(f"  ${cost:.3f}  #{number}  ({len(ids)} session(s))")
            if not rows:
                print("  No logged branches match a pull request (is gh installed and signed in?).")
        return
    if as_json or as_html:
        data = ({
            "month": month, "total": str(total), "skipped": bad,
            "daily_average": str(total / elapsed) if elapsed else None,
            "month_end_pace": str(total * days / elapsed) if 0 < elapsed < days else None,
            **{field: [{"label": label, "cost": str(cost)} for label, cost in
                       sorted(amounts.items(), key=lambda item: (-item[1], item[0] or ""))]
               for field, amounts in groups.items()}})
        print(json.dumps(data) if as_json else html_report(data))
        return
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
    costs = data.get("cost") or {}
    cost = costs.get("total_cost_usd")
    duration = costs.get("total_duration_ms")
    if not isinstance(session, str) or not session or isinstance(cost, bool) \
            or not isinstance(cost, (int, Decimal)) or not 0 <= cost <= 10**12:
        return
    if type(duration) is not int or duration < 0:
        duration = None
    state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = state_dir.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
        return
    state = state_dir / ("logged-" + hashlib.sha256(session.encode()).hexdigest()[:32])
    append = os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(append).st_mode):
            return
        fcntl.flock(append, fcntl.LOCK_EX)
        size = os.fstat(append).st_size
        repair = b"\n" if size and os.pread(append, 1, size - 1) != b"\n" else b""

        cutoff = time.time() - 30 * 86400
        with os.scandir(state_dir) as entries:
            for entry in entries:
                if (entry.name.startswith("logged-") and entry.is_file(follow_symlinks=False)
                        and entry.stat(follow_symlinks=False).st_mtime < cutoff):
                    os.unlink(entry.path)

        previous = ["0", None]
        try:
            fd = os.open(state, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd) as file:
                raw = file.read(4096)
            # Older releases stored only the cumulative cost.
            previous = json.loads(raw) if raw.startswith("[") else [raw.strip() or "0", None]
        except FileNotFoundError:
            pass
        try:
            last, last_duration = Decimal(previous[0]), previous[1]
            if not last.is_finite() or last < 0 or (last_duration is not None
                                                    and (type(last_duration) is not int or last_duration < 0)):
                raise ValueError("Bad session state")
        except (ValueError, TypeError, IndexError, ArithmeticError):
            # Damaged state: reset the baseline instead of silently never logging again.
            last, last_duration = Decimal(0), None
        if last_duration is not None:
            if duration is None:
                return
            # ponytail: a drop to under half of both counters means a resumed session reset them
            # (new baseline); a smaller drop is an out-of-order snapshot. Raise the cutoff if resets
            # that restart above half are lost.
            reset = duration < last_duration / 2 and cost < last / 2
            if not reset and (duration < last_duration or (duration == last_duration and cost < last)):
                return
            if not reset and cost < last:
                # Moderate cost drop with rising duration: new baseline, nothing to log.
                write_json(state, [str(cost), duration])
                return
        delta = Decimal(cost) - (last if last <= cost else 0)
        state_data = [str(cost), duration]
        if not delta:
            write_json(state, state_data)
            return

        workspace = data.get("workspace") or {}
        record = {"timestamp": datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                  "session_id": session}
        for field, value in (("project", workspace.get("project_dir")),
                             ("branch", branch or workspace.get("git_worktree")),
                             ("model", (data.get("model") or {}).get("display_name"))):
            if isinstance(value, str) and value:
                record[field] = os.path.basename(value.rstrip("/")) if field == "project" else value[:160]
        line = (json.dumps(record)[:-1] + f', "costUSD": {delta}}}\n').encode()
        if len(line) > MAX_RECORD:
            return
        # An unterminated fragment becomes one counted malformed line instead of blocking logging.
        line = repair + line
        # Persist the baseline first so a killed renderer cannot count the same delta twice.
        write_json(state, state_data, durable=True)
        try:
            if os.write(append, line) != len(line):
                raise OSError("Short usage log write")
        except OSError:
            os.ftruncate(append, size)
            write_json(state, previous, durable=True)
            raise
    finally:
        os.close(append)


def budget_limit(value):
    if not re.fullmatch(r"(?:0|[1-9][0-9]{0,11})(?:[.][0-9]{1,3})?", value) or Decimal(value) <= 0:
        raise ValueError("Expected a positive USD budget")
    return Decimal(value)


def parse_guard_args(args):
    limit, *options = args
    limit = budget_limit(limit)
    project = project_limit = None
    if options:
        flag, assignment = options
        project, separator, amount = assignment.rpartition("=")
        if (flag != "--project" or not separator or not project.strip()
                or len(project) > 160 or not project.isprintable()):
            raise ValueError("Expected a project label")
        project_limit = budget_limit(amount)
    return limit, project, project_limit


def main():
    if sys.argv[1] == "--check-guard-args":
        try:
            parse_guard_args(sys.argv[2:])
        except ValueError:
            return 1
        return 0
    if sys.argv[1] == "log":
        try:
            log_usage(Path(sys.argv[2]), Path(sys.argv[3]), int(sys.argv[4]), sys.argv[5], sys.stdin.read())
        except (OSError, ValueError, ArithmeticError, RecursionError, AttributeError, TypeError, IndexError):
            pass
        return 0
    mode, filename, month, *args = sys.argv[1:]
    if mode == "--report" and "--by-pr" in args and "--html" in args:
        print("--by-pr cannot be combined with --html.", file=sys.stderr)
        return 1
    path = Path(filename)
    if mode == "display":
        cache_dir, now = args
    if mode == "--budget-guard":
        try:
            cache_dir, now, *guard_args = args
            limit, project, project_limit = parse_guard_args(guard_args)
        except ValueError:
            print("Usage: --budget-guard POSITIVE_USD_LIMIT [--project NAME=POSITIVE_USD_LIMIT]",
                  file=sys.stderr)
            return 1
    try:
        if mode == "display":
            found = totals(path, Path(cache_dir), month, int(now), name="display-spend", tail=True)
            if found is None:
                return 1
            print(f"?.???:{found[2]}" if found[2] else f"{found[0]:.3f}")
        elif mode == "--budget-guard":
            result = guard(path, Path(cache_dir), month, int(now), limit, project, project_limit)
            if result:
                print(json.dumps(result))
        else:
            report(path, month, datetime.fromtimestamp(int(args[0]), timezone.utc).date(),
                   "--json" in args[1:], "--by-pr" in args[1:], "--html" in args[1:])
    except (OSError, ValueError, OverflowError):
        if mode == "--budget-guard":
            return 0
        if mode == "--report":
            print("Cannot report spend. Check the usage log and YYYY-MM month.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
