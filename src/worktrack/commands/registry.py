"""evidence registry commands (docs/FORMAT.md 15.13): wk measure, wk evidence ls|show|compare.

A record logs one measurement or piece of evidence once (state `record`, kind `evidence`), with the
conditions and the method needed to reproduce it, linked to any number of targets. It is append-only:
a correction is a new record with `supersedes`. `wk evidence` itself is registered by research.py (the
hypothesis form); its ls|show|compare forms dispatch to this module."""
import argparse
import datetime as dt
import os
import platform
import re
import socket
import sys

from .. import __version__, gitinfo, ids
from ..card import RECORD_STATE, Card, clean
from ..cmdutil import emit, me
from ..store import Store, short_group
from ..util import NOT_FOUND, REFUSED, USAGE, WkError, iso, now, one_line, parse_duration, parse_ts, sha

ETYPES = ["measurement", "test-run", "benchmark", "observation", "log", "review"]
VERDICTS = ["pass", "fail", "info"]
KEY_RX = re.compile(r"^[A-Za-z0-9_./-]+$")
KEY_CHARSET = "A-Z a-z 0-9 _ . - /"
REMOTE_RX = re.compile(r"^([^\s:;/#=]+):([^\s;#]+)$")
COND_KEY_RX = re.compile(r"^[A-Za-z0-9_.-]+$")
METRIC_RX = re.compile(r"^(-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)([A-Za-z%µμ°]*(?:/[A-Za-z]+)?)$")
IGNORED_CONDS = ("date", "by", "commit", "dirty")  # a differing value of these never makes records incomparable
SHOW_MAX = 10


# --- parsing helpers -----------------------------------------------------------------------
def _split_kv(spec, what, fix):
    k, sep, v = str(spec).partition("=")
    if not sep or not k.strip() or not v.strip():
        raise WkError(f"{what} '{spec}' is not key=value", code=REFUSED, fix=fix)
    return k.strip(), v.strip()


def parse_metrics(s):
    """'p50=53us p99=0.61ms loss=0/4492' -> [(key, raw value, number or None, unit)] in order."""
    out = []
    for tok in (s or "").split():
        k, _, v = tok.partition("=")
        m = METRIC_RX.match(v)
        out.append((k, v, float(m.group(1)) if m else None, m.group(2) if m else ""))
    return out


def parse_conditions(s):
    """'k=v; k=v' -> {k: v} in order."""
    out = {}
    for part in (s or "").split(";"):
        k, sep, v = part.strip().partition("=")
        if sep and k.strip():
            out[k.strip()] = v.strip()
    return out


def _targets_of(card):
    return [t.strip() for t in card.fields.get("targets", "").split(",") if t.strip()]


def _file_sha16(path):
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def _stored_path(st, p):
    """The path as recorded: relative to the code repository when inside it, else absolute."""
    real = os.path.realpath(os.path.join(st.cwd, p))
    top = os.path.realpath(st.code_root) if st.code_root else None
    if top and (real == top or real.startswith(top + os.sep)):
        return os.path.relpath(real, top)
    return real


def _is_url(p):
    return bool(re.match(r"^[a-z][a-z0-9+.-]*://", p))


def _artifact_entry(st, spec):
    if _is_url(spec):
        return clean(spec)
    real = os.path.join(st.cwd, spec)
    if not os.path.exists(real):
        raise WkError(f"artifact {spec} does not exist", code=REFUSED,
                      fix="pass an existing file or directory, or a URL: --artifact <path|url>")
    path = _stored_path(st, spec)
    if os.path.isfile(real):
        return f"{path} sha256:{_file_sha16(real)} size:{os.path.getsize(real)}"
    return path


def _remote_entry(spec):
    """`host:path[#sha256=<hex>]` -> `remote://host:path unverified` or `remote://host:path claimed-sha256:<hex>`.
    The scheme makes older wk versions treat it as a URL (never read, never an error)."""
    fix = "wk measure ... --artifact-remote <host>:<path>[#sha256=<hex>]"
    loc, sep, h = str(spec).partition("#")
    m = REMOTE_RX.match(loc)
    if not m or (sep and not re.match(r"^sha256=[0-9A-Fa-f]{16,64}$", h)):
        raise WkError(f"remote artifact '{spec}' is not host:path[#sha256=<16-64 hex>] (no spaces, ';' or '#' in the path)",
                      code=REFUSED, fix=fix)
    base = f"remote://{m.group(1)}:{m.group(2)}"
    return f"{base} claimed-sha256:{h[7:].lower()}" if sep else f"{base} unverified"


