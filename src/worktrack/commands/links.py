"""links commands (docs/FORMAT.md 15.14): `wk link`, `wk unlink`, and the anchor machinery behind
`refs:` (parse, render, resolve, relocate). `wk check` and `wk fsck --repair` use resolve()."""
import hashlib
import os
import re
import unicodedata

from .. import gitinfo
from ..card import clean
from ..cmdutil import card_write, check_rev, emit
from ..store import Store, short_group
from ..util import NOT_FOUND, REFUSED, USAGE, WkError

REF_RX = re.compile(r"\[([^\]]*)\]\(([^)#\s]*)(?:#([^)\s]*))?\)(?: h=([0-9a-f]{8}))?( ext)?")
RANGE_RX = re.compile(r"^L(\d+)(?:-L(\d+))?$")
HEAD_RX = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
ROLES = ["implements", "tests", "documents", "caused-by"]


# --- refs: parse / render -------------------------------------------------------------------
def parse_refs(value):
    """The `refs` line value -> [{label, path, anchor, h}] (anchor "" for the whole file, h None if absent)."""
    return [{"label": m.group(1), "path": m.group(2), "anchor": m.group(3) or "", "h": m.group(4),
             **({"ext": True} if m.group(5) else {})}
            for m in REF_RX.finditer(value or "")]


def render_refs(refs):
    return "; ".join(f"[{r['label']}]({r['path']}{'#' + r['anchor'] if r['anchor'] else ''})"
                     + (f" h={r['h']}" if r.get("h") else "") + (" ext" if r.get("ext") else "") for r in refs)


def ref_text(ref):
    """`path:<a>` (or `path`) for plain-text output."""
    a = ref["anchor"]
    m = RANGE_RX.match(a or "")
    return f"{ref['path']}:{m.group(1)}" if m else (f"{ref['path']}#{a}" if a else ref["path"])


# --- anchors --------------------------------------------------------------------------------
def slug(heading):
    """GitHub-style heading slug: lower case, spaces to `-`, punctuation removed."""
    out = []
    for ch in heading.strip().lower():
        if ch in " -":
            out.append("-" if ch == " " else ch)
        elif ch == "_" or unicodedata.category(ch)[0] in "LN" or unicodedata.category(ch) == "Mn":
            out.append(ch)
    return "".join(out)


def _hash(lines):
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()[:8]


def read_lines(path):
    text = path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return lines


def headings(lines):
    """[(slug with GitHub duplicate suffix, level, 0-based line)] outside code fences."""
    out, seen, fence = [], {}, False
    for i, ln in enumerate(lines):
        if ln.lstrip().startswith(("```", "~~~")):
            fence = not fence
            continue
        m = None if fence else HEAD_RX.match(ln)
        if m:
            base = slug(m.group(2))
            n = seen.get(base, 0)
            seen[base] = n + 1
            out.append((base if n == 0 else f"{base}-{n}", len(m.group(1)), i))
    return out


def section_span(lines, anchor):
    """(start, end) 0-based, end exclusive, of the heading section `anchor`; None if absent."""
    hs = headings(lines)
    for k, (s, lvl, i) in enumerate(hs):
        if s == anchor:
            end = len(lines)
            for s2, lvl2, j in hs[k + 1:]:
                if lvl2 <= lvl:
                    end = j
                    break
            return i, end
    return None


def span(lines, anchor):
    """(start, end) 0-based end-exclusive for an anchor, or None when it does not resolve."""
    if not anchor:
        return 0, len(lines)
    m = RANGE_RX.match(anchor)
    if m:
        a = int(m.group(1))
        b = int(m.group(2) or a)
        if a < 1 or b < a or b > len(lines):
            return None
        return a - 1, b
    return section_span(lines, anchor)


def is_external(code_root, path):
    """True for an absolute path or a path that leaves the code root (a sibling repository)."""
    if os.path.isabs(path):
        return True
    root = os.path.realpath(code_root)
    p = os.path.realpath(os.path.join(root, path))
    return not (p == root or p.startswith(root + os.sep))


