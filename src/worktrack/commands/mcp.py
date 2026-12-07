"""`wk mcp`: a stdio MCP server (newline-delimited JSON-RPC 2.0). stdout carries protocol lines only.
Tools are a thin layer over the CLI: each runs `cli.main([...argv, "--json"])` in-process with the
output captured. Pure stdlib."""
import contextlib
import io
import json
import os
import sys

from .. import __version__

SUPPORTED = ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"]
INSTRUCTIONS = ("Work tracker. Call the context tool first (no arguments gives the entry view; pass an id, "
                "topic or path for more). Follow the links it prints; never grep or read the .works files.")

# Parameter kinds: pos = positional; opt = --flag value; rep = repeated --flag value; list = --flag v1 v2 ...;
# bool = --flag. Every entry: (name, kind, json type, description). A leading "!" in name marks required.
_STR, _INT = "string", "integer"
TOOLS = {
    "context": ("budgeted context for an item, group:<g>, a topic or a path (nothing given: the entry view)", [
        ("target", "pos", _STR, "<id> or group:<g>"), ("topic", "opt", _STR, "topic text"),
        ("path", "opt", _STR, "repo-relative path"), ("budget", "opt", _INT, "token budget")]),
    "list": ("the worklist: active by lane, queue, blocked/parked", [("lane", "opt", _STR, "only this lane")]),
    "show": ("show a card at a reading tier", [
        ("!id", "pos", _STR, "item id"), ("level", "opt", _INT, "0 line, 1 head, 2 full card"),
        ("full", "bool", "boolean", "the archived card of a closed item")]),
    "claim": ("claim an item (one claim wins; takeover needs takeover and why)", [
        ("!id", "pos", _STR, "item id"), ("as", "opt", _STR, "claim as this name"), ("lane", "opt", _STR, "lane"),
        ("lease", "opt", _STR, "lease length"), ("takeover", "bool", "boolean", "take over another claim"),
        ("force", "bool", "boolean", "force"), ("why", "opt", _STR, "reason"),
        ("worktree", "opt", _STR, "claim for the git worktree at this path"),
        ("no-worktree", "bool", "boolean", "bind to no git worktree (shared checkout, remote run); needs why unless configured")]),
    "release": ("drop a claim without parking: back to open, Resume and lane kept", [
        ("!id", "pos", _STR, "item id"), ("!why", "opt", _STR, "reason"),
        ("force", "bool", "boolean", "release another agent's running claim"), ("if-rev", "opt", _STR, "expected revision")]),
    "note": ("append a log note, a close-when criterion or a link", [
        ("!id", "pos", _STR, "item id"), ("text", "pos", _STR, "note text"), ("when", "opt", _STR, "close-when criterion"),
        ("link", "opt", _STR, "link"), ("section", "opt", _STR, "append to this kind section"),
        ("replace", "bool", "boolean", "with section: replace the text"), ("if-rev", "opt", _STR, "expected revision")]),
    "park": ("park (or block) an item: needs a Resume and a resurface trigger", [
        ("!id", "pos", _STR, "item id"), ("resume", "opt", _STR, "how to resume"),
        ("until", "opt", _STR, "date:YYYY-MM-DD | after:<id> | event:<text> | area:<area>"),
        ("blocked", "bool", "boolean", "block instead of park"), ("caveats", "opt", _STR, "what to know before resuming"),
        ("blocked-by", "list", _STR, "ids this item waits for"), ("reason", "opt", _STR, "why it is parked"),
        ("if-rev", "opt", _STR, "expected revision")]),
    "close": ("close an item: done (with proof), dropped, superseded or duplicate", [
        ("!id", "pos", _STR, "item id"), ("!reason", "opt", _STR, "done | dropped | superseded | duplicate"),
        ("proof", "opt", _STR, "commit:<sha> | trailer:<ref> | test:<file> | bench:<id> | evidence:<id> | unverified:<text>"),
        ("by", "opt", _STR, "superseding item"), ("why", "opt", _STR, "reason"), ("learned", "opt", _STR, "what was learned"),
        ("unmerged", "bool", "boolean", "close a queued item whose branch is not merged"),
        ("if-rev", "opt", _STR, "expected revision")]),
    "measure": ("log a measurement as an append-only evidence record", [
        ("!what", "pos", _STR, "the quantity or claim"), ("!targets", "list", _STR, "item ids, group:<g>, project"),
        ("type", "opt", _STR, "measurement|test-run|benchmark|observation|log|review"), ("area", "opt", _STR, "evidence area"),
        ("metric", "rep", _STR, "K=V[unit], repeatable"), ("cond", "rep", _STR, "K=V condition, repeatable"),
        ("cmd", "opt", _STR, "the exact command"), ("script", "opt", _STR, "script path"),
        ("artifact", "opt", _STR, "produced file or URL"), ("artifact-remote", "rep", _STR, "host:path[#sha256=<hex>] on another machine (never read)"), ("criterion", "opt", _STR, "criterion"),
        ("verdict", "opt", _STR, "pass|fail|info"), ("result", "opt", _STR, "human-readable values"),
        ("caveat", "opt", _STR, "caveat"), ("series", "opt", _STR, "series"), ("baseline", "opt", _STR, "baseline record"),
        ("supersedes", "opt", _STR, "record this one corrects")]),
    "evidence": ("record a finding for or against a hypothesis (or ls|show|compare records)", [
        ("!id", "pos", _STR, "hypothesis id, or ls|show|compare"), ("rest", "list_pos", _STR, "record ids for ls|show|compare"),
        ("for", "opt", _STR, "finding for"), ("against", "opt", _STR, "finding against"), ("why", "opt", _STR, "reason"),
        ("if-rev", "opt", _STR, "expected revision"), ("target", "opt", _STR, "target"), ("series", "opt", _STR, "series"),
        ("since", "opt", _STR, "since"), ("project", "bool", "boolean", "project scope")]),
    "new": ("create an item", [
        ("!title", "pos", _STR, "title"), ("group", "opt", _STR, "group"), ("kind", "opt", _STR, "kind"),
        ("area", "opt", _STR, "area"), ("parent", "opt", _STR, "parent id"), ("summary", "opt", _STR, "summary"),
        ("when", "rep", _STR, "close-when criterion, repeatable"), ("link", "opt", _STR, "link"),
        ("class", "opt", _STR, "class"), ("option", "bool", "boolean", "create in the pool"),
        ("register", "bool", "boolean", "force the register"), ("blocked-by", "list", _STR, "ids this item waits for"),
        ("new-group", "bool", "boolean", "allow a group that forks or resembles an existing one")]),
    "order": ("move an item in the queue (journalled)", [
        ("!id", "pos", _STR, "item id"), ("where", "pos", _STR, "up|down|top|bottom"),
        ("before", "opt", _STR, "place before this id"), ("after", "opt", _STR, "place after this id"),
        ("!why", "opt", _STR, "reason for the move")]),
}


