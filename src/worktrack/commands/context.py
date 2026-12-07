"""`wk context`: the budgeted read an agent starts from (docs/FORMAT.md 15.14). One call returns the item, its
blockers, refs, governing links, children, evidence and siblings in priority order, never more than --budget
tokens, each cut tier closed by a `more: wk <command>` pointer. Library entry point: build()."""
import os
import re

from .. import index
from ..card import LIVE_STATES, SEP
from ..cmdutil import emit
from ..store import Store, card_link, rank_key, row_l0, short_group
from ..util import NOT_FOUND, USAGE, WkError, tokens
from .links import parse_related, ref_status, ref_text

DEFAULT_BUDGET = 1200
LINK_RX = re.compile(r"\]\(([^)\s:]+\.md)(#[^)\s]*)?\)")


def relink(text, root, base):
    """Store-relative Markdown links (`[x](groups/a.md#L3-L9)`) re-based for a reader whose cwd is `base`: relative
    when the store lies under base, else absolute (a linked worktree reading the main checkout's store)."""
    root, base = os.path.realpath(root), os.path.realpath(base)
    inside = root == base or root.startswith(base + os.sep)

    def sub(m):
        full = os.path.join(root, m.group(1))
        p = os.path.relpath(full, base) if inside else full
        return f"]({p.replace(os.sep, '/')}{m.group(2) or ''})"
    return LINK_RX.sub(sub, text)


class Pack:
    """Collects lines under a hard token budget; `more` pointers are reserved before a line is accepted."""

    def __init__(self, budget, fix=None):
        self.budget, self.lines, self.more, self.fix = budget, [], [], fix or (lambda s: s)

    def text(self, extra_lines=(), extra_more=()):
        return "\n".join(self.lines + list(extra_lines) + self.more + list(extra_more))

    def used(self):
        return tokens(self.text()) if (self.lines or self.more) else 0

    def tier(self, lines, ptr):
        """Add lines while they fit; at the first that does not, stop and add the pointer (if it fits)."""
        cut = False
        for ln in lines:
            ln = self.fix(ln)
            if tokens(self.text([ln], [ptr])) <= self.budget:
                self.lines.append(ln)
            else:
                cut = True
                break
        if cut and tokens(self.text(extra_more=[ptr])) <= self.budget:
            self.more.append(ptr)


def _l0(r, tag=""):
    return f"{row_l0(r)}{SEP}{tag + ' ' if tag else ''}{card_link(r)}"


def _live(r):
    return r["state"] in LIVE_STATES


def _order(r):
    return (not r["group"].startswith("registers/"), rank_key(r), r["id"])


def _target_line(rows, tgt, role):
    r = rows.get(tgt)
    if r:
        return _l0(r, role)
    if tgt.startswith("group:"):
        return f"- {role} {tgt}{SEP}wk context {tgt}"
    return None if tgt == "project" else f"- {role} {tgt}"


def _tier_b(st, rows, cid, seen):
    r = rows[cid]
    lines = []
    for field, role in (("blocked-by", "blocked-by"), ("waits-on", "waits-on")):
        for t in index._split(r.get(field)):
            if t in rows and t not in seen:
                seen.add(t)
                lines.append(_l0(rows[t], role))
    p, guard = r.get("parent"), set()
    while p and p in rows and p not in guard:
        guard.add(p)
        if p not in seen:
            seen.add(p)
            lines.append(_l0(rows[p], "parent"))
        p = rows[p].get("parent")
    return lines


def _tier_d(st, rows, cid, seen, card=None):
    lines = []
    rel = [(x["target"], x["role"] or "related") for x in parse_related(card.fields.get("related"))] if card else []
    back = [(s, r) for s, r in index.backlinks(st, cid) if r not in ("parent", "targets")]
    back = sorted(back, key=lambda sr: _order(rows[sr[0]]) if sr[0] in rows else (True, 0, sr[0]))
    for t, role in rel + [(s, f"linked-from {r}") for s, r in back]:
        if t in seen:
            continue
        ln = _target_line(rows, t, role)
        if ln:
            seen.add(t)
            lines.append(ln)
    return lines


def _tier_f(st, rows, cid, seen):
    from .registry import linked
    items, _ = linked(st, cid)
    out, got = [], set()
    for it in items:
        key = it["series"] or it["id"]
        if it["superseded_by"] or key in got:
            continue
        got.add(key)
        r = rows.get(it["id"])
        out.append(f"- evidence {it['id']}{SEP}{it['verdict'] or '-'}{SEP}{it['metrics'] or '-'}{SEP}{it['what']}"
                   + (f"{SEP}{card_link(r)}" if r else ""))
    return out


