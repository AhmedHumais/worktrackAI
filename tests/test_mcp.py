"""wk mcp: the stdio MCP server, driven as a subprocess."""
import json
import subprocess

import pytest

from worktrack import __version__


class Client:
    def __init__(self, p):
        self.p, self.n = p, 0

    def send(self, method, params=None, notify=False):
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        if not notify:
            self.n += 1
            msg["id"] = self.n
        self.p.stdin.write(json.dumps(msg) + "\n")
        self.p.stdin.flush()
        if notify:
            return None
        line = self.p.stdout.readline()
        assert line, self.p.stderr.read()
        r = json.loads(line)
        assert r["id"] == self.n
        return r

    def call(self, name, **args):
        r = self.send("tools/call", {"name": name, "arguments": args})
        return r["result"]


@pytest.fixture
def mcp(wk):
    p = wk.proc("mcp", env={"WK_WRITER": "dev"}, stdin=subprocess.PIPE)
    yield Client(p)
    if p.poll() is None:
        p.stdin.close()
        p.wait(timeout=20)


def text(res):
    return res["content"][0]["text"]


def test_initialize_and_fallback(mcp):
    r = mcp.send("initialize", {"protocolVersion": "2025-06-18"})["result"]
    assert r["protocolVersion"] == "2025-06-18"
    assert r["serverInfo"] == {"name": "worktrack", "version": __version__}
    assert "tools" in r["capabilities"] and "resources" in r["capabilities"]
    assert r["instructions"]
    assert mcp.send("initialize", {"protocolVersion": "1999-01-01"})["result"]["protocolVersion"] == "2025-11-25"
    assert mcp.send("ping")["result"] == {}


def test_notification_gets_no_reply(mcp):
    mcp.send("notifications/initialized", notify=True)
    assert mcp.send("ping")["result"] == {}  # the next reply is ping's, so nothing was sent for the notification


def test_tools_list(mcp):
    tools = mcp.send("tools/list")["result"]["tools"]
    names = [t["name"] for t in tools]
    assert sorted(names) == sorted("context list show claim release note park close measure evidence new order".split())
    for t in tools:
        s = t["inputSchema"]
        assert s["type"] == "object" and isinstance(s["properties"], dict) and t["description"]
        assert set(s.get("required", [])) <= set(s["properties"])
    show = next(t for t in tools if t["name"] == "show")["inputSchema"]
    assert show["required"] == ["id"] and "level" in show["properties"]


def test_flow(mcp):
    r = mcp.call("new", title="first thing", summary="a summary")
    assert not r["isError"], r
    cid = json.loads(text(r))["id"]
    r = mcp.call("show", id=cid, level=2)
    assert not r["isError"] and cid in text(r)
    assert not mcp.call("claim", id=cid)["isError"]
    assert not mcp.call("note", id=cid, text="a note from the agent")["isError"]
    r = mcp.call("context", target=cid)
    assert not r["isError"] and cid in text(r)
    r = mcp.call("list")
    assert not r["isError"] and cid in text(r)
    r = mcp.call("context")
    assert not r["isError"]


def test_error_has_fix(mcp):
    r = mcp.call("show", id="nope-999")
    assert r["isError"] is True
    assert "fix" in text(r)


def test_cwd_restored(mcp, wk):
    mcp.call("list")
    assert mcp.call("list")["isError"] is False  # server cwd intact for the next call


def test_unknown_method_and_tool(mcp):
    assert mcp.send("nope/nothing")["error"]["code"] == -32601
    assert mcp.send("tools/call", {"name": "nosuch", "arguments": {}})["error"]["code"] == -32602
    assert mcp.send("tools/call", {"name": "show", "arguments": {}})["error"]["code"] == -32602
    assert mcp.send("tools/call", {"name": "show", "arguments": {"id": "x", "bogus": 1}})["error"]["code"] == -32602
    assert mcp.send("tools/call", {"arguments": {}})["error"]["code"] == -32602


def test_resources(mcp):
    cid = json.loads(text(mcp.call("new", title="res item")))["id"]
    res = mcp.send("resources/list")["result"]["resources"]
    assert {"wk://worklist", "wk://index"} <= {r["uri"] for r in res}
    tpl = mcp.send("resources/templates/list")["result"]["resourceTemplates"]
    assert {t["uriTemplate"] for t in tpl} == {"wk://item/{id}", "wk://context/{id}"}
    wl = mcp.send("resources/read", {"uri": "wk://worklist"})["result"]["contents"][0]
    assert cid in wl["text"]
    it = mcp.send("resources/read", {"uri": f"wk://item/{cid}"})["result"]["contents"][0]
    assert cid in it["text"] and it["uri"] == f"wk://item/{cid}"
    assert cid in mcp.send("resources/read", {"uri": f"wk://context/{cid}"})["result"]["contents"][0]["text"]
    assert "error" in mcp.send("resources/read", {"uri": "wk://item/zzz-404"})
    assert "error" in mcp.send("resources/read", {"uri": "http://other"})


def test_stdout_only_json_and_eof(wk):
    p = wk.proc("mcp", env={"WK_WRITER": "dev"}, stdin=subprocess.PIPE)
    msgs = [{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "list", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "show", "arguments": {"id": "zz"}}}]
    out, err = p.communicate("\n".join(json.dumps(m) for m in msgs) + "\nnot json\n", timeout=60)
    assert p.returncode == 0
    lines = out.splitlines()
    assert len(lines) == 3
    for ln in lines:
        assert json.loads(ln)["jsonrpc"] == "2.0"


def test_tool_schemas_match_cli_flags():
    """Every MCP tool parameter maps to a real flag (or positional) of its CLI command, so schemas cannot drift."""
    import argparse
    from worktrack import cli
    from worktrack.commands.mcp import TOOLS
    sub = next(a for a in cli.build_parser()._actions if isinstance(a, argparse._SubParsersAction))
    for tool, (_, params) in TOOLS.items():
        sp = sub.choices[tool]
        flags = {s for a in sp._actions for s in a.option_strings}
        dests = {a.dest for a in sp._actions if not a.option_strings}
        for name, kind, _, _ in params:
            name = name.lstrip("!")
            if kind in ("pos", "list_pos"):
                assert name.replace("-", "_") in dests, (tool, name)
            else:
                assert f"--{name}" in flags, (tool, name)
