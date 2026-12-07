"""`wk branches` (branches of the code repository versus items), `wk trim` (safe cleanup, dry run by
default) and the `stale-resume` check. Nothing is deleted: wk never removes a git branch, and a live
item is never changed by trim (it is reported with a fix)."""
import subprocess

from .. import gitinfo, journal
from ..card import CLOSED_STATES, LIVE_STATES
from ..cmdutil import card_write, emit
from ..store import Store
from ..util import parse_ts


def _lines(cwd, *args):
    try:
        p = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    except FileNotFoundError:
        return []
    return [ln.strip().lstrip("*+ ").strip() for ln in p.stdout.splitlines() if ln.strip()] if p.returncode == 0 else []


def _local_branches(cwd):
    return _lines(cwd, "for-each-ref", "--format=%(refname:short)", "refs/heads")


def _merged_into(cwd, target):
    return set(_lines(cwd, "branch", "--format=%(refname:short)", "--merged", target))


def _resume_time(st, card, cid):
    """When the Resume section last changed: the card's `resumed` field, else the last journal event that
    wrote the Resume section; None if neither exists."""
    v = card.fields.get("resumed")
    if v:
        try:
            return parse_ts(v)
        except ValueError:
            pass
    best = None
    for e in journal.events(st.root):
        if e.get("id") == cid and "Resume" in (e.get("sections") or {}):
            try:
                ts = parse_ts(e["ts"])
            except (KeyError, ValueError):
                continue
            best = ts if best is None or ts > best else best
    return best


def stale_resume(st, rows, p):
    """Problems `stale-resume`: a claimed or active live item whose branch has a commit newer than its Resume.
    One `git log -1` per such item; items without a branch, or whose branch is missing, are skipped."""
    out = []
    if not st.code_root:
        return out
    for cid, r in rows.items():
        b = r.get("branch")
        if not b or r["state"] not in LIVE_STATES or not (r["claim"] or r["state"] == "active"):
            continue
        ct = gitinfo.commit_time(st.cwd, b)  # None when the branch is missing
        if ct is None:
            continue
        card = st.read_group(r["group"]).get(cid)
        if card is None:
            continue
        rt = _resume_time(st, card, cid)
        if rt is None or ct > rt.timestamp():
            out.append(p("stale-resume", cid, f"branch {b} has a commit newer than the Resume section",
                         f"wk resume {cid} --set \"<where it stands; next step>\"", r.get("group")))
    return out


def _scan(st, show_all):
    cwd = st.cwd
    rows = st.all_rows()
    target = st.cfg["git"].get("integration_target", "main")
    local = _local_branches(cwd)
    named = {r["branch"] for r in rows.values() if r.get("branch") and r["state"] in LIVE_STATES}
    merged = _merged_into(cwd, target) if gitinfo.ref_exists(cwd, target) else set()
    orphans = [{"branch": b, "merged": b in merged} for b in local
               if b != target and b not in named and (show_all or b not in merged)]
    gone_live, gone_closed = [], []
    for cid, r in rows.items():
        b = r.get("branch")
        if not b or b in local:
            continue
        if r["state"] in LIVE_STATES:
            gone_live.append({"id": cid, "branch": b, "state": r["state"],
                              "fix": f"wk park {cid} --reason \"branch gone\" --resume \"<...>\" --until <trigger>"
                                     f"   (or: wk note {cid} \"branch {b} gone: <what happened>\")"})
        elif r["state"] in CLOSED_STATES:
            gone_closed.append({"id": cid, "branch": b, "worktree": r.get("worktree") or ""})
    return orphans, gone_live, gone_closed


def cmd_branches(args):
    st = Store.discover()
    if not st.code_root:
        emit(args, {"orphans": [], "gone": []}, "branches: not inside a git repository")
        return
    orphans, gone, _ = _scan(st, args.all)
    text = [f"orphan {o['branch']}{' (merged)' if o['merged'] else ''}: no live item names it" for o in orphans]
    text += [f"branch-gone {g['id']}: branch {g['branch']} does not exist\n  fix: {g['fix']}" for g in gone]
    emit(args, {"orphans": orphans, "gone": gone}, "\n".join(text) or "branches: ok")


def cmd_trim(args):
    st = Store.discover()
    if not st.code_root:
        emit(args, {"clear": [], "report": [], "commands": []}, "trim: not inside a git repository")
        return
    orphans, gone, closed = _scan(st, True)
    cmds = [f"git branch -d {o['branch']}" for o in orphans if o["merged"]]
    if args.apply:
        for c in closed:
            def fn(tx, card, c=c):
                for k in ("branch", "worktree"):
                    card.fields.pop(k, None)
                return tx.put(card, op="trim", log=f"cleared branch {c['branch']}: branch gone",
                              event={"why": "branch gone"})
            card_write(st, c["id"], "trim", fn)
    verb = "cleared" if args.apply else "would clear"
    text = [f"{verb} branch/worktree of closed {c['id']} (branch {c['branch']} gone)" for c in closed]
    text += [f"live {g['id']}: branch {g['branch']} gone (unchanged)\n  fix: {g['fix']}" for g in gone]
    text += [f"merged, no item: {c}" for c in cmds]
    if not args.apply and closed:
        text.append("dry run: nothing changed; apply with: wk trim --apply")
    emit(args, {"applied": bool(args.apply), "clear": closed, "report": gone, "commands": cmds},
         "\n".join(text) or "trim: nothing to do")


def register(add):
    sp = add("branches", cmd_branches, "branches no live item names; items whose branch is gone")
    sp.add_argument("--all", action="store_true", help="also list branches merged into the integration target")
    sp = add("trim", cmd_trim, "safe cleanup: dry run; --apply clears branch/worktree of closed items whose branch is gone")
    sp.add_argument("--apply", action="store_true")