def _item(st, pack, rows, cid):
    key = rows[cid]["group"]
    card = st.read_group(key).get(cid)
    ptr = f"more: wk show {cid} -l 2"
    seen = {cid}
    # a) the item: heading, state line, the whole Summary, close-when status, Resume, then the other structured
    # lines. Imported items carry their substance in the Summary, so it comes before anything else.
    struct = card.struct_lines()
    a = [f"## {card.id} · {card.title} {card_link(rows[cid])}"] + struct[:1]
    summary = card.sections.get("Summary", "").strip()
    if summary:
        a += ["summary:"] + summary.split("\n")
    if card.when:
        open_when = [w for w in card.when if not w[0]]
        a.append(f"close-when: {len(card.when) - len(open_when)}/{len(card.when)} proven")
        a += [f"- [ ] {w[1]}" for w in open_when]
    resume = card.sections.get("Resume", "").strip()
    if resume:
        a += ["resume:"] + resume.split("\n")
    a += struct[1:]
    pack.tier(a, ptr)
    pack.tier(_tier_b(st, rows, cid, seen), ptr)
    refs = [f"- ref {ref_text(r)}{SEP}{s}" + (f" -> #{na}" if na else "") for r, s, na in ref_status(st, card)]
    pack.tier(refs, ptr)
    pack.tier(_tier_d(st, rows, cid, seen, card), ptr)
    kids = sorted((r for r in rows.values() if r.get("parent") == cid and r["id"] not in seen),
                  key=lambda r: (not _live(r), rank_key(r), r["id"]))
    seen.update(r["id"] for r in kids)
    pack.tier([_l0(r, "child") for r in kids], f"more: wk ls --all --group {short_group(key)}")
    pack.tier(_tier_f(st, rows, cid, seen), f"more: wk evidence ls --target {cid}")
    # g) siblings, lowest priority: the nearest few by rank ([budgets] context_siblings), the rest behind "more:"
    sib = sorted((r for r in rows.values() if r["group"] == key and _live(r) and r["id"] not in seen),
                 key=lambda r: (rank_key(r), r["id"]))
    ids = [r["id"] for r in sorted(rows.values(), key=lambda r: (rank_key(r), r["id"])) if r["group"] == key]
    pos = ids.index(cid) if cid in ids else 0
    sib.sort(key=lambda r: (abs(ids.index(r["id"]) - pos), rank_key(r), r["id"]))
    cap = max(0, int(st.cfg["budgets"].get("context_siblings", 5)))
    ptr = f"more: wk ls --group {short_group(key)}"
    pack.tier([_l0(r, "sibling") for r in sib[:cap]], ptr)
    if len(sib) > cap and ptr not in pack.more and tokens(pack.text(extra_more=[ptr])) <= pack.budget:
        pack.more.append(ptr)


def _group(st, pack, rows, g):
    key = st.norm_group(g)
    if key not in st.group_keys():
        raise WkError(f"no group {g}", code=NOT_FOUND, fix="wk groups   (lists the groups)")
    sg = short_group(key)
    members = sorted((r for r in rows.values() if r["group"] == key), key=lambda r: (rank_key(r), r["id"]))
    live = [r for r in members if _live(r)]
    pack.tier([f"# group {sg}: {len(live)} live of {len(members)}"], f"more: wk ls --group {sg}")
    pack.tier([_l0(r) for r in live], f"more: wk ls --group {sg}")
    back = [(s, role) for s, role in index.backlinks(st, f"group:{sg}") if s in rows]
    pack.tier([_l0(rows[s], f"linked-from {role}") for s, role in sorted(back, key=lambda x: x[0])],
              f"more: wk ls --group {sg}")


def _topic(st, pack, rows, text):
    hits = index.topic(st, text, k=5)
    ptr = f'more: wk find "{text}"'
    pack.tier([f"{score:.4f}{SEP}{_l0(rows[cid])}" for cid, score in hits if cid in rows], ptr)
    if hits and hits[0][0] in rows:
        top = hits[0][0]
        seen = {h[0] for h in hits}
        card = st.read_group(rows[top]["group"]).get(top)
        pack.tier(_tier_b(st, rows, top, seen), f"more: wk context {top}")
        pack.tier(_tier_d(st, rows, top, seen, card), f"more: wk context {top}")


def _path(st, pack, rows, path):
    ids = [i for i in index.items_for_path(st, path) if i in rows and _live(rows[i])]
    ids.sort(key=lambda i: _order(rows[i]))
    pack.tier([_l0(rows[i]) for i in ids], f"more: wk find {index.norm_path(st, path)}")


def _entry(st, pack):
    p = st.root / "INDEX.md"
    text = p.read_text(encoding="utf-8") if p.exists() else st.render_index()
    pack.tier(text.rstrip("\n").split("\n"), "more: wk ls")


def build(st, target=None, topic=None, path=None, budget=DEFAULT_BUDGET, link_base=None):
    """{"target", "budget", "used", "lines", "more"}: the context for one item, group:<g>, --topic or --path;
    none of them gives the INDEX.md entry view. `used` never exceeds `budget`. With `link_base` (the reader's cwd)
    the card links are re-based so they resolve from there; the budget is applied after re-basing."""
    if sum(x is not None for x in (target, topic, path)) > 1:
        raise WkError("give at most one of <id|group:g>, --topic, --path", code=USAGE, fix="wk context <id>")
    pack, rows = Pack(int(budget), (lambda s: relink(s, st.root, link_base)) if link_base else None), st.all_rows()
    if target is not None and target.startswith("group:"):
        _group(st, pack, rows, target[6:])
    elif target is not None:
        if target not in rows:
            raise WkError(f"no item {target}", code=NOT_FOUND, fix=f"wk find {target}   (or: wk ls --all)")
        _item(st, pack, rows, target)
    elif topic is not None:
        _topic(st, pack, rows, topic)
    elif path is not None:
        _path(st, pack, rows, path)
    else:
        _entry(st, pack)
    name = target or (f"topic:{topic}" if topic is not None else f"path:{path}" if path is not None else "index")
    return {"target": name, "budget": int(budget), "used": pack.used(), "lines": pack.lines, "more": pack.more}


def cmd_context(args):
    st = Store.discover()
    data = build(st, args.target, args.topic, args.path, args.budget, link_base=os.getcwd())
    emit(args, data, "\n".join(data["lines"] + data["more"]) or "(nothing)")


def register(add):
    sp = add("context", cmd_context, "budgeted context for an item, group:<g>, --topic or --path (no argument: the entry index)")
    sp.add_argument("target", nargs="?", help="<id> or group:<g>")
    sp.add_argument("--topic", "-t")
    sp.add_argument("--path", "-P")
    sp.add_argument("--budget", "-b", type=int, default=DEFAULT_BUDGET, help=f"token budget (default {DEFAULT_BUDGET})")
