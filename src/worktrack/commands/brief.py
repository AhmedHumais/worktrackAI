"""`wk brief <id>`: the agent brief for one item. A `governing:` block comes first and names every decision, limit or
standing item that governs the item: linked to it, to an ancestor (parent chain) or to its group, in either
direction. The rest of the budget goes to `wk context`. The brief never exceeds [budgets] brief_tokens; the
governing block is never cut short (titles drop first, then the lines merge, but every id stays)."""
import os

from .. import index
from ..cmdutil import emit
from ..store import Store, card_link, rank_key, short_group
from ..util import NOT_FOUND, USAGE, WkError, tokens
from .context import build as context_build, relink

GOV_KINDS = ("decision", "limit", "standing")
GOV_GROUPS = tuple(f"registers/{k}" for k in GOV_KINDS)
TITLE_CHARS = 80


def is_governing(r):
    """A decision, limit or standing rule that still governs: superseded, dropped or duplicate ones do not."""
    if r.get("state") in ("superseded", "dropped", "duplicate"):
        return False
    return r.get("kind") in GOV_KINDS or r.get("group", "").startswith(GOV_GROUPS)


def _linked(st, rows, target):
    """Ids linked to target in either direction (its own links and the links that point at it)."""
    out = {x for x, _ in index.forward(st, target)} | {s for s, _ in index.backlinks(st, target)}
    return {x for x in out if x in rows}


def governing(st, rows, cid):
    """[id] of the governing items, nearest first: tier 0 the item (and itself, if it is one), tier 1 its
    ancestors, tier 2 its group. Ties sort by rank, then id, so the output is deterministic."""
    found = {}
    if is_governing(rows[cid]):
        found[cid] = 0
    chain, guard, p = [], {cid}, rows[cid].get("parent", "")
    while p and p in rows and p not in guard:
        guard.add(p)
        chain.append(p)
        p = rows[p].get("parent", "")
    tiers = [(cid, 0)] + [(a, 1) for a in chain] + [(f"group:{short_group(rows[cid]['group'])}", 2)]
    for target, tier in tiers:
        for x in sorted(_linked(st, rows, target)):
            if is_governing(rows[x]) and x not in found:
                found[x] = tier
    return [x for x, _ in sorted(found.items(), key=lambda kv: (kv[1], rank_key(rows[kv[0]]), kv[0]))]


def _block(st, rows, ids, form, link_base):
    if not ids:
        return ["governing: none"]
    if form == "line":
        return ["governing: " + " ".join(ids)]
    out = ["governing:"]
    for x in ids:
        if form == "full":
            r = rows[x]
            title = " ".join(r["title"].split())[:TITLE_CHARS]
            ln = f"- {x} {title} {card_link(r)}"
        else:
            ln = f"- {x}"
        out.append(relink(ln, st.root, link_base) if link_base else ln)
    return out


def _head(st, rows, ids, budget, link_base):
    """The most detailed governing block that fits: full lines, then ids only, then one line of ids."""
    for form in ("full", "ids", "line"):
        block = _block(st, rows, ids, form, link_base)
        if tokens("\n".join(block)) <= budget:
            return block
    raise WkError(f"the governing block ({len(ids)} ids) does not fit in {budget} tokens",
                  code=USAGE,
                  fix="raise [budgets] brief_tokens in .works/config.toml")


def build(st, cid, budget=None, link_base=None):
    """{"id", "budget", "used", "governing", "lines", "more"}: `used` = tokens of the whole text <= budget."""
    rows = st.all_rows()
    if cid not in rows:
        raise WkError(f"no item {cid}", code=NOT_FOUND, fix=f"wk find {cid}   (or: wk ls --all)")
    budget = max(0, int(budget if budget is not None else st.cfg["budgets"].get("brief_tokens", 4000)))
    gov = governing(st, rows, cid)
    head = _head(st, rows, gov, budget, link_base)
    rem = budget - tokens("\n".join(head)) - 1  # one newline joins the block to the context
    while True:
        ctx = context_build(st, cid, budget=max(rem, 0), link_base=link_base)
        lines, more = head + ctx["lines"], ctx["more"]
        used = tokens("\n".join(lines + more))
        if used <= budget or rem <= 0:
            break
        rem -= used - budget
    return {"id": cid, "budget": budget, "used": used, "governing": gov, "lines": lines, "more": more}


def cmd_brief(args):
    st = Store.discover()
    data = build(st, args.id, args.budget, link_base=os.getcwd())
    emit(args, data, "\n".join(data["lines"] + data["more"]))


def register(add):
    sp = add("brief", cmd_brief, "agent brief for one item: its governing decisions first, then the budgeted context")
    sp.add_argument("id", help="item id")
    sp.add_argument("--budget", "-b", type=int, default=None,
                    help="token budget (default [budgets] brief_tokens, 4000)")
