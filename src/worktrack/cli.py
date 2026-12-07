"""The `wk` command line. Every command takes --json, exits with a fixed code (see util.py) and, on an
error, prints the exact command that fixes it."""
import argparse
import getpass
import datetime as dt
import hashlib
import json
import os
import re
import socket
import sys

from . import __version__, checks, config, gitinfo, ids, journal
from .card import CLOSED_STATES, LIVE_STATES, POOL_STATES, RECORD_STATE, SEP, Card, clean
from .store import WORKLIST, Store, fmt_rank, rank_key, row_l0, short_group
from .util import (CONFLICT, INTERNAL, NOT_FOUND, OK, PROBLEMS, REFUSED, USAGE, WkError, iso, now, one_line,
                   parse_duration, parse_ts, tokens)

from .cmdutil import (PROOF_TYPES, unblock_ready, TRIGGER_HELP, card_write, check_rev, emit, me, parse_proof, parse_trigger,
                      refuse_record, trigger_due)
from . import commands
from .commands import hooks, registry
from .commands.archive import close_put


# --- commands ---------------------------------------------------------------------------
def cmd_init(args):
    cwd = os.getcwd()
    base = gitinfo.toplevel(cwd) or cwd
    if args.store and (args.embedded or args.agent_files):
        raise WkError("--store keeps everything out of the code repository", code=USAGE,
                      fix="drop --embedded / --agent-files (put the wk rules in the harness instructions yourself)")
    if args.git and not args.store:
        raise WkError("--git belongs to --store", code=USAGE, fix="wk init --store <dir> --git")
    prefix = args.prefix or (re.sub(r"[^a-z]", "", os.path.basename(base).lower())[:2] or "wk")
    try:
        st = Store.init(cwd, prefix, args.name or os.path.basename(base), "embedded" if args.embedded else "own",
                        args.profile, store_dir=args.store, git=args.git)
    except WkError as e:
        if not (args.agent_files and e.code == REFUSED):
            raise
        files = hooks.write_agent_files(base)  # the store exists: only (re)write the agent files
        emit(args, {"agent_files": files}, f"store exists; agent files: {', '.join(files) or 'unchanged'}")
        return
    files = hooks.write_agent_files(base) if args.agent_files else []
    emit(args, {"root": str(st.root), "prefix": prefix, "profile": args.profile, "agent_files": files},
         f"initialised {st.root} (prefix {prefix}, mode {'embedded' if args.embedded else 'own'})"
         + (f"; export WK_STORE={st.root} so wk finds it (shell or agent environment)" if args.store else "")
         + (f"; wrote {', '.join(files) or 'agent files (unchanged)'}" if args.agent_files else ""))


def cmd_new(args):
    st = Store.discover()
    kind = args.kind
    kinds = st.cfg["kinds"]
    if kind not in kinds["items"] + kinds["registers"]:
        raise WkError(f"unknown kind '{kind}'", code=USAGE,
                      fix=f"use one of: {', '.join(kinds['items'] + kinds['registers'])}")
    if args.option and args.blocked_by:
        raise WkError("an option cannot be blocked yet", code=USAGE,
                      fix="create the option, then after `wk commit`: wk block <id> --by <ids>")
    if args.register and kind not in kinds["registers"]:
        raise WkError(f"'{kind}' is not a register kind", code=USAGE, fix=f"use one of: {', '.join(kinds['registers'])}")
    is_register = args.register or kind not in kinds["items"]  # an item kind of the same name wins
    if args.group:
        key = st.norm_group(args.group)
        st.check_new_group(key, args.new_group)
    elif is_register:
        key = st.register_key(kind, args.area)
    else:
        key = st.norm_group(args.area + "/" + st.cfg["project"]["default_group"] if args.area
                            else st.cfg["project"]["default_group"])
    if args.parent:
        st.group_of(args.parent)
    for b in args.blocked_by or []:
        st.group_of(b)
    existing = st.all_ids()
    with st.write([key], "new") as tx:
        u, cid = ids.new_ulid_and_id(st.prefix, existing | {c.id for g in tx.groups.values() for c in g.cards},
                                     st.cfg["project"]["id_min_len"])
        card = Card(cid, clean(args.title))
        card.fields.update({"state": "option" if args.option else "open", "kind": kind, "class": args.cls or "",
                            "rank": st.next_rank(tx.groups[key]), "parent": args.parent or ""})
        if args.blocked_by:
            card.fields.update({"state": "blocked", "blocked-by": ",".join(args.blocked_by),
                                "resurface": "after:" + args.blocked_by[0]})
        card.sections["Summary"] = (args.summary or "").strip()
        card.sections["Links"] = "\n".join(f"- {clean(x)}" for x in args.link or [])
        if getattr(args, "abstract", None):
            card.set_section("Abstract", args.abstract.strip())
        card.when = [[False, clean(w), ""] for w in args.when or []]
        tx.put(card, op="new", group=key, new_ulid=u)
    s, e = tx.groups[key].ranges[cid]
    emit(args, {"id": cid, "group": short_group(key), "file": st.rel(key), "range": [s, e]},
         f"{cid}  {st.rel(key)}:{s}-{e}")


def cmd_show(args):
    st = Store.discover()
    if args.id.startswith("group:"):
        return registry.group_show(st, args)
    c, key, g = st.load_card(args.id)
    s, e = g.ranges[c.id]
    if getattr(args, "full", False):
        rel = c.fields.get("archived")
        snap = st.read_archive(rel).get(c.id) if rel else None
        if snap is None:
            raise WkError(f"{c.id} has no archived card", code=NOT_FOUND,
                          fix=f"wk show {c.id}   (only a closed item has an archive)")
        text = snap.render()
        emit(args, {"id": c.id, "level": 2, "full": True, "archived": rel, "rev": c.rev, "state": c.state,
                    "group": short_group(key), "text": text, "tokens": tokens(text)},
             f"# {rel} (archived card of {c.id})\n{text}")
        return
    text = c.l0() if args.level == 0 else c.l1() if args.level == 1 else c.render()
    extra_lines, extra = registry.show_extras(st, c)  # linked evidence records (FORMAT 15.13)
    shown = text.rstrip("\n") + ("\n" + "\n".join(extra_lines) if extra_lines else "")
    emit(args, {"id": c.id, "level": args.level, "file": st.rel(key), "range": [s, e], "rev": c.rev,
                "state": c.state, "group": short_group(key), "text": text, "tokens": tokens(text), **extra},
         f"# {st.rel(key)}:{s}-{e} · rev {c.rev}\n{shown}")


