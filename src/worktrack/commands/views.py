"""views commands (see docs/FORMAT.md 15.9): wk tree, wk research (wk pool lives in pool.py)."""
from .. import journal
from ..cmdutil import area_of_group, emit
from ..store import Store, rank_key, short_group

DEFAULT_DEPTH = 6
TREND_LEN = 5
TREND_SCAN = 5000  # newest journal events per file the trend reads; older ones cannot reach the last 5 verdicts


def _toks(s):
    return [x for x in (s or "").replace(",", " ").split() if x]


def _verdict_suffix(r):
    """' · <verdict> <confidence>' for a hypothesis with a verdict, else ''."""
    if r["kind"] != "hypothesis" or not r["verdict"]:
        return ""
    return f" · {r['verdict']}" + (f" {r['confidence']}" if r["confidence"] else "")


def _preorder(rows, root, depth):
    """(level, row) pairs of the item and its descendants, in tree order, down to `depth` levels.
    Records are skipped; a parent cycle is cut at the first repeat."""
    kids = {}
    for r in rows.values():
        if r["state"] == "record" or not r["parent"]:
            continue
        kids.setdefault(r["parent"], []).append(r)
    for lst in kids.values():
        lst.sort(key=lambda r: (rank_key(r), r["id"]))
    out, seen = [], set()

    def walk(r, level):
        if r["id"] in seen:
            return
        seen.add(r["id"])
        out.append((level, r))
        if level < depth:
            for c in kids.get(r["id"], []):
                walk(c, level + 1)
    walk(rows[root], 0)
    return out


def cmd_tree(args):
    st = Store.discover()
    rows = st.all_rows()
    if args.id not in rows:
        st.group_of(args.id)  # raises the not-found error with its fix
    flat = _preorder(rows, args.id, args.depth)
    limit = st.cfg["budgets"]["tree_lines"]
    shown, more = flat[:limit], len(flat) - limit
    if args.json:
        # nested form of the shown prefix: preorder, so a stack rebuilds the parents
        root, stack = None, []
        for level, r in shown:
            hyp = r["kind"] == "hypothesis"
            node = {"id": r["id"], "state": r["state"], "title": r["title"], "kind": r["kind"],
                    "verdict": r["verdict"] if hyp else "", "confidence": r["confidence"] if hyp else "",
                    "children": []}
            while stack and stack[-1][0] >= level:
                stack.pop()
            if stack:
                stack[-1][1]["children"].append(node)
            else:
                root = node
            stack.append((level, node))
        if more > 0:
            root["more"] = more
        emit(args, root, None)
        return
    lines = [("  " * level) + f"{r['id']} [{r['state']}] {r['title']} · {r['kind']}" + _verdict_suffix(r)
             for level, r in shown]
    if more > 0:
        lines.append(f"… {more} more")
    emit(args, {}, "\n".join(lines))


def _trends(st):
    """{id: [confidence of each verdict event, oldest first]} from the newest TREND_SCAN events of each
    journal file ('-' if none). Small journals are read whole, so their output is unchanged."""
    evs = [e for e in journal.tail_events(st.root, TREND_SCAN) if e.get("id") and e.get("op") == "verdict"]
    evs.sort(key=lambda e: (e.get("ts", ""), int((e.get("fields") or {}).get("rev", 0) or 0)))
    out = {}
    for e in evs:
        out.setdefault(e["id"], []).append((e.get("fields") or {}).get("confidence", "") or "-")
    return out


def cmd_research(args):
    st = Store.discover()
    rows = st.all_rows()
    trends = _trends(st)
    want = args.area.strip("/") if args.area else None
    hyps = [r for r in rows.values()
            if r["kind"] == "hypothesis" and r["state"] != "record"
            and (want is None or area_of_group(r["group"]) == want)]
    hyps.sort(key=lambda r: (rank_key(r), r["id"]))
    items, lines = [], []
    for r in hyps:
        ev = _toks(r["evidence"])
        fo = sum(1 for x in ev if x.startswith("+"))
        ag = sum(1 for x in ev if x.startswith("-"))
        trend = trends.get(r["id"], [])[-TREND_LEN:]
        vc = (r["verdict"] or "open") + (f" {r['confidence']}" if r["confidence"] else "")
        lines.append(f"{r['id']} · {r['title']} · {vc} · trend {'→'.join(trend) or '-'} · evidence +{fo}/-{ag}")
        items.append({"id": r["id"], "title": r["title"], "state": r["state"], "area": area_of_group(r["group"]),
                      "group": short_group(r["group"]), "verdict": r["verdict"] or "open",
                      "confidence": r["confidence"], "trend": trend, "for": fo, "against": ag})
    emit(args, {"items": items}, "\n".join(lines) or "(no hypotheses)")


def register(add):
    sp = add("tree", cmd_tree, "an item and its descendants by parent, indented (--depth N, default 6)")
    sp.add_argument("id")
    sp.add_argument("--depth", type=int, default=DEFAULT_DEPTH)

    sp = add("research", cmd_research, "hypotheses with verdict, confidence trend and evidence counts")
    sp.add_argument("--area", "-a")
