"""`wk sync`: fetch, merge the store's branch with its upstream, push, verify nothing is left unpushed.

The store's git repository is `.works` itself (mode own) or the code repository (mode embedded); git
commands run in the store folder, so both work. A diverged merge is never left to git's line merge:

* journal files are append-only: both sides' lines are united, de-duplicated, ordered by time then id;
* every card is merged by its id (not by file position): the home group follows a move, structured
  fields and the close-when list merge field by field (a field changed on both sides keeps the later
  `updated` side and says so in the card's Log), free sections merge as "base + both appends"; text that
  both sides changed differently is kept in full, with a `[sync-conflict ...]` line between the two
  versions, which `wk check` reports as `sync-conflict`;
* each card that needed a merge gets one journalled `sync` event (rev = max + 1), so a journal replay
  (`wk fsck --repair`) rebuilds exactly the merged card;
* two different items with the same id abort the merge (nothing is overwritten).
Derived files (WORKLIST.md, INDEX.md, archive/, .idx) are rebuilt by `wk fsck --repair` afterwards.
"""
import re
import subprocess

from .. import checks, gitinfo, ids, journal
from ..card import FREE_SECTIONS, Card, GroupFile, apply_event
from ..cmdutil import emit
from ..store import FORMAT, Store
from ..util import CONFLICT, PROBLEMS, REFUSED, WkError, iso, now

GROUP_RX = re.compile(r"^(groups|registers|evidence)/.+\.md$")
JOURNAL_RX = re.compile(r"^journal/.+\.jsonl$")
DERIVED_RX = re.compile(r"^(WORKLIST\.md|WORKS\.md|INDEX\.md|archive/.+)$")
SKIP_FIELDS = ("hash", "rev", "updated")
PUSH_TRIES = 5


def git(root, *args, check=False):
    p = subprocess.run(["git", *args], cwd=str(root), capture_output=True, text=True)
    if check and p.returncode != 0:
        raise WkError(f"git {args[0]} failed: {(p.stderr or p.stdout).strip()[:300]}", code=REFUSED,
                      fix=f"git -C {root} status")
    return p


def upstream(root):
    """(remote, branch, upstream ref) of the store's repository, or a WkError with the fix."""
    br = gitinfo.branch(str(root))
    if not gitinfo.toplevel(str(root)):
        raise WkError("the store is not in a git repository", code=REFUSED,
                      fix=f"git -C {root} init && git -C {root} remote add origin <url>")
    if not br:
        raise WkError("the store's repository has no branch checked out (detached HEAD)", code=REFUSED,
                      fix=f"git -C {root} switch <branch>")
    remote = git(root, "config", f"branch.{br}.remote").stdout.strip()
    merge = git(root, "config", f"branch.{br}.merge").stdout.strip()
    if not remote or not merge:
        have = git(root, "remote").stdout.split()
        fix = (f"git -C {root} push -u {have[0]} {br}" if have else
               f"git -C {root} remote add origin <url> && git -C {root} push -u origin {br}")
        raise WkError(f"branch {br} of the store has no upstream to sync with", code=REFUSED, fix=fix)
    return remote, merge.replace("refs/heads/", "", 1), f"{remote}/{merge.replace('refs/heads/', '', 1)}"


def commit_all(root, msg):
    """Commit every change under the store folder; True when a commit was made."""
    if not git(root, "status", "--porcelain", "--", ".").stdout.strip():
        return False
    git(root, "add", "-A", "--", ".", check=True)
    merging = git(root, "rev-parse", "-q", "--verify", "MERGE_HEAD").returncode == 0
    p = git(root, "commit", "-q", "--no-verify", "-m", msg, *([] if merging else ["--", "."]))
    if p.returncode != 0 and "nothing to commit" not in p.stdout + p.stderr:
        raise WkError(f"git commit failed: {(p.stderr or p.stdout).strip()[:300]}", code=REFUSED,
                      fix=f"git -C {root} status")
    return p.returncode == 0


