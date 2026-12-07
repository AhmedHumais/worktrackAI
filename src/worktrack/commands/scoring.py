"""scoring commands (see docs/FORMAT.md 15.7 and 15.11): wk score, wk rerank, wk changes.

A score is computed from four 1-5 fields (value, odds, cost, info). `score(cfg, row)` is the one
place that turns a row into a number; `wk pool` imports it from here.
"""
import argparse
import ast
import functools
import operator
import re

from .. import journal
from ..cmdutil import card_write, emit
from ..store import Store, rank_key
from ..util import NOT_FOUND, REFUSED, USAGE, WkError, now, parse_duration, parse_ts

FIELDS = ("value", "odds", "cost", "info")
MISSING = 3  # a field that is not set counts as 3
WATCHED = ("state", "rank", "verdict", "confidence", "lane", "claim", "review-due")
RECORD = "record"
_FIX_FORMULA = "set [scoring] formula in .works/config.toml to ice, rice, wsjf or a plain expression"

_BIN = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}
_UN = {ast.USub: operator.neg, ast.UAdd: operator.pos}
_CALLS = {"min": min, "max": max}


def _refuse(expr, why):
    return WkError(f"scoring formula {expr!r} is refused: {why}", code=REFUSED, fix=_FIX_FORMULA)


def _check(node, expr):
    """Walk the tree; only the whitelisted node types pass."""
    if isinstance(node, ast.BinOp):
        if type(node.op) not in _BIN:
            raise _refuse(expr, "operator not allowed (use + - * /)")
        _check(node.left, expr)
        _check(node.right, expr)
    elif isinstance(node, ast.UnaryOp):
        if type(node.op) not in _UN:
            raise _refuse(expr, "unary operator not allowed")
        _check(node.operand, expr)
    elif isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
            raise _refuse(expr, "only numbers are allowed as constants")
    elif isinstance(node, ast.Name):
        if node.id not in FIELDS:
            raise _refuse(expr, f"unknown name {node.id!r} (use value, odds, cost, info)")
    elif isinstance(node, ast.Call):
        if not (isinstance(node.func, ast.Name) and node.func.id in _CALLS):
            raise _refuse(expr, "only min and max may be called")
        if node.keywords or not node.args:
            raise _refuse(expr, "min and max take positional arguments only")
        for a in node.args:
            _check(a, expr)
    else:
        raise _refuse(expr, f"{type(node).__name__} is not allowed")


@functools.lru_cache(maxsize=64)
def _parse(expr):
    """Parse and check a formula once; the result is the checked expression tree."""
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError:
        raise _refuse(expr, "it does not parse") from None
    _check(tree.body, expr)
    return tree.body


def _eval(node, env):
    if isinstance(node, ast.BinOp):
        return _BIN[type(node.op)](_eval(node.left, env), _eval(node.right, env))
    if isinstance(node, ast.UnaryOp):
        return _UN[type(node.op)](_eval(node.operand, env))
    if isinstance(node, ast.Constant):
        return float(node.value)
    if isinstance(node, ast.Name):
        return env[node.id]
    return _CALLS[node.func.id](*[_eval(a, env) for a in node.args])


def _num(row, key):
    """A field as a number, or None when it is empty; a non-number is a loud error."""
    raw = str(row.get(key) or "").strip()
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        raise WkError(f"{row.get('id', '?')}: {key} is {raw!r}, not a number", code=REFUSED,
                      fix=f"wk score {row.get('id', '<id>')} --{key} N   (N is 1-5)") from None


def score(cfg, row):
    """The score of a row (a dict with string keys value/odds/cost/info), or None.

    None when all four fields are empty, or when the formula divides by zero."""
    vals = {k: _num(row, k) for k in FIELDS}
    if all(v is None for v in vals.values()):
        return None
    env = {k: (MISSING if v is None else v) for k, v in vals.items()}
    formula = (cfg.get("scoring") or {}).get("formula", "ice")
    v, o, c, i = env["value"], env["odds"], env["cost"], env["info"]
    try:
        if formula == "ice":
            return float(v * o * (6 - c))
        if formula == "rice":
            return float(v * o * i / c)
        if formula == "wsjf":
            return float((v + i) / c)
        return float(_eval(_parse(formula), env))
    except ZeroDivisionError:
        return None


