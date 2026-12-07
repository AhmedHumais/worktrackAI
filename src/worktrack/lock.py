"""Per-group lock files made with O_EXCL (works on local disks, NTFS, NFS and in containers; no flock).

The lock file holds JSON: pid, host, time, writer, session and, while a write is in flight, the
transaction id and the journal file that holds its intent. A lock is stale when its process is gone
(same host) or it is older than `stale_after` seconds; a stale lock is taken over and the takeover
is reported to the caller, which journals it.
"""
import calendar
import json
import os
import socket
import time

from .util import CONFLICT, WkError, atomic_write, iso, now


def pid_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def read_lock(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.loads(f.read() or "{}")
    except FileNotFoundError:
        return None
    except ValueError:
        return {}  # torn: judged by file age


def is_stale(info, stale_after, path=None):
    if not info:
        # missing, empty (being written right now) or torn: judge by the file age only
        try:
            return time.time() - os.stat(path).st_mtime > stale_after if path else False
        except OSError:
            return False
    if info.get("host") == socket.gethostname() and isinstance(info.get("pid"), int):
        if not pid_alive(info["pid"]):
            return True
    try:
        t = calendar.timegm(time.strptime(info.get("time", ""), "%Y-%m-%dT%H:%M:%SZ"))
        return time.time() - t > stale_after
    except ValueError:
        return True


class GroupLock:
    def __init__(self, path, writer, session, timeout=10.0, stale_after=120.0):
        self.path, self.writer, self.session = str(path), writer, session
        self.timeout, self.stale_after = timeout, stale_after
        self.info = None
        self.taken_over = None  # the stale lock's content, if we took one over

    def _content(self, **extra):
        info = {"pid": os.getpid(), "host": socket.gethostname(), "time": iso(now_real()),
                "writer": self.writer, "session": self.session}
        info.update(extra)
        return info

    def acquire(self):
        deadline = time.monotonic() + self.timeout
        delay = 0.005
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        while True:
            info = self._content()
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(json.dumps(info))
                self.info = info
                return self
            except FileExistsError:
                pass
            held = read_lock(self.path)
            if held is not None and is_stale(held, self.stale_after, self.path):
                aside = f"{self.path}.stale.{os.getpid()}"
                try:
                    os.rename(self.path, aside)
                except FileNotFoundError:
                    continue
                moved = read_lock(aside)
                if moved != held:  # someone replaced it between our read and rename: put it back
                    try:
                        os.link(aside, self.path)
                    except OSError:
                        pass
                    os.unlink(aside)
                    continue
                os.unlink(aside)
                self.taken_over = held
                continue
            if time.monotonic() > deadline:
                h = held or {}
                raise WkError(
                    f"lock {os.path.basename(self.path)} held by pid {h.get('pid')} on {h.get('host')} "
                    f"({h.get('writer')}) since {h.get('time')}", code=CONFLICT,
                    fix="retry in a moment; if that process is gone, run: wk fsck --repair")
            time.sleep(delay)
            delay = min(delay * 2, 0.1)

    def mark(self, **extra):
        """Record the in-flight transaction in the lock file (replaced atomically, never absent)."""
        self.info = self._content(**extra)
        atomic_write(self.path, json.dumps(self.info), durable=False)

    def release(self):
        try:
            os.unlink(self.path)
        except FileNotFoundError:
            pass


def now_real():
    """Locks use the real clock, never WK_NOW, so stale detection works in tests that move time."""
    import datetime as dt
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
