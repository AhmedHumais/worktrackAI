"""`wk hooks run|install|uninstall`: agent-harness hooks (Claude Code). `run` reads the hook JSON on stdin and prints
the hook's JSON answer; it is a silent no-op (no output, exit 0) without a store, on any internal error, or when
nothing applies. Also holds the AGENTS.md block that `wk init --agent-files` writes (same wording as the README)."""
import json
import os
import sys
from pathlib import Path

from ..cmdutil import emit, me
from ..store import STORE_DIR, Store, rank_key
from ..card import LIVE_STATES, POOL_STATES
from .. import gitinfo
from ..util import USAGE, WkError

BEGIN, END = "<!-- wk:begin -->", "<!-- wk:end -->"
AGENT_TEXT = ("Work context is injected at session start; otherwise run `wk context` (or `wk context <id>`). "
              "Follow the links it prints; never grep or read .works files directly.")
CMD_PREFIX = "wk hooks run "
EVENTS = {"session-start": ("SessionStart", None), "post-tool": ("PostToolUse", "Read|Edit|Write"),
          "stop": ("Stop", None)}


def agent_block():
    return f"{BEGIN}\n## Work tracking (wk)\n{AGENT_TEXT}\n{END}\n"


def write_agent_files(base):
    """Create/update the marked block in AGENTS.md; CLAUDE.md gets `@AGENTS.md` when absent. Idempotent."""
    base = Path(base)
    p = base / "AGENTS.md"
    block = agent_block()
    old = p.read_text(encoding="utf-8") if p.exists() else ""
    i, j = old.find(BEGIN), old.find(END)
    if i >= 0 and j > i:
        new = old[:i] + block.rstrip("\n") + old[j + len(END):]
    else:
        new = old + ("\n" if old and not old.endswith("\n\n") else "") + block
    done = []
    if new != old:
        p.write_text(new, encoding="utf-8")
        done.append("AGENTS.md")
    c = base / "CLAUDE.md"
    if not c.exists():
        c.write_text("@AGENTS.md\n", encoding="utf-8")
        done.append("CLAUDE.md")
    return done


# --- run --------------------------------------------------------------------------------
def _out(event, text):
    sys.stdout.write(json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}))


def _text(data):
    return "\n".join(data["lines"] + data["more"])


def active_item(st, cwd):
    """The item this session works on: the live item whose `worktree` is the git toplevel of cwd (a claim records
    it), else one claimed by me (WK_AGENT@writer), else by my agent name; active before other states, then rank."""
    rows = [r for r in st.all_rows().values() if r["state"] in LIVE_STATES and r["state"] not in POOL_STATES]
    top = gitinfo.toplevel(cwd) if cwd else None
    real = os.path.realpath(top) if top else None
    agent = os.environ.get("WK_AGENT")
    for pick in (lambda r: real and r.get("worktree") and os.path.realpath(r["worktree"]) == real,
                 lambda r: r["claim"] == me(st),
                 lambda r: agent and r["claim"].partition("@")[0] == agent):
        hits = sorted((r for r in rows if pick(r)), key=lambda r: (r["state"] != "active", rank_key(r), r["id"]))
        if hits:
            return hits[0]["id"]
    return None


def _run(ev, payload):
    from . import context
    cwd = payload.get("cwd") or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
    st = Store.discover(cwd)
    if ev == "session-start":
        text = _text(context.build(st, active_item(st, cwd), budget=1500, link_base=cwd))
        if text:
            _out("SessionStart", text)
    elif ev == "post-tool":
        path = (payload.get("tool_input") or {}).get("file_path")
        if not path or STORE_DIR in Path(path).parts:
            return
        text = _text(context.build(st, path=path, budget=150, link_base=cwd))
        if text:
            _out("PostToolUse", text)
    elif ev == "stop":
        if payload.get("stop_hook_active"):
            return
        from .. import checks
        from ..util import now
        mine = {r["id"] for r in st.all_rows().values() if r["claim"] == me(st)}
        probs = [p for p in checks.check(st, now()) if p.get("id") in mine]
        if probs:
            msg = f"{len(probs)} wk problems: " + "; ".join(f"{p['code']} {p['id']} ({p['fix']})" for p in probs[:5])
            sys.stdout.write(json.dumps({"systemMessage": msg}))


def cmd_run(args):
    try:
        raw = sys.stdin.read() if not sys.stdin.isatty() else ""
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            payload = {}
        _run(args.event, payload)
    except BaseException:  # a hook never fails the session
        pass
    return 0


# --- install ----------------------------------------------------------------------------
def _settings_path(args):
    return (Path.home() if args.glob else Path.cwd()) / ".claude" / "settings.json"


def _load(p):
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8") or "{}")
    except ValueError:
        raise WkError(f"{p} is not valid JSON", code=USAGE, fix=f"fix {p} by hand, then retry")
    if not isinstance(data, dict):
        raise WkError(f"{p} is not a JSON object", code=USAGE, fix=f"fix {p} by hand, then retry")
    return data


def _ours(h):
    return isinstance(h, dict) and str(h.get("command", "")).startswith(CMD_PREFIX)


def _need_claude(args):
    if not args.claude:
        raise WkError("choose a harness", code=USAGE, fix="wk hooks install --claude")


def cmd_install(args):
    _need_claude(args)
    p = _settings_path(args)
    data = _load(p)
    hooks = data.setdefault("hooks", {})
    added = []
    for ev, (name, matcher) in EVENTS.items():
        groups = hooks.setdefault(name, [])
        if any(_ours(h) for g in groups for h in g.get("hooks", [])):
            continue
        g = {"hooks": [{"type": "command", "command": CMD_PREFIX + ev}]}
        if matcher:
            g = {"matcher": matcher, **g}
        groups.append(g)
        added.append(name)
    if added:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    emit(args, {"file": str(p), "added": added}, f"{p}: " + (f"added {', '.join(added)}" if added else "already installed"))


def cmd_uninstall(args):
    _need_claude(args)
    p = _settings_path(args)
    data = _load(p)
    hooks = data.get("hooks", {})
    removed = []
    for name in list(hooks):
        keep = []
        for g in hooks[name]:
            hs = g.get("hooks", [])
            rest = [h for h in hs if not _ours(h)]
            if len(rest) != len(hs):
                removed.append(name)
            if rest or not hs:
                keep.append({**g, "hooks": rest} if len(rest) != len(hs) else g)
        if keep:
            hooks[name] = keep
        else:
            del hooks[name]
    if removed:
        if not hooks:
            data.pop("hooks", None)
        p.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    emit(args, {"file": str(p), "removed": removed}, f"{p}: " + (f"removed {', '.join(removed)}" if removed else "nothing to remove"))


def register(add):
    sp = add("hooks", lambda a: a.hfn(a), "agent hooks: run <event> (stdin JSON), install/uninstall --claude")
    sub = sp.add_subparsers(dest="hcmd", required=True)
    r = sub.add_parser("run", help="run one hook event (reads the hook JSON on stdin)")
    r.add_argument("event", choices=list(EVENTS))
    r.set_defaults(hfn=cmd_run)
    for name, fn in (("install", cmd_install), ("uninstall", cmd_uninstall)):
        s = sub.add_parser(name, help=f"{name} the hooks in .claude/settings.json")
        s.add_argument("--claude", action="store_true")
        s.add_argument("--global", dest="glob", action="store_true", help="user settings (~/.claude/settings.json)")
        s.set_defaults(hfn=fn)
