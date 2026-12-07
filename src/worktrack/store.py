"""The store: a `.works/` folder of group files, their .idx sidecars, WORKLIST.md and the journal.

Writes go through a transaction (`Store.write`): lock the groups (O_EXCL lock files, sorted order),
finish any write a dead process left behind, absorb hand edits of free text, then on commit:
journal intent first (fsync), group files (temp + fsync + rename), .idx sidecars, WORKLIST.md, and an
automatic git commit of the store.
"""
import getpass
import json
import os
import re
import socket
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

from . import config, gitinfo, ids, journal
from .card import CLOSED_STATES, FREE_SECTIONS, LIVE_STATES, RECORD_STATE, SEP, Card, GroupFile, apply_event, clean
from .lock import GroupLock
from .util import (CONFLICT, NOT_FOUND, REFUSED, USAGE, WkError, atomic_write, crash_point, iso, now, sha,
                   short_ts, slug)

STORE_DIR = ".works"
IDX_COLS = ["id", "start", "end", "rev", "state", "kind", "rank", "hash", "sechash", "parent", "claim",
            "lease", "resurface", "closed", "updated", "since", "branch", "lane", "worktree", "blocked-by",
            "waits-on", "active", "reason", "prev-worktree", "created", "parked", "mode", "value", "odds", "cost",
            "info", "verdict", "confidence", "evidence", "review-due", "source", "archived", "next", "title",
            "series", "etype", "targets"]
IDX_VERSION = "2"
FORMAT = 2  # store format: config.toml [project] format; journal events "v"
WORKLIST = "WORKLIST.md"
INDEX = "INDEX.md"
LEGACY_WORKLIST = "WORKS.md"
GROUP_RX = re.compile(r"^[a-z0-9][a-z0-9._-]*(/[a-z0-9][a-z0-9._-]*){0,3}$")
GITIGNORE = "*.lock\n*.lock.*\n*.tmp\n*.idx\n.index/\n"


def short_group(key):
    return key[len("groups/"):] if key.startswith("groups/") else key


