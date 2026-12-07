"""`wk check` (the lint: budgets, hand edits, stale work) and `wk fsck` (consistency and repair)."""
import datetime as dt
import os
import re
import subprocess

from . import config, gitinfo, journal
from .card import FREE_SECTIONS, LIVE_STATES, RECORD_STATE, apply_event
from .lock import is_stale, read_lock
from .store import FORMAT, INDEX, LEGACY_WORKLIST, WORKLIST, archive_card, archive_file, archive_rel, short_group
from .util import atomic_write, iso, parse_ts, tokens


SYNC_MARK = "[sync-conflict"  # `wk sync` puts this line between two kept versions of one free-text section


def _p(code, cid, msg, fix, group=None, level=None):
    p = {"code": code, "id": cid, "msg": msg, "fix": fix, "group": short_group(group) if group else None}
    if level:  # "info": reported, never counted by the exit code of `wk check`
        p["level"] = level
    return p


def stale(st, rows, t, hours=None):
    """Stale live cards: claimed with no event for N hours, an ended lease, parked with no resurface
    trigger, a claim whose branch or git worktree is gone. (Phase 2: a branch with commits newer than
    the last Resume write.)"""
    hours = hours if hours is not None else st.cfg["claims"]["stale_hours"]
    out = []
    branch_cache = {}
    for cid, r in rows.items():
        if r["state"] not in LIVE_STATES:
            continue
        if r["claim"]:
            try:
                age = t - parse_ts(r["updated"])
            except ValueError:
                age = dt.timedelta(0)
            if age > dt.timedelta(hours=hours):
                out.append(_p("stale-claim", cid, f"claimed by {r['claim']}, no event for {age.total_seconds() / 3600:.0f} h",
                              f"wk resume {cid} --set \"<where it stands>\"   (or: wk park {cid} ...)", r.get("group")))
        if r["claim"] and r.get("lease") and r["lease"] < iso(t):
            out.append(_p("lease-expired", cid, f"the lease of {r['claim']} ended at {r['lease']} (STALE; never taken over silently)",
                          f"wk claim {cid}   (the owner renews)  or: wk reassign {cid} --lane <lane> --why \"<reason>\"",
                          r.get("group")))
        if r["state"] == "active" and r.get("worktree") and not os.path.isdir(r["worktree"]):
            out.append(_p("worktree-missing", cid, f"git worktree {r['worktree']} of this active item is gone",
                          f"wk park {cid} --reason \"worktree gone\" --resume \"<...>\" --until <trigger>", r.get("group")))
        if r["state"] in ("parked", "blocked") and not r["resurface"] and not r.get("blocked-by"):
            out.append(_p("parked-no-trigger", cid, "parked without a resurface trigger",
                          f"wk park {cid} --until date:YYYY-MM-DD|after:<id>|event:<text>", r.get("group")))
        b = r.get("branch")
        if b and st.code_root and r["state"] in ("active", "review", "pending-merge", "parked", "blocked"):
            if b not in branch_cache:
                branch_cache[b] = gitinfo.ref_exists(st.cwd, b)
            exists = branch_cache[b]
            if not exists:
                out.append(_p("ref-missing", cid, f"branch {b} of this card does not exist",
                              f"wk note {cid} \"branch {b} gone: <what happened>\"   (then claim, park or close it)",
                              r.get("group")))
    return out


def unpushed(st):
    """autopush on and the store branch is ahead of its remote branch (local only: no network), or the
    last background push failed."""
    if not st.cfg["git"].get("autopush"):
        return []

    def git(*a):
        return subprocess.run(["git", *a], cwd=str(st.root), capture_output=True, text=True, timeout=10)
    try:
        if not git("remote").stdout.strip():
            return []
        br = git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
        n = 0
        for ref in (f"origin/{br}", "@{u}"):
            p = git("rev-list", "--count", f"{ref}..HEAD")
            if p.returncode == 0:
                n = int(p.stdout.strip())
                break
        else:  # never pushed
            p = git("rev-list", "--count", "HEAD")
            n = int(p.stdout.strip()) if p.returncode == 0 else 0
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    from . import autopush
    why = autopush.failure(st.root)
    if n <= 0 and not why:
        return []
    return [_p("unpushed", None, f"{n} store commit(s) not pushed (autopush is on)" + (f"; last push: {why[:120]}" if why else ""),
               f"git -C {st.root} push")]


