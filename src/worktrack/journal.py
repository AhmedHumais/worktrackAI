"""The journal: append-only JSON Lines, one file per writer (machine + worktree) per month.

Every change is one event, written and fsynced BEFORE the files it changes (write-ahead intent), so
`wk fsck` can finish or replay any write that a killed process left half done.
"""
import json
import os
from pathlib import Path


def journal_path(store_dir, writer, t):
    return Path(store_dir) / "journal" / t.strftime("%Y-%m") / f"{writer}.jsonl"


def append(path, events):
    """Append events as one write (one line each) and fsync."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    data = "".join(json.dumps(e, ensure_ascii=False, sort_keys=True) + "\n" for e in events).encode("utf-8")
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)


def read_file(path):
    out = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass  # a torn last line from a crash is ignored
    except FileNotFoundError:
        pass
    return out


def files(store_dir, months=None):
    root = Path(store_dir) / "journal"
    if not root.exists():
        return []
    dirs = sorted(p for p in root.iterdir() if p.is_dir())
    if months:
        dirs = dirs[-months:]
    return [f for d in dirs for f in sorted(d.glob("*.jsonl"))]


def events(store_dir, months=None):
    for f in files(store_dir, months):
        yield from read_file(f)


def tail_file(path, limit, block=65536):
    """The last `limit` events of one file, oldest first, read from the end in blocks (no full load).
    Same parsing as read_file: blank and torn lines are skipped."""
    out = []  # newest first while reading backwards
    try:
        f = open(path, "rb")
    except FileNotFoundError:
        return []
    with f:
        pos = f.seek(0, os.SEEK_END)
        rest = b""  # bytes of a line whose start is not read yet
        while pos > 0 and len(out) < limit:
            step = min(block, pos)
            pos -= step
            f.seek(pos)
            parts = (f.read(step) + rest).split(b"\n")
            rest = parts[0]
            for raw in reversed(parts[1:]):
                if len(out) >= limit:
                    break
                ev = _parse(raw)
                if ev is not None:
                    out.append(ev)
        if pos == 0 and len(out) < limit:
            ev = _parse(rest)
            if ev is not None:
                out.append(ev)
    out.reverse()
    return out


def _parse(raw):
    line = raw.strip()
    if not line:
        return None
    try:
        return json.loads(line.decode("utf-8"))
    except ValueError:
        return None  # a torn last line from a crash is ignored


def tail_events(store_dir, limit, months=None):
    """Events in files() order, each file cut to its last `limit` events (bounded read for trends)."""
    return [e for f in files(store_dir, months) for e in tail_file(f, limit)]


def find_txn(path, txn):
    return [e for e in read_file(path) if e.get("txn") == txn]