def cmd_resume(args):
    st = Store.discover()
    if args.set is not None or args.append is not None:
        def fn(tx, card):
            check_rev(card, args.if_rev)
            if args.set is not None:
                card.sections["Resume"] = args.set.strip()
            else:
                cur = card.sections.get("Resume", "")
                card.sections["Resume"] = (cur + "\n" if cur else "") + args.append.strip()
            card.fields["resumed"] = iso(tx.t)
            return tx.put(card, op="resume", log="resume updated")
        c = card_write(st, args.id, "resume", fn)
        emit(args, {"id": c.id, "rev": c.rev}, f"{c.id}: Resume updated (rev {c.rev})")
        return
    c, key, g = st.load_card(args.id)
    rows = st.all_rows()
    anc, seen, p = [], set(), c.fields.get("parent")
    while p and p not in seen and len(anc) < 6:
        seen.add(p)
        r = rows.get(p)
        if not r:
            anc.append(f"- {p} (not found)")
            break
        anc.append(row_l0(r))
        p = r.get("parent")
    evs = [e for e in journal.events(st.root, months=2) if e.get("id") == c.id]
    evs.sort(key=lambda e: (e.get("ts", ""), int(e.get("fields", {}).get("rev", 0))))
    evlines = [f"- {e.get('ts', '')[:16]} {e.get('op')} {e.get('agent', '')}"
               + (f": {one_line(e['log'].split(': ', 1)[1], 100)}" if ": " in e.get("log", "") else "")
               + (f" ({one_line(e['why'], 80)})" if e.get("why") else "") for e in evs[-5:]]
    gs = gitinfo.state(st.cwd)
    gl = []
    if gs.get("repo"):
        gl.append(f"branch: {gs.get('branch') or '(detached)'} · head: {gs.get('head')} · dirty: {gs['dirty_count']}"
                  + (f" · ahead {gs['ahead']} / behind {gs['behind']}" if "ahead" in gs else ""))
        if gs["dirty"]:
            gl.append("dirty files: " + ", ".join(gs["dirty"]))
        b = c.fields.get("branch")
        if b:
            gl.append(f"card branch: {b} ({'exists' if gitinfo.ref_exists(st.cwd, b) else 'MISSING'})")
    else:
        gl.append("not in a git work tree")
    s, e = g.ranges[c.id]
    card = c.render()
    text = (f"# {st.rel(key)}:{s}-{e} · rev {c.rev}\n{card}"
            + ("## Ancestors\n" + "\n".join(anc) + "\n" if anc else "")
            + ("## Recent events\n" + "\n".join(evlines) + "\n" if evlines else "")
            + "## Git\n" + "\n".join(gl) + "\n")
    emit(args, {"id": c.id, "rev": c.rev, "text": text, "card": card, "ancestors": anc, "events": evlines,
                "git": gs, "tokens": tokens(text)}, text)


def _filter_rows(st, args):
    rows = st.all_rows()
    out = []
    mine = me(st)
    for cid, r in rows.items():
        if args.state and r["state"] != args.state:
            continue
        if not args.state and not args.all and r["state"] not in LIVE_STATES:
            continue
        if args.group and r["group"] != st.norm_group(args.group):
            continue
        if args.kind and r["kind"] != args.kind:
            continue
        if args.mine and r["claim"] != mine:
            continue
        out.append(r)
    out.sort(key=lambda r: (r["group"], r["rank"], r["id"]))
    return out


def _item(r):
    return {"id": r["id"], "state": r["state"], "kind": r["kind"], "title": r["title"],
            "group": short_group(r["group"]), "claim": r["claim"], "rank": r["rank"], "parent": r["parent"]}


def cmd_ls(args):
    st = Store.discover()
    rows = _filter_rows(st, args)
    allrows = st.all_rows() if any(r.get("blocked-by") for r in rows) else None
    emit(args, {"items": [_item(r) for r in rows]},
         "\n".join(f"{row_l0(r, allrows)}{SEP}{short_group(r['group'])}" for r in rows) or "(nothing)")


def cmd_now(args):
    st = Store.discover()
    try:  # items stuck [blocked] by an older version resurface here
        unblock_ready(st)
    except (WkError, OSError):
        pass
    t = now()
    rows = st.all_rows()
    live = {k: r for k, r in rows.items() if r["state"] in LIVE_STATES and r["state"] not in POOL_STATES}
    pool = [r for r in rows.values() if r["state"] in POOL_STATES]  # options and shelved: not live work
    stale = checks.stale(st, rows, t)
    stale_ids = {p["id"] for p in stale}
    claimed = [r for r in live.values() if r["claim"] and r["id"] not in stale_ids]
    review = [r for r in live.values() if r["state"] in ("review", "pending-merge") and not r["claim"]]
    due = [r for r in live.values() if r["state"] in ("parked", "blocked") and r["resurface"]
           and trigger_due(rows, r["resurface"], t, r)]
    opn = sorted((r for r in live.values() if r["state"] == "open"), key=lambda r: (r["group"], r["rank"]))
    wl = st.root / WORKLIST
    worklist_lines = len(wl.read_text(encoding="utf-8").split("\n")) if wl.exists() else 0
    warnings = []
    if worklist_lines > st.cfg["budgets"]["worklist_lines"]:
        warnings.append(f"WORKLIST.md has {worklist_lines} lines (budget {st.cfg['budgets']['worklist_lines']}): "
                        "finish or park work before starting more")
        parked = sorted((r for r in live.values() if r["state"] == "parked"), key=lambda r: r["updated"])
        due = due + [r for r in parked if r not in due][:5]
    counts = {s: sum(1 for r in live.values() if r["state"] == s) for s in LIVE_STATES if s not in POOL_STATES}
    counts["live"] = len(live)
    counts["pool"] = len(pool)
    counts["worklist_lines"] = worklist_lines
    out = [f"# NOW · {st.cfg['project']['name']} · {iso(t)}"] + [f"! {w}" for w in warnings]

    def block(title, items, extra=None):
        if items:
            out.append(f"## {title}")
            for r in items[:10]:
                out.append(row_l0(r) + (extra(r) if extra else ""))
    if stale:
        out.append("## Stale (fix first)")
        for p in stale[:10]:
            out.append(f"- {p['id']}: {p['msg']}\n    fix: {p['fix']}")
    block("Claimed", claimed)
    block("Review / pending merge", review)
    block("Resurfacing", due)
    block("Open (top 10 by rank)", opn)
    extra_json = {}
    for mod in commands.modules():  # feature sections: (title, json key, [row dicts], [text lines])
        for title, jkey, items, lines in (mod.now_sections(st, rows, t) if hasattr(mod, "now_sections") else []):
            extra_json[jkey] = items
            if lines:
                out.append(f"## {title}")
                out.extend(lines[:10])
    out.append(" · ".join(f"{k} {v}" for k, v in counts.items() if v))
    emit(args, {"stale": stale, "claimed": [_item(r) for r in claimed], "review": [_item(r) for r in review],
                "due": [_item(r) for r in due], "open": [_item(r) for r in opn[:10]], "warnings": warnings,
                "counts": counts, **extra_json}, "\n".join(out[:60]))


def _claim_place(st, args):
    """(worktree, branch) a claim binds to: the git worktree of --worktree <path> or of the cwd."""
    where = st.cwd
    if args.worktree:
        where = os.path.abspath(os.path.expanduser(args.worktree))
        if not os.path.isdir(where) or not gitinfo.toplevel(where):
            raise WkError(f"--worktree {args.worktree} is not a git worktree", code=USAGE,
                          fix="git worktree list   (then: wk claim <id> --worktree <one of its paths>)")
    wt = gitinfo.toplevel(where) or ""
    br = gitinfo.branch(where)
    br = br if br and gitinfo.ref_exists(where, br) else ""  # an unborn branch (no commit yet) is not recorded
    return wt, br


def _unbound(st, args, kind):
    """A claim without a git worktree (FORMAT 15.16): --no-worktree, [claims] bind_worktree = false, or a kind in
    [claims] unbound_kinds. Returns (unbound, override): override = --no-worktree against a bound default."""
    c = st.cfg["claims"]
    default = not c.get("bind_worktree", True) or kind in (c.get("unbound_kinds") or [])
    if args.no_worktree and args.worktree:
        raise WkError("--no-worktree and --worktree exclude each other", code=USAGE, fix="wk claim <id> --no-worktree --why \"<why>\"")
    return (default or args.no_worktree), (args.no_worktree and not default)


def _role_change(st, cur, who):
    """The same writer moving from the default identity (no WK_AGENT: the OS user) to a named role is not a
    takeover (FORMAT 15.16): the claim keeps its owner, only its name changes."""
    a, _, w = (cur or "").partition("@")
    return bool(cur) and cur != who and w == st.writer and a == clean(getpass.getuser())