class Store:
    def __init__(self, root, cwd=None):
        self.root = Path(root)
        self.cwd = str(cwd or os.getcwd())
        self.cfg = config.load(self.root / "config.toml")
        self.format = int(self.cfg["project"].get("format", 1))
        if self.format > FORMAT:
            raise WkError(f"store format {self.format} is newer than this wk (format {FORMAT})", code=REFUSED,
                          fix="upgrade wk")
        top = gitinfo.toplevel(self.cwd)
        cr = self.cfg["project"].get("code_root")  # a store outside the code repository names it (FORMAT 15.15)
        if cr and os.path.isdir(cr):
            top = str(cr)
        self.code_root = top
        self.writer = slug(os.environ.get("WK_WRITER") or
                           f"{socket.gethostname()}-{os.path.basename(top or self.cwd)}-{sha(top or self.cwd, 4)}")
        self.session = os.environ.get("WK_SESSION") or f"pid{os.getppid()}"
        self.agent = clean(os.environ.get("WK_AGENT") or getpass.getuser())

    # --- discovery / init -----------------------------------------------------------
    @classmethod
    def discover(cls, cwd=None):
        cwd = Path(cwd or os.getcwd()).resolve()
        env = os.environ.get("WK_STORE")
        if env:
            if (Path(env) / "config.toml").exists():
                return cls(env, cwd)
            raise WkError(f"WK_STORE={env} is not a store", code=NOT_FOUND, fix="unset WK_STORE, or run: wk init")
        for d in [cwd, *cwd.parents]:
            if (d / STORE_DIR / "config.toml").exists():
                return cls(d / STORE_DIR, cwd)
        common = gitinfo.common_dir(str(cwd))  # a linked worktree shares the main checkout's store
        if common:
            main = Path(common).parent / STORE_DIR
            if (main / "config.toml").exists():
                return cls(main, cwd)
        raise WkError("no .works store found here or above", code=NOT_FOUND,
                      fix="wk init --prefix <short-project-code>")

    @classmethod
    def init(cls, cwd, prefix, name, mode="own", profile="both", store_dir=None, git=False):
        """`store_dir`: a store outside the code repository (nothing in the repository is touched);
        autocommit is then off unless `git` (the store directory becomes its own small repository)."""
        base = Path(gitinfo.toplevel(str(cwd)) or cwd)
        root = Path(store_dir).expanduser().resolve() if store_dir else base / STORE_DIR
        if (root / "config.toml").exists():
            raise WkError(f"a store already exists at {root}", code=REFUSED, fix="wk fsck   (to check the existing store)")
        if not re.fullmatch(r"[a-z][a-z0-9]{0,7}", prefix):
            raise WkError(f"bad prefix '{prefix}'", code=USAGE, fix="wk init --prefix ab   (1-8 lower-case letters/digits)")
        for d in ["groups", "registers", "journal"]:
            (root / d).mkdir(parents=True, exist_ok=True)
        outside = bool(store_dir)
        atomic_write(root / "config.toml", config.render(
            name, prefix, mode, profile, autocommit=git if outside else None,
            code_root=str(base.resolve()) if outside else None))
        atomic_write(root / ".gitignore", GITIGNORE)
        st = cls(root, cwd)
        st.regen_works()
        if mode == "own" and (git or not outside):
            own_top = gitinfo.toplevel(str(root))
            if not own_top or Path(own_top).resolve() != root.resolve():
                subprocess.run(["git", "init", "-q"], cwd=root, check=True)  # else: already its own checkout
            exclude = base / ".git" / "info" / "exclude"
            if not outside and exclude.parent.exists():
                txt = exclude.read_text() if exclude.exists() else ""
                if "/.works/" not in txt.split("\n"):
                    with open(exclude, "a") as f:
                        f.write(("" if txt.endswith("\n") or not txt else "\n") + "/.works/\n")
        st.autocommit("init", [])
        return st

    # --- paths and keys -------------------------------------------------------------
    @property
    def prefix(self):
        return self.cfg["project"]["prefix"]

    def norm_group(self, g):
        g = g.strip().strip("/")
        if g.endswith(".md"):
            g = g[:-3]
        key = g if g.startswith(("groups/", "registers/")) else "groups/" + g
        if not GROUP_RX.match(key.split("/", 1)[1]):
            raise WkError(f"bad group name '{g}'", code=USAGE, fix="use lower-case path segments, e.g. core/cli")
        return key

    def register_key(self, kind, area):
        return self.norm_group(f"registers/{kind}/{area or 'general'}")

    def evidence_key(self, area, t):
        """Group key of the evidence records of an area and month: evidence/<area>/<YYYY-MM> (FORMAT 15.13)."""
        area = (area or "general").strip().strip("/")
        if not GROUP_RX.match(area):
            raise WkError(f"bad area '{area}'", code=USAGE, fix="use lower-case path segments, e.g. perf/startup")
        return f"evidence/{area}/{t:%Y-%m}"

    def group_path(self, key):
        return self.root / f"{key}.md"

    def idx_path(self, key):
        return self.root / f"{key}.idx"

    def lock_path(self, key):
        return self.root / f"{key}.md.lock"

    def group_keys(self):
        out = []
        for top in ("groups", "registers", "evidence"):
            for p in sorted((self.root / top).rglob("*.md")):
                out.append(str(p.relative_to(self.root))[:-3].replace(os.sep, "/"))
        return out

    def check_new_group(self, key, allow_new=False):
        """Refuse (REFUSED) creating a group by accident (FORMAT 15.18): `key` does not exist yet and either
        groups/<key>/ already holds groups (it would fork them: k3.md beside k3/deliver.md) or a sibling of
        the same name in a near form exists (k-3, K3, k_3). Nesting a new child under an existing flat group
        (k3/x while k3.md exists) is normal and allowed. Existing groups and allow_new=True never refuse."""
        if allow_new:
            return
        keys = self.group_keys()
        if key in keys:
            return
        kids = sorted(k for k in keys if k.startswith(key + "/"))
        parent, _, leaf = key.rpartition("/")
        squash = lambda x: re.sub(r"[-_.]", "", x.lower())
        near = sorted(k for k in keys if k.rpartition("/")[0] == parent and k != key
                      and squash(k.rpartition("/")[2]) == squash(leaf))
        if not (kids or near):
            return
        shown = [short_group(k) for k in (kids or near)]
        more = ", ".join(shown[:4]) + (" ..." if len(shown) > 4 else "")
        what = "has groups under it" if kids else "is close to an existing group"
        raise WkError(f"group '{short_group(key)}' does not exist and {what}: {more}", code=REFUSED,
                      fix=f"did you mean {', '.join(shown[:4])}{' ...' if len(shown) > 4 else ''}? "
                          f"or: repeat the command with --new-group to create '{short_group(key)}'")

    def rel(self, key):
        return f"{key}.md"

    def read_archive(self, rel):
        """The cards of one archive file ({id: Card}); {} when it does not exist."""
        try:
            text = (self.root / rel).read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        return {c.id: c for c in GroupFile.parse(rel[:-3], text).cards}

    def write_archive(self, rel, cards):
        p = self.root / rel
        if cards:
            atomic_write(p, archive_file(rel, list(cards.values())))
        elif p.exists():
            p.unlink()

    # --- reading ----------------------------------------------------------------------
    def read_group(self, key):
        p = self.group_path(key)
        try:
            text = p.read_text(encoding="utf-8")
        except FileNotFoundError:
            text = ""
        g = GroupFile.parse(key, text)
        g.text = text
        return g

    def read_idx(self, key):
        """(header dict, {id: row}) or (None, {}) when missing."""
        try:
            lines = self.idx_path(key).read_text(encoding="utf-8").split("\n")
        except FileNotFoundError:
            return None, {}
        if not lines or lines[0].split()[:3] != ["#", "wk-idx", IDX_VERSION] or len(lines) < 2 \
                or lines[1] != "\t".join(IDX_COLS):
            return None, {}  # missing, foreign, an older version or other columns: rebuilt from the group file
        head = dict(kv.split("=", 1) for kv in lines[0].split()[3:])
        rows = {}
        for ln in lines[2:]:  # line 1: header, line 2: column names
            if not ln or ln.startswith("#"):
                continue
            cols = ln.split("\t")
            row = dict(zip(IDX_COLS, cols + [""] * (len(IDX_COLS) - len(cols))))
            rows[row["id"]] = row
        return head, rows

    @staticmethod
    def idx_rows(g):
        rows = {}
        for c in g.cards:
            s, e = g.ranges[c.id]
            f = c.fields
            rows[c.id] = {"id": c.id, "start": str(s), "end": str(e), "rev": str(c.rev), "state": c.state,
                          "kind": f.get("kind", "work"), "rank": f.get("rank", ""), "hash": f.get("hash", ""),
                          "sechash": c.section_hashes(), "parent": f.get("parent", ""), "claim": f.get("claim", ""),
                          "lease": f.get("lease", ""), "resurface": f.get("resurface", ""),
                          "closed": f.get("closed", ""), "updated": f.get("updated", ""), "since": f.get("since", ""),
                          "branch": f.get("branch", ""), "lane": f.get("lane", ""),
                          "worktree": f.get("worktree", ""), "blocked-by": f.get("blocked-by", ""),
                          "waits-on": f.get("waits-on", ""), "active": f.get("active", ""),
                          "reason": f.get("reason", ""), "prev-worktree": f.get("prev-worktree", ""),
                          **{k: f.get(k, "") for k in ("created", "parked", "mode", "value", "odds", "cost", "info",
                                                       "verdict", "confidence", "evidence", "review-due", "source",
                                                       "archived")},
                          "next": clean(c.sections.get("Resume", "").strip().split("\n")[0])[:160],
                          "series": f.get("series", ""), "etype": f.get("etype", ""),
                          "targets": f.get("targets", ""), "title": c.title}
        return rows

    def write_idx(self, key, g, text):
        p = self.group_path(key)
        stt = p.stat()
        head = f"# wk-idx {IDX_VERSION} size={stt.st_size} mtime={stt.st_mtime_ns} sha={sha(text, 16)}"
        rows = self.idx_rows(g)
        body = ["\t".join(r[c].replace("\t", " ") for c in IDX_COLS) for r in rows.values()]
        atomic_write(self.idx_path(key), "\n".join([head, "\t".join(IDX_COLS)] + body) + "\n", durable=False)

    def fresh_rows(self, key):
        """Index rows for a group, re-parsed from the file when the .idx is missing or stale."""
        head, rows = self.read_idx(key)
        p = self.group_path(key)
        try:
            stt = p.stat()
        except FileNotFoundError:
            return {}
        if head and head.get("size") == str(stt.st_size) and head.get("mtime") == str(stt.st_mtime_ns):
            return rows
        return self.idx_rows(self.read_group(key))

    def all_rows(self):
        out = {}
        for key in self.group_keys():
            for cid, row in self.fresh_rows(key).items():
                row["group"] = key
                out[cid] = row
        return out

    def group_of(self, cid):
        for key in self.group_keys():
            if cid in self.fresh_rows(key):
                return key
        raise WkError(f"no item {cid}", code=NOT_FOUND, fix=f"wk find {cid}   (or: wk ls --all)")

    def load_card(self, cid):
        """(card, group key, GroupFile) for reading; absorbs pending hand edits first."""
        key = self.group_of(cid)
        g = self.read_group(key)
        c = g.get(cid)
        if c is None:
            raise WkError(f"no item {cid}", code=NOT_FOUND, fix=f"wk fsck --repair")
        if c.fields.get("hash") != c.struct_hash():
            raise WkError(f"{cid}: a structured line was edited by hand", code=REFUSED,
                          fix=f"wk fsck --repair   (restores it from the journal), then change it with wk")
        _, rows = self.read_idx(key)
        row = rows.get(cid)
        if row and row["rev"] == str(c.rev) and row["sechash"] != c.section_hashes():
            with self.write([key], op="absorb"):
                pass
            g = self.read_group(key)
            c = g.get(cid)
        return c, key, g

    # --- writing --------------------------------------------------------------------
    @contextmanager
    def write(self, keys, op, repair=False):
        if self.format < FORMAT and not repair:
            raise WkError(f"store format {self.format} must be migrated to format {FORMAT} before writing",
                          code=REFUSED, fix="wk fsck --repair   (migrates the store; nothing is lost)")
        tx = Tx(self, sorted(set(keys)), op, repair)
        try:
            tx.begin()
            yield tx
            tx.commit()
        finally:
            tx.release()

    def regen_works(self):
        """Rewrite WORKLIST.md and INDEX.md under their own lock (both are derived from the .idx rows)."""
        lock = GroupLock(self.root / f"{WORKLIST}.lock", self.writer, self.session)
        lock.acquire()
        try:
            rows = self.all_rows()
            for name, text in ((WORKLIST, self.render_works(rows)), (INDEX, self.render_index(rows))):
                p = self.root / name
                if not p.exists() or p.read_text(encoding="utf-8") != text:
                    atomic_write(p, text, durable=False)
            legacy = self.root / LEGACY_WORKLIST
            if legacy.exists():  # migration from the phase-1 name: the worklist replaces it
                legacy.unlink()
        finally:
            lock.release()
        if self.cfg.get("mirror"):
            from .commands import mirror
            mirror.run_all(self, quiet=True)

    @contextmanager
    def lane_lock(self):
        """The store-wide lane lock (FORMAT 15.12): taken before any group lock, held until the group
        transaction has committed, so lane WIP counts made under it cannot go stale."""
        lock = GroupLock(self.root / "lanes.lock", self.writer, self.session)
        lock.acquire()
        try:
            yield
        finally:
            lock.release()

    def lane_limit(self, lane):
        lanes = self.cfg.get("lanes", {})
        v = lanes.get(lane, lanes.get("default_wip", 1))
        return int(v)

    def render_works(self, rows=None, lane=None):
        """The worklist: ACTIVE by lane, QUEUE, BLOCKED / PARKED, INTEGRATION QUEUE. Closed items never
        appear. Card references are ids only."""
        from .util import now as _now
        rows = rows if rows is not None else self.all_rows()
        live = [r for r in rows.values() if r["state"] in LIVE_STATES and (not lane or r["lane"] == lane)]
        name = self.cfg["project"]["name"]
        qmax = int(self.cfg["budgets"].get("queue_lines", 100))
        out = [f"# WORKLIST: {name}",
               "<!-- Generated by wk; do not edit. Read it with `wk list` (or `wk list --lane L`), not whole. -->", ""]
        out.append("## ACTIVE")
        active = sorted((r for r in live if r["state"] == "active"), key=lambda r: (r["lane"], rank_key(r)))
        lanes = sorted({r["lane"] for r in active})
        for ln in lanes:
            items = [r for r in active if r["lane"] == ln]
            out.append(f"### lane {ln or '-'} ({len(items)}/{self.lane_limit(ln)})")
            for r in items:
                out.append(f"- {ln or '-'} · {card_link(r)} · {r['title']} · {r['worktree'] or '-'} @ {r['branch'] or '-'}"
                           f" · {r['claim'] or 'unclaimed'} · since {r['since'][5:16]}Z / last {(r['active'] or r['updated'])[5:16]}Z"
                           + (f" · LEASE ENDED {r['lease'][5:16]}Z" if r['lease'] and r['lease'] < iso(_now()) else "")
                           + f" · next: {r['next'] or '(no Resume)'}")
        out.append("")
        out.append("## QUEUE")
        queue = sorted((r for r in live if r["state"] in ("open", "regressed")), key=rank_key)
        for n, r in enumerate(queue[:qmax], 1):
            out.append(f"{n}. {card_link(r)} · {r['title']} · {r['kind']}" + (" · REGRESSED" if r["state"] == "regressed" else "") + (f" · lane {r['lane']}" if r["lane"] else "")
                       + (f" · {blocked_text(r, rows)}" if r["blocked-by"] else "")
                       + (f" · was in {r['prev-worktree']}" if r.get("prev-worktree") else ""))
        if len(queue) > qmax:
            out.append(f"… {len(queue) - qmax} more: wk ls --state open")
        out.append("")
        out.append("## BLOCKED / PARKED")
        for r in sorted((r for r in live if r["state"] in ("parked", "blocked")), key=rank_key):
            out.append(f"- {card_link(r)} · {r['title']} · {r['state']}" + (f" · {r['reason']}" if r["reason"] else "")
                       + (f" · {blocked_text(r, rows)}" if r["blocked-by"] else "")
                       + (f" · until {r['resurface']}" if r["resurface"] and not (r["blocked-by"] and r["resurface"].startswith("after:")) else "")
                       + f" · resume: wk resume {r['id']}")
        out.append("")
        out.append("## INTEGRATION QUEUE")
        integ = sorted((r for r in live if r["state"] in ("review", "pending-merge")), key=rank_key)
        for n, r in enumerate(integ, 1):
            w = r["waits-on"]
            out.append(f"{n}. {r['branch'] or '-'} · {card_link(r)} · {r['title']} · waits-on {w or 'nothing'}"
                       f" · readiness: wk queue")
        return "\n".join(out).rstrip("\n") + "\n"

    def render_index(self, rows=None):
        """INDEX.md (FORMAT 15.14): the entry point of a store with no item at hand. Areas, registers,
        evidence and the pool, each with links to the exact card lines; sorted; bounded by index_lines."""
        rows = rows if rows is not None else self.all_rows()
        budget = int(self.cfg["budgets"].get("index_lines", 150))
        by_group = {}
        for r in rows.values():
            by_group.setdefault(r["group"], []).append(r)
        keys = sorted(self.group_keys())
        out = [f"# {self.cfg['project']['name']}",
               "> Map of this work store. Start with: wk context <id> (or wk now). Links point at exact card lines.",
               "", "## Areas"]
        for key in (k for k in keys if k.startswith("groups/")):
            rs = by_group.get(key, [])
            live = [r for r in rs if r["state"] in LIVE_STATES]
            active = [r for r in rs if r["state"] == "active"]
            opened = sorted((r for r in rs if r["state"] in ("open", "regressed")), key=lambda r: (rank_key(r), r["id"]))
            top = " ".join(card_link(r) for r in opened[:3]) or "-"
            out.append(f"- [{key[len('groups/'):]}]({key}.md): {len(live)} live, {len(active)} active, "
                       f"{len(opened)} open; top: {top}")
        out += ["", "## Registers"]
        for key in (k for k in keys if k.startswith("registers/")):
            live = [r for r in by_group.get(key, []) if r["state"] in LIVE_STATES]
            out.append(f"- [{key[len('registers/'):]}]({key}.md): {len(live)} live")
        out += ["", "## Evidence"]
        for key in (k for k in keys if k.startswith("evidence/")):
            recs = [r for r in by_group.get(key, []) if r["state"] == RECORD_STATE]
            out.append(f"- [{key[len('evidence/'):]}]({key}.md): {len(recs)} records")
        out += ["", "## Pool"]
        opts = sorted((r for r in rows.values() if r["state"] == "option"), key=lambda r: (rank_key(r), r["id"]))
        top = " ".join(card_link(r) for r in opts[:5]) or "-"
        out.append(f"- {len(opts)} options; top: {top}")
        if len(out) > budget:
            out = out[:budget - 1] + ["… more: wk ls"]
        return "\n".join(out).rstrip("\n") + "\n"

    def autocommit(self, op, cids):
        g = self.cfg["git"]
        if not g.get("autocommit"):
            return True
        root = str(self.root)
        if g.get("mode", "own") == "own":
            add, commit = ["add", "-A"], ["commit", "-q", "--no-verify", "-m"]
            tail = []
        else:
            add, commit, tail = ["add", "-A", "--", root], ["commit", "-q", "--no-verify", "-m"], ["--", root]
        msg = f"wk: {op} {' '.join(cids)}".strip()
        for attempt in range(6):
            a = subprocess.run(["git", *add], cwd=root, capture_output=True, text=True)
            c = subprocess.run(["git", *commit, msg, *tail], cwd=root, capture_output=True, text=True)
            if c.returncode == 0:
                if g.get("autopush"):
                    self.autopush()
                return True
            if "nothing to commit" in (c.stdout + c.stderr) or "nothing added" in (c.stdout + c.stderr):
                return True
            time.sleep(0.05 * (attempt + 1))
        os.sys.stderr.write(f"warning: store auto-commit failed ({(a.stderr + c.stderr).strip()[:200]}); "
                            "the next write commits it\n")
        return False

    def autopush(self, timeout=20, tries=3):
        """`[git] autopush = true`: push the store branch after an autocommit. Never blocks or fails a write:
        a failure is one warning line. A store without a remote is skipped silently."""
        root = str(self.root)

        def git(*a, t=timeout):
            return subprocess.run(["git", *a], cwd=root, capture_output=True, text=True, timeout=t)
        try:
            if not git("remote", "-v", t=10).stdout.strip():
                return False
            br = git("rev-parse", "--abbrev-ref", "HEAD", t=10).stdout.strip()
            if not br or br == "HEAD":
                return False
            cmd = ["push", "-q"] if git("rev-parse", "--abbrev-ref", "@{u}", t=10).returncode == 0 \
                else ["push", "-q", "origin", br]
            err = ""
            for attempt in range(tries):
                try:
                    p = git(*cmd)
                    if p.returncode == 0:
                        return True
                    err = (p.stderr or p.stdout).strip()
                except subprocess.TimeoutExpired:
                    err = f"timed out after {timeout} s"
                time.sleep(0.5 * (attempt + 1))
        except (OSError, subprocess.SubprocessError) as e:
            err = str(e)
        os.sys.stderr.write(f"warning: store autopush failed ({err[:160]}); run: git -C {root} push\n")
        return False

    def next_rank(self, g=None):
        """Ranks are global fractional keys (one queue across groups); a new item goes to the end."""
        ranks = [rank_key(r) for r in self.all_rows().values()]
        if g is not None:
            ranks += [rank_key({"rank": c.fields.get("rank", "")}) for c in g.cards]
        top = int(max(ranks, default=0))
        return fmt_rank(top + 1024)

    def all_ids(self):
        return set(self.all_rows())


