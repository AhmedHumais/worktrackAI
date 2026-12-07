"""archive commands (docs/FORMAT.md 15.6): shrink + archive on close, `wk reopen`."""
from ..card import CLOSED_STATES, FREE_SECTIONS, Card, clean
from ..cmdutil import card_write, check_rev, emit
from ..store import Store
from ..util import REFUSED, WkError, iso, short_ts

KEEP_KEYS = ["state", "kind", "parent", "closed", "by", "proof", "learned", "verdict", "confidence",
             "evidence", "source", "archived", "created", "updated"]  # rev and hash are set by put
KEEP_SECTIONS = ["Caveats", "Abstract"]
CLOSE_KEYS = ["closed", "by", "proof", "proof-checked", "archived", "learned", "was"]


def close_put(tx, card, was, log=None, event=None):
    """Write the close of `card` (close fields already set; `was` = its state before the close): the full card
    goes to the archive (carried by the event, written by Tx.commit), the card in its group file shrinks.
    Used by `wk close` and `wk merged`."""
    when = iso(tx.t)
    msg = f"- {short_ts(tx.t)} close ({tx.st.agent})" + (f": {clean(log)}" if log else "")
    secs = card.section_map()
    entries = [x for x in secs.get("Log", "").split("\n") if x.strip()] + [msg]
    secs["Log"] = "\n".join(entries[-int(tx.st.cfg["budgets"]["log_entries"]):])
    snap_fields = {k: v for k, v in card.fields.items() if k not in ("hash", "rev") and v not in (None, "")}
    snap_fields["was"] = was
    snap_fields["updated"] = when
    snap = {"title": card.title, "fields": snap_fields, "sections": {s: t for s, t in secs.items() if t},
            "criteria": [list(w) for w in card.when], "when": when}
    rel = f"archive/{when[:4]}/{tx.key_of(card.id)}.md"
    kept = {s: secs[s] for s in KEEP_SECTIONS if secs.get(s, "").strip()}
    card.fields = {k: v for k, v in card.fields.items() if k in KEEP_KEYS and v not in (None, "")}
    card.fields["archived"] = rel
    card.sections = {s: "" for s in FREE_SECTIONS}
    card.extra = list(kept.items())
    card.when = []
    ev = dict(event or {})
    ev.update({"reset": True, "sections": kept, "archive": snap, "log": "", "when": []})
    return tx.put(card, op="close", log=log, event=ev)


def cmd_reopen(args):
    st = Store.discover()
    if not args.why:
        raise WkError("reopen needs --why", code=REFUSED, fix=f"wk reopen {args.id} --why \"<why>\"")

    def fn(tx, card):
        check_rev(card, args.if_rev)
        f = card.fields
        ev = {"why": args.why}
        if card.state == "shelved":
            f["state"] = "option"
            for k in ("resurface", "parked"):
                f.pop(k, None)
            log = f"shelved -> option: {args.why}"
        elif card.state in CLOSED_STATES:
            rel = f.get("archived")
            if rel:
                snap = tx.st.read_archive(rel).get(card.id)
                if snap is None:
                    raise WkError(f"{card.id}: its archive entry is missing in {rel}", code=REFUSED,
                                  fix="wk fsck --repair   (rebuilds the archive from the journal)")
                card = snap.copy()
                f = card.fields
                f["state"] = "option" if f.get("was") in ("option", "shelved") else "open"
                for k in CLOSE_KEYS:
                    f.pop(k, None)
                ev.update({"reset": True, "unarchive": rel, "when": card.when,
                           "sections": {s: t for s, t in card.section_map().items() if t}})
            else:  # a format-1 closed card: it was never shrunk
                f["state"] = "open"
                for k in ("closed", "proof-checked"):
                    f.pop(k, None)
            log = f"reopened: {args.why}"
        else:
            raise WkError(f"{card.id} is {card.state}: only a closed or a shelved item can be reopened",
                          code=REFUSED, fix=f"wk show {card.id}")
        return tx.put(card, op="reopen", log=log, event=ev)
    c = card_write(st, args.id, "reopen", fn)
    emit(args, {"id": c.id, "state": c.state, "rev": c.rev}, f"{c.id} reopened: {c.state}")


def register(add):
    sp = add("reopen", cmd_reopen, "reopen a closed item (restores the archived card) or move a shelved item back to option")
    sp.add_argument("id")
    sp.add_argument("--why")
    sp.add_argument("--if-rev", type=int)
