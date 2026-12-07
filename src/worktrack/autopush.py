"""`[git] autopush = true`: push the store branch in the background, never in the write path.

A write only marks "a push is wanted" (a pending file) and starts a detached worker if none runs.
One worker at a time holds a lock; it pushes, and pushes once more when writes landed meanwhile
(coalescing). A failed push is recorded in a state file; `wk check` reports it as `unpushed`."""
import hashlib
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

try:
    import fcntl
except ImportError:  # no flock: the worker still runs, uncoalesced
    fcntl = None


def _base(root):
    h = hashlib.sha1(str(Path(root).resolve()).encode()).hexdigest()[:16]
    return Path(tempfile.gettempdir()) / f"wk-autopush-{h}"


def _paths(root):
    b = _base(root)
    return b.with_suffix(".lock"), b.with_suffix(".pending"), b.with_suffix(".failed")


def _lock_free(lockp):
    if fcntl is None:
        return True
    try:
        fd = os.open(lockp, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        return True
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


def idle(root):
    """No worker running and no push wanted (for tests and `wk check`)."""
    lockp, pend, _ = _paths(root)
    return not pend.exists() and _lock_free(lockp)


def failure(root):
    """The last background push error of this store, or ''."""
    try:
        return _paths(root)[2].read_text().strip()
    except OSError:
        return ""


def request(root):
    """Called after an autocommit: note that a push is wanted and start the worker unless one is running."""
    lockp, pend, _ = _paths(root)
    try:
        pend.write_text(str(time.time()))
        if not _lock_free(lockp):
            return  # the running worker sees the pending file and pushes again
        env = dict(os.environ)
        env.pop("WK_TIMING", None)
        env["PYTHONPATH"] = os.pathsep.join([str(Path(__file__).resolve().parent.parent)]
                                            + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else []))
        subprocess.Popen([sys.executable, "-m", "worktrack", "_autopush", str(root)], env=env,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True, cwd=str(root))
    except OSError:
        pass  # never fails a write; `wk check` still sees the unpushed commits


def push_now(root, timeout=20, tries=3):
    """Push the store branch. Returns '' on success or when there is nothing to do, else the error."""
    root = str(root)

    def git(*a, t=timeout):
        return subprocess.run(["git", *a], cwd=root, capture_output=True, text=True, timeout=t)
    err = ""
    try:
        if not git("remote", "-v", t=10).stdout.strip():
            return ""
        br = git("rev-parse", "--abbrev-ref", "HEAD", t=10).stdout.strip()
        if not br or br == "HEAD":
            return ""
        up = git("rev-parse", "--abbrev-ref", "@{u}", t=10)
        cmd = ["push", "-q"] if up.returncode == 0 and up.stdout.strip().endswith("/" + br) \
            else ["push", "-q", "origin", br]
        for attempt in range(tries):
            try:
                p = git(*cmd)
                if p.returncode == 0:
                    return ""
                err = (p.stderr or p.stdout).strip()
            except subprocess.TimeoutExpired:
                err = f"timed out after {timeout} s"
            time.sleep(0.5 * (attempt + 1))
    except (OSError, subprocess.SubprocessError) as e:
        err = str(e)
    return err or "push failed"


def work(root):
    """The detached worker: one at a time; loops while writes land during a push."""
    lockp, pend, failed = _paths(root)
    while True:
        fd = os.open(lockp, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            if fcntl is not None:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    return 0  # another worker runs and will see the pending file
            while pend.exists():
                try:
                    pend.unlink()
                except OSError:
                    pass
                err = push_now(root)
                try:
                    if err:
                        failed.write_text(err[:300])
                    elif failed.exists():
                        failed.unlink()
                except OSError:
                    pass
        finally:
            os.close(fd)  # releases the flock
        if not pend.exists():
            return 0