def ahead_behind(root):
    out = git(root, "rev-list", "--left-right", "--count", "@{upstream}...HEAD").stdout.split()
    return (int(out[1]), int(out[0])) if len(out) == 2 else (None, None)


# --- snapshots of a revision ------------------------------------------------------------------
def snapshot(root, rev):
    """{path relative to the store: text} of every group and journal file at `rev`."""
    if rev is None:
        return {}
    names = git(root, "ls-tree", "-r", "-z", "--name-only", rev, "--", ".", check=True).stdout.split("\0")
    out = {}
    for n in names:
        if n and (GROUP_RX.match(n) or JOURNAL_RX.match(n)):
            p = git(root, "show", f"{rev}:./{n}")
            if p.returncode == 0:
                out[n] = p.stdout
    return out


def key_of_path(path):
    return path[:-3]


def cards_of(snap):
    """({id: (group key, Card)}, {group key: header lines}, {group key: [ids in file order]})."""
    cards, headers, order = {}, {}, {}
    for path, text in snap.items():
        if not GROUP_RX.match(path):
            continue
        key = key_of_path(path)
        g = GroupFile.parse(key, text)
        headers[key] = g.header
        order[key] = [c.id for c in g.cards]
        for c in g.cards:
            cards.setdefault(c.id, (key, c))
    return cards, headers, order


# --- merging ------------------------------------------------------------------------------------
def same(a, b):
    return a is not None and b is not None and a[0] == b[0] and a[1].render() == b[1].render()


def m3(b, o, t, later_is_ours):
    """Three-way value merge: (value, conflict). On a real conflict the later side wins."""
    if o == t:
        return o, False
    if o == b:
        return t, False
    if t == b:
        return o, False
    return (o if later_is_ours else t), True


def merge_text(b, o, t):
    """Three-way merge of one free section: (text, kept_both)."""
    if o == t or t == b:
        return o, False
    if o == b:
        return t, False
    bl, ol, tl = b.split("\n") if b else [], o.split("\n") if o else [], t.split("\n") if t else []
    if bl and ol[:len(bl)] == bl and tl[:len(bl)] == bl:  # both only appended: keep base, then both appends
        extra_o, extra_t = ol[len(bl):], tl[len(bl):]
        return "\n".join(bl + extra_o + [x for x in extra_t if x not in extra_o]), False
    mark = f"{checks.SYNC_MARK}: two versions of this text were kept; keep one, delete the other and this line]"
    return f"{o}\n{mark}\n{t}", True


def merge_log(b, o, t, keep):
    lines = []
    for src in (b, o, t):
        for ln in src.split("\n") if src else []:
            if ln.strip() and ln not in lines:
                lines.append(ln)
    lines.sort(key=lambda s: s[:18])  # "- YYYY-MM-DD HH:MM": stable, so equal minutes keep their order
    return "\n".join(lines[-keep:])