def cmd_claim(args):
    st = Store.discover()
    agent = clean(args.as_ or st.agent)
    who = f"{agent}@{st.writer}"
    rows = {}
    wt, br = _claim_place(st, args)
    lease = parse_duration(args.lease) if args.lease else dt.timedelta(hours=st.cfg["claims"]["lease_hours"])
    out = {}

    def fn(tx, card):
        refuse_record(card, "claimed")
        if not card.live:
            raise WkError(f"{card.id} is closed ({card.state})", code=REFUSED,
                          fix=f"wk new \"<follow-up>\" --link {card.id}")
        f = card.fields
        if card.state in ("option", "shelved"):
            raise WkError(f"{card.id} is in the pool ({card.state}), not committed to work", code=REFUSED,
                          fix=f"wk commit {card.id}   (then claim it)")
        cur = f.get("claim")
        log = "claimed"
        unbound, override = _unbound(st, args, f.get("kind", ""))
        if override and not args.why:
            raise WkError(f"{card.id}: a claim without a git worktree needs a reason here ([claims] bind_worktree is on)",
                          code=REFUSED, fix=f"wk claim {card.id} --no-worktree --why \"<why: e.g. shared checkout, remote run>\"")
        role = _role_change(st, cur, who)
        lane = clean(args.lane or f.get("lane") or os.environ.get("WK_LANE") or agent)
        blockers = [b for b in f.get("blocked-by", "").replace(",", " ").split()
                    if rows.get(b, {}).get("state") in LIVE_STATES]
        if blockers:
            raise WkError(f"{card.id} is blocked by {', '.join(blockers)}", code=REFUSED,
                          fix=f"finish {blockers[0]} first (wk show {blockers[0]}), or pick another item: wk list")
        others = [r for r in rows.values() if r["id"] != card.id and r["state"] == "active" and r["claim"]]
        busy = [r for r in others if r["lane"] == lane]
        if cur != who and not role and len(busy) >= st.lane_limit(lane):
            fix = f"wk park {busy[0]['id']} --reason \"<why>\" --resume \"<next step>\" --until <trigger>   (then claim)"
            if not (args.as_ or args.lane or os.environ.get("WK_AGENT") or os.environ.get("WK_LANE")):
                fix = (f"if you are another agent (e.g. a subagent), name yourself: WK_AGENT=<name> wk claim {card.id}"
                       f"   or: wk claim {card.id} --lane <lane>   (lane {lane} is the default of every agent "
                       f"without WK_AGENT); else: {fix}")
            raise WkError(f"lane {lane} is at its WIP limit ({len(busy)}/{st.lane_limit(lane)}: "
                          f"{', '.join(r['id'] for r in busy)})", code=REFUSED, fix=fix)
        same = [] if unbound else [r for r in others if wt and r["worktree"] == wt and (r["branch"] or "") == (br or "")]
        if same and cur != who and not role:
            home = f.get("worktree")
            if home and home != wt and os.path.isdir(home):  # the item already has its own worktree (F-7)
                fix = f"cd {home} && wk claim {card.id}   or, for another agent: wk claim {card.id} --worktree {home}"
            else:
                fix = (f"wk park {same[0]['id']} ... first, or claim it for another git worktree: "
                       f"wk claim {card.id} --worktree <path>   (new one: git worktree add ../<dir> -b <branch>), "
                       f"or without a worktree: wk claim {card.id} --no-worktree --why \"<why>\"")
            raise WkError(f"git worktree {wt} ({br or '-'}) already has active item {same[0]['id']} "
                          "(one active item = one worktree = one branch = one owner)", code=CONFLICT, fix=fix)
        if role:
            log = f"role change: {cur} -> {who}"
        elif cur and cur != who:
            try:
                expired = parse_ts(f.get("lease", "")) <= tx.t
            except ValueError:
                expired = True
            if not args.takeover:
                if expired:
                    raise WkError(f"{card.id}: the lease of {cur} ended at {f.get('lease')}", code=CONFLICT,
                                  fix=f"wk claim {card.id} --takeover --why \"<reason>\"")
                raise WkError(f"{card.id} is claimed by {cur} (lease until {f.get('lease')})", code=CONFLICT,
                              fix=f"wait for the lease to end or ask {cur}; then: wk claim {card.id} --takeover --why \"<reason>\"")
            if not expired and not args.force:
                raise WkError(f"{card.id}: the lease of {cur} runs until {f.get('lease')}", code=CONFLICT,
                              fix=f"wk claim {card.id} --takeover --force --why \"<reason>\"   (only if {cur} is gone)")
            if not args.why:
                raise WkError("a takeover needs a reason", code=REFUSED,
                              fix=f"wk claim {card.id} --takeover --why \"<reason>\"")
            a, _, w = cur.partition("@")
            out["displaced"] = {"agent": a, "writer": w, "since": f.get("since"), "lease": f.get("lease")}
            log = f"takeover from {cur}: {args.why}"
        f["claim"] = who
        f["lane"] = lane
        if cur != who and not role:
            f["since"] = iso(tx.t)
        f["active"] = iso(tx.t)
        f["lease"] = iso(tx.t + lease)
        if unbound:  # bound to no git worktree; where it was claimed is in the log line only
            if f.get("worktree") or f.get("branch"):
                f["prev-worktree"] = f"{f.get('worktree') or '-'} @ {f.get('branch') or '-'}"
            f.pop("worktree", None)
            f.pop("branch", None)
            log += f" (no worktree; in {socket.gethostname()}:{st.cwd})" + (f": {args.why}" if override else "")
        else:
            if wt:
                f["worktree"] = wt
            if br:
                f["branch"] = br
        if card.state in ("open", "parked", "blocked", "review"):
            f["state"] = "active"
        for k in ("resurface", "reason", "waits-on"):
            f.pop(k, None)
        ev = {"why": args.why} if args.why else {}
        if role:
            ev["role-from"] = cur
        return tx.put(card, op="takeover" if out.get("displaced") else "claim", log=log, event=ev or None)
    with st.lane_lock():  # FORMAT 15.12: recount WIP from fresh rows while holding it
        rows.update(st.all_rows())
        c = card_write(st, args.id, "claim", fn)
    data = {"id": c.id, "claim": c.fields["claim"], "lease": c.fields["lease"], "rev": c.rev,
            "resume": c.sections.get("Resume", ""), **out}
    text = f"{c.id} claimed by {c.fields['claim']} until {c.fields['lease']}"
    if out.get("displaced"):
        text += f" (took over from {out['displaced']['agent']})"
    if not c.fields.get("worktree"):
        text += " (no worktree)"
    if data["resume"]:
        text += "\nResume:\n" + data["resume"]
    emit(args, data, text)


def cmd_release(args):
    """Drop a claim (FORMAT 15.16): active -> open, claim/lease gone, Resume and lane kept; the worktree binding
    moves to prev-worktree. Another agent's running lease needs --force. Journalled with the reason."""
    st = Store.discover()

    def fn(tx, card):
        check_rev(card, args.if_rev)
        refuse_record(card, "released")
        f = card.fields
        cur = f.get("claim")
        if not cur:
            raise WkError(f"{card.id} is not claimed", code=REFUSED, fix=f"wk show {card.id}")
        if cur != me(st) and not _role_change(st, cur, me(st)):
            try:
                running = parse_ts(f.get("lease", "")) > tx.t
            except ValueError:
                running = False
            if running and not args.force:
                raise WkError(f"{card.id} is claimed by {cur} (lease until {f.get('lease')})", code=CONFLICT,
                              fix=f"ask {cur}, or: wk release {card.id} --force --why \"{args.why}\"")
        if f.get("worktree") or f.get("branch"):
            f["prev-worktree"] = f"{f.get('worktree') or '-'} @ {f.get('branch') or '-'}"
        for k in ("claim", "since", "lease", "active", "worktree", "branch"):
            f.pop(k, None)
        if card.state == "active":
            f["state"] = "open"
        return tx.put(card, op="release", log=f"released ({cur}): {args.why}", event={"why": args.why, "from": cur})
    c = card_write(st, args.id, "release", fn)
    emit(args, {"id": c.id, "state": c.state, "lane": c.fields.get("lane", ""), "rev": c.rev},
         f"{c.id} released · {c.state}" + (f" · lane {c.fields['lane']}" if c.fields.get("lane") else ""))


