"""Proof checks against the code repository (FORMAT 15.1, `wk proofs`): is a done item's proof commit still on the
integration target, was it squashed or rebased (same `git patch-id --stable`), or was it reverted. Read-only git;
every question fails soft (None / empty) outside a repository. The history scans are capped (SCAN_MAX)."""
import json
import os
import re
import subprocess

from . import gitinfo

SCAN_MAX = 5000
REVERT_RE = re.compile(r"This reverts commit ([0-9a-f]{7,40})")
PROOF_COMMIT_RE = re.compile(r"(?:^|; )commit:([0-9a-f]{7,40})")


def commit_proofs(proof):
    """The commit shas in a stored `proof` field (`commit:<sha>`, `commit:<sha> via trailer`), in order."""
    return PROOF_COMMIT_RE.findall(proof or "")


def _run(cwd, args, stdin=None):
    try:
        p = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, input=stdin)
    except FileNotFoundError:
        return None
    return p.stdout if p.returncode == 0 else None


def _patch_ids(cwd, diff_text):
    """[(patch-id, commit)] for a `git log -p` / `git diff` text."""
    out = _run(cwd, ["patch-id", "--stable"], stdin=diff_text) if diff_text else None
    return [ln.split()[:2] for ln in (out or "").splitlines() if len(ln.split()) >= 2]


def patch_id(cwd, sha, inverse=False):
    """`git patch-id --stable` of a commit's change (inverse: of the change that undoes it); None for merges/roots."""
    diff = _run(cwd, ["diff", sha, f"{sha}^"] if inverse else ["diff-tree", "-p", sha])
    ids = _patch_ids(cwd, diff)
    return ids[0][0] if ids else None


class Scan:
    """History of the target, read once per run: who reverts what, and patch-id -> commit (lazy)."""

    def __init__(self, cwd, target, reverts=True):
        self.cwd, self.target, self.want_reverts = cwd, target, reverts
        self._reverts = None
        self._pids = None

    def reverts(self):
        """{reverted sha (40 hex): reverting commit}, from `This reverts commit <sha>` lines on the target."""
        if self._reverts is None:
            self._reverts = {}
            out = _run(self.cwd, ["log", f"--max-count={SCAN_MAX}", "--format=%H%x1f%B%x1e", self.target]) or ""
            for rec in out.split("\x1e"):
                h, _, body = rec.strip("\n").partition("\x1f")
                for m in REVERT_RE.finditer(body):
                    full = gitinfo.resolve_commit(self.cwd, m.group(1))
                    if full:
                        self._reverts.setdefault(full, h)
        return self._reverts

    def pids(self):
        """{patch-id: commit} over the target's non-merge commits (newest first wins nothing: the oldest is kept).
        Cached per repository in <git common dir>/worktrack-patch-ids.json, keyed by the target's head: a later run
        reads only the commits added since (a full `git log -p` of a large history takes seconds)."""
        if self._pids is None:
            head = gitinfo.resolve_commit(self.cwd, self.target)
            cache = _cache_path(self.cwd)
            old = _load_cache(cache) if head else None
            if old and old.get("head") == head:
                self._pids = old["pids"]
                return self._pids
            base = old.get("head") if old and gitinfo.is_ancestor(self.cwd, old.get("head"), head) else None
            self._pids = dict(old["pids"]) if base else {}
            rng = f"{base}..{self.target}" if base else self.target
            diff = _run(self.cwd, ["log", "-p", "--no-merges", f"--max-count={SCAN_MAX}", rng]) or ""
            for pid, c in reversed(_patch_ids(self.cwd, diff)):
                if base:
                    self._pids.setdefault(pid, c)  # an older commit with the same patch-id stays
                else:
                    self._pids[pid] = c
            if head and cache:
                _save_cache(cache, {"head": head, "pids": self._pids})
        return self._pids


def _cache_path(cwd):
    d = gitinfo.common_dir(cwd)
    return os.path.join(d, "worktrack-patch-ids.json") if d else None


def _load_cache(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data.get("pids"), dict) and isinstance(data.get("head"), str) else None
    except (OSError, ValueError, AttributeError, TypeError):
        return None


def _save_cache(path, data):
    try:  # a cache: never fails the check (read-only checkouts simply rescan)
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, path)
    except OSError:
        pass


def revert_chain(reverts, sha):
    """[R1, R2, ...]: R1 reverts sha, R2 reverts R1, ... (any depth; cycle-safe, one dict lookup per link)."""
    chain, cur = [], sha
    while cur in reverts and reverts[cur] not in chain:
        cur = reverts[cur]
        chain.append(cur)
    return chain


def classify(scan, sha, find_revert=True):
    """Status of one proof commit against the target:
    {"status": ok | equivalent | reverted | unmerged | missing, "sha": full sha, "by": commit that explains it}."""
    cwd, target = scan.cwd, scan.target
    full = gitinfo.resolve_commit(cwd, sha)
    if not full:
        return {"status": "missing", "sha": sha, "by": None}
    if gitinfo.is_ancestor(cwd, full, target):
        res = {"status": "ok", "sha": full, "by": None}
        base = full
    else:
        pid = patch_id(cwd, full)
        eq = scan.pids().get(pid) if pid else None
        if not eq:
            return {"status": "unmerged", "sha": full, "by": None}
        res = {"status": "equivalent", "sha": full, "by": eq}
        base = eq
    if find_revert:
        chain = revert_chain(scan.reverts(), base) or revert_chain(scan.reverts(), full)
        if chain:  # revert of a revert re-applies the change: an odd depth is reverted, an even one is present
            rv = chain[-1] if len(chain) % 2 else None
            return {"status": "reverted", "sha": full, "by": rv} if rv else res
        inv = patch_id(cwd, base, inverse=True)
        hit = scan.pids().get(inv) if inv else None
        if hit and hit != base and gitinfo.is_ancestor(cwd, base, hit):
            return {"status": "reverted", "sha": full, "by": hit}
    return res
