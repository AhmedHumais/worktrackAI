"""wk digest: a short Markdown summary of the store, readable on a phone (<= 60 lines).

Sections: counts, Done since (closed items, from the journal), New since, Stale / needs attention
(checks.stale and the check codes), Top of queue (5 by rank), Evidence since (records). Ids are printed
plain. The output goes to stdout, a file (atomic write) or a GitHub issue body (`gh issue edit`).
Nothing is committed. The clock is util.now(), so WK_NOW fixes the output for tests and replays.
"""
import shutil
import subprocess

from .. import checks, journal
from ..card import CLOSED_STATES, LIVE_STATES, POOL_STATES, RECORD_STATE
from ..cmdutil import emit
from ..store import Store, rank_key
from ..util import WkError, atomic_write, iso, now, one_line, parse_duration, parse_ts, USAGE

DEFAULT_SINCE = "24h"
ITEM_CAP = 6  # items per section: keeps the whole digest under 60 lines on a phone
TAIL = 5000   # newest journal events per file that are read (the window is filtered from these)
TITLE_LEN = 72
FIX_GH = "install the GitHub CLI (gh) or use --out file:<path>"


def _window(since):
    try:
        return parse_duration(since)
    except WkError:
        raise WkError(f"bad window '{since}'", code=USAGE, fix="use --since 24h or --since 7d")


def _when(s):
    try:
        return parse_ts(s)
    except (ValueError, TypeError):
        return None


def _item(cid, title):
    return {"id": cid, "title": one_line(title or "", TITLE_LEN)}


def _cap(items):
    """(shown items, count not shown)."""
    return items[:ITEM_CAP], max(0, len(items) - ITEM_CAP)


def _journal_window(st, since):
    """Journal events at or after `since`, read from the newest TAIL events of the last two months."""
    out = []
    for f in journal.files(st.root, months=2):
        for ev in journal.tail_file(f, TAIL):
            t = _when(ev.get("ts", ""))
            if t is not None and t >= since:
                out.append(ev)
    out.sort(key=lambda e: e.get("ts", ""))
    return out


def build(st, t, since_td, window):
    """The digest as data: counts, and one list per section (lists of dicts)."""
    since = t - since_td
    rows = st.all_rows()
    live = [r for r in rows.values() if r["state"] in LIVE_STATES and r["state"] not in POOL_STATES]
    pool = [r for r in rows.values() if r["state"] in POOL_STATES]
    counts = {"live": len(live)}
    for s in ("active", "parked", "blocked", "regressed"):
        counts[s] = sum(1 for r in live if r["state"] == s)
    counts["pool"] = len(pool)
    counts["pool-by-state"] = {s: sum(1 for r in pool if r["state"] == s) for s in POOL_STATES}

    done = []
    for ev in _journal_window(st, since):
        if ev.get("op") == "close" and (ev.get("fields") or {}).get("state", "done") in CLOSED_STATES:
            done.append({**_item(ev.get("id", ""), ev.get("title")),
                         "reason": (ev.get("fields") or {}).get("state", "done")})

    new = []
    for r in rows.values():
        if r["state"] == RECORD_STATE or not r.get("created"):
            continue
        c = _when(r["created"])
        if c is not None and c >= since:
            new.append({**_item(r["id"], r["title"]), "state": r["state"]})
    new.sort(key=lambda d: d["id"])

    stale = [{"id": p["id"] or "", "code": p["code"], "msg": one_line(p["msg"], TITLE_LEN)}
             for p in checks.stale(st, rows, t)]
    codes = {}
    for p in checks.check(st, t):
        codes[p["code"]] = codes.get(p["code"], 0) + 1

    queue = sorted((r for r in live if r["state"] == "open"), key=lambda r: (rank_key(r), r["id"]))
    top = [{**_item(r["id"], r["title"]), "rank": r.get("rank", "")} for r in queue[:5]]

    evidence = []
    for r in rows.values():
        if r["state"] != RECORD_STATE:
            continue
        c = _when(r.get("created", ""))
        if c is not None and c >= since:
            evidence.append({**_item(r["id"], r["title"]), "verdict": r.get("verdict") or "-",
                             "confidence": r.get("confidence") or ""})
    evidence.sort(key=lambda d: d["id"])

    return {"project": st.cfg["project"]["name"], "date": iso(t)[:10], "window": window, "counts": counts,
            "check-codes": codes, "done": done, "new": new, "stale": stale, "queue": top, "evidence": evidence}