def _shelve(st, tx, card, args):
    """wk park on a pool item: option -> shelved (FORMAT 15.1); no Resume, needs a trigger and Caveats."""
    f = card.fields
    if not args.until:
        raise WkError(f"{card.id}: shelving needs a resurface trigger", code=REFUSED,
                      fix=f"wk park {card.id} --until {TRIGGER_HELP} --caveats \"<what to know before resuming it>\"")
    have = card.get_section("Caveats").strip()
    if not args.caveats and not have:
        raise WkError(f"{card.id}: shelving needs Caveats (none written yet)", code=REFUSED,
                      fix=f"wk park {card.id} --until {args.until} --caveats \"<what to know before resuming it>\"")
    if args.caveats:
        card.set_section("Caveats", (have + "\n" if have else "") + args.caveats.strip())
    f["resurface"] = parse_trigger(st, card.id, args.until)
    f["state"] = "shelved"
    f["parked"] = iso(tx.t)
    if args.reason:
        f["reason"] = one_line(args.reason, 120)
    why = args.reason or args.why
    return tx.put(card, op="park", log=f"shelved until {f['resurface']}" + (f"; {why}" if why else ""),
                  event={"why": why} if why else None)


def cmd_park(args):
    st = Store.discover()

    def fn(tx, card):
        check_rev(card, args.if_rev)
        refuse_record(card, "parked")
        if not card.live:
            raise WkError(f"{card.id} is closed ({card.state})", code=REFUSED, fix=f"wk show {card.id}")
        f = card.fields
        if card.state in ("option", "shelved"):
            return _shelve(st, tx, card, args)
        fix = f"wk park {card.id} --resume \"<where it stopped; the next step>\" --until {TRIGGER_HELP}"
        if args.resume:
            card.sections["Resume"] = args.resume.strip()
            f["resumed"] = iso(tx.t)
        else:
            fresh = card.sections.get("Resume", "").strip() and (
                not f.get("since") or (f.get("resumed") or "") >= f.get("since"))
            if not fresh:
                need = "a Resume written since the claim" if f.get("since") else "a Resume"
                raise WkError(f"{card.id}: parking needs {need}", code=REFUSED, fix=fix)
        if args.blocked_by:
            for b in args.blocked_by:
                st.group_of(b)
            f["blocked-by"] = ",".join(args.blocked_by)
        if not args.until and not args.blocked_by:
            raise WkError(f"{card.id}: parking needs a resurface trigger", code=REFUSED, fix=fix)
        if args.until:
            f["resurface"] = parse_trigger(st, card.id, args.until)
        else:
            f["resurface"] = "after:" + args.blocked_by[0]
        if args.reason:
            f["reason"] = one_line(args.reason, 120)
        f["state"] = "blocked" if (args.blocked or args.blocked_by) else "parked"
        f["parked"] = iso(tx.t)
        for k in ("claim", "since", "lease", "active"):
            f.pop(k, None)
        why = args.reason or args.why
        return tx.put(card, op="park", log=f"{f['state']} until {f['resurface']}" + (f"; {why}" if why else ""))
    c = card_write(st, args.id, "park", fn)
    emit(args, {"id": c.id, "state": c.state, "resurface": c.fields["resurface"], "rev": c.rev},
         f"{c.id} {c.state} until {c.fields['resurface']}")


def _integration_refs(st, target):
    """Refs that count as `target`: origin/<target> after a bounded fetch (the local branch of a long-lived
    checkout is stale); offline: the local branch too, with one warning."""
    g = st.cfg["git"]
    refs, warn = gitinfo.integration_refs(st.cwd, target, g.get("remote"), int(g.get("fetch_timeout", 15)))
    if warn:
        sys.stderr.write(f"warning: {warn}\n")
    return refs


def cmd_close(args):
    st = Store.discover()
    st.group_of(args.id)  # an unknown id is "not found" before any other check
    if args.reason not in CLOSED_STATES:
        raise WkError(f"unknown close reason '{args.reason}'", code=REFUSED,
                      fix=f"wk close {args.id} --reason {'|'.join(CLOSED_STATES)}")
    proofs = [parse_proof(st, args.id, p) for p in args.proof or []]
    if args.reason == "done" and not proofs:
        raise WkError(f"{args.id}: closing as done needs a proof", code=REFUSED,
                      fix=f"wk close {args.id} --reason done --proof {PROOF_TYPES}")
    if args.reason in ("duplicate", "superseded"):
        if not args.by:
            raise WkError(f"--reason {args.reason} needs --by <id>", code=REFUSED,
                          fix=f"wk close {args.id} --reason {args.reason} --by <id>")
        st.group_of(args.by)
    if args.reason == "dropped" and not args.why:
        raise WkError("--reason dropped needs --why", code=REFUSED, fix=f"wk close {args.id} --reason dropped --why \"<why>\"")

    def fn(tx, card):
        check_rev(card, args.if_rev)
        refuse_record(card, "closed")
        if not card.live:
            raise WkError(f"{card.id} is already closed ({card.state})", code=REFUSED, fix=f"wk show {card.id}")
        open_when = [n + 1 for n, w in enumerate(card.when) if not w[0]]
        if args.reason == "done" and open_when:
            raise WkError(f"{card.id}: close-when criteria {open_when} have no proof", code=REFUSED,
                          fix=f"wk prove {card.id} {open_when[0]} <{PROOF_TYPES}>")
        f = card.fields
        override = None
        if args.reason == "done" and card.state in ("review", "pending-merge"):
            target = st.cfg["git"].get("integration_target", "main")
            shas = [p.split(":", 1)[1].split()[0] for p in proofs if p.startswith("commit:")]
            refs = (getattr(args, 'refs', None) or _integration_refs(st, target)) if shas else [target]
            if not any(gitinfo.merged_into(st.cwd, h, refs) for h in shas):
                if not (getattr(args, "unmerged", False) and args.why):
                    raise WkError(f"{card.id} is in the integration queue and no proof commit is merged into {target}",
                                  code=REFUSED, fix=f"wk merged {card.id}   (after the merge)   or, deliberately: "
                                  f"wk close {card.id} --reason done --proof ... --unmerged --why \"<why>\"")
                override = "unmerged"
        was = card.state
        f["state"] = args.reason
        f["closed"] = iso(tx.t)
        if proofs:
            f["proof"] = "; ".join(proofs)
        if args.by:
            f["by"] = args.by
        if args.learned:
            f["learned"] = one_line(args.learned, 200)
        for k in ("claim", "since", "lease", "resurface", "active", "reason", "waits-on"):
            f.pop(k, None)
        ev = {"why": args.why} if args.why else {}
        if override:
            ev["override"] = override
        return close_put(tx, card, was, log=f"{args.reason}" + (" (UNMERGED override)" if override else "")
                         + (f": {args.why}" if args.why else ""), event=ev or None)
    c = card_write(st, args.id, "close", fn)
    try:
        unblocked = unblock_ready(st)
    except WkError:  # the close is done; `wk now` or `wk fsck --repair` will resurface them
        unblocked = []
    emit(args, {"id": c.id, "state": c.state, "proof": c.fields.get("proof", ""), "rev": c.rev, "unblocked": unblocked},
         f"{c.id} closed: {c.state}" + (f" · proof {c.fields['proof']}" if c.fields.get("proof") else "")
         + (f"\nunblocked: {' '.join(unblocked)}" if unblocked else ""))


def cmd_prove(args):
    st = Store.discover()
    proof = parse_proof(st, args.id, args.proof)

    def fn(tx, card):
        if not 1 <= args.n <= len(card.when):
            raise WkError(f"{card.id} has {len(card.when)} close-when criteria", code=USAGE,
                          fix=f"wk show {card.id} -l 2")
        card.when[args.n - 1] = [True, card.when[args.n - 1][1], proof]
        return tx.put(card, op="prove", log=f"criterion {args.n} proven by {proof}")
    c = card_write(st, args.id, "prove", fn)
    emit(args, {"id": c.id, "n": args.n, "proof": proof, "rev": c.rev}, f"{c.id}: criterion {args.n} proven ({proof})")