def merge_card(cid, b, o, t, keep, who):
    """Merge one card from its base/ours/theirs (key, Card) pairs. Returns (key, card or None, event or None,
    notes, collision). `notes` are human lines about conflicts that were resolved by a rule."""
    notes = []
    if o is None and t is None:
        return None, None, None, notes, False
    if o is None or t is None:
        y = o or t
        if b is None:
            return y[0], y[1], None, notes, False  # new on one side
        if same(y, b):
            return None, None, None, notes, False  # unchanged on one side, removed on the other
        notes.append(f"{cid}: removed on one side but edited on the other; kept the edited card")
        return y[0], y[1], None, notes, False
    if same(o, t):
        return o[0], o[1], None, notes, False
    if b is None and (o[1].title != t[1].title or o[1].fields.get("created") != t[1].fields.get("created")):
        return o[0], o[1], None, notes, True
    if b is not None and same(o, b):
        return t[0], t[1], None, notes, False
    if b is not None and same(t, b):
        return o[0], o[1], None, notes, False
    bk, bc = b if b is not None else (None, Card(cid))
    oc, tc = o[1], t[1]
    ours_later = oc.fields.get("updated", "") > tc.fields.get("updated", "")
    key = o[0]
    if b is not None:
        if o[0] != bk and t[0] == bk:
            key = o[0]
        elif t[0] != bk and o[0] == bk:
            key = t[0]
        elif o[0] != t[0]:
            key = o[0] if ours_later else t[0]
            notes.append(f"{cid}: moved to {o[0]} on one machine and {t[0]} on the other; kept {key}")
    fields, logs = {}, []
    for k in sorted(set(bc.fields) | set(oc.fields) | set(tc.fields)):
        if k in SKIP_FIELDS:
            continue
        v, conflict = m3(bc.fields.get(k), oc.fields.get(k), tc.fields.get(k), ours_later)
        if conflict:
            other = tc.fields.get(k) if v == oc.fields.get(k) else oc.fields.get(k)
            notes.append(f"field-conflict {cid}: {k} was '{oc.fields.get(k)}' here and '{tc.fields.get(k)}' there; kept '{v}'")
            logs.append(f"sync: {k} was '{other}' on the other machine; kept '{v}'")
        if v not in (None, ""):
            fields[k] = v
    title, tconf = m3(bc.title, oc.title, tc.title, ours_later)
    when, wconf = m3(bc.when, oc.when, tc.when, ours_later)
    if tconf or wconf:
        what = " and ".join(x for x, c in (("title", tconf), ("close-when", wconf)) if c)
        notes.append(f"field-conflict {cid}: {what} changed on both sides; kept the later one")
        logs.append(f"sync: {what} changed on both machines; kept the later version (the journal has both)")
    secs = {}
    names = list(dict.fromkeys(list(bc.section_map()) + list(oc.section_map()) + list(tc.section_map())))
    for s in names:
        bs, os_, ts = (x.section_map().get(s, "") for x in (bc, oc, tc))
        if s == "Log":
            secs[s] = merge_log(bs, os_, ts, keep)
            continue
        text, both = merge_text(bs, os_, ts)
        secs[s] = text
        if both:
            notes.append(f"{cid}: section {s} changed on both sides; both versions kept, marked {checks.SYNC_MARK}")
    if logs:
        secs["Log"] = "\n".join([x for x in secs.get("Log", "").split("\n") if x.strip()] +
                                [f"- {iso(now())[:16].replace('T', ' ')} sync ({who}): {x}" for x in logs])
    rev = max(oc.rev, tc.rev) + 1
    fields["rev"] = str(rev)
    fields["updated"] = max(oc.fields.get("updated", ""), tc.fields.get("updated", ""), iso(now()))
    ev = {"op": "sync", "id": cid, "group": key, "rev": rev, "title": title, "fields": fields,
          "sections": {s: secs.get(s, "") for s in names}, "when": when, "log": "",
          "why": "wk sync merged two machines' edits"}
    if o[0] != key:
        ev["from"] = o[0]
    elif t[0] != key:
        ev["from"] = t[0]
    card = apply_event(oc, ev, keep)
    return key, card, ev, notes, False


def union_journal(texts):
    """Union of the lines of several versions of one journal file, de-duplicated. An append-only history
    (one version is a prefix of the other) keeps its order; otherwise time then id."""
    versions = [[ln for ln in (x or "").split("\n") if ln.strip()] for x in texts]
    longest = max(versions, key=len)
    if all(longest[:len(v)] == v for v in versions):
        return "\n".join(longest) + "\n" if longest else ""
    seen, out = set(), []
    for v in versions:
        for ln in v:
            if ln not in seen:
                seen.add(ln)
                out.append(ln)

    def key(ln):
        import json
        try:
            e = json.loads(ln)
            return (e.get("ts", ""), e.get("id") or "", int(e.get("rev", 0) or 0) if isinstance(e.get("rev", 0), (int, str)) and str(e.get("rev", 0)).isdigit() else 0)
        except ValueError:
            return ("", "", 0)
    out.sort(key=key)
    return "\n".join(out) + "\n"


def abort_merge(root):
    git(root, "merge", "--abort")