def _scale(text):
    try:
        n = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not an integer") from None
    if not 1 <= n <= 5:
        raise argparse.ArgumentTypeError(f"{n} is out of range (1-5)")
    return n


def _score_fields(card):
    return {k: card.fields.get(k, "") for k in FIELDS}


def cmd_score(args):
    st = Store.discover()
    given = {k: getattr(args, k) for k in FIELDS if getattr(args, k) is not None}
    if not given and not args.mode:
        raise WkError("nothing to score", code=USAGE,
                      fix=f"wk score {args.id} --value N --odds N --cost N --info N --why T")

    def fn(tx, card):
        if card.state == RECORD:
            raise WkError(f"{card.id} is an evidence record: records are append-only and not scored",
                          code=REFUSED, fix=f"wk show {card.id}")
        for k, v in given.items():
            card.fields[k] = str(v)
        if args.mode:
            card.fields["mode"] = args.mode
        parts = [f"{k} {v}" for k, v in given.items()] + ([f"mode {args.mode}"] if args.mode else [])
        return tx.put(card, op="score", log="scored: " + ", ".join(parts) + f": {args.why}",
                      event={"why": args.why})
    c = card_write(st, args.id, "score", fn)
    s = score(st.cfg, {"id": c.id, **_score_fields(c)})
    shown = "-" if s is None else f"{s:.1f}"
    formula = (st.cfg.get("scoring") or {}).get("formula", "ice")
    emit(args, {"id": c.id, "score": s, "mode": c.fields.get("mode", ""), **_score_fields(c)},
         f"{c.id} scored {shown} ({formula})")


def _since(text):
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        try:
            return parse_ts(text + "T00:00:00Z")
        except ValueError:
            raise WkError(f"bad date '{text}'", code=USAGE,
                          fix="use --since YYYY-MM-DD or a duration like 2d") from None
    return now() - parse_duration(text)


def _rev(ev):
    try:
        return int(ev["fields"].get("rev", 0))
    except (TypeError, ValueError):
        return 0


def cmd_changes(args):
    st = Store.discover()
    cutoff = _since(args.since)
    by_id = {}
    for ev in journal.events(st.root):
        if ev.get("id") and isinstance(ev.get("fields"), dict) and (not args.id or ev["id"] == args.id):
            by_id.setdefault(ev["id"], []).append(ev)
    changes = []
    for cid, evs in by_id.items():
        evs.sort(key=lambda e: (_rev(e), e.get("ts", "")))
        prev = {}
        for ev in evs:
            fields = ev["fields"]
            if parse_ts(ev["ts"]) >= cutoff:
                for k in WATCHED:
                    old, new = str(prev.get(k, "")), str(fields.get(k, ""))
                    if old != new:
                        changes.append({"ts": ev["ts"], "id": cid, "op": ev.get("op"), "field": k,
                                        "old": old, "new": new, "why": ev.get("why")})
            prev = fields
    changes.sort(key=lambda c: (c["ts"], c["id"], c["field"]))
    lines = [f"{c['ts']} {c['id']} {c['op']} {c['field']}: {c['old'] or '-'} -> {c['new'] or '-'} "
             f"· why: {c['why'] or '-'}" for c in changes]
    emit(args, {"since": args.since, "changes": changes}, "\n".join(lines) or f"(no changes since {args.since})")


def _participants(st, which):
    """The items a rerank covers, in their current order: open+regressed (queue) or option (pool)."""
    states = ("option",) if which == "pool" else ("open", "regressed")
    rows = [r for r in st.all_rows().values() if r["state"] in states]
    rows.sort(key=lambda r: (rank_key(r), r["id"]))
    return rows