class RpcError(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code, self.msg = code, msg


def _schema(params):
    props, req = {}, []
    for raw, kind, typ, desc in params:
        name = raw.lstrip("!")
        if raw.startswith("!"):
            req.append(name)
        props[name] = {"type": "array", "items": {"type": typ}, "description": desc} if kind in ("list", "list_pos") \
            else {"type": typ, "description": desc}
        if kind == "rep":
            props[name] = {"oneOf": [{"type": typ}, {"type": "array", "items": {"type": typ}}], "description": desc}
    out = {"type": "object", "properties": props}
    if req:
        out["required"] = req
    return out


def tool_list():
    return [{"name": n, "description": d, "inputSchema": _schema(p)} for n, (d, p) in TOOLS.items()]


def _arr(v):
    return [str(x) for x in v] if isinstance(v, list) else [str(v)]


def build_argv(name, arguments):
    if name not in TOOLS:
        raise RpcError(-32602, f"unknown tool: {name}")
    if not isinstance(arguments, dict):
        raise RpcError(-32602, "arguments must be an object")
    params = TOOLS[name][1]
    known = {p[0].lstrip("!") for p in params}
    extra = sorted(set(arguments) - known)
    if extra:
        raise RpcError(-32602, f"unknown argument(s) for {name}: {', '.join(extra)}")
    missing = [p[0][1:] for p in params if p[0].startswith("!") and p[0][1:] not in arguments]
    if missing:
        raise RpcError(-32602, f"missing required argument(s) for {name}: {', '.join(missing)}")
    argv, pos, tail = [name], [], []
    for raw, kind, _t, _d in params:
        n = raw.lstrip("!")
        if n not in arguments or arguments[n] is None:
            continue
        v = arguments[n]
        if kind == "pos":
            pos.append(str(v))
        elif kind == "list_pos":
            tail += _arr(v)
        elif kind == "opt":
            argv += [f"--{n}", str(v)]
        elif kind == "rep":
            for x in _arr(v):
                argv += [f"--{n}", x]
        elif kind == "list":
            argv += [f"--{n}", *_arr(v)]
        elif kind == "bool" and v:
            argv.append(f"--{n}")
    # options first, then positionals (a list option must not swallow them); "--" protects dash-leading values
    return argv + ["--json"] + (["--"] if pos or tail else []) + pos + tail


def run_cli(argv):
    """Run the CLI in-process; returns (code, stdout, stderr). Restores the cwd."""
    from .. import cli
    out, err, cwd = io.StringIO(), io.StringIO(), os.getcwd()
    code = 1
    try:
        proj = os.environ.get("CLAUDE_PROJECT_DIR")
        if proj and os.path.isdir(proj):
            os.chdir(proj)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = cli.main(argv)
            except SystemExit as e:
                code = e.code if isinstance(e.code, int) else 1
            except Exception as e:  # never let a tool call kill the server
                err.write(f"internal error: {type(e).__name__}: {e}\n")
                code = 1
    finally:
        os.chdir(cwd)
    return code, out.getvalue(), err.getvalue()


def call_tool(name, arguments):
    argv = build_argv(name, arguments or {})
    code, out, err = run_cli(argv)
    text = out + (("\n" if out and not out.endswith("\n") else "") + err if err else "")
    return {"content": [{"type": "text", "text": text}], "isError": code != 0}


FIXED = [("wk://worklist", "worklist", "the worklist"), ("wk://index", "index", "the entry index")]
TEMPLATES = [("wk://item/{id}", "item", "a card in full"), ("wk://context/{id}", "context", "budgeted context for an item")]


def _res(uri, name, desc):
    return {"uri": uri, "name": name, "description": desc, "mimeType": "text/plain"}


def read_resource(uri):
    if uri == "wk://worklist":
        argv = ["list"]
    elif uri == "wk://index":
        argv = ["context"]
    elif uri.startswith("wk://item/") and len(uri) > 10:
        argv = ["show", "-l", "2", "--", uri[10:]]
    elif uri.startswith("wk://context/") and len(uri) > 13:
        argv = ["context", "--", uri[13:]]
    else:
        raise RpcError(-32002, f"resource not found: {uri}")
    code, out, err = run_cli(argv)
    if code != 0:
        raise RpcError(-32002, (err or out).strip() or f"cannot read {uri}")
    return {"contents": [{"uri": uri, "mimeType": "text/plain", "text": out}]}


def handle(method, params):
    params = params if isinstance(params, dict) else {}
    if method == "initialize":
        v = params.get("protocolVersion")
        return {"protocolVersion": v if v in SUPPORTED else SUPPORTED[0],
                "capabilities": {"tools": {}, "resources": {}},
                "serverInfo": {"name": "worktrack", "version": __version__}, "instructions": INSTRUCTIONS}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": tool_list()}
    if method == "tools/call":
        name = params.get("name")
        if not isinstance(name, str):
            raise RpcError(-32602, "missing tool name")
        return call_tool(name, params.get("arguments"))
    if method == "resources/list":
        return {"resources": [_res(u, n, d) for u, n, d in FIXED]}
    if method == "resources/templates/list":
        return {"resourceTemplates": [{"uriTemplate": u, "name": n, "description": d, "mimeType": "text/plain"}
                                      for u, n, d in TEMPLATES]}
    if method == "resources/read":
        uri = params.get("uri")
        if not isinstance(uri, str):
            raise RpcError(-32602, "missing uri")
        return read_resource(uri)
    raise RpcError(-32601, f"method not found: {method}")


def _send(obj):
    sys.__stdout__.write(json.dumps(obj, separators=(",", ":")) + "\n")
    sys.__stdout__.flush()


def serve(stdin=None):
    stdin = stdin or sys.stdin
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            _send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
            continue
        if not isinstance(msg, dict) or not isinstance(msg.get("method"), str):
            if isinstance(msg, dict) and "id" in msg and "method" not in msg:
                continue  # a response to us: nothing to do
            _send({"jsonrpc": "2.0", "id": msg.get("id") if isinstance(msg, dict) else None,
                   "error": {"code": -32600, "message": "invalid request"}})
            continue
        if "id" not in msg:  # notification: never answered
            continue
        try:
            _send({"jsonrpc": "2.0", "id": msg["id"], "result": handle(msg["method"], msg.get("params"))})
        except RpcError as e:
            _send({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": e.code, "message": e.msg}})
        except Exception as e:
            sys.stderr.write(f"mcp internal error: {type(e).__name__}: {e}\n")
            _send({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32603, "message": f"internal error: {e}"}})
    return 0


def cmd_mcp(args):
    return serve()


def register(add):
    add("mcp", cmd_mcp, "run the MCP server on stdio (tools: context, list, show, claim, note, park, close, ...)")