def merge_diverged(st, up_ref):
    """Merge `up_ref` into HEAD with the journal-aware rules above. Returns {"merged": [...], "notes": [...]}."""
    root = st.root
    base = git(root, "merge-base", "HEAD", up_ref).stdout.strip() or None
    snap_b, snap_o, snap_t = snapshot(root, base), snapshot(root, "HEAD"), snapshot(root, up_ref)
    (cb, _, _), (co, ho, oo), (ct, ht, ot) = cards_of(snap_b), cards_of(snap_o), cards_of(snap_t)
    p = git(root, "merge", "--no-commit", "--no-ff", "-q", up_ref)
    if p.returncode != 0:
        unmerged = {x for x in git(root, "ls-files", "-u", "-z", "--", ".").stdout.split("\0") if x}
        paths = sorted({x.split("\t", 1)[1] for x in unmerged if "\t" in x})
        other = [x for x in paths if not (GROUP_RX.match(x) or JOURNAL_RX.match(x) or DERIVED_RX.match(x))]
        if not paths or other:
            abort_merge(root)
            raise WkError(f"the merge conflicts in files wk cannot merge: {', '.join(other) or p.stderr.strip()[:200]}",
                          code=CONFLICT, fix=f"resolve them by hand in {root} (git merge {up_ref}), then wk sync")
        for x in paths:
            if DERIVED_RX.match(x):  # rebuilt by fsck below
                if git(root, "checkout", "--ours", "--", x).returncode != 0:
                    git(root, "rm", "-q", "-f", "--", x)
    # journal files: union
    for path in sorted(set(k for k in list(snap_o) + list(snap_t) if JOURNAL_RX.match(k))):
        texts = [snap_o.get(path), snap_t.get(path)]
        merged = union_journal(texts)
        dest = root / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.exists() or dest.read_text(encoding="utf-8") != merged:
            dest.write_text(merged, encoding="utf-8")
    keep = st.cfg["budgets"]["log_entries"]
    who = st.agent
    merged_cards, events, notes, collisions = {}, [], [], []
    for cid in list(dict.fromkeys(list(co) + list(ct))):
        key, card, ev, n, collision = merge_card(cid, cb.get(cid), co.get(cid), ct.get(cid), keep, who)
        notes += n
        if collision:
            collisions.append(cid)
        if card is not None:
            merged_cards[cid] = (key, card)
        if ev is not None:
            ev["fields"] = {k: v for k, v in card.fields.items() if k != "hash"}
            events.append(ev)
    if collisions:
        abort_merge(root)
        raise WkError(f"two different items have the same id: {', '.join(collisions)}", code=CONFLICT,
                      fix=f"in one clone give the item a new unique id in its group file, commit it, then wk sync "
                          f"(nothing was merged or overwritten)")
    # group files
    by_key = {}
    for cid, (key, card) in merged_cards.items():
        by_key.setdefault(key, {})[cid] = card
    for key in sorted(set(by_key) | set(ho) | set(ht)):
        cards = by_key.get(key, {})
        order = [i for i in oo.get(key, []) + ot.get(key, []) if i in cards]
        order += [i for i in cards if i not in order]
        path = st.group_path(key)
        if not cards:
            if path.exists():
                path.unlink()
            continue
        g = GroupFile(key, ho.get(key) or ht.get(key) or [], [cards[i] for i in dict.fromkeys(order)])
        text = g.render()
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists() or path.read_text(encoding="utf-8") != text:
            path.write_text(text, encoding="utf-8")
    # one journalled event per merged card
    if events:
        t = now()
        txn = ids.ulid()
        evs = [{"v": FORMAT, "txn": txn, "ts": iso(t), "writer": st.writer, "session": st.session,
                "agent": st.agent, **e} for e in events]
        journal.append(journal.journal_path(root, st.writer, t), evs)
    return {"merged": sorted(e["id"] for e in events), "notes": notes}