def check(st, t, hours=None, cheap=False):
    """All problems. cheap (the Stop hook): skip the git-heavy proof check."""
    problems = _format_problems(st)
    b = st.cfg["budgets"]
    rows = {}
    for key in st.group_keys():
        g = st.read_group(key)
        for e in g.errors:
            problems.append(_p("format", None, f"{st.rel(key)}: {e}", "wk fsck --repair", key))
        _, idx = st.read_idx(key)
        live = 0
        for c in g.cards:
            if c.fields.get("hash") != c.struct_hash():
                problems.append(_p("hand-edit-structured", c.id, f"a structured line of {c.id} was edited by hand",
                                   f"wk fsck --repair   (restores it from the journal), then change it with wk", key))
            row = idx.get(c.id)
            if row and row["rev"] == str(c.rev) and row["sechash"] != c.section_hashes():
                problems.append(_p("hand-edit-pending", c.id, "free text edited by hand, not yet absorbed",
                                   f"wk show {c.id}   (absorbs it as a note event)", key))
            if c.state == RECORD_STATE:
                problems += evidence_problems(st, c, key)
            for sname, stext in c.section_map().items():
                if SYNC_MARK in stext:
                    problems.append(_p("sync-conflict", c.id, f"{c.id}: section {sname} keeps two versions from `wk sync`",
                                       f"wk show {c.id}; keep one version, delete the other and the {SYNC_MARK} line "
                                       f"(wk note {c.id} --section {sname} --replace \"<text>\")", key))
            if not c.live:
                continue
            problems += ref_problems(st, c, key)
            live += 1
            n = tokens(c.render())
            if n > b["card_tokens"]:
                problems.append(_p("budget-card", c.id, f"card is {n} tokens (budget {b['card_tokens']})",
                                   f"shorten Summary/Resume/Links of {c.id}", key))
            for s, lim in (("Summary", b["summary_lines"]), ("Resume", b["resume_lines"]),
                           ("Log", b["log_entries"])):
                k = len([x for x in c.sections.get(s, "").split("\n") if x.strip()])
                if k > lim:
                    problems.append(_p(f"budget-{s.lower()}", c.id, f"{s} has {k} lines (budget {lim})",
                                       f"shorten the {s} section of {c.id}", key))
        if live > b["group_cards"]:
            problems.append(_p("budget-group-cards", None, f"{st.rel(key)} has {live} live cards (budget {b['group_cards']})",
                               f"wk split {short_group(key)} <new-group> --parent <epic-id>", key))
        size = len(getattr(g, "text", "").encode("utf-8"))
        if size > b["group_kb"] * 1024:
            problems.append(_p("budget-group-kb", None, f"{st.rel(key)} is {size // 1024} KB (budget {b['group_kb']})",
                               f"wk split {short_group(key)} <new-group> --ids <id>...", key))
        for cid, r in st.idx_rows(g).items():
            r["group"] = key
            rows[cid] = r
    works = st.root / WORKLIST
    if works.exists():
        n = len(works.read_text(encoding="utf-8").split("\n"))
        if n > b["worklist_lines"]:
            problems.append(_p("budget-works", None, f"WORKLIST.md has {n} lines (budget {b['worklist_lines']})",
                               "finish, close or park work before starting more (wk now)"))
    problems += stale(st, rows, t, hours)
    problems += unpushed(st)
    problems += orphan_worktrees(st, rows)
    try:  # proofs of recent done items must be on the integration target (FORMAT 15.1); never breaks the check
        if not cheap:
            from .commands.proofs import check_problems
            problems += check_problems(st, rows)
    except Exception:
        pass
    from .commands import branches
    problems += branches.stale_resume(st, rows, _p)
    if st.cfg.get("mirror"):
        from .commands import mirror
        problems += mirror.problems(st)
    return problems


