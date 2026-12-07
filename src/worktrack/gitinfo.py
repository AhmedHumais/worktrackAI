"""Read-only questions to the code repository (the git work tree wk runs in): branch, dirty files,
ahead/behind, commit lookup, and `Work: <id>` trailers. All of them fail soft outside a repository."""
import subprocess


def _git(cwd, *args, check=False):
    try:
        p = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    except FileNotFoundError:
        return None
    if p.returncode != 0:
        return None
    return p.stdout


def toplevel(cwd):
    out = _git(cwd, "rev-parse", "--show-toplevel")
    return out.strip() if out else None


def common_dir(cwd):
    out = _git(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")
    return out.strip() if out else None


def branch(cwd):
    out = _git(cwd, "symbolic-ref", "-q", "--short", "HEAD")
    return out.strip() if out else None


def ref_exists(cwd, ref):
    return _git(cwd, "rev-parse", "-q", "--verify", f"{ref}^{{commit}}") is not None


def resolve_commit(cwd, rev):
    out = _git(cwd, "rev-parse", "-q", "--verify", f"{rev}^{{commit}}")
    return out.strip() if out else None


def commit_time(cwd, ref):
    out = _git(cwd, "log", "-1", "--format=%ct", ref)
    return int(out.strip()) if out and out.strip() else None


def state(cwd):
    """Branch, dirty files and ahead/behind against the upstream, for `wk resume`."""
    if not toplevel(cwd):
        return {"repo": False}
    st = {"repo": True, "branch": branch(cwd), "head": (resolve_commit(cwd, "HEAD") or "")[:12]}
    porcelain = _git(cwd, "status", "--porcelain") or ""
    dirty = [ln[3:] for ln in porcelain.splitlines() if ln.strip()]
    st["dirty"] = dirty[:10]
    st["dirty_count"] = len(dirty)
    ab = _git(cwd, "rev-list", "--left-right", "--count", "@{upstream}...HEAD")
    if ab:
        behind, ahead = ab.split()
        st["ahead"], st["behind"] = int(ahead), int(behind)
    return st


def trailers(cwd, ref="HEAD", key="Work", max_count=5000):
    """Commits reachable from `ref` that carry `<key>: <id>` trailers: [{"commit", "ids", "subject"}].
    Squash merges and cherry-picks keep the message, so the trailer survives them."""
    fmt = f"%H%x1f%s%x1f%(trailers:key={key},valueonly,separator=%x2c)%x1e"
    out = _git(cwd, "log", f"--max-count={max_count}", f"--format={fmt}", ref)
    if out is None:
        return None
    res = []
    for rec in out.split("\x1e"):
        rec = rec.strip("\n")
        if not rec:
            continue
        h, subj, vals = (rec.split("\x1f") + ["", ""])[:3]
        ids = [v.strip() for v in vals.replace("\n", ",").split(",") if v.strip()]
        if ids:
            res.append({"commit": h, "subject": subj, "ids": ids})
    return res


def worktrees(cwd):
    """[{"path", "branch"}] of every git worktree (checkout) of the repository at cwd."""
    out = _git(cwd, "worktree", "list", "--porcelain")
    if out is None:
        return []
    res, cur = [], {}
    for line in out.splitlines() + [""]:
        if not line:
            if cur.get("path"):
                res.append(cur)
            cur = {}
        elif line.startswith("worktree "):
            cur["path"] = line[9:]
        elif line.startswith("branch "):
            cur["branch"] = line[7:].replace("refs/heads/", "", 1)
        elif line == "bare":
            cur["bare"] = True
    return [w for w in res if not w.get("bare")]


def is_ancestor(cwd, commit, ref):
    """True when `commit` is reachable from `ref` (merged into it)."""
    try:
        p = subprocess.run(["git", "merge-base", "--is-ancestor", commit, ref], cwd=cwd, capture_output=True)
    except FileNotFoundError:
        return False
    return p.returncode == 0


def remote_of(cwd, remote=None):
    """The remote to compare with: the configured one if it exists, else origin (None when there is none)."""
    out = _git(cwd, "remote")
    names = out.split() if out else []
    if remote and remote in names:
        return remote
    return "origin" if "origin" in names else (names[0] if len(names) == 1 else None)


def integration_refs(cwd, target, remote=None, timeout=15):
    """(refs, warning): the refs a branch must be reachable from to count as merged into `target`.
    The remote's `<remote>/<target>` after a bounded fetch; when the fetch fails (offline) the local
    target and the last known remote ref, with a warning. No remote: the local target."""
    rem = remote_of(cwd, remote)
    if not rem:
        return [target], None
    remote_ref = f"{rem}/{target}"
    err = ""
    try:
        p = subprocess.run(["git", "fetch", "-q", rem, target], cwd=cwd, capture_output=True, text=True, timeout=timeout)
        if p.returncode == 0:
            return ([remote_ref] if ref_exists(cwd, remote_ref) else [target]), None
        err = (p.stderr or p.stdout).strip().splitlines()[-1:] or ["fetch failed"]
        err = err[0]
    except subprocess.TimeoutExpired:
        err = f"timed out after {timeout} s"
    except OSError as e:
        err = str(e)
    refs = [target] + ([remote_ref] if ref_exists(cwd, remote_ref) else [])
    return refs, f"could not fetch {rem} ({err[:120]}); compared with {' and '.join(refs)}, which may be stale"


def merged_into(cwd, commit, refs):
    return any(is_ancestor(cwd, commit, r) for r in refs)


def upstream_status(cwd, branch, base):
    """Why a branch is not ready to merge: [] when pushed, in sync with its remote branch and up to date
    with `base`; otherwise reasons such as 'not pushed', 'unpushed commits', 'behind main'.
    The branch is compared with <remote>/<branch>; an upstream that is a different branch (a worktree
    branch cut from origin/main) is ignored."""
    why = []
    if not ref_exists(cwd, branch):
        return ["branch missing"]
    up = (_git(cwd, "rev-parse", "--abbrev-ref", f"{branch}@{{upstream}}") or "").strip()
    rem = up.split("/", 1)[0] if up and "/" in up else remote_of(cwd)
    cmp_ref = f"{rem}/{branch}" if rem else None
    if up and up == cmp_ref:
        pass
    elif cmp_ref and ref_exists(cwd, f"refs/remotes/{cmp_ref}"):
        up = cmp_ref
    else:
        up = ""
    if not up:
        why.append("not pushed")
    else:
        ahead = _git(cwd, "rev-list", "--count", f"{up}..{branch}")
        if ahead and int(ahead) > 0:
            why.append("unpushed commits")
    if ref_exists(cwd, base) and not is_ancestor(cwd, base, branch):
        why.append(f"behind {base}")
    return why