def card_link(r):
    """An id as a Markdown link to its card's exact lines, relative to the store root (FORMAT 15.14)."""
    return f"[{r['id']}]({r['group']}.md#L{r['start']}-L{r['end']})"


def rank_key(r):
    from decimal import Decimal, InvalidOperation
    try:
        return Decimal(r.get("rank") or "0")
    except InvalidOperation:
        return Decimal(0)


def fmt_rank(d):
    """A rank as a fixed-width decimal string, e.g. 0002048 or 0002048.5."""
    from decimal import Decimal
    d = Decimal(d)
    i = int(d)
    frac = str(d - i)[1:] if d != i else ""
    return f"{i:07d}{frac.rstrip('0') if frac else ''}"


def archive_rel(ev):
    """Archive file of a close event: archive/<YYYY of the close>/<group key>.md (FORMAT 15.6)."""
    return f"archive/{ev['archive']['when'][:4]}/{ev['group']}.md"


def archive_card(ev):
    """The archived snapshot card carried by a close event (shared by commit and the fsck replay)."""
    a = ev["archive"]
    fields = {k: str(v) for k, v in a["fields"].items()}
    fields["rev"] = str(ev["fields"]["rev"])
    c = Card(ev["id"], a["title"], fields, when=a.get("criteria"))
    for name, text in a["sections"].items():
        c.set_section(name, text)
    c.fields["hash"] = c.struct_hash()
    return c


