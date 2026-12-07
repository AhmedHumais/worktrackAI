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


def find_txn(path, txn):
    return [e for e in read_file(path) if e.get("txn") == txn]
