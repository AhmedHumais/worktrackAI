"""Small shared helpers: time, hashing, token estimate, atomic writes, errors with fix commands."""
import datetime as _dt
import hashlib
import os
import re
import tempfile

# Fixed exit codes (documented in docs/FORMAT.md).
OK, INTERNAL, USAGE, NOT_FOUND, CONFLICT, REFUSED, PROBLEMS = 0, 1, 2, 3, 4, 5, 6


class WkError(Exception):
    """An error the user can act on: a message, an exit code and the exact command that fixes it."""

    def __init__(self, msg, code=REFUSED, fix=None, **data):
        super().__init__(msg)
        self.msg, self.code, self.fix, self.data = msg, code, fix, data


def now():
    """Current UTC time; WK_NOW (ISO 8601) overrides it for tests and replays."""
    v = os.environ.get("WK_NOW")
    if v:
        return parse_ts(v)
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0)


def parse_ts(s):
    s = s.strip().replace("Z", "+00:00")
    t = _dt.datetime.fromisoformat(s)
    if t.tzinfo is None:
        t = t.replace(tzinfo=_dt.timezone.utc)
    return t.astimezone(_dt.timezone.utc)


def iso(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def short_ts(t):
    return t.strftime("%Y-%m-%d %H:%M")


def parse_duration(s):
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([smhd])", s.strip())
    if not m:
        raise WkError(f"bad duration '{s}'", code=USAGE, fix="use a duration like 30s, 90m, 2h or 1d")
    n = float(m.group(1))
    if m.group(2) == "s":
        return _dt.timedelta(seconds=n)
    return _dt.timedelta(minutes=n) if m.group(2) == "m" else _dt.timedelta(hours=n) if m.group(2) == "h" \
        else _dt.timedelta(days=n)


def sha(text, n=8):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:n]


def tokens(text):
    """Token estimate used for every budget: characters / 4."""
    return (len(text) + 3) // 4


def crash_point(name):
    """Fault injection for crash tests: WK_CRASH_AT=<name> kills the process at that point."""
    if os.environ.get("WK_CRASH_AT") == name:
        os._exit(9)


def atomic_write(path, text, durable=True):
    """Write via a temp file in the same folder, fsync (durable files only), then rename over the target.
    Derived files (.idx, WORKLIST.md, lock marks) skip the fsync: they are rebuilt by `wk fsck --repair`."""
    path = str(path)
    d = os.path.dirname(path) or "."
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="." + os.path.basename(path) + ".", suffix=".tmp", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
            if durable:
                f.flush()
                os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def slug(s):
    return re.sub(r"[^a-z0-9._-]+", "-", s.lower()).strip("-") or "x"


def one_line(s, n=None):
    s = " ".join(s.split())
    if n and len(s) > n:
        s = s[: n - 1] + "…"
    return s