def ref_problems(st, c, key):
    """Re-resolve the refs of a card (FORMAT 15.14): moved (fsck --repair), broken, missing file."""
    if not c.fields.get("refs"):
        return []
    from .commands.links import ref_status, ref_text
    out = []
    for r, status, na in ref_status(st, c):
        where = ref_text(r)
        spec = f"{r['path']}#{r['anchor']}" if r["anchor"] else r["path"]
        unlink = f"wk unlink {c.id} --ref \"{spec}\" --why \"<why>\"   (or: wk link {c.id} --ref \"<new path#anchor>\")"
        if status == "moved":
            out.append(_p("ref-moved", c.id, f"{where} moved to #{na}", "wk fsck --repair", key))
        elif status == "broken":
            out.append(_p("ref-broken", c.id, f"{where}: the anchored text is gone", unlink, key))
        elif status == "unreachable":
            out.append(_p("ref-unreachable", c.id, f"{where}: external file not reachable from here", unlink, key,
                          level="info"))
        elif status == "missing":
            out.append(_p("ref-missing-file", c.id, f"{where}: file not found in the code repository", unlink, key))
    return out


def _file_sha16(path):
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def _local_path(st, p):
    return p if os.path.isabs(p) else os.path.join(st.code_root or st.cwd, p)


def evidence_problems(st, c, key):
    """The evidence-* problems of one record (FORMAT 15.13)."""
    out, f = [], c.fields
    if not f.get("conditions"):
        out.append(_p("evidence-no-conditions", c.id, f"{c.id} has no conditions",
                      f"wk measure \"<what>\" --supersedes {c.id} --cond <k=v> ...", key))
    if not f.get("method") and not f.get("script"):
        out.append(_p("evidence-no-method", c.id, f"{c.id} has neither method nor script",
                      f"wk measure \"<what>\" --supersedes {c.id} --cmd \"<command>\" ...", key))
    for ent in [e.strip() for e in (f.get("artifact") or "").split(";") if e.strip()]:
        m = re.match(r"^(.*?)(?: sha256:([0-9a-f]{16}))?(?: size:(\d+))?$", ent)
        path, want = m.group(1), m.group(2)
        if re.match(r"^[a-z][a-z0-9+.-]*://", path):
            if path.startswith("remote://") and path.endswith(" unverified"):
                out.append(_p("artifact-unverified", c.id, f"{c.id}: remote artifact {path[9:-11]} has no recorded hash",
                              f"wk measure \"<what>\" --supersedes {c.id} --artifact-remote <host:path>#sha256=<hex> ...",
                              key, level="info"))
            continue
        real = _local_path(st, path)
        if not os.path.exists(real):
            out.append(_p("evidence-artifact-missing", c.id, f"{c.id}: artifact {path} does not exist",
                          f"restore {path}, or record the correction: wk measure \"<what>\" --supersedes {c.id} ...", key))
        elif want and os.path.isfile(real):
            if _file_sha16(real) != want:
                out.append(_p("evidence-artifact-changed", c.id, f"{c.id}: artifact {path} changed (sha256 differs)",
                              f"restore {path}, or record the correction: wk measure \"<what>\" --supersedes {c.id} ...", key))
    if f.get("script") and "@sha256:" in f["script"]:
        path, _, want = f["script"].rpartition("@sha256:")
        real = _local_path(st, path)
        if os.path.isfile(real) and _file_sha16(real) != want:
            out.append(_p("evidence-script-changed", c.id, f"{c.id}: script {path} changed (sha256 differs)",
                          f"restore {path}, or record the re-run: wk measure \"<what>\" --supersedes {c.id} ...", key))
    return out


def orphan_worktrees(st, rows):
    """A git worktree (checkout) of the code repository with no active item: one active item = one
    git worktree = one branch = one owner."""
    if not st.code_root:
        return []
    used = set()  # any live card (active, parked, blocked, queued) that names the worktree accounts for it
    for r in rows.values():
        if r["state"] not in LIVE_STATES:
            continue
        for w in (r.get("worktree"), (r.get("prev-worktree") or "").split(" @ ")[0]):
            if w and w != "-":
                used.add(os.path.realpath(w))
    out = []
    for w in gitinfo.worktrees(st.cwd)[1:]:  # the main checkout is exempt; linked worktrees are lanes
        if os.path.realpath(w["path"]) == os.path.realpath(str(st.root)):
            continue  # the store's own checkout
        if os.path.realpath(w["path"]) not in used:
            out.append(_p("orphan-worktree", None, f"git worktree {w['path']} ({w.get('branch', 'detached')}) has no active item",
                          f"wk claim <id>   (from inside it)  or remove it: git worktree remove {w['path']}"))
    return out


