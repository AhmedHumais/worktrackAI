"""research commands (docs/FORMAT.md 15.4): wk verdict, wk evidence, wk reviewed; the Re-review section of wk now."""
from ..card import LIVE_STATES, POOL_STATES
from ..cmdutil import card_write, check_rev, emit
from ..store import Store, row_l0, short_group
from ..util import CONFLICT, REFUSED, USAGE, WkError, short_ts

VERDICTS = ["open", "supported", "refuted", "inconclusive"]


def _toks(s):
    return [x for x in (s or "").replace(",", " ").split() if x]


def _pairs(s):
    """review-due value -> list of "<cause> <id>" pairs."""
    parts = [p.strip() for p in (s or "").split(",") if p.strip()]
    return [" ".join(p.split()) for p in parts]


def _dependents(rows, hid):
    return sorted(r["id"] for r in rows.values()
                  if r["state"] in LIVE_STATES and r["id"] != hid
                  and (r["parent"] == hid or hid in _toks(r["blocked-by"])))


def _hyp_write(st, hid, op, mutate, cause, why):
    """Change a hypothesis and mark its live dependents review-due, in one transaction."""
    for _ in range(3):
        rows = st.all_rows()
        row = rows.get(hid)
        if row is None:
            st.group_of(hid)  # raises the not-found error with its fix
        deps = _dependents(rows, hid)
        keys = sorted({row["group"]} | {rows[d]["group"] for d in deps})
        with st.write(keys, op) as tx:
            if tx.key_of(hid) is None:
                continue
            card = tx.card(hid)
            if card.fields.get("kind", "work") != "hypothesis":
                raise WkError(f"{hid} is a {card.fields.get('kind', 'work')}, not a hypothesis", code=REFUSED,
                              fix=f"wk show {hid}")
            out = mutate(tx, card)
            marked = []
            for d in deps:
                if tx.key_of(d) is None:
                    continue
                dc = tx.card(d)
                cur = _pairs(dc.fields.get("review-due", ""))
                if cause in cur:
                    continue
                dc.fields["review-due"] = ", ".join(cur + [cause])
                tx.put(dc, op="review-due", log=f"review due: {cause}", event={"why": f"{cause}: {why}"})
                marked.append(d)
            return out, marked
    raise WkError(f"{hid} keeps moving between groups", code=CONFLICT, fix=f"wk show {hid}; then retry")


def _append_evidence(st, card, tx, line):
    cur = card.get_section("Evidence")
    lines = ([x for x in cur.split("\n") if x] if cur else []) + [line]
    keep = st.cfg["budgets"]["evidence_entries"]
    card.set_section("Evidence", "\n".join(lines[-keep:]))


def cmd_verdict(args):
    st = Store.discover()
    if args.verdict not in VERDICTS:
        raise WkError(f"bad verdict '{args.verdict}'", code=REFUSED, fix=f"wk verdict {args.id} <{'|'.join(VERDICTS)}> --confidence N --why T")
    if args.verdict != "open" and args.confidence is None:
        raise WkError(f"verdict {args.verdict} needs --confidence", code=REFUSED,
                      fix=f"wk verdict {args.id} {args.verdict} --confidence <0-100> --why \"{args.why}\"")
    if args.confidence is not None and not 0 <= args.confidence <= 100:
        raise WkError(f"confidence {args.confidence} is outside 0-100", code=REFUSED,
                      fix=f"wk verdict {args.id} {args.verdict} --confidence <0-100> --why \"{args.why}\"")

    def fn(tx, card):
        check_rev(card, args.if_rev)
        f = card.fields
        f["verdict"] = args.verdict
        if args.confidence is None:
            f.pop("confidence", None)
        else:
            f["confidence"] = str(args.confidence)
        conf = "" if args.confidence is None else f" {args.confidence}"
        _append_evidence(st, card, tx, f"- {short_ts(tx.t)} verdict {args.verdict}{conf}: {args.why}")
        return tx.put(card, op="verdict", log=f"verdict {args.verdict}{conf}: {args.why}", event={"why": args.why})
    c, marked = _hyp_write(st, args.id, "verdict", fn, f"verdict {args.id}", args.why)
    emit(args, {"id": c.id, "verdict": args.verdict, "confidence": c.fields.get("confidence", ""),
                "review_due": marked, "rev": c.rev},
         f"{c.id} verdict {args.verdict}" + (f" ({c.fields['confidence']})" if c.fields.get("confidence") else "")
         + (f"; review due: {', '.join(marked)}" if marked else ""))