def archive_file(rel, cards):
    """Render an archive file: one card per id, ordered by id (so a replay renders the same text)."""
    g = GroupFile(rel[:-3], [], sorted(cards, key=lambda c: c.id))
    return g.render()


def blockers_of(r):
    """The ids in a row's `blocked-by` (comma or space separated)."""
    return (r.get("blocked-by") or "").replace(",", " ").split()


def live_blockers(rows, r):
    """Blockers not yet closed (an id that does not exist counts as live: never resurface on a typo)."""
    return [b for b in blockers_of(r) if rows.get(b, {}).get("state") not in CLOSED_STATES]


def blocked_text(r, rows=None):
    """`blocked-by a,b,c (2 live)` (the count needs `rows`); empty when the row has no blocker."""
    ids = blockers_of(r)
    if not ids:
        return ""
    return f"blocked-by {','.join(ids)}" + (f" ({len(live_blockers(rows, r))} live)" if rows is not None else "")


def row_l0(r, rows=None):
    c = Card(r["id"], r["title"], {k: r.get(k, "") for k in ("state", "kind", "claim", "lease", "resurface", "closed")})
    line = c.l0()
    if r.get("state") in ("parked", "blocked") and blockers_of(r) and str(r.get("resurface", "")).startswith("after:"):
        line = line.replace(f"{SEP}until {r['resurface']}", f"{SEP}{blocked_text(r, rows)}", 1)
    return line