def _moves(cfg, items, only=None):
    """Scored items sorted by score (highest first) among the slots they occupy; unscored keep their places.

    Returns [(row, old position, new position, score)] for every item that moves (1-based positions)."""
    scored = []
    for i, r in enumerate(items):
        if only is not None and r["id"] not in only:
            continue
        s = score(cfg, r)
        if s is not None:
            scored.append((i, r, s))
    slots = [i for i, _, _ in scored]
    ranked = sorted(scored, key=lambda x: (-x[2], x[0]))
    moves = []
    for slot, (old, r, s) in zip(slots, ranked):
        if slot != old:
            moves.append((r, old + 1, slot + 1, s))
    return moves


def cmd_rerank(args):
    st = Store.discover()
    which = "pool" if args.pool else "queue"
    items = _participants(st, which)
    if args.suggest:
        moves = _moves(st.cfg, items)
        out = [{"id": r["id"], "old": old, "new": new, "score": s, "delta": new - old}
               for r, old, new, s in moves]
        lines = [f"{m['id']} {m['old']} -> {m['new']} (score {m['score']:.1f}, delta {m['delta']:+d})"
                 for m in out]
        emit(args, {"set": which, "moves": out}, "\n".join(lines) or f"(nothing to move in the {which})")
        return
    if not args.why:
        raise WkError("rerank --apply needs --why", code=USAGE,
                      fix=f"wk rerank --apply {' '.join(args.apply)} --why T")
    only = None
    if args.apply != ["all"]:
        known = {r["id"]: r for r in items}
        for cid in args.apply:
            if cid not in known:
                raise WkError(f"{cid} is not in the {which}", code=NOT_FOUND,
                              fix=f"wk rerank --suggest --{which}")
            if score(st.cfg, known[cid]) is None:
                raise WkError(f"{cid} has no score", code=REFUSED,
                              fix=f"wk score {cid} --value N --odds N --cost N --info N --why T")
        only = set(args.apply)
    moves = _moves(st.cfg, items, only)
    if not moves:
        emit(args, {"set": which, "moved": []}, f"(nothing to move in the {which})")
        return
    # Permutation of the scored items over their own slots: the item moving into a slot takes that slot's
    # existing rank value, so no rank is used twice and unscored items keep their ranks and places.
    by_pos = {i + 1: r for i, r in enumerate(items)}
    keys = sorted({r["group"] for r, _, _, _ in moves})
    done = []
    with st.write(keys, "order") as tx:
        for r, old, new, s in moves:
            card = tx.card(r["id"])
            prev = card.fields.get("rank", "")
            card.fields["rank"] = by_pos[new]["rank"]
            tx.put(card, op="order", log=f"queue position {old} -> {new} (score {s:.1f}): {args.why}",
                   event={"why": args.why, "from_rank": prev})
            done.append({"id": r["id"], "old": old, "new": new, "score": s})
    lines = [f"{d['id']} {d['old']} -> {d['new']} (score {d['score']:.1f})" for d in done]
    emit(args, {"set": which, "moved": done}, "\n".join(lines))


def register(add):
    sp = add("score", cmd_score, "score an item: --value/--odds/--cost/--info (1-5) and --mode, journalled with --why")
    sp.add_argument("id")
    for k in FIELDS:
        sp.add_argument(f"--{k}", type=_scale, metavar="N")
    sp.add_argument("--mode", choices=["explore", "exploit"])
    sp.add_argument("--why", required=True)

    sp = add("rerank", cmd_rerank, "suggest or apply moves that sort scored items by score (queue or pool)")
    g = sp.add_mutually_exclusive_group(required=True)
    g.add_argument("--suggest", action="store_true", help="print the moves; change nothing")
    g.add_argument("--apply", nargs="+", metavar="ID", help="ids to rerank among their slots, or 'all'")
    which = sp.add_mutually_exclusive_group()
    which.add_argument("--pool", action="store_true", help="the pool (options) instead of the queue")
    which.add_argument("--queue", action="store_true", help="the queue (open items; the default)")
    sp.add_argument("--why", default=None, help="required with --apply")

    sp = add("changes", cmd_changes, "list state, rank, verdict, confidence, lane, claim and review-due changes")
    sp.add_argument("--since", required=True, metavar="DATE|DURATION", help="YYYY-MM-DD or a duration like 2d")
    sp.add_argument("--id", default=None)