def auto_conditions(st, t):
    """Conditions captured by `wk measure` (a missing one is left out, never guessed)."""
    c = {}
    if st.code_root:
        head = gitinfo.resolve_commit(st.cwd, "HEAD")
        if head:
            c["commit"] = head[:12]
        c["dirty"] = "yes" if gitinfo.state(st.cwd).get("dirty_count") else "no"
        br = gitinfo.branch(st.cwd)
        if br:
            c["branch"] = br
    c["host"] = socket.gethostname()
    c["os"] = f"{platform.system()} {platform.release()}"
    c["python"] = sys.version.split()[0]
    c["wk"] = __version__
    c["date"] = iso(t)
    c["by"] = me(st)
    return {k: v.replace(";", ",") for k, v in c.items() if v}


# --- records -------------------------------------------------------------------------------
def records(st):
    """Every evidence record, as [(Card, group key)], newest first."""
    out = []
    for key in st.group_keys():
        if key.startswith("evidence/"):
            out += [(c, key) for c in st.read_group(key).cards if c.state == RECORD_STATE]
    out.sort(key=lambda x: (x[0].fields.get("created", ""), x[0].id), reverse=True)
    return out


def superseded_by(recs):
    out = {}
    for c, _ in recs:
        s = c.fields.get("supersedes")
        if s:
            out.setdefault(s, []).append(c.id)
    return out


def _norm_target(st, rows, spec):
    spec = spec.strip()
    if spec == "project":
        return spec
    if spec.startswith("group:"):
        key = st.norm_group(spec[len("group:"):])
        if key not in st.group_keys():
            raise WkError(f"no group '{short_group(key)}'", code=NOT_FOUND, fix="wk ls --all   (lists groups and items)")
        return "group:" + short_group(key)
    if spec not in rows:
        st.group_of(spec)  # the not-found error with its fix
    return spec


def _need_record(rows, rid, what):
    r = rows.get(rid)
    if r is None or r["state"] != RECORD_STATE:
        raise WkError(f"{what} {rid} is not an evidence record", code=REFUSED, fix="wk evidence ls")
    return r