def replay(st):
    """Rebuild every card from the journal: {id: (group key, card, last event)}."""
    evs = [e for e in journal.events(st.root) if e.get("id") and e.get("fields")]
    evs.sort(key=lambda e: (e["id"], int(e["fields"].get("rev", 0)), e.get("ts", "")))
    out = {}
    keep = st.cfg["budgets"]["log_entries"]
    for e in evs:
        prev = out.get(e["id"])
        card = apply_event(prev[1] if prev else None, e, keep)
        out[e["id"]] = (e["group"], card, e)
    return out


def _format_problems(st):
    if st.format < FORMAT:
        return [_p("format-old", None, f"the store is format {st.format}; wk writes format {FORMAT}",
                   "wk fsck --repair   (migrates config.toml; changes no existing line)")]
    return []


def replay_archive(st):
    """The archive files the journal implies: {relative path: {id: Card}} for every path a close or reopen
    event touched (a path whose cards were all reopened maps to {})."""
    evs = [e for e in journal.events(st.root) if e.get("id") and e.get("fields")
           and (e.get("archive") or e.get("unarchive"))]
    evs.sort(key=lambda e: (e["id"], int(e["fields"].get("rev", 0)), e.get("ts", "")))
    out = {}
    for e in evs:
        if e.get("archive"):
            out.setdefault(archive_rel(e), {})[e["id"]] = archive_card(e)
        else:
            out.setdefault(e["unarchive"], {}).pop(e["id"], None)
    return out


def _archive_problems(st, expected):
    out = []
    for rel, cards in sorted(expected.items()):
        p = st.root / rel
        have = p.read_text(encoding="utf-8") if p.exists() else ""
        want = archive_file(rel, list(cards.values())) if cards else ""
        if have != want:
            out.append(_p("archive-stale", None, f"{rel} does not match the journal", "wk fsck --repair"))
    return out


def migrate(st):
    """Format 1 -> 2: config.toml gains the format line and the missing tables (atomic, no line changed)."""
    path = st.root / "config.toml"
    text = path.read_text(encoding="utf-8")
    new = config.migrate_text(text)
    if new != text:
        atomic_write(path, new)
    st.cfg = config.load(path)
    st.format = int(st.cfg["project"].get("format", 1))


