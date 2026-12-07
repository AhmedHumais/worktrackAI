"""Local map cache `.works/.index/map.json` (gitignored, never format): forward/back links, ref paths and a
tf-idf term index over every card. Rebuilt lazily when the group files change; read commands never fail on it."""
import json
import math
import os
import re

from .card import LIVE_STATES
from .commands.links import parse_refs, parse_related
from .util import atomic_write, sha

VERSION = 1
TERM_RX = re.compile(r"[a-z0-9]{2,}")
STOP = frozenset("""a an and are as at be but by for from has have he her his i if in into is it its of on or our
she so such that the their them then there these they this to was we were what when which who will with you your
not no do does did can could should would may might also than via per""".split())
SKIP_SECTIONS = ("Log", "Links")
ID_FIELDS = (("parent", "parent"), ("blocked-by", "blocked-by"), ("by", "by"), ("evidence", "evidence"),
             ("targets", "targets"))


def _path(st):
    return st.root / ".index" / "map.json"


def _sig(st):
    lines = []
    for key in st.group_keys():
        s = st.group_path(key).stat()
        lines.append(f"{key}:{s.st_size}:{s.st_mtime_ns}")
    return sha("\n".join(lines), 16)


def terms(text):
    return [t for t in TERM_RX.findall((text or "").lower()) if t not in STOP]


def _split(v):
    return [x for x in re.split(r"[,\s]+", v or "") if x]


def build(st):
    forward, paths, docs, df, meta = {}, {}, {}, {}, {}
    cards = []
    for key in st.group_keys():
        for c in st.read_group(key).cards:
            cards.append((key, c))
    ids = {c.id for _, c in cards}
    for key, c in cards:
        f = c.fields
        meta[c.id] = {"group": key, "state": c.state, "live": c.state in LIVE_STATES, "kind": f.get("kind", "work"),
                      "rank": f.get("rank", ""), "title": c.title}
        out = set()
        for field, role in ID_FIELDS:
            for t in _split(f.get(field)):
                out.add((t, role))
        for t in _split(f.get("waits-on")):
            if t in ids:
                out.add((t, "waits-on"))
        for r in parse_related(f.get("related")):
            out.add((r["target"], r["role"] or "related"))
        forward[c.id] = sorted([t, r] for t, r in out)
        for r in parse_refs(f.get("refs")):
            paths.setdefault(r["path"], set()).add(c.id)
        text = [c.title] + [t for name, t in c.section_map().items() if name not in SKIP_SECTIONS]
        tf = {}
        for tm in terms("\n".join(text)):
            tf[tm] = tf.get(tm, 0) + 1
        docs[c.id] = tf
        for tm in tf:
            df[tm] = df.get(tm, 0) + 1
    back = {}
    for src, lst in forward.items():
        for t, r in lst:
            back.setdefault(t, []).append([src, r])
    for lst in back.values():
        lst.sort()
    return {"v": VERSION, "sig": _sig(st), "forward": forward, "back": back,
            "paths": {p: sorted(v) for p, v in paths.items()}, "docs": docs, "df": df, "n": len(docs), "meta": meta}


def rebuild(st):
    data = build(st)
    try:
        atomic_write(_path(st), json.dumps(data, sort_keys=True, ensure_ascii=False), durable=False)
    except OSError:
        pass
    return data


def load(st):
    try:
        data = json.loads(_path(st).read_text(encoding="utf-8"))
        if data.get("v") == VERSION and data.get("sig") == _sig(st):
            return data
    except (OSError, ValueError, AttributeError):
        pass
    return rebuild(st)


def backlinks(st, target):
    return [(s, r) for s, r in load(st)["back"].get(target, [])]


def forward(st, cid):
    return [(t, r) for t, r in load(st)["forward"].get(cid, [])]


def norm_path(st, path):
    p = (path or "").strip()
    if os.path.isabs(p) and st.code_root:
        root = os.path.realpath(st.code_root)
        rp = os.path.realpath(p)
        if rp == root or rp.startswith(root + os.sep):
            p = os.path.relpath(rp, root)
    while p.startswith("./"):
        p = p[2:]
    return p.replace(os.sep, "/")


def items_for_path(st, path):
    p = norm_path(st, path)
    out = set()
    for rp, ids in load(st)["paths"].items():
        d = rp.rstrip("/")
        if d == p.rstrip("/") or p.startswith(d + "/"):
            out.update(ids)
    return sorted(out)


def topic(st, text, k=5, live_only=False):
    data = load(st)
    n, df, meta = data["n"], data["df"], data["meta"]
    q = sorted(set(terms(text)))
    res = []
    for cid, tf in data["docs"].items():
        live = meta[cid]["live"]
        if live_only and not live:
            continue
        s = 0.0
        for tm in q:
            if tm in tf:
                s += (1 + math.log(tf[tm])) * (math.log((n + 1) / (df.get(tm, 0) + 1)) + 1)
        if s > 0:
            res.append((cid, round(s * (1.5 if live and not live_only else 1.0), 4)))
    res.sort(key=lambda x: (-x[1], x[0]))
    return res[:k]