def create_record(st, what, fields, sections=None, auto=True):
    """Create one evidence record (op `measure`) and return (card, group key, (first line, last line)).

    fields (all optional but `targets`): etype, area, targets (list or comma string), series, baseline,
    supersedes, metrics (list of 'k=v[unit]' or a string), criterion, verdict (pass|fail|info), conditions
    (dict, list of 'k=v' or a string; added after the auto-captured ones), method, script (path of an
    existing file; stored with its hash), artifacts (list of paths or URLs), created (UTC ISO time, used
    by the importer), source. sections: {"Result": ..., "Caveats": ...}. auto=False skips the capture."""
    f = dict(fields or {})
    rows = st.all_rows()
    t = parse_ts(f["created"]) if f.get("created") else now()
    etype = f.get("etype") or "measurement"
    if etype not in ETYPES:
        raise WkError(f"unknown record type '{etype}'", code=USAGE, fix=f"use one of: {', '.join(ETYPES)}")
    verdict = f.get("verdict") or "info"
    if verdict not in VERDICTS:
        raise WkError(f"bad verdict '{verdict}'", code=USAGE, fix=f"use one of: {', '.join(VERDICTS)}")
    targets = f.get("targets") or []
    if isinstance(targets, str):
        targets = targets.replace(",", " ").split()
    if not targets:
        raise WkError("a record needs at least one target", code=USAGE,
                      fix=f"wk measure \"{what}\" --targets <item-id|group:<g>|project> ...")
    targets = list(dict.fromkeys(_norm_target(st, rows, x) for x in targets))
    for k in ("baseline", "supersedes"):
        if f.get(k):
            _need_record(rows, f[k], k)
    metrics = f.get("metrics") or []
    if isinstance(metrics, str):
        metrics = metrics.split()
    mfix = f"wk measure \"{what}\" --metric p99=0.61ms ..."
    mparts = []
    for m in metrics:
        k, v = _split_kv(m, "metric", mfix)
        if not KEY_RX.match(k):
            bad = "".join(dict.fromkeys(ch for ch in k if not KEY_RX.match(ch)))
            raise WkError(f"bad metric key '{k}' (not allowed: {bad!r}; allowed characters: {KEY_CHARSET}, no spaces)",
                          code=REFUSED, fix=f"rename the key to use only {KEY_CHARSET}: " + mfix)
        if " " in v:
            raise WkError(f"bad metric '{m}' (key '{k}': no spaces in the value)", code=REFUSED, fix=mfix)
        mparts.append(f"{k}={v}")
    captured = auto_conditions(st, t) if auto else {}
    user = f.get("conditions") or {}
    if isinstance(user, str):
        user = parse_conditions(user)
    elif not isinstance(user, dict):
        user = dict(_split_kv(x, "condition", f"wk measure \"{what}\" --cond key=value") for x in user)
    for k, v in user.items():
        if not COND_KEY_RX.match(k) or ";" in v or ";" in k:
            raise WkError(f"bad condition '{k}={v}' (key [A-Za-z0-9_.-]+, no ';' in the value)", code=REFUSED,
                          fix=f"wk measure \"{what}\" --cond key=value")
    conds = {**captured, **user}
    script = ""
    if f.get("script"):
        real = os.path.join(st.cwd, f["script"])
        if not os.path.isfile(real):
            raise WkError(f"script {f['script']} is not a file", code=REFUSED, fix="pass the path of the script that was run")
        script = f"{_stored_path(st, f['script'])}@sha256:{_file_sha16(real)}"
    arts = [_artifact_entry(st, a) for a in f.get("artifacts") or []]
    arts += [_remote_entry(a) for a in f.get("remote_artifacts") or []]
    key = st.evidence_key(f.get("area"), t)
    existing = st.all_ids()
    with st.write([key], "measure") as tx:
        u, rid = ids.new_ulid_and_id("ev", existing | {c.id for g in tx.groups.values() for c in g.cards},
                                     st.cfg["project"]["id_min_len"])
        card = Card(rid, clean(what))
        card.fields.update({"state": RECORD_STATE, "kind": "evidence", "etype": etype, "targets": ",".join(targets),
                            "series": clean(f.get("series") or ""), "baseline": f.get("baseline") or "",
                            "supersedes": f.get("supersedes") or "", "metrics": " ".join(mparts),
                            "criterion": clean(f.get("criterion") or ""), "verdict": verdict,
                            "conditions": "; ".join(f"{k}={v}" for k, v in conds.items()),
                            "method": clean(f.get("method") or ""), "script": script, "artifact": "; ".join(arts),
                            "source": f.get("source") or ""})
        if f.get("created"):
            card.fields["created"] = iso(t)
        for s, text in (sections or {}).items():
            if text and text.strip():
                card.set_section(s, text.strip())
        tx.put(card, op="measure", group=key, new_ulid=u, log=one_line(what, 60))
    s, e = tx.groups[key].ranges[rid]
    return tx.groups[key].get(rid), key, (s, e)


def cmd_measure(args):
    st = Store.discover()
    fields = {"etype": args.type, "area": args.area, "targets": args.targets, "series": args.series,
              "baseline": args.baseline, "supersedes": args.supersedes, "metrics": args.metric or [],
              "criterion": args.criterion, "verdict": args.verdict, "conditions": args.cond or [],
              "method": args.cmd, "script": args.script, "artifacts": args.artifact or [], "remote_artifacts": args.artifact_remote or []}
    secs = {"Result": args.result or "", "Caveats": args.caveat or ""}
    c, key, (s, e) = create_record(st, args.what, fields, secs, auto=True)
    emit(args, {"id": c.id, "group": key, "file": st.rel(key), "range": [s, e], "verdict": c.fields["verdict"],
                "conditions": parse_conditions(c.fields["conditions"])},
         f"{c.id}  {st.rel(key)}:{s}-{e}  ({c.fields['verdict']})")