def cmd_note(args):
    st = Store.discover()
    if not (args.text or args.when or args.link):
        raise WkError("nothing to note", code=USAGE, fix=f"wk note {args.id} \"<text>\"")
    if args.section and not args.text:
        raise WkError("--section needs the text", code=USAGE, fix=f"wk note {args.id} --section {args.section} \"<text>\"")
    if args.replace and not args.section:
        raise WkError("--replace needs --section", code=USAGE, fix=f"wk note {args.id} --section <Name> --replace \"<text>\"")

    def fn(tx, card):
        check_rev(card, args.if_rev)
        if args.section:
            allowed = config.section_names(st.cfg, card.fields.get("kind", "work"))
            if args.section not in allowed + ["Summary", "Resume", "Links"]:
                raise WkError(f"{card.id}: section '{args.section}' is not allowed for kind {card.fields.get('kind', 'work')}",
                              code=REFUSED, fix=f"use --section with one of: {', '.join(allowed + ['Summary', 'Resume', 'Links'])}")
            cur = card.get_section(args.section)
            text = clean(args.text)
            card.set_section(args.section, text if args.replace or not cur else cur + "\n" + text)
            return tx.put(card, op="note", log=f"{args.section}: {one_line(text, 60)}")
        for w in args.when or []:
            card.when.append([False, clean(w), ""])
        if args.link:
            cur = card.sections.get("Links", "")
            card.sections["Links"] = (cur + "\n" if cur else "") + "\n".join(f"- {clean(x)}" for x in args.link)
        return tx.put(card, op="note", log=args.text or ("criterion added" if args.when else "link added"))
    c = card_write(st, args.id, "note", fn)
    emit(args, {"id": c.id, "rev": c.rev}, f"{c.id}: noted (rev {c.rev})")


def _move(st, cids, dst, op, allow_new=False):
    dkey = st.norm_group(dst)
    st.check_new_group(dkey, allow_new)
    moved = []
    for cid in cids:
        for _ in range(3):
            src = st.group_of(cid)
            if src == dkey:
                break
            with st.write([src, dkey], op) as tx:
                if tx.key_of(cid) != src:
                    continue
                card = tx.card(cid)
                card.fields["rank"] = st.next_rank(tx.groups[dkey])
                tx.put(card, op=op, group=dkey, log=f"moved from {short_group(src)} to {short_group(dkey)}")
                moved.append(cid)
                break
    return dkey, moved


def cmd_mv(args):
    st = Store.discover()
    dkey, moved = _move(st, [args.id], args.group, "mv", args.new_group)
    emit(args, {"id": args.id, "group": short_group(dkey), "moved": moved}, f"{args.id} -> {short_group(dkey)}")


def cmd_split(args):
    st = Store.discover()
    skey = st.norm_group(args.src)
    g = st.read_group(skey)
    if args.ids:
        cids = args.ids
        missing = [c for c in cids if not g.get(c)]
        if missing:
            raise WkError(f"not in {short_group(skey)}: {', '.join(missing)}", code=NOT_FOUND, fix=f"wk ls --group {args.src}")
    else:
        children = {c.fields.get("parent"): [] for c in g.cards}
        for c in g.cards:
            children.setdefault(c.fields.get("parent"), []).append(c.id)
        cids, todo = [], [args.parent]
        while todo:
            for k in children.get(todo.pop(), []):
                if k not in cids:
                    cids.append(k)
                    todo.append(k)
        if not cids:
            raise WkError(f"no children of {args.parent} in {short_group(skey)}", code=NOT_FOUND,
                          fix=f"wk ls --group {args.src}")
    dkey, moved = _move(st, cids, args.dst, "split", args.new_group)
    emit(args, {"group": short_group(dkey), "moved": moved}, f"moved {len(moved)} card(s) to {short_group(dkey)}")


def cmd_find(args):
    st = Store.discover()
    q = args.text
    rx = re.compile(q if args.regex else re.escape(q), re.I)
    hits, seen = [], set()
    for key in st.group_keys():
        try:
            text = st.group_path(key).read_text(encoding="utf-8")
        except FileNotFoundError:
            continue
        if not rx.search(text):
            continue
        g = st.read_group(key)
        lines = text.split("\n")
        for c in g.cards:
            if c.id in seen or (args.live and not c.live):
                continue
            s, e = g.ranges[c.id]
            for n in range(s - 1, e):
                if rx.search(lines[n]):
                    seen.add(c.id)
                    hits.append({"id": c.id, "state": c.state, "title": c.title, "group": short_group(key),
                                 "file": st.rel(key), "range": [s, e], "line": n + 1,
                                 "match": one_line(lines[n], 160), "l0": c.l0()})
                    break
    hits.sort(key=lambda h: (h["id"] != q, h["title"].lower().find(q.lower()) < 0))
    hits = hits[: args.limit]
    emit(args, {"hits": hits},
         "\n".join(f"{h['l0']}\n    {h['file']}:{h['range'][0]}-{h['range'][1]} · {h['match']}" for h in hits)
         or "(no match)")


def cmd_check(args):
    st = Store.discover()
    problems = checks.check(st, now(), args.hours)
    if args.mine:
        mine = {i for i, r in st.all_rows().items() if r["claim"] == me(st)}
        problems = [p for p in problems if p.get("id") in mine]
    emit(args, {"problems": problems},
         "\n".join(f"{p['code']}: {p['msg']}\n  fix: {p['fix']}" for p in problems) or "check: ok")
    if args.json:
        pass
    return PROBLEMS if any(p.get("level") != "info" for p in problems) else OK


def cmd_fsck(args):
    st = Store.discover()
    problems, repaired = checks.fsck(st, repair=args.repair)
    text = "\n".join([f"repaired: {r}" for r in repaired] +
                     [f"{p['code']}: {p['msg']}\n  fix: {p['fix']}" for p in problems]) or "fsck: ok"
    emit(args, {"problems": problems, "repaired": repaired}, text)
    return PROBLEMS if problems else OK


def cmd_trailers(args):
    st = Store.discover()
    found = gitinfo.trailers(st.cwd, args.ref, max_count=args.max)
    if found is None:
        raise WkError(f"ref {args.ref} not found", code=NOT_FOUND, fix="git branch -a")
    flat = [{"id": i, "commit": c["commit"], "subject": c["subject"]} for c in found for i in c["ids"]]
    emit(args, {"commits": flat}, "\n".join(f"{x['id']}  {x['commit'][:12]}  {x['subject']}" for x in flat) or "(none)")


def cmd_merged(args):
    """Close a queued item as done once its branch (or --commit) is merged into the integration target."""
    st = Store.discover()
    c, _, _ = st.load_card(args.id)
    target = args.target or st.cfg["git"].get("integration_target", "main")
    ref = args.commit or c.fields.get("branch")
    sha = gitinfo.resolve_commit(st.cwd, ref) if ref else None
    if not sha:
        raise WkError(f"{args.id}: no branch or commit to check", code=REFUSED,
                      fix=f"wk merged {args.id} --commit <sha of the merged work>")
    refs = _integration_refs(st, target)
    if not gitinfo.merged_into(st.cwd, sha, refs):
        raise WkError(f"{args.id}: {ref} ({sha[:12]}) is not merged into {target}", code=REFUSED,
                      fix=f"merge it first (git merge {ref}), or for a squash merge: wk close {args.id} --reason done --proof trailer:{target}")
    ns = argparse.Namespace(id=args.id, reason="done", proof=[f"commit:{sha}"], by=None, why=f"merged into {target}",
                            learned=args.learned, if_rev=None, unmerged=False, json=args.json, refs=refs)
    return cmd_close(ns)