def render(d):
    """Markdown lines for the digest data (at most 60 lines)."""
    c = d["counts"]
    ps = c["pool-by-state"]
    lines = [f"# {d['project']} digest · {d['date']} (last {d['window']})", "",
             f"Live {c['live']} · active {c['active']} · parked {c['parked']} · blocked {c['blocked']} · "
             f"regressed {c['regressed']}",
             f"Pool {c['pool']} (option {ps.get('option', 0)}, shelved {ps.get('shelved', 0)})", ""]

    def section(title, items, fmt, empty="(none)"):
        lines.append(f"## {title}")
        shown, more = _cap(items)
        if not items:
            lines.append(empty)
        lines.extend(fmt(x) for x in shown)
        if more:
            lines.append(f"… {more} more")
        lines.append("")

    section("Done since", d["done"], lambda x: f"- {x['id']} {x['title']}")
    section("New since", d["new"], lambda x: f"- {x['id']} [{x['state']}] {x['title']}")
    attention = [f"- {s['code']} {s['id']}: {s['msg']}" if s["id"] else f"- {s['code']}: {s['msg']}"
                 for s in d["stale"]]
    codes = ", ".join(f"{k} {v}" for k, v in sorted(d["check-codes"].items()))
    lines.append("## Stale / needs attention")
    shown, more = _cap(attention)
    lines.extend(shown or ["(none)"])
    if more:
        lines.append(f"… {more} more")
    if codes:
        lines.append(f"check: {codes}")
    lines.append("")
    section("Top of queue", d["queue"], lambda x: f"- {x['id']} {x['title']}")
    section("Evidence since", d["evidence"],
            lambda x: f"- {x['id']} {x['verdict']}{(' ' + x['confidence']) if x['confidence'] else ''}: {x['title']}")
    return lines


def _text(d):
    return "\n".join(render(d)).rstrip("\n") + "\n"


# --- outputs: each takes (markdown text, target after the colon) and returns a confirmation line or None ---

def _out_stdout(text, target):
    print(text, end="")
    return None


def _out_file(text, target):
    if not target:
        raise WkError("--out file needs a path", code=USAGE, fix="wk digest --out file:<path>")
    atomic_write(target, text)
    return f"digest written to {target}"


def _out_gh_issue(text, target):
    if not target or not target.isdigit():
        raise WkError("--out gh-issue needs an issue number", code=USAGE, fix="wk digest --out gh-issue:<number>")
    if shutil.which("gh") is None:
        raise WkError("the GitHub CLI (gh) is not installed", code=USAGE, fix=FIX_GH)
    res = subprocess.run(["gh", "issue", "edit", target, "--body-file", "-"], input=text,
                         capture_output=True, text=True)
    if res.returncode != 0:
        raise WkError(f"gh issue edit {target} failed: {one_line(res.stderr or res.stdout)}",
                      code=USAGE, fix=FIX_GH)
    return f"digest written to issue #{target}"


OUTPUTS = {"stdout": _out_stdout, "file": _out_file, "gh-issue": _out_gh_issue}


def cmd_digest(args):
    st = Store.discover()
    t = now()
    d = build(st, t, _window(args.since), args.since)
    text = _text(d)
    name, _, target = args.out.partition(":")
    if name not in OUTPUTS:
        raise WkError(f"unknown output '{name}'", code=USAGE, fix="use --out stdout|file:<path>|gh-issue:<number>")
    if name == "stdout":
        emit(args, d, text.rstrip("\n"))
        return
    msg = OUTPUTS[name](text, target)
    emit(args, {**d, "out": args.out}, msg)


def register(add):
    sp = add("digest", cmd_digest, "a short Markdown summary for a phone (--since 24h|7d, --out stdout|file:<path>|gh-issue:<n>)")
    sp.add_argument("--since", default=DEFAULT_SINCE, help="the window: 24h (default) or 7d")
    sp.add_argument("--out", default="stdout", help="stdout (default), file:<path> or gh-issue:<number>")