# --- reading -------------------------------------------------------------------------------
def _item(c, key, sup):
    f = c.fields
    return {"id": c.id, "what": c.title, "etype": f.get("etype", ""), "verdict": f.get("verdict", ""),
            "metrics": f.get("metrics", ""), "unverified": "unverified" in f.get("artifact", "").split(), "targets": _targets_of(c), "series": f.get("series", ""),
            "group": key, "created": f.get("created", ""), "superseded_by": sup.get(c.id, [])}


def _line(it):
    s = f"{it['id']} · {it['what']} · {it['etype']} · {it['verdict'] or '-'} · {it['metrics'] or '-'}"
    if it.get("unverified"):
        s += " · unverified artifact"
    if it["superseded_by"]:
        s += f" · superseded by {', '.join(it['superseded_by'])}"
    return s


def _since(spec):
    try:
        return iso(now() - parse_duration(spec))
    except WkError:
        pass
    try:
        return iso(parse_ts(spec))
    except ValueError:
        raise WkError(f"bad --since '{spec}'", code=USAGE, fix="use a date (2026-12-01) or a duration (7d)")


def _target_names(st, spec):
    """The names a record's `targets` may carry for --target X / `wk show X`."""
    if spec.startswith("group:"):
        return {"group:" + short_group(st.norm_group(spec[len("group:"):]))}
    return {spec}


def linked(st, spec, limit=None):
    """Records that target `spec` (an item id, project or group:<g>): (items, total)."""
    recs = records(st)
    sup = superseded_by(recs)
    names = _target_names(st, spec)
    items = [_item(c, k, sup) for c, k in recs if names & set(_targets_of(c))]
    return (items[:limit] if limit else items), len(items)


def show_extras(st, card):
    """Lines and json for `wk show`: the records targeting the item, or who supersedes a record."""
    lines, data = [], {}
    if card.state == RECORD_STATE:
        sup = superseded_by(records(st)).get(card.id, [])
        if sup:
            lines.append(f"superseded by: {', '.join(sup)}")
        data["superseded_by"] = sup
        return lines, data
    items, total = linked(st, card.id, SHOW_MAX)
    data["records"] = items
    return _record_lines(card.id, items, total), data


def _record_lines(spec, items, total):
    lines = [_line(it) for it in items]
    if total > len(items):
        lines.append(f"… {total - len(items)} more: wk evidence ls --target {spec}")
    return (["records:"] + lines) if lines else []


def group_show(st, args):
    spec = args.id
    key = st.norm_group(spec[len("group:"):])
    if key not in st.group_keys():
        raise WkError(f"no group '{short_group(key)}'", code=NOT_FOUND, fix="wk ls --all")
    name = "group:" + short_group(key)
    items, total = linked(st, name, SHOW_MAX)
    text = "\n".join(_record_lines(name, items, total)) or "(no records)"
    emit(args, {"id": name, "records": items, "total": total}, f"# {name}\n{text}")


def cmd_ls(args):
    st = Store.discover()
    recs = records(st)
    sup = superseded_by(recs)
    since = _since(args.since) if args.since else None
    want = set()
    if args.target:
        want |= _target_names(st, args.target)
    if args.project:
        want.add("project")
    items = []
    for c, key in recs:
        if want and not want & set(_targets_of(c)):
            continue
        if args.series and c.fields.get("series") != args.series:
            continue
        if since and c.fields.get("created", "") < since:
            continue
        items.append(_item(c, key, sup))
    emit(args, {"items": items}, "\n".join(_line(it) for it in items) or "(no records)")


def cmd_show(args):
    from ..cli import cmd_show as show
    if not args.rest:
        raise WkError("which record?", code=USAGE, fix="wk evidence show <ev-id>")
    rid = args.rest[0]
    _need_record(Store.discover().all_rows(), rid, "item")
    ns = argparse.Namespace(id=rid, level=2, full=False, json=args.json)
    return show(ns)