def cmd_evidence(args):
    if args.id in ("ls", "show", "compare"):  # the registry forms (FORMAT 15.13)
        from .registry import cmd_evidence_sub
        return cmd_evidence_sub(args)
    st = Store.discover()
    if not args.why:
        raise WkError("--why is required", code=USAGE, fix=f"wk evidence {args.id} --for <finding-id|ev-id> --why \"<text>\"")
    if bool(args.for_) == bool(args.against):
        raise WkError("give exactly one of --for or --against", code=REFUSED,
                      fix=f"wk evidence {args.id} --for <finding-id> --why \"<text>\"")
    fid = args.for_ or args.against
    sign = "+" if args.for_ else "-"
    row = st.all_rows().get(fid)
    if row is None:
        st.group_of(fid)
    if row["kind"] not in ("finding", "evidence"):
        raise WkError(f"{fid} is a {row['kind']}, evidence must be a finding or a record", code=REFUSED,
                      fix=f"wk new \"<title>\" --kind finding   (then record it with wk evidence)")

    def fn(tx, card):
        check_rev(card, args.if_rev)
        cur = _toks(card.fields.get("evidence", ""))
        if sign + fid in cur:
            raise WkError(f"{card.id} already has {sign}{fid}", code=REFUSED, fix=f"wk show {card.id}")
        card.fields["evidence"] = ",".join(cur + [sign + fid])
        _append_evidence(st, card, tx, f"- {short_ts(tx.t)} {sign}{fid}: {args.why}")
        return tx.put(card, op="evidence", log=f"{sign}{fid}: {args.why}", event={"why": args.why})
    c, marked = _hyp_write(st, args.id, "evidence", fn, f"evidence {fid}", args.why)
    emit(args, {"id": c.id, "evidence": c.fields["evidence"], "review_due": marked, "rev": c.rev},
         f"{c.id} evidence {sign}{fid}" + (f"; review due: {', '.join(marked)}" if marked else ""))


def cmd_reviewed(args):
    st = Store.discover()

    def fn(tx, card):
        check_rev(card, args.if_rev)
        cur = _pairs(card.fields.get("review-due", ""))
        if not cur:
            raise WkError(f"{card.id} has no review-due", code=REFUSED, fix=f"wk now   (lists what is due)")
        if args.cause:
            want = " ".join(args.cause.split())
            if want not in cur:
                raise WkError(f"{card.id} has no review-due '{want}'", code=REFUSED,
                              fix=f"wk reviewed {card.id} --why \"{args.why}\" --cause \"{cur[0]}\"")
            cur = [p for p in cur if p != want]
        else:
            cur = []
        if cur:
            card.fields["review-due"] = ", ".join(cur)
        else:
            card.fields.pop("review-due", None)
        return tx.put(card, op="reviewed", log=f"reviewed{' ' + args.cause if args.cause else ''}: {args.why}",
                      event={"why": args.why})
    c = card_write(st, args.id, "reviewed", fn)
    emit(args, {"id": c.id, "review_due": c.fields.get("review-due", ""), "rev": c.rev},
         f"{c.id} reviewed" + (f"; still due: {c.fields['review-due']}" if c.fields.get("review-due") else ""))


def now_sections(st, rows, t):
    due = sorted((r for r in rows.values() if r["state"] in LIVE_STATES and r["state"] not in POOL_STATES
                  and r["review-due"]), key=lambda r: r["id"])
    items = [{"id": r["id"], "title": r["title"], "state": r["state"], "kind": r["kind"],
              "group": short_group(r["group"]), "review_due": _pairs(r["review-due"])} for r in due]
    lines = [f"{row_l0(r)} · {r['review-due']}" for r in due]
    return [("Re-review", "rereview", items, lines)]


def register(add):
    sp = add("verdict", cmd_verdict, "set a hypothesis verdict (open|supported|refuted|inconclusive) with confidence")
    sp.add_argument("id")
    sp.add_argument("verdict", choices=VERDICTS)
    sp.add_argument("--confidence", type=int, help="0-100, required unless the verdict is open")
    sp.add_argument("--why", required=True)
    sp.add_argument("--if-rev", type=int)

    sp = add("evidence", cmd_evidence, "record a finding as evidence for or against a hypothesis")
    sp.add_argument("id")
    sp.add_argument("--for", dest="for_", metavar="FINDING")
    sp.add_argument("--against", metavar="FINDING")
    sp.add_argument("--why")
    sp.add_argument("--if-rev", type=int)
    sp.add_argument("rest", nargs="*", help="ls|show|compare: the record id(s)")  # registry forms (15.13)
    sp.add_argument("--target")
    sp.add_argument("--series")
    sp.add_argument("--since")
    sp.add_argument("--project", action="store_true")

    sp = add("reviewed", cmd_reviewed, "clear review-due (one --cause \"<cause> <id>\", or all)")
    sp.add_argument("id")
    sp.add_argument("--why", required=True)
    sp.add_argument("--cause")
    sp.add_argument("--if-rev", type=int)