def cmd_alloc(args):
    """Lead: allocate an item to a lane (the lane's agent then claims it)."""
    st = Store.discover()

    def fn(tx, card):
        if not card.live:
            raise WkError(f"{card.id} is closed ({card.state})", code=REFUSED, fix=f"wk show {card.id}")
        card.fields["lane"] = clean(args.lane)
        return tx.put(card, op="alloc", log=f"allocated to lane {args.lane}")
    with st.lane_lock():
        c = card_write(st, args.id, "alloc", fn)
    emit(args, {"id": c.id, "lane": c.fields["lane"], "rev": c.rev}, f"{c.id} -> lane {c.fields['lane']}")


def cmd_reassign(args):
    """Lead: move an item to another lane and release its claim; an explicit, journalled event."""
    st = Store.discover()

    def fn(tx, card):
        f = card.fields
        prev = f.get("claim", "")
        if f.get("state") == "active":
            if args.resume:
                card.sections["Resume"] = args.resume.strip()
                f["resumed"] = iso(tx.t)
            elif not (card.sections.get("Resume", "").strip() and (f.get("resumed") or "") >= (f.get("since") or "")):
                raise WkError(f"{card.id} is active: reassigning it needs a Resume written since the claim",
                              code=REFUSED, fix=f"wk reassign {card.id} --lane {args.lane} --why \"{args.why}\" "
                              "--resume \"<where it stands; the next step>\"")
            if f.get("worktree") or f.get("branch"):
                f["prev-worktree"] = f"{f.get('worktree') or '-'} @ {f.get('branch') or '-'}"
            f.pop("worktree", None)
            f["state"] = "open"
        f["lane"] = clean(args.lane)
        for k in ("claim", "since", "lease", "active"):
            f.pop(k, None)
        return tx.put(card, op="reassign", log=f"reassigned to lane {args.lane}" + (f" from {prev}" if prev else "")
                      + f": {args.why}", event={"why": args.why, "displaced": prev})
    with st.lane_lock():
        c = card_write(st, args.id, "reassign", fn)
    emit(args, {"id": c.id, "lane": c.fields["lane"], "rev": c.rev}, f"{c.id} reassigned to lane {c.fields['lane']}")


def cmd_block(args):
    st = Store.discover()
    for b in args.by:
        st.group_of(b)

    def fn(tx, card):
        f = card.fields
        if not card.live:
            raise WkError(f"{card.id} is closed ({card.state})", code=REFUSED, fix=f"wk show {card.id}")
        if f.get("claim"):
            raise WkError(f"{card.id} is claimed: park it with a Resume instead", code=REFUSED,
                          fix=f"wk park {card.id} --blocked-by {' '.join(args.by)} --resume \"<next step>\"")
        f["state"] = "blocked"
        f["blocked-by"] = ",".join(args.by)
        f["resurface"] = "after:" + args.by[0]
        if args.reason:
            f["reason"] = one_line(args.reason, 120)
        return tx.put(card, op="block", log=f"blocked by {', '.join(args.by)}" + (f": {args.reason}" if args.reason else ""))
    c = card_write(st, args.id, "block", fn)
    emit(args, {"id": c.id, "state": c.state, "blocked-by": c.fields["blocked-by"], "rev": c.rev},
         f"{c.id} blocked by {c.fields['blocked-by']}")


def cmd_order(args):
    """Move an item in the queue: up, down, top, bottom, or --before/--after another item."""
    if not (args.where or args.before or args.after):
        raise WkError("where to?", code=USAGE, fix=f"wk order {args.id} up|down|top|bottom   (or --before/--after <id>)")
    st = Store.discover()
    rows = st.all_rows()
    if args.id not in rows:
        st.group_of(args.id)
    queue = sorted((r for r in rows.values() if r["state"] == "open"), key=rank_key)
    ids_ = [r["id"] for r in queue]
    if rows[args.id]["state"] == RECORD_STATE:
        raise WkError(f"{args.id} is an evidence record: it cannot be ordered", code=REFUSED,
                      fix=f"wk show {args.id}")
    if args.id not in ids_:
        raise WkError(f"{args.id} is not in the queue (state {rows[args.id]['state']})", code=REFUSED,
                      fix="wk list   (only open items are queued)")
    rest = [r for r in queue if r["id"] != args.id]
    pos = ids_.index(args.id)
    if args.where == "top":
        i = 0
    elif args.where == "bottom":
        i = len(rest)
    elif args.where == "up":
        i = max(pos - 1, 0)
    elif args.where == "down":
        i = min(pos + 1, len(rest))
    else:
        other = args.before or args.after
        if other not in [r["id"] for r in rest]:
            raise WkError(f"{other} is not in the queue", code=NOT_FOUND, fix="wk list")
        i = [r["id"] for r in rest].index(other) + (1 if args.after else 0)
    lo = rank_key(rest[i - 1]) if i > 0 else None
    hi = rank_key(rest[i]) if i < len(rest) else None
    if lo is None and hi is None:
        new = rank_key(rows[args.id])
    elif lo is None:
        new = hi - 1024 if hi >= 2048 else hi / 2
    elif hi is None:
        new = lo + 1024
    else:
        new = (lo + hi) / 2
    key = fmt_rank(new)

    def fn(tx, card):
        old = card.fields.get("rank", "")
        card.fields["rank"] = key
        return tx.put(card, op="order", log=f"queue position {pos + 1} -> {i + 1}: {args.why}",
                      event={"from_rank": old, "why": args.why})
    c = card_write(st, args.id, "order", fn)
    emit(args, {"id": c.id, "rank": key, "position": i + 1}, f"{c.id} now at queue position {i + 1}")


def cmd_submit(args):
    """Put a finished branch into the integration queue (releases the lane's WIP slot)."""
    st = Store.discover()

    def fn(tx, card):
        if not card.live:
            raise WkError(f"{card.id} is closed ({card.state})", code=REFUSED, fix=f"wk show {card.id}")
        f = card.fields
        if not f.get("branch"):
            b = gitinfo.branch(st.cwd)
            if not b:
                raise WkError(f"{card.id} has no branch", code=REFUSED, fix=f"run it from the item's git worktree")
            f["branch"] = b
        f["state"] = "review" if args.waits_on == "review" else "pending-merge"
        if args.waits_on and args.waits_on != "none":
            f["waits-on"] = args.waits_on
        else:
            f.pop("waits-on", None)
        for k in ("claim", "since", "lease", "active"):
            f.pop(k, None)
        return tx.put(card, op="submit", log=f"submitted {f['branch']}" + (f", waits on {args.waits_on}" if args.waits_on else ""))
    c = card_write(st, args.id, "submit", fn)
    emit(args, {"id": c.id, "state": c.state, "branch": c.fields.get("branch"), "waits-on": c.fields.get("waits-on", "")},
         f"{c.id} in the integration queue ({c.fields.get('branch')})")


def cmd_list(args):
    """The worklist (default view): ACTIVE by lane, QUEUE, BLOCKED / PARKED, INTEGRATION QUEUE."""
    st = Store.discover()
    rows = st.all_rows()
    from .commands.context import relink  # card links resolve from the caller's cwd
    text = relink(st.render_works(rows, lane=args.lane), st.root, os.getcwd())
    live = [r for r in rows.values() if r["state"] in LIVE_STATES and (not args.lane or r["lane"] == args.lane)]
    data = {
        "active": [_item(r) for r in sorted(live, key=rank_key) if r["state"] == "active"],
        "queue": [_item(r) for r in sorted(live, key=rank_key) if r["state"] == "open"],
        "parked": [_item(r) for r in sorted(live, key=rank_key) if r["state"] in ("parked", "blocked")],
        "integration": [_item(r) for r in sorted(live, key=rank_key) if r["state"] in ("review", "pending-merge")],
    }
    emit(args, data, text)


