"""pool commands (see docs/FORMAT.md 15.1 and 15.9): wk idea, wk commit, wk pool."""
import argparse

from ..cmdutil import card_write, check_rev, emit, refuse_record
from ..store import Store, rank_key, short_group
from ..util import REFUSED, WkError

try:
    from .scoring import score
except ImportError:  # scoring not merged yet: scores show as "-"
    score = None


def _score(cfg, row):
    if score is None:
        return None
    return score(cfg, row)


def cmd_idea(args):
    from ..cli import cmd_new
    ns = argparse.Namespace(title=args.title, group=args.group, kind="idea", area=args.area, parent=None,
                            summary=None, abstract=args.abstract, when=None, link=None, cls=None, option=True,
                            register=False, blocked_by=None, json=args.json)
    return cmd_new(ns)


def cmd_commit(args):
    st = Store.discover()

    def fn(tx, card):
        check_rev(card, args.if_rev)
        refuse_record(card, "committed")
        if card.state not in ("option", "shelved"):
            raise WkError(f"{card.id} is {card.state}: only an option or a shelved item can be committed",
                          code=REFUSED, fix=f"wk show {card.id}")
        f = card.fields
        was = card.state
        f["state"] = "open"
        f["rank"] = st.next_rank(tx.groups[tx.key_of(card.id)])  # a fresh bottom-of-queue rank
        for k in ("resurface", "reason", "waits-on"):
            f.pop(k, None)
        if args.lane:
            f["lane"] = args.lane.strip()
        return tx.put(card, op="commit", log=f"committed from {was}" + (f": {args.why}" if args.why else ""),
                      event={"why": args.why} if args.why else None)
    c = card_write(st, args.id, "commit", fn)
    emit(args, {"id": c.id, "state": c.state, "rank": c.fields["rank"], "lane": c.fields.get("lane", ""),
                "rev": c.rev}, f"{c.id} committed (open, rank {c.fields['rank']})")


def _area_of(row):
    parts = short_group(row["group"]).split("/")
    return parts[0]


def cmd_pool(args):
    st = Store.discover()
    states = ("option", "shelved") if args.all else ("option",)
    rows = []
    for r in st.all_rows().values():
        if r["state"] not in states:
            continue
        if args.kind and r["kind"] != args.kind:
            continue
        if args.area and _area_of(r) != args.area.strip("/") and not short_group(r["group"]).startswith(args.area.strip("/") + "/"):
            continue
        rows.append((r, _score(st.cfg, r)))
    rows.sort(key=lambda x: (-(x[1] if x[1] is not None else float("-inf")), rank_key(x[0]), x[0]["id"]))
    items, lines = [], []
    for r, s in rows:
        sc = "-" if s is None else (f"{s:.1f}" if isinstance(s, float) else str(s))
        line = (f"{r['id']} · {r['title']} · {r['kind']} · score {sc} · {r['mode'] or '-'} · {r['verdict'] or '-'}")
        if r["state"] == "shelved":
            line += f" · shelved until {r['resurface'] or '-'}"
        lines.append(line)
        items.append({"id": r["id"], "title": r["title"], "kind": r["kind"], "state": r["state"], "score": s,
                      "mode": r["mode"], "verdict": r["verdict"], "resurface": r["resurface"],
                      "group": short_group(r["group"])})
    emit(args, {"items": items}, "\n".join(lines) or "(the pool is empty)")


def register(add):
    sp = add("idea", cmd_idea, "put an idea in the pool (= new --option --kind idea)")
    sp.add_argument("title")
    sp.add_argument("--abstract")
    sp.add_argument("--area", "-a")
    sp.add_argument("--group", "-g")

    sp = add("commit", cmd_commit, "commit a pool item (option or shelved) to the queue: it becomes open")
    sp.add_argument("id")
    sp.add_argument("--lane")
    sp.add_argument("--why")
    sp.add_argument("--if-rev", type=int)

    sp = add("pool", cmd_pool, "list options by score (--all adds shelved ones with their trigger)")
    sp.add_argument("--area", "-a")
    sp.add_argument("--kind", "-k")
    sp.add_argument("--all", action="store_true")
