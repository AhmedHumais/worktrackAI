"""Helpers shared by every command module (cli.py and commands/*.py)."""
import datetime as dt
import hashlib
import json
import os
import re

from . import gitinfo
from .card import CLOSED_STATES, LIVE_STATES, RECORD_STATE, SEP, Card, clean
from .store import Store, blockers_of, live_blockers, short_group
from .util import (CONFLICT, NOT_FOUND, REFUSED, USAGE, WkError, iso, now, one_line, parse_ts, tokens)

PROOF_TYPES = "commit:<sha> | trailer:<ref> | test:<result-file> | bench:<id> | evidence:<ev-id> | unverified:<text>"
TRIGGER_HELP = "date:YYYY-MM-DD | after:<id> | event:<text> | area:<area>"


# --- helpers ----------------------------------------------------------------------------
def card_write(st, cid, op, fn):
    """Run fn(tx, card) inside a transaction on the card's group (retrying if the card moved)."""
    for _ in range(3):
        key = st.group_of(cid)
        with st.write([key], op) as tx:
            if tx.key_of(cid) is None:
                continue
            return fn(tx, tx.card(cid))
    raise WkError(f"{cid} keeps moving between groups", code=CONFLICT, fix=f"wk show {cid}; then retry")


def stuck_blocked(rows):
    """Items [blocked] on blockers that are all closed (every blocker exists and is closed)."""
    return sorted((r for r in rows.values() if r["state"] == "blocked" and blockers_of(r)
                   and str(r.get("resurface") or "after:").startswith("after:") and not live_blockers(rows, r)),
                  key=lambda r: r["id"])


def unblock_ready(st, rows=None):
    """Resurface to open every [blocked] item whose blockers are all closed (keeps lane, rank, Resume).
    Journalled as 'unblock'. Returns the ids. Called after a close, by `wk now` and by `wk fsck --repair`
    (stores written by versions before 0.4.1 have items stuck at '(0 live)')."""
    done = []
    for r in stuck_blocked(rows if rows is not None else st.all_rows()):
        def fn(tx, card, cid=r["id"]):
            f = card.fields
            if card.state != "blocked":
                return None
            for k in ("resurface", "reason", "waits-on"):
                f.pop(k, None)
            f["state"] = "open"
            return tx.put(card, op="unblock", log="unblocked: " + ", ".join(blockers_of(f)) + " closed")
        if card_write(st, r["id"], "unblock", fn):
            done.append(r["id"])
    return done


def refuse_record(card, what):
    """Evidence records (FORMAT 15.13) are never work: claim, park, close, commit and order refuse them."""
    if card.state == RECORD_STATE:
        raise WkError(f"{card.id} is an evidence record: it cannot be {what}", code=REFUSED,
                      fix=f"wk show {card.id}   (records are append-only; a correction is: wk measure ... --supersedes {card.id})")


def check_rev(card, if_rev):
    if if_rev is not None and card.rev != if_rev:
        raise WkError(f"{card.id} changed since you read it (rev {if_rev} -> {card.rev})", code=CONFLICT,
                      fix=f"wk show {card.id} -l 2   (read rev {card.rev}, merge your change, retry with --if-rev {card.rev})")


def me(st):
    return f"{st.agent}@{st.writer}"