def cmd_lanes(args):
    st = Store.discover()
    rows = st.all_rows()
    lanes = {}
    for r in rows.values():
        if r["state"] in LIVE_STATES and r["lane"]:
            d = lanes.setdefault(r["lane"], {"lane": r["lane"], "active": [], "allocated": []})
            (d["active"] if r["state"] == "active" else d["allocated"]).append(r["id"])
    for d in lanes.values():
        d["limit"] = st.lane_limit(d["lane"])
        d["full"] = len(d["active"]) >= d["limit"]
    out = sorted(lanes.values(), key=lambda d: d["lane"])
    emit(args, {"lanes": out}, "\n".join(
        f"{d['lane']}: {len(d['active'])}/{d['limit']}{' FULL' if d['full'] else ''} · active {' '.join(d['active']) or '-'}"
        f" · allocated {' '.join(d['allocated']) or '-'}" for d in out) or "(no lanes)")


def cmd_queue(args):
    st = Store.discover()
    rows = [r for r in st.all_rows().values() if r["state"] in ("review", "pending-merge")]
    rows.sort(key=rank_key)
    base = st.cfg["git"].get("integration_target", "main")
    items = []
    for n, r in enumerate(rows, 1):
        why = ([f"waits on {r['waits-on']}"] if r["waits-on"] else []) + \
            (gitinfo.upstream_status(st.cwd, r["branch"], base) if r["branch"] else ["no branch"])
        items.append({"order": n, "branch": r["branch"], "id": r["id"], "title": r["title"], "ready": not why,
                      "why": why, "waits-on": r["waits-on"]})
    emit(args, {"items": items, "target": base}, "\n".join(
        f"{x['order']}. {x['branch'] or '-'} · {x['id']} · {x['title']} · "
        + ("ready" if x["ready"] else "not ready: " + ", ".join(x["why"])) for x in items)
        or "(integration queue empty)")


# --- parser -------------------------------------------------------------------------------
def build_parser():
    p = argparse.ArgumentParser(prog="wk", description="Plain-text work tracking for parallel agent sessions.")
    p.add_argument("--version", action="version", version=f"wk {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True, metavar="<command>")

    def add(name, fn, help_):
        sp = sub.add_parser(name, help=help_, description=help_)
        sp.set_defaults(fn=fn)
        return sp

    sp = add("init", cmd_init, "create a .works store here")
    sp.add_argument("--prefix")
    sp.add_argument("--name")
    sp.add_argument("--embedded", action="store_true", help="track the store in the code repository")
    sp.add_argument("--profile", choices=["software", "research", "both"], default="both",
                    help="which item kinds to enable (default both)")
    sp.add_argument("--store", metavar="DIR",
                    help="create the store in DIR outside the code repository (no commit there, nothing written there); find it with WK_STORE")
    sp.add_argument("--git", action="store_true", help="with --store: DIR becomes its own small git repository with autocommit")
    sp.add_argument("--agent-files", action="store_true",
                    help="also write the wk block into AGENTS.md (and @AGENTS.md into a missing CLAUDE.md)")

    sp = add("new", cmd_new, "create an item")
    sp.add_argument("title")
    sp.add_argument("--group", "-g")
    sp.add_argument("--kind", "-k", default="work")
    sp.add_argument("--area", "-a")
    sp.add_argument("--parent", "-p")
    sp.add_argument("--summary", "-s")
    sp.add_argument("--when", "-w", action="append", help="a close-when criterion (repeatable)")
    sp.add_argument("--link", action="append")
    sp.add_argument("--class", dest="cls")
    sp.add_argument("--option", action="store_true", help="create it in the pool (state option, not in the queue)")
    sp.add_argument("--register", action="store_true", help="force the register when a kind is both an item and a register")
    sp.add_argument("--blocked-by", nargs="+", help="ids this new item waits for")
    sp.add_argument("--new-group", action="store_true", help="allow creating a group that forks or resembles an existing one")

    sp = add("show", cmd_show, "show a card at a reading tier: -l 0 line, 1 head, 2 full card")
    sp.add_argument("id")
    sp.add_argument("-l", "--level", type=int, choices=[0, 1, 2], default=1)
    sp.add_argument("--full", action="store_true", help="the archived card of a closed item (before its shrink)")

    sp = add("resume", cmd_resume, "the resume read (card, ancestors, events, git state), or --set/--append")
    sp.add_argument("id")
    g = sp.add_mutually_exclusive_group()
    g.add_argument("--set")
    g.add_argument("--append")
    sp.add_argument("--if-rev", type=int)

    for name, fn, help_ in (("ls", cmd_ls, "list items (live by default)"),):
        sp = add(name, fn, help_)
        sp.add_argument("--mine", action="store_true")
        sp.add_argument("--group", "-g")
        sp.add_argument("--state")
        sp.add_argument("--kind", "-k")
        sp.add_argument("--all", action="store_true", help="include closed items")

    add("now", cmd_now, "what needs attention: stale work first, then claims, review, resurfacing, open")

    sp = add("claim", cmd_claim, "claim an item (one claim wins; takeover needs --takeover --why)")
    sp.add_argument("id")
    sp.add_argument("--as", dest="as_")
    sp.add_argument("--lane", help="the lane (default: the allocated lane, WK_LANE, or the agent name)")
    sp.add_argument("--lease")
    sp.add_argument("--takeover", action="store_true")
    sp.add_argument("--force", action="store_true")
    sp.add_argument("--why")
    sp.add_argument("--worktree", help="claim for the git worktree at this path (a coordinator claiming for an agent)")
    sp.add_argument("--no-worktree", action="store_true",
                    help="bind the claim to no git worktree (shared checkout, remote run); needs --why unless "
                         "[claims] bind_worktree = false or the kind is in [claims] unbound_kinds")

    sp = add("release", cmd_release, "drop a claim without parking: the item goes back to open, its Resume is kept")
    sp.add_argument("id")
    sp.add_argument("--why", required=True)
    sp.add_argument("--force", action="store_true", help="release another agent's claim whose lease still runs")
    sp.add_argument("--if-rev", type=int)

    sp = add("park", cmd_park, "park (or block) an item: needs a Resume and a resurface trigger")
    sp.add_argument("id")
    sp.add_argument("--resume")
    sp.add_argument("--until", help=TRIGGER_HELP)
    sp.add_argument("--blocked", action="store_true")
    sp.add_argument("--caveats", help="on an option: what to know before resuming it (shelves it)")
    sp.add_argument("--blocked-by", nargs="+", help="ids this item waits for (implies blocked)")
    sp.add_argument("--reason", help="why it is parked (shown in the worklist)")
    sp.add_argument("--why", help=argparse.SUPPRESS)
    sp.add_argument("--if-rev", type=int)

    sp = add("close", cmd_close, "close an item: done (with proof), dropped, superseded or duplicate")
    sp.add_argument("id")
    sp.add_argument("--reason", "-r", required=True)
    sp.add_argument("--proof", action="append", help=PROOF_TYPES)
    sp.add_argument("--by")
    sp.add_argument("--why")
    sp.add_argument("--learned")
    sp.add_argument("--unmerged", action="store_true", help="close a queued item whose branch is not merged (needs --why)")
    sp.add_argument("--if-rev", type=int)

    sp = add("merged", cmd_merged, "close a queued item as done once its branch is merged into the integration target")
    sp.add_argument("id")
    sp.add_argument("--commit", help="the merged commit (default: the item's branch tip)")
    sp.add_argument("--target", help="default: [git] integration_target, else main")
    sp.add_argument("--learned")

    sp = add("prove", cmd_prove, "mark close-when criterion N as proven")
    sp.add_argument("id")
    sp.add_argument("n", type=int)
    sp.add_argument("proof", help=PROOF_TYPES)

    sp = add("note", cmd_note, "append a log note (or --when criterion, --link)")
    sp.add_argument("id")
    sp.add_argument("text", nargs="?")
    sp.add_argument("--when", "-w", action="append")
    sp.add_argument("--link", action="append")
    sp.add_argument("--section", help="append the text to this kind section (see FORMAT 15.3)")
    sp.add_argument("--replace", action="store_true", help="with --section: replace the section text")
    sp.add_argument("--if-rev", type=int)

    sp = add("mv", cmd_mv, "move an item to another group (its id never changes)")
    sp.add_argument("id")
    sp.add_argument("group")
    sp.add_argument("--new-group", action="store_true", help="allow creating a group that forks or resembles an existing one")

    sp = add("split", cmd_split, "move cards from one group to a new one, by parent or by ids")
    sp.add_argument("src")
    sp.add_argument("dst")
    g = sp.add_mutually_exclusive_group(required=True)
    g.add_argument("--parent")
    g.add_argument("--ids", nargs="+")
    sp.add_argument("--new-group", action="store_true", help="allow creating a group that forks or resembles an existing one")

    sp = add("find", cmd_find, "search cards (ids, titles, text); prints L0 lines with file:range")
    sp.add_argument("text")
    sp.add_argument("--live", action="store_true")
    sp.add_argument("--regex", action="store_true")
    sp.add_argument("--limit", type=int, default=50)

    sp = add("check", cmd_check, "lint: budgets, hand edits, stale work (exit 6 on problems)")
    sp.add_argument("--hours", type=float, help="stale claim threshold (default from config)")
    sp.add_argument("--mine", action="store_true", help="only problems of items I have claimed")

    sp = add("fsck", cmd_fsck, "verify the store; --repair finishes interrupted writes and rebuilds from the journal")
    sp.add_argument("--repair", action="store_true")

    sp = add("list", cmd_list, "the worklist: ACTIVE by lane, QUEUE, BLOCKED / PARKED, INTEGRATION QUEUE")
    sp.add_argument("--lane")

    add("lanes", cmd_lanes, "per-lane load against its WIP limit")
    add("queue", cmd_queue, "the integration queue: finished branches waiting to merge")

    sp = add("alloc", cmd_alloc, "(lead) allocate an item to a lane")
    sp.add_argument("id")
    sp.add_argument("--lane", required=True)

    sp = add("reassign", cmd_reassign, "(lead) move an item to another lane, releasing its claim (journalled)")
    sp.add_argument("id")
    sp.add_argument("--lane", required=True)
    sp.add_argument("--why", required=True)

    sp.add_argument("--resume", help="required for an active item unless its Resume is fresh")

    sp = add("block", cmd_block, "mark an unclaimed item blocked by other items (no Resume needed)")
    sp.add_argument("id")
    sp.add_argument("--by", nargs="+", required=True)
    sp.add_argument("--reason")

    sp = add("order", cmd_order, "move an item in the queue (journalled)")
    sp.add_argument("id")
    sp.add_argument("where", nargs="?", choices=["up", "down", "top", "bottom"])
    sp.add_argument("--before")
    sp.add_argument("--after")
    sp.add_argument("--why", required=True, help="the reason for the move (kept in the journal and the log)")

    sp = add("submit", cmd_submit, "put the item's branch into the integration queue")
    sp.add_argument("id")
    sp.add_argument("--waits-on", choices=["owner-word", "gate", "review", "none"])

    sp = add("trailers", cmd_trailers, "list commits carrying 'Work: <id>' trailers")
    sp.add_argument("ref", nargs="?", default="HEAD")
    sp.add_argument("--max", type=int, default=5000)
    for mod in commands.modules():  # one module per feature area; each adds its own commands
        mod.register(add)
    return p


def _parse(parser, argv):
    """parse_args that also accepts an optional positional after options (`wk note <id> --section S "text"`):
    before Python 3.12 argparse fills such a positional (empty) with the first one and rejects the later word."""
    args, extra = parser.parse_known_args(argv)
    if extra:
        sub = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction)).choices.get(args.cmd)
        for act in (sub._actions if sub else []):
            if (extra and not act.option_strings and act.nargs == "?" and getattr(args, act.dest) == act.default
                    and not extra[0].startswith("-") and (not act.choices or extra[0] in act.choices)):
                setattr(args, act.dest, act.type(extra.pop(0)) if act.type else extra.pop(0))
        if extra:
            parser.error(f"unrecognized arguments: {' '.join(extra)}")
    return args


