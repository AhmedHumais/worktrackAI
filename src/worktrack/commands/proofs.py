"""proofs command (docs/FORMAT.md 15.1): `wk proofs [ID...] [--since 90d] [--apply]` checks the commit proofs of done
items against the integration target. Ancestor: ok. Not an ancestor but a commit on the target has the same patch-id
(squash, rebase): equivalent (--apply records it). Reverted on the target ("This reverts commit", or the inverted
patch-id): --apply reopens the item as `regressed`. Not found: problem `proof-not-merged` with a fix line.
Dry-run by default: nothing is written without --apply, and every change is printed and journalled with its why."""
from .. import gitinfo
from ..cmdutil import card_write, emit
from ..proofgit import Scan, classify, commit_proofs
from ..store import Store
from ..util import USAGE, WkError, iso, now, parse_duration, parse_ts
from .archive import CLOSE_KEYS


def done_cards(st, ids=None):
    out = []
    for key in st.group_keys():
        for c in st.read_group(key).cards:
            if c.state == "done" and commit_proofs(c.fields.get("proof")) and (not ids or c.id in ids):
                out.append(c)
    return sorted(out, key=lambda c: c.id)


def examine(st, cards, target, since=None, find_revert=True):
    """One finding per (item, proof commit): {id, status, sha, by, fix, why}. `since` (timedelta): only items
    closed that long ago and not re-checked within it (the periodic re-check)."""
    scan = Scan(st.cwd, target)
    t = now()
    out = []
    for c in cards:
        if since is not None:
            closed, checked = c.fields.get("closed"), c.fields.get("proof-checked")
            if closed and t - parse_ts(closed) < since:
                continue
            if checked and t - parse_ts(checked) < since:
                continue
        for sha in commit_proofs(c.fields.get("proof")):
            r = classify(scan, sha, find_revert)
            r["id"] = c.id
            if r["status"] in ("unmerged", "missing"):
                r["code"] = "proof-not-merged"
                r["fix"] = (f"wk reopen {c.id} --why \"proof commit {r['sha'][:12]} is not on {target}\"   "
                            f"(then merge it, or close again with a proof that is on {target})")
            out.append(r)
    return out


def describe(f, target):
    s, sha, by = f["status"], f["sha"][:12], (f.get("by") or "")[:12]
    return {"ok": f"{f['id']}: proof {sha} is on {target}",
            "equivalent": f"{f['id']}: proof {sha} is not on {target} but {by} has the same patch-id (squash/rebase)",
            "reverted": f"{f['id']}: proof {sha} was reverted by {by}",
            "unmerged": f"{f['id']}: proof {sha} is not merged into {target}  (problem proof-not-merged)",
            "missing": f"{f['id']}: proof commit {sha} not found in the code repository  (problem proof-not-merged)"}[s]


def _regress(args_id, why):
    st = Store.discover()

    def fn(tx, card):
        if card.state != "done":
            return card
        rel = card.fields.get("archived")
        ev = {"why": why}
        if rel:
            snap = tx.st.read_archive(rel).get(card.id)
            if snap is None:
                raise WkError(f"{card.id}: its archive entry is missing in {rel}", code=5,
                              fix="wk fsck --repair   (rebuilds the archive from the journal)")
            card = snap.copy()
            ev.update({"reset": True, "unarchive": rel, "when": card.when,
                       "sections": {s: t for s, t in card.section_map().items() if t}})
        for k in CLOSE_KEYS:
            card.fields.pop(k, None)
        card.fields["state"] = "regressed"
        return tx.put(card, op="regress", log=f"regressed: {why}", event=ev)
    return card_write(st, args_id, "regress", fn)


def _record_equivalent(st, cid, old, new, why):
    def fn(tx, card):
        if card.state != "done" or old not in card.fields.get("proof", ""):
            return card
        card.fields["proof"] = card.fields["proof"].replace(old, new)
        card.fields["proof-checked"] = iso(tx.t)
        return tx.put(card, op="proof", log=f"proof {old[:12]} -> {new[:12]}: {why}", event={"why": why})
    return card_write(st, cid, "proof", fn)