def make_anchor_hash(code_root, path, anchor, ext=False):
    """h of the anchored span; raises WkError when the file or the anchor does not resolve."""
    f = _file(code_root, path, ext)
    if f is None:
        raise WkError(f"{path}: not a file in the code repository", code=REFUSED,
                      fix="give the path relative to the code repository root of an existing file")
    lines = read_lines(f)
    sp = span(lines, anchor)
    if sp is None:
        raise WkError(f"{path}#{anchor}: the anchor does not resolve in the file ({len(lines)} lines)", code=REFUSED,
                      fix="use #L<a>-L<b>, #L<a>, a heading slug, or no anchor")
    return _hash(lines[sp[0]:sp[1]])


def _file(code_root, path, ext=False):
    """The file of a ref. An internal ref must stay inside the code root; an external one (FORMAT 15.17)
    may be absolute or outside it."""
    if not code_root or not path or (os.path.isabs(path) and not ext):
        return None
    root = os.path.realpath(code_root)
    p = os.path.realpath(os.path.join(root, path))
    if not ext and p != root and not p.startswith(root + os.sep):
        return None
    from pathlib import Path
    return Path(p) if os.path.isfile(p) else None


def resolve(code_root, ref):
    """Re-resolve one ref: (status, new_anchor or None, excerpt lines).
    status: ok | moved (new_anchor is the relocated anchor) | broken | missing (file gone)
    | unreachable (an external ref whose file is not here: info only)."""
    ext = bool(ref.get("ext"))
    f = _file(code_root, ref["path"], ext)
    if f is None:
        return ("unreachable" if ext else "missing"), None, []
    lines = read_lines(f)
    anchor, h = ref["anchor"], ref.get("h")
    sp = span(lines, anchor)
    m = RANGE_RX.match(anchor or "")
    if not m:  # whole file or a heading: it resolves where it is (the hash is a drift marker only)
        return ("ok", None, lines[sp[0]:sp[1]]) if sp else ("broken", None, [])
    if sp and (h is None or _hash(lines[sp[0]:sp[1]]) == h):
        return "ok", None, lines[sp[0]:sp[1]]
    n = int(m.group(2) or m.group(1)) - int(m.group(1)) + 1
    old = int(m.group(1)) - 1
    if h:
        hits = [i for i in range(len(lines) - n + 1) if _hash(lines[i:i + n]) == h]
        if hits:
            i = min(hits, key=lambda x: abs(x - old))
            a = f"L{i + 1}" if n == 1 else f"L{i + 1}-L{i + n}"
            return "moved", a, lines[i:i + n]
    want = slug(ref.get("label") or "")
    hs = section_span(lines, want) if want else None
    if hs:
        return "moved", want, lines[hs[0]:hs[1]]
    return "broken", None, []


def _fresh_h(code_root, path, anchor, ext=False):
    f = _file(code_root, path, ext)
    lines = read_lines(f)
    sp = span(lines, anchor)
    return _hash(lines[sp[0]:sp[1]])


# --- related --------------------------------------------------------------------------------
def parse_related(value):
    out = []
    for part in (value or "").split(","):
        part = part.strip()
        m = re.match(r"^(\S+?)(?: \((.*)\))?$", part)
        if m:
            out.append({"target": m.group(1), "role": m.group(2) or ""})
    return out


def render_related(items):
    return ", ".join(i["target"] + (f" ({i['role']})" if i["role"] else "") for i in items)


# --- commands -------------------------------------------------------------------------------
def _split_ref(spec):
    path, _, anchor = spec.partition("#")
    return path.strip(), anchor.strip()