# --- the command --------------------------------------------------------------------------------
def integrate(st, remote, branch, up_ref, report):
    root = st.root
    f = git(root, "fetch", "-q", remote)
    if f.returncode != 0:
        raise WkError(f"git fetch {remote} failed: {f.stderr.strip()[:300]}", code=REFUSED,
                      fix=f"check the remote: git -C {root} remote -v   (then wk sync)")
    if not gitinfo.ref_exists(str(root), up_ref):
        return  # the remote branch does not exist yet: the push creates it
    if gitinfo.is_ancestor(str(root), up_ref, "HEAD"):
        return
    if gitinfo.is_ancestor(str(root), "HEAD", up_ref):
        git(root, "merge", "--ff-only", "-q", up_ref, check=True)
        report["pulled"] = True
        return
    res = merge_diverged(st, up_ref)
    report["merged"] += res["merged"]
    report["notes"] += res["notes"]
    commit_all(root, f"wk: sync merge {up_ref}")
    if git(root, "rev-parse", "-q", "--verify", "MERGE_HEAD").returncode == 0:
        git(root, "commit", "-q", "--no-verify", "--no-edit", check=True)  # a merge with no file changes
    report["pulled"] = True


DERIVED_CODES = ("idx-stale", "works-stale", "index-stale", "archive-stale")


def refresh(st, report):
    """After a pull: rewrite the local derived files (.idx, WORKLIST.md, INDEX.md); run the full repair
    (`wk fsck --repair`, which journals one fsck event) only when something else is off."""
    for key in st.group_keys():
        g = st.read_group(key)
        st.write_idx(key, g, g.text)
    st.regen_works()
    problems, _ = checks.fsck(st, repair=False)
    if [p for p in problems if p["code"] not in DERIVED_CODES]:
        problems, repaired = checks.fsck(st, repair=True)
        report["repaired"] += repaired
    elif problems:
        problems, repaired = checks.fsck(st, repair=True)
        report["repaired"] += repaired
    report["problems"] = problems
    commit_all(st.root, "wk: sync repair")


def cmd_sync(args):
    st = Store.discover()
    root = st.root
    remote, branch, up_ref = upstream(root)
    report = {"pulled": False, "pushed": False, "merged": [], "notes": [], "repaired": [], "problems": [],
              "tries": 0}
    commit_all(root, "wk: sync (store changes not yet committed)")
    for attempt in range(1, PUSH_TRIES + 1):
        report["tries"] = attempt
        report["pulled"] = False
        integrate(st, remote, branch, up_ref, report)
        if report["pulled"]:
            refresh(Store(root, st.cwd), report)
        ahead, _ = ahead_behind(root) if gitinfo.ref_exists(str(root), up_ref) else (1, 0)
        if ahead == 0:
            break
        p = git(root, "push", "-q", remote, f"HEAD:refs/heads/{branch}")
        if p.returncode == 0:
            report["pushed"] = True
            git(root, "fetch", "-q", remote)
            break
    git(root, "fetch", "-q", remote)
    ahead, behind = ahead_behind(root)
    if ahead != 0:
        raise WkError(f"{ahead} store commit(s) are not pushed to {up_ref} after {PUSH_TRIES} tries", code=CONFLICT,
                      fix=f"git -C {root} push {remote} HEAD:{branch}   (see the error it prints), then wk sync")
    problems = checks.check(Store(root, st.cwd), now())
    conflicts = [p for p in problems if p["code"] == "sync-conflict"]
    report["conflicts"] = conflicts
    lines = [f"sync: {'merged ' + str(len(report['merged'])) + ' card(s)' if report['merged'] else 'in sync'}"
             f"{', pushed' if report['pushed'] else ''} ({up_ref}, nothing unpushed)"]
    lines += [f"  note: {n}" for n in report["notes"]]
    lines += [f"{p['code']}: {p['msg']}\n  fix: {p['fix']}" for p in conflicts]
    emit(args, report, "\n".join(lines))
    fields = [n for n in report["notes"] if n.startswith("field-conflict ")]
    return PROBLEMS if conflicts or fields else 0


def register(add):
    sp = add("sync", cmd_sync, "fetch, merge (journal-aware), push the store's repository; fail loudly if unpushed")
    return sp