class Tx:
    """One write transaction over one or more groups."""

    def __init__(self, store, keys, op, repair=False):
        self.st, self.keys, self.op, self.repair = store, keys, op, repair
        self.locks, self.groups, self.events, self.changed = {}, {}, [], set()
        self.txn = ids.ulid()
        self.t = now()
        self.arch_pending = []  # rolled-forward events whose archive effect must be (re)applied
        self.damaged = []  # (key, cid) with structured hand edits (repair mode only)

    def _event(self, **kw):
        ev = {"v": FORMAT, "txn": self.txn, "ts": iso(self.t), "writer": self.st.writer, "session": self.st.session,
              "agent": self.st.agent}
        ev.update(kw)
        return ev

    def add_key(self, key):
        """Lock one more group after begin (only for groups that sort after the held ones, else retry)."""
        if key in self.locks:
            return
        if self.locks and key < max(self.locks):
            raise WkError("lock order", code=CONFLICT, fix="retry the command")
        self._lock_and_load(key)

    def begin(self):
        for key in self.keys:
            self._lock_and_load(key)

    def _lock_and_load(self, key):
        lock = GroupLock(self.st.lock_path(key), self.st.writer, self.st.session)
        lock.acquire()
        self.locks[key] = lock
        if key not in self.keys:
            self.keys.append(key)
        g = self.st.read_group(key)
        self.groups[key] = g
        if lock.taken_over is not None:
            held = lock.taken_over
            self.events.append(self._event(op="lock-takeover", id=None, group=key, held=held))
            self.changed.add(key)
            if held.get("txn"):
                self._roll_forward(key, held)
        if g.errors and not self.repair:
            raise WkError(f"{self.st.rel(key)}: {g.errors[0]}", code=REFUSED, fix="wk fsck --repair")
        self._absorb(key, g)

    def _roll_forward(self, key, held):
        evs = journal.find_txn(held.get("journal", ""), held["txn"])
        others = {e.get("group") for e in evs} | {e.get("from") for e in evs if e.get("from")}
        others.discard(None)
        if not others <= set(self.locks) and not self.repair:
            raise WkError(f"an interrupted write ({held['txn']}) spans other groups", code=CONFLICT,
                          fix="wk fsck --repair")
        for ev in evs:
            if ev.get("id") and ev.get("op") != "lock-takeover":
                self._apply_existing(ev)

    def _apply_existing(self, ev):
        """Apply a journalled event to the files if they do not have it yet (idempotent)."""
        cid = ev["id"]
        if ev.get("archive") or ev.get("unarchive"):
            self.arch_pending.append(ev)
        cur, curkey = None, None
        for k, g in self.groups.items():
            c = g.get(cid)
            if c:
                cur, curkey = c, k
        if cur is not None and cur.rev >= int(ev["fields"]["rev"]):
            return
        newc = apply_event(cur, ev, self.st.cfg["budgets"]["log_entries"])
        self._place(newc, curkey, ev["group"])

    def _place(self, card, from_key, to_key):
        if to_key not in self.groups:
            self.groups[to_key] = self.st.read_group(to_key)
        if from_key and from_key != to_key:
            g = self.groups[from_key]
            g.cards = [c for c in g.cards if c.id != card.id]
            self.changed.add(from_key)
        g = self.groups[to_key]
        for n, c in enumerate(g.cards):
            if c.id == card.id:
                g.cards[n] = card
                break
        else:
            g.cards.append(card)
        self.changed.add(to_key)

    def _absorb(self, key, g):
        _, rows = self.st.read_idx(key)
        for c in list(g.cards):
            if c.fields.get("hash") != c.struct_hash():
                if self.repair:
                    self.damaged.append((key, c.id))
                    continue
                raise WkError(f"{c.id}: a structured line was edited by hand in {self.st.rel(key)}",
                              code=REFUSED, fix="wk fsck --repair   (restores it from the journal), then use wk")
            row = rows.get(c.id)
            if not row or row["rev"] != str(c.rev) or row["sechash"] == c.section_hashes():
                continue
            old = dict(x.split("=", 1) for x in row["sechash"].split("|") if "=" in x)
            new = dict(x.split("=", 1) for x in c.section_hashes().split("|") if "=" in x)
            secs = c.section_map()
            changed = {s: secs.get(s, "") for s in list(new) + [s for s in old if s not in new]
                       if old.get(s) != new.get(s)}
            fields = {k: v for k, v in c.fields.items() if k != "hash"}
            fields["rev"] = str(c.rev + 1)
            fields["updated"] = iso(self.t)
            ev = self._event(op="absorb", id=c.id, group=key, rev=c.rev + 1, title=c.title, fields=fields,
                             sections=changed, why="hand edit of free text absorbed")
            self.events.append(ev)
            self._place(apply_event(c, ev, self.st.cfg["budgets"]["log_entries"]), key, key)

    # --- API used by commands -------------------------------------------------------
    def card(self, cid):
        for g in self.groups.values():
            c = g.get(cid)
            if c:
                return c.copy()
        raise WkError(f"no item {cid}", code=NOT_FOUND, fix=f"wk find {cid}")

    def key_of(self, cid):
        for k, g in self.groups.items():
            if g.get(cid):
                return k
        return None

    def put(self, card, op=None, log=None, group=None, event=None, new_ulid=None):
        """Record the change from the loaded card to `card` as one event and apply it."""
        op = op or self.op
        cur_key = self.key_of(card.id)
        orig = self.groups[cur_key].get(card.id) if cur_key else None
        to_key = group or cur_key
        if to_key is None:
            raise WkError("no group for a new card", code=USAGE)
        if orig is not None and orig.state == RECORD_STATE and op != "absorb":
            self._guard_record(orig, card, cur_key, to_key)
        if to_key not in self.groups:
            self.add_key(to_key)
        fields = {k: v for k, v in card.fields.items() if k != "hash" and v not in (None, "")}
        rev = (orig.rev if orig else 0) + 1
        fields["rev"] = str(rev)
        fields["updated"] = iso(self.t)
        if fields.get("claim") and fields["claim"] == f"{self.st.agent}@{self.st.writer}":
            fields["active"] = iso(self.t)  # the owner's own writes refresh last-active
        if orig is None:
            fields.setdefault("created", iso(self.t))
        new_secs = card.section_map()
        old_secs = orig.section_map() if orig is not None else {}
        sections = {s: t for s, t in new_secs.items() if orig is None or t != old_secs.get(s, "")}
        sections.update({s: "" for s in old_secs if s not in new_secs})
        if orig is not None and "Log" in sections and card.sections.get("Log") == orig.sections.get("Log"):
            sections.pop("Log")
        b = self.st.cfg["budgets"]
        limits = [("Summary", b["summary_lines"]), ("Resume", b["resume_lines"])]
        limits += [(s, b["section_lines"]) for s in sections if s not in FREE_SECTIONS and s != "Evidence"]
        for s, limit in limits:
            if s in sections and len(sections[s].split("\n")) > limit and op != "absorb":
                raise WkError(f"{card.id}: {s} would have {len(sections[s].splitlines())} lines (budget {limit})",
                              code=REFUSED, fix=f"shorten it to {limit} lines; put detail in a linked item or note")
        ev = self._event(op=op, id=card.id, group=to_key, rev=rev, title=card.title, fields=fields, sections=sections)
        if orig is None or card.when != orig.when:
            ev["when"] = card.when
        if cur_key and cur_key != to_key:
            ev["from"] = cur_key
        if new_ulid:
            ev["ulid"] = new_ulid
        msg = f"{short_ts(self.t)} {op} ({self.st.agent})" + (f": {clean(log)}" if log else "")
        ev["log"] = "- " + msg
        if event:
            ev.update(event)
        self.events.append(ev)
        newc = apply_event(orig, ev, b["log_entries"])
        self._place(newc, cur_key, to_key)
        return newc

    @staticmethod
    def _guard_record(orig, card, cur_key, to_key):
        """Evidence records are append-only (FORMAT 15.13): only the free sections may grow."""
        skip = ("hash", "rev", "updated")
        a = {k: v for k, v in orig.fields.items() if k not in skip}
        b = {k: v for k, v in card.fields.items() if k not in skip and v not in (None, "")}
        if a != b or orig.title != card.title or orig.when != card.when or cur_key != to_key:
            raise WkError(f"{orig.id} is an evidence record: it is append-only", code=REFUSED,
                          fix=f"wk measure \"<what>\" --supersedes {orig.id} ...   (a correction is a new record), or: wk note {orig.id} --section Notes \"<text>\"")

    def commit(self):
        if not self.events and not self.changed:
            return
        jpath = journal.journal_path(self.st.root, self.st.writer, self.t)
        for lock in self.locks.values():
            lock.mark(txn=self.txn, journal=str(jpath))
        if self.events:
            journal.append(jpath, self.events)
        crash_point("after-journal")
        self._write_archives()
        texts = {}
        for key in sorted(self.changed):
            g = self.groups[key]
            text = g.render() if g.cards else ""
            texts[key] = text
            if text:
                atomic_write(self.st.group_path(key), text)
            else:
                for p in (self.st.group_path(key), self.st.idx_path(key)):
                    if p.exists():
                        p.unlink()
        crash_point("after-group")
        for key, text in texts.items():
            if text:
                self.st.write_idx(key, self.groups[key], text)
        crash_point("after-idx")
        self.st.regen_works()
        self.committed = True

    def _write_archives(self):
        """Archive files of close events (written) and reopen events (card removed); idempotent, so a
        roll-forward or a journal replay gives the same files. Runs under the group lock."""
        files = {}
        for ev in self.arch_pending + self.events:
            if ev.get("archive"):
                rel = archive_rel(ev)
                files.setdefault(rel, self.st.read_archive(rel))[ev["id"]] = archive_card(ev)
            elif ev.get("unarchive"):
                rel = ev["unarchive"]
                files.setdefault(rel, self.st.read_archive(rel)).pop(ev["id"], None)
        for rel, cards in files.items():
            self.st.write_archive(rel, cards)

    def release(self):
        for lock in self.locks.values():
            lock.release()
        self.locks = {}
        if getattr(self, "committed", False):
            self.st.autocommit(self.op, sorted({e["id"] for e in self.events if e.get("id")})[:8])