def parse_proof(st, cid, spec):
    typ, _, val = spec.partition(":")
    val = val.strip()
    fix = f"wk close {cid} --reason done --proof {PROOF_TYPES}"
    if not val:
        raise WkError(f"proof '{spec}' has no value", code=REFUSED, fix=fix)
    if typ == "commit":
        full = gitinfo.resolve_commit(st.cwd, val)
        if not full:
            raise WkError(f"commit {val} not found in the code repository", code=REFUSED, fix=fix)
        return f"commit:{full}"
    if typ == "trailer":
        found = gitinfo.trailers(st.cwd, val)
        if found is None:
            raise WkError(f"ref {val} not found in the code repository", code=REFUSED, fix=fix)
        for c in found:
            if cid in c["ids"]:
                return f"commit:{c['commit']} via trailer"
        raise WkError(f"no commit on {val} carries the trailer 'Work: {cid}'", code=REFUSED,
                      fix=f"add the line 'Work: {cid}' to the commit message, or: wk close {cid} --reason done --proof commit:<sha>")
    if typ == "test":
        try:
            with open(val, "rb") as f:
                h = hashlib.sha256(f.read()).hexdigest()[:16]
        except OSError:
            raise WkError(f"test result file {val} not readable", code=REFUSED, fix=fix)
        return f"test:sha256:{h}@{os.path.basename(val)}"
    if typ == "evidence" or (typ == "bench" and val.startswith("ev-")):
        row = st.all_rows().get(val)
        if row is None or row["state"] != RECORD_STATE:
            raise WkError(f"{val} is not an evidence record", code=REFUSED,
                          fix=f"wk evidence ls   (find the record), or: wk close {cid} --reason done --proof unverified:<text>")
        if row["verdict"] != "pass":
            raise WkError(f"evidence {val} has verdict {row['verdict'] or '-'}, not pass", code=REFUSED,
                          fix=f"wk measure \"<what>\" --verdict pass --supersedes {val} ...   (a new record), "
                              f"or: wk close {cid} --reason done --proof unverified:<text>")
        return f"{typ}:{val}"
    if typ == "bench":
        return f"bench:{val}"
    if typ == "unverified":
        return f"unverified:{one_line(val, 200)}"
    raise WkError(f"unknown proof type '{typ}'", code=REFUSED, fix=fix)


def parse_trigger(st, cid, spec):
    typ, _, val = spec.partition(":")
    val = val.strip()
    fix = f"wk park {cid} --until {TRIGGER_HELP}"
    if typ == "date":
        try:
            dt.date.fromisoformat(val)
        except ValueError:
            raise WkError(f"bad date '{val}'", code=REFUSED, fix=fix)
    elif typ == "after":
        st.group_of(val)
    elif typ not in ("event", "area") or not val:
        raise WkError(f"bad resurface trigger '{spec}'", code=REFUSED, fix=fix)
    return f"{typ}:{one_line(val, 120)}"


def area_of_group(key):
    """First path segment of a group key (groups/<area>/...), or the area of registers/<kind>/<area>."""
    parts = key.split("/")
    if parts[0] == "registers":
        return parts[2] if len(parts) > 2 else ""
    return parts[1] if parts[0] == "groups" and len(parts) > 1 else parts[0]


def trigger_due(rows, trig, t, row=None):
    typ, _, val = trig.partition(":")
    if typ == "area":
        since = (row or {}).get("parked") or (row or {}).get("updated") or ""
        if not since:
            return False
        try:
            t0 = parse_ts(since)
        except (ValueError, TypeError):
            return False
        for r in rows.values():
            if r["kind"] != "finding" or area_of_group(r.get("group", "")) != val:
                continue
            for col in ("created", "closed"):
                try:
                    if r.get(col) and parse_ts(r[col]) > t0:
                        return True
                except (ValueError, TypeError):
                    pass
        return False
    if typ == "date":
        try:
            return dt.date.fromisoformat(val) <= t.date()
        except ValueError:
            return False
    if typ == "after":
        ids = blockers_of(row) if row else []
        if len(ids) > 1 or (ids and val in ids):  # several blockers: all must be closed (the stored after: is the first)
            return all(rows.get(b, {}).get("state") in CLOSED_STATES for b in ids)
        r = rows.get(val)
        return bool(r and r["state"] in CLOSED_STATES)
    return False


def emit(args, data, text):
    if args.json:
        print(json.dumps({"ok": True, **data}, ensure_ascii=False))
    elif text is not None:
        print(text.rstrip("\n"))