def _timed(fn, argv):
    """WK_TIMING=1: one stderr line with where the time of this call went (total, lock waits, git, fsync)."""
    import subprocess
    import time
    from . import lock
    spent = {"git": [0.0, 0], "fsync": [0.0, 0], "lock": [0.0, 0]}
    calls = []

    def wrap(f, k):
        def g(*a, **kw):
            t = time.monotonic()
            try:
                return f(*a, **kw)
            finally:
                dt = time.monotonic() - t
                spent[k][0] += dt
                spent[k][1] += 1
                if k == "git":
                    argv = a[0] if a and isinstance(a[0], (list, tuple)) else []
                    calls.append((dt, " ".join(str(x) for x in argv[:3])))
        return g
    saved = (subprocess.run, os.fsync, lock.GroupLock.acquire)
    subprocess.run, os.fsync = wrap(subprocess.run, "git"), wrap(os.fsync, "fsync")
    lock.GroupLock.acquire = wrap(lock.GroupLock.acquire, "lock")
    t0 = time.monotonic()
    try:
        return fn(argv)
    finally:
        subprocess.run, os.fsync, lock.GroupLock.acquire = saved
        sys.stderr.write(f"wk timing: {time.monotonic() - t0:.2f} s total; " + "; ".join(
            f"{k} {v[0]:.2f} s in {v[1]}" for k, v in spent.items()) + "\n")
        if calls:
            sys.stderr.write("wk timing git calls: " + "; ".join(
                f"{c} {dt * 1000:.0f} ms" for dt, c in sorted(calls, reverse=True)) + "\n")


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["_autopush"] and len(argv) == 2:  # the detached background push (autopush.py)
        from . import autopush
        return autopush.work(argv[1])
    if os.environ.get("WK_TIMING") and not os.environ.get("_WK_TIMED"):
        os.environ["_WK_TIMED"] = "1"
        try:
            return _timed(main, argv)
        finally:
            os.environ.pop("_WK_TIMED", None)
    as_json = "--json" in argv
    argv = [a for a in argv if a != "--json"] or ["list"]  # bare `wk` shows the worklist
    if argv[0] == "--agent" and len(argv) > 1 or argv[0].startswith("--agent="):  # wk --agent <name> <cmd>: WK_AGENT
        name = argv[0].split("=", 1)[1] if "=" in argv[0] else argv[1]
        argv = argv[1:] if "=" in argv[0] else argv[2:]
        old = os.environ.get("WK_AGENT")
        os.environ["WK_AGENT"] = name
        try:
            return main((argv or ["list"]) + (["--json"] if as_json else []))
        finally:  # in-process callers (tests, the MCP server) keep their environment
            if old is None:
                os.environ.pop("WK_AGENT", None)
            else:
                os.environ["WK_AGENT"] = old
    parser = build_parser()
    try:
        args = _parse(parser, argv)
    except SystemExit as e:
        return USAGE if e.code not in (0, None) else OK
    args.json = as_json
    try:
        rc = args.fn(args)
        return rc if isinstance(rc, int) else OK
    except WkError as e:
        if as_json:
            print(json.dumps({"ok": False, "code": e.code, "error": e.msg, "fix": e.fix, **e.data}))
        else:
            sys.stderr.write(f"error: {e.msg}\n" + (f"  fix: {e.fix}\n" if e.fix else ""))
        return e.code
    except KeyboardInterrupt:
        return 130
    except Exception as e:  # loud: an internal error is never silent
        if as_json:
            print(json.dumps({"ok": False, "code": INTERNAL, "error": f"{type(e).__name__}: {e}",
                              "fix": "report this with the command that failed"}))
        else:
            sys.stderr.write(f"internal error: {type(e).__name__}: {e}\n")
        if os.environ.get("WK_DEBUG"):
            raise
        return INTERNAL