def cmd_link(args):
    st = Store.discover()
    if bool(args.ref) == bool(args.related):
        raise WkError("give exactly one of --ref or --related", code=USAGE,
                      fix=f"wk link {args.id} --ref \"<path>[#anchor]\"   or   wk link {args.id} --related <id|group:g> [--role R]")
    if args.ref:
        path, anchor = _split_ref(args.ref)
        if any(c in path for c in ");[]") or any(c.isspace() for c in path):
            raise WkError(f"path '{path}' has characters a ref cannot hold", code=REFUSED,
                          fix="rename the file or link a neighbouring one")
        if anchor and not (RANGE_RX.match(anchor) or re.match(r"^[^\s)]+$", anchor)):
            raise WkError(f"anchor '{anchor}' is not valid", code=REFUSED, fix="use L<a>-L<b>, L<a> or a heading slug")
        ext = False
        if st.code_root and os.path.isabs(path):
            real = os.path.realpath(path)
            root = os.path.realpath(st.code_root)
            if real == root or real.startswith(root + os.sep):
                path = os.path.relpath(real, root)  # an absolute path inside the code root is stored relative
        if st.code_root and is_external(st.code_root, path):
            ext = True
        h = make_anchor_hash(st.code_root, path, anchor, ext)
        label = clean(args.label or os.path.basename(path)).replace("]", ")")
        new = {"label": label, "path": path, "anchor": anchor, "h": h, **({"ext": True} if ext else {})}
        key = "refs"
    else:
        tgt = args.related
        if tgt.startswith("group:"):
            g = tgt[6:]
            if g not in {short_group(k) for k in st.group_keys()}:
                raise WkError(f"no group {g}", code=NOT_FOUND, fix="wk groups   (lists the groups)")
        elif tgt not in st.all_rows():
            raise WkError(f"no item {tgt}", code=NOT_FOUND, fix=f"wk find {tgt}   (or: wk ls --all)")
        if tgt == args.id:
            raise WkError("an item cannot be related to itself", code=REFUSED, fix=f"wk link {args.id} --related <other id>")
        role = clean(args.role or "").replace(",", " ").replace("(", "").replace(")", "")
        new = {"target": tgt, "role": role}
        key = "related"

    def fn(tx, card):
        check_rev(card, args.if_rev)
        if key == "refs":
            cur = parse_refs(card.fields.get("refs"))
            if any(r["path"] == new["path"] and r["anchor"] == new["anchor"] for r in cur):
                raise WkError(f"{card.id} already has the ref {new['path']}#{new['anchor']}", code=REFUSED,
                              fix=f"wk unlink {card.id} --ref \"{new['path']}#{new['anchor']}\" --why \"<why>\"   (then link again)")
            card.fields["refs"] = render_refs(cur + [new])
            log = f"ref {ref_text(new)}" + (f": {args.why}" if args.why else "")
        else:
            cur = parse_related(card.fields.get("related"))
            if any(r["target"] == new["target"] and r["role"] == new["role"] for r in cur):
                raise WkError(f"{card.id} is already related to {new['target']}", code=REFUSED,
                              fix=f"wk unlink {card.id} --related {new['target']} --why \"<why>\"")
            card.fields["related"] = render_related(cur + [new])
            log = f"related {new['target']}" + (f" ({new['role']})" if new["role"] else "")
        ev = {"link": dict(new)}
        if args.why:
            ev["why"] = args.why
        return tx.put(card, op="link", log=log, event=ev)
    c = card_write(st, args.id, "link", fn)
    emit(args, {"id": c.id, "rev": c.rev, "link": new}, f"{c.id} linked: " + (ref_text(new) if key == "refs" else new["target"]))