def _stamp(st, cid):
    def fn(tx, card):
        if card.state != "done":
            return card
        card.fields["proof-checked"] = iso(tx.t)
        return tx.put(card, op="proof", log=None, event={"why": "proof re-checked"})
    return card_write(st, cid, "proof", fn)


def cmd_proofs(args):
    st = Store.discover()
    if not gitinfo.toplevel(st.cwd):
        raise WkError("not inside a git repository", code=USAGE, fix="run wk inside the code repository")
    target = args.target or st.cfg["git"].get("integration_target", "main")
    if not gitinfo.ref_exists(st.cwd, target):
        raise WkError(f"integration target {target} not found", code=USAGE, fix="wk proofs --target <branch>")
    since = parse_duration(args.since) if args.since else None
    findings = examine(st, done_cards(st, set(args.ids or [])), target, since)
    changes = []
    for f in findings:
        if f["status"] == "reverted":
            why = f"reverted by {f['by']}"
            if args.apply:
                _regress(f["id"], why)
            changes.append({"id": f["id"], "change": "regressed", "why": why})
        elif f["status"] == "equivalent":
            why = f"squash/rebase equivalent {f['by']} (same patch-id)"
            if args.apply:
                _record_equivalent(st, f["id"], f["sha"], f["by"], why)
            changes.append({"id": f["id"], "change": "proof-equivalent", "why": why, "commit": f["by"]})
        elif f["status"] == "ok" and args.apply:
            _stamp(st, f["id"])
    lines = [describe(f, target) for f in findings if f["status"] != "ok" or args.verbose]
    lines += [f"  fix: {f['fix']}" for f in findings if f.get("fix")]
    lines += [("applied: " if args.apply else "would apply (--apply): ") + f"{c['id']} -> {c['change']} ({c['why']})"
              for c in changes]
    n_ok = sum(1 for f in findings if f["status"] == "ok")
    lines.append(f"{len(findings)} proof(s) checked against {target}, {n_ok} ok"
                 + ("" if args.apply or not changes else "; dry-run, nothing written"))
    emit(args, {"target": target, "applied": bool(args.apply), "findings": findings, "changes": changes},
         "\n".join(lines))


def register(add):
    sp = add("proofs", cmd_proofs, "check the commit proofs of done items against the integration target; --apply records")
    sp.add_argument("ids", nargs="*", help="items to check (default: all done items with a commit proof)")
    sp.add_argument("--since", help="re-check only items done at least this long ago and not checked since (e.g. 90d)")
    sp.add_argument("--target", help="default: [git] integration_target, else main")
    sp.add_argument("--apply", action="store_true", help="write: regress reverted items, record equivalent commits")
    sp.add_argument("-v", "--verbose", action="store_true", help="list the ok proofs too")


def check_problems(st, rows, limit=30):
    """`wk check`: the commit proofs of the most recently closed done items must be on the target (cheap: at most
    `limit` items, no revert scan)."""
    target = st.cfg["git"].get("integration_target", "main")
    if not gitinfo.toplevel(st.cwd) or not gitinfo.ref_exists(st.cwd, target):
        return []
    done = sorted((r for r in rows.values() if r["state"] == "done"), key=lambda r: r.get("closed", ""), reverse=True)
    cards = []
    for r in done[:limit]:
        c, _, _ = st.load_card(r["id"])
        if commit_proofs(c.fields.get("proof")):
            cards.append(c)
    return [{"code": f["code"], "id": f["id"], "group": None, "fix": f["fix"],
             "msg": f"proof {f['sha'][:12]} of {f['id']} is not merged into {target}"}
            for f in examine(st, cards, target, find_revert=False) if f.get("code")]