def fsck(st, repair=False):
    """Check (and with repair=True fix) locks, temp files, sentinels, .idx sidecars, journal replay,
    structured hand edits and WORKLIST.md. Returns (problems, repaired)."""
    problems, repaired = _format_problems(st), []
    if repair and st.format < FORMAT:
        migrate(st)
        repaired.append(f"migrated config.toml to format {FORMAT}")
    for p in list(st.root.rglob("*.lock")):
        info = read_lock(p)
        if is_stale(info, 120, p):
            pending = f" with an unfinished write {info.get('txn')}" if info and info.get("txn") else ""
            problems.append(_p("stale-lock", None, f"stale lock {p.relative_to(st.root)}{pending}", "wk fsck --repair"))
    for p in list(st.root.rglob("*.tmp")):
        problems.append(_p("temp-file", None, f"leftover temp file {p.relative_to(st.root)}", "wk fsck --repair"))
        if repair:
            p.unlink()
            repaired.append(f"removed {p.relative_to(st.root)}")
    keys = st.group_keys()
    rp = replay(st)
    rp_keys = {g for g, _, _ in rp.values()}
    seen = {}
    for key in keys:
        g = st.read_group(key)
        for e in g.errors:
            problems.append(_p("format", None, f"{st.rel(key)}: {e}", "wk fsck --repair", key))
        head, idx = st.read_idx(key)
        if head is None or head.get("sha") != _sha16(g.text) or set(idx) != {c.id for c in g.cards}:
            problems.append(_p("idx-stale", None, f"{st.rel(key)[:-3]}.idx is missing or stale", "wk fsck --repair", key))
        for c in g.cards:
            if c.id in seen:
                problems.append(_p("duplicate-id", c.id, f"{c.id} is in {seen[c.id]} and {key}", "wk fsck --repair", key))
            seen[c.id] = key
            if c.fields.get("hash") != c.struct_hash():
                problems.append(_p("hand-edit-structured", c.id, f"structured line of {c.id} edited by hand",
                                   "wk fsck --repair", key))
            r = rp.get(c.id)
            if r and int(r[1].fields["rev"]) > c.rev:
                problems.append(_p("behind-journal", c.id, f"{c.id} is at rev {c.rev}, the journal at {r[1].fields['rev']}",
                                   "wk fsck --repair", key))
            elif r and int(r[1].fields["rev"]) < c.rev:
                problems.append(_p("journal-missing", c.id, f"{c.id} rev {c.rev} is newer than its journal (rev "
                                   f"{r[1].fields['rev']}); was the journal synced?", "wk sync   (phase 2)", key))
    for cid, (gk, card, _) in rp.items():
        if cid not in seen:
            problems.append(_p("card-missing", cid, f"{cid} is in the journal but in no group file", "wk fsck --repair", gk))
    from .cmdutil import stuck_blocked, unblock_ready
    for r in stuck_blocked(st.all_rows()):
        problems.append(_p("blockers-closed", r["id"], f"{r['id']} is [blocked] but every blocker is closed",
                           "wk fsck --repair   (or wk now)", r.get("group")))
    arch = replay_archive(st)
    problems += _archive_problems(st, arch)
    if (st.root / LEGACY_WORKLIST).exists():
        problems.append(_p("legacy-worklist", None, "WORKS.md is the old name of WORKLIST.md", "wk fsck --repair"))
    works = st.root / WORKLIST
    if not works.exists() or works.read_text(encoding="utf-8") != st.render_works():
        problems.append(_p("works-stale", None, "WORKLIST.md does not match the group files", "wk fsck --repair"))
    index = st.root / INDEX
    index_stale = not index.exists() or index.read_text(encoding="utf-8") != st.render_index()
    if index_stale:
        problems.append(_p("index-stale", None, "INDEX.md does not match the group files", "wk fsck --repair"))
    if repair:
        repaired += _repair(st, sorted(set(keys) | rp_keys), rp, arch)
        repaired += [f"unblocked {c} (every blocker is closed)" for c in unblock_ready(st)]
        if index_stale:
            st.regen_works()
            repaired.append("rewrote INDEX.md")
        from .commands.links import relocate_refs
        repaired += relocate_refs(st)
        remaining, _ = fsck(st, repair=False)
        _rebuild_index(st)
        return remaining, repaired
    _rebuild_index(st)
    return problems, repaired


def _rebuild_index(st):
    """Refresh the local `.index` cache; a cache failure never fails fsck."""
    try:
        from . import index
        index.rebuild(st)
    except Exception:
        pass


def _sha16(text):
    from .util import sha
    return sha(text, 16)


def _repair(st, keys, rp, arch):
    done = []
    with st.write(keys, op="fsck", repair=True) as tx:
        # cards behind the journal, damaged by hand, or missing: rebuild them from the replay
        present = {}
        for key, g in tx.groups.items():
            for c in g.cards:
                present[c.id] = (key, c)
        damaged = {cid for _, cid in tx.damaged}
        for cid, (gk, card, ev) in rp.items():
            cur = present.get(cid)
            if cur is None or cid in damaged or cur[1].rev < card.rev:
                tx._place(card, cur[0] if cur else None, gk)
                done.append(f"rebuilt {cid} from the journal (rev {card.fields['rev']})")
                damaged.discard(cid)
        for cid in damaged:
            done.append(f"{cid}: edited by hand and not in the journal; left as is")
        for rel, cards in sorted(arch.items()):
            if _archive_problems(st, {rel: cards}):
                st.write_archive(rel, cards)
                done.append(f"rebuilt {rel} from the journal")
        for key in tx.groups:
            tx.changed.add(key)  # rewrite every file, .idx and WORKLIST.md
        done.append("rewrote group files, .idx sidecars and WORKLIST.md")
        tx.events.append(tx._event(op="fsck", id=None, group=None, repaired=done))
    return done
