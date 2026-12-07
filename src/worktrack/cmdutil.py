"""Helpers shared by every command module (cli.py and commands/*.py)."""
import datetime as dt
import hashlib
import json
import os
import re

from . import gitinfo
from .card import CLOSED_STATES, LIVE_STATES, SEP, Card, clean
from .store import Store, short_group
from .util import (CONFLICT, NOT_FOUND, REFUSED, USAGE, WkError, iso, now, one_line, parse_ts, tokens)

PROOF_TYPES = "commit:<sha> | trailer:<ref> | test:<result-file> | bench:<id> | unverified:<text>"
TRIGGER_HELP = "date:YYYY-MM-DD | after:<id> | event:<text>"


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
    elif typ != "event" or not val:
        raise WkError(f"bad resurface trigger '{spec}'", code=REFUSED, fix=fix)
    return f"{typ}:{one_line(val, 120)}"


def trigger_due(rows, trig, t):
    typ, _, val = trig.partition(":")
    if typ == "date":
        try:
            return dt.date.fromisoformat(val) <= t.date()
        except ValueError:
            return False
    if typ == "after":
        r = rows.get(val)
        return bool(r and r["state"] in CLOSED_STATES)
    return False


def emit(args, data, text):
    if args.json:
        print(json.dumps({"ok": True, **data}, ensure_ascii=False))
    elif text is not None:
        print(text.rstrip("\n"))