def cmd_unlink(args):
    st = Store.discover()
    if bool(args.ref) == bool(args.related):
        raise WkError("give exactly one of --ref or --related", code=USAGE,
                      fix=f"wk unlink {args.id} --ref \"<path#anchor>\" --why \"<why>\"")
    if not args.why:
        what = f'--ref "{args.ref}"' if args.ref else f"--related {args.related}"
        raise WkError("unlink needs --why (nothing is removed without a reason)", code=REFUSED,
                      fix=f'wk unlink {args.id} {what} --why "<why>"')

    def fn(tx, card):
        check_rev(card, args.if_rev)
        if args.ref:
            path, anchor = _split_ref(args.ref)
            cur = parse_refs(card.fields.get("refs"))
            hit = [r for r in cur if r["path"] == path and (not anchor or r["anchor"] == anchor)]
            if len(hit) != 1:
                raise WkError(f"{card.id}: {'no' if not hit else 'several'} ref matches {args.ref}", code=NOT_FOUND,
                              fix=f"wk show {card.id}   (refs line); give path#anchor exactly")
            rest = [r for r in cur if r is not hit[0]]
            if rest:
                card.fields["refs"] = render_refs(rest)
            else:
                card.fields.pop("refs", None)
            gone = ref_text(hit[0])
        else:
            cur = parse_related(card.fields.get("related"))
            hit = [r for r in cur if r["target"] == args.related]
            if not hit:
                raise WkError(f"{card.id} is not related to {args.related}", code=NOT_FOUND, fix=f"wk show {card.id}")
            rest = [r for r in cur if r["target"] != args.related]
            if rest:
                card.fields["related"] = render_related(rest)
            else:
                card.fields.pop("related", None)
            gone = args.related
        return tx.put(card, op="unlink", log=f"unlinked {gone}: {args.why}", event={"why": args.why, "unlink": gone})
    c = card_write(st, args.id, "unlink", fn)
    emit(args, {"id": c.id, "rev": c.rev}, f"{c.id} unlinked")


# --- check / fsck hooks ---------------------------------------------------------------------
def ref_status(st, card):
    """[(ref, status, new_anchor)] for every ref of a card (empty outside a code repository)."""
    if not st.code_root:
        return []
    return [(r,) + resolve(st.code_root, r)[:2] for r in parse_refs(card.fields.get("refs"))]


def relocate_refs(st):
    """`wk fsck --repair`: write the relocated anchors (op ref-relocate). Returns the repaired lines."""
    if not st.code_root:
        return []
    todo = {}
    for key in st.group_keys():
        for c in st.read_group(key).cards:
            if c.fields.get("refs") and c.fields.get("hash") == c.struct_hash() and any(
                    s == "moved" for _, s, _ in ref_status(st, c)):
                todo.setdefault(key, []).append(c.id)
    done = []
    for key, ids in todo.items():
        with st.write([key], "ref-relocate") as tx:
            for cid in ids:
                card = tx.card(cid)
                refs, notes = parse_refs(card.fields.get("refs")), []
                for r in refs:
                    status, na, _ = resolve(st.code_root, r)
                    if status != "moved":
                        continue
                    old = r["anchor"]
                    r["anchor"] = na
                    r["h"] = _fresh_h(st.code_root, r["path"], na, r.get("ext"))
                    notes.append(f"{r['path']}#{old} -> #{na}")
                card.fields["refs"] = render_refs(refs)
                why = "anchor relocated: " + "; ".join(notes)
                tx.put(card, op="ref-relocate", log=why, event={"why": why})
                done.append(f"{cid}: {why}")
    return done


def register(add):
    sp = add("link", cmd_link, "link an item to a file span (--ref path[#anchor]) or to another item/group (--related)")
    sp.add_argument("id")
    sp.add_argument("--ref", help="path relative to the code repository root, with optional #L<a>-L<b>, #L<a> or #<heading-slug>; "
                    "an absolute path or one outside the root (a sibling repository) is stored as written and flagged external")
    sp.add_argument("--label")
    sp.add_argument("--related", help="<id> or group:<g>")
    sp.add_argument("--role", help="implements | tests | documents | caused-by | free text")
    sp.add_argument("--why")
    sp.add_argument("--if-rev", type=int)
    sp = add("unlink", cmd_unlink, "remove a ref or related link (needs --why)")
    sp.add_argument("id")
    sp.add_argument("--ref", help="<path#anchor>")
    sp.add_argument("--related", help="<id|group:g>")
    sp.add_argument("--why")
    sp.add_argument("--if-rev", type=int)