def _fmt_num(x):
    return f"{x:+.4g}"


def cmd_compare(args):
    st = Store.discover()
    if len(args.rest) != 2:
        raise WkError("compare needs two records", code=USAGE, fix="wk evidence compare <ev-a> <ev-b>")
    rows = st.all_rows()
    ca, cb = (st.load_card(r)[0] for r in args.rest)
    for r in args.rest:
        _need_record(rows, r, "item")
    ma = {k: (raw, n, u) for k, raw, n, u in parse_metrics(ca.fields.get("metrics", ""))}
    mb = {k: (raw, n, u) for k, raw, n, u in parse_metrics(cb.fields.get("metrics", ""))}
    comparable = True
    mlines, mdata = [], []
    for k in list(ma) + [k for k in mb if k not in ma]:
        a, b = ma.get(k), mb.get(k)
        ra, rb = (a[0] if a else "-"), (b[0] if b else "-")
        row = {"key": k, "a": ra, "b": rb, "comparable": False}
        if a and b and a[1] is not None and b[1] is not None and a[2] == b[2]:
            d = b[1] - a[1]
            pct = f", {d / a[1] * 100:+.1f}%" if a[1] else ""
            mlines.append(f"{k}: {ra} -> {rb} ({_fmt_num(d)}{a[2]}{pct})")
            row.update(comparable=True, delta=d)
        else:
            if a and b and a[1] is not None and b[1] is not None:
                comparable = False  # the same metric in different units
            mlines.append(f"{k}: {ra} -> {rb} (not comparable)")
        mdata.append(row)
    cond_a, cond_b = parse_conditions(ca.fields.get("conditions", "")), parse_conditions(cb.fields.get("conditions", ""))
    clines, diffs = [], []
    for k in list(cond_a) + [k for k in cond_b if k not in cond_a]:
        if cond_a.get(k) != cond_b.get(k):
            clines.append(f"{k}: {cond_a.get(k, '-')} | {cond_b.get(k, '-')}")
            diffs.append(k)
            if k not in IGNORED_CONDS:
                comparable = False
    text = "\n".join(mlines + clines + [f"comparable: {'yes' if comparable else 'no'}"])
    emit(args, {"a": ca.id, "b": cb.id, "metrics": mdata, "conditions_differ": diffs, "comparable": comparable}, text)


def cmd_evidence_sub(args):
    """wk evidence ls|show|compare (research.py dispatches here when the id is one of these words)."""
    return {"ls": cmd_ls, "show": cmd_show, "compare": cmd_compare}[args.id](args)


def register(add):
    sp = add("measure", cmd_measure, "log a measurement or piece of evidence as an append-only record, with its conditions")
    sp.add_argument("what", help="the quantity or claim (the record's title)")
    sp.add_argument("--targets", nargs="+", required=True, metavar="T", help="item ids, group:<g>, project")
    sp.add_argument("--type", choices=ETYPES, default="measurement")
    sp.add_argument("--area", "-a", help="evidence/<area>/<YYYY-MM>.md (default general)")
    sp.add_argument("--metric", action="append", metavar="K=V", help="key=value[unit], repeatable; key characters: " + KEY_CHARSET)
    sp.add_argument("--cond", action="append", metavar="K=V", help="a condition beyond the auto-captured ones")
    sp.add_argument("--cmd", help="the exact command that produced it")
    sp.add_argument("--script", help="path of the script that was run (stored with its hash)")
    sp.add_argument("--artifact", action="append", metavar="PATH|URL", help="a produced file (hashed) or URL")
    sp.add_argument("--artifact-remote", action="append", metavar="HOST:PATH[#sha256=HEX]",
                    help="a file on another machine: stored verbatim, never read; without #sha256= it is flagged unverified")
    sp.add_argument("--criterion")
    sp.add_argument("--verdict", choices=VERDICTS, default="info")
    sp.add_argument("--result", help="human-readable values (Result section)")
    sp.add_argument("--caveat")
    sp.add_argument("--series")
    sp.add_argument("--baseline", metavar="EV")
    sp.add_argument("--supersedes", metavar="EV", help="the record this one corrects")
