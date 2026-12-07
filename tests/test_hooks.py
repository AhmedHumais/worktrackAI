import json
import subprocess
import sys

from conftest import new


def hook(root, ev, payload, env=None):
    import os
    e = dict(os.environ)
    e.update(env or {})
    p = subprocess.run([sys.executable, "-m", "worktrack", "hooks", "run", ev], cwd=root, env=e, input=json.dumps(payload),
                       capture_output=True, text=True, timeout=60)
    return p.returncode, p.stdout


def setup(wk):
    a = new(wk, "Parse the config", "-g", "perf/startup")
    assert wk("claim", a).code == 0
    (wk.root / "lib").mkdir()
    (wk.root / "lib" / "a.txt").write_text("x\ny\n")
    (wk.root / "other.txt").write_text("z\n")
    assert wk("link", a, "--ref", "lib/a.txt").code == 0
    return a


def break_item(wk, cid):
    """Hand-edit the state line of one card: a hand-edit-structured problem on that item."""
    for f in (wk.store / "groups").rglob("*.md"):
        t = f.read_text()
        i = t.find(cid)
        if i >= 0:
            j = t.index("state: ", i)
            k = t.index("\n", j)
            f.write_text(t[:j] + "state: done" + t[k:])
            return
    raise AssertionError(cid)


def test_no_store_is_silent(tmp_path):
    for ev in ("session-start", "post-tool", "stop"):
        assert hook(tmp_path, ev, {"tool_input": {"file_path": str(tmp_path / "x")}}) == (0, "")


def test_garbage_stdin_is_silent(wk):
    p = subprocess.run([sys.executable, "-m", "worktrack", "hooks", "run", "stop"], cwd=wk.root, input="not json",
                       capture_output=True, text=True)
    assert (p.returncode, p.stdout) == (0, "")


def test_session_start(wk):
    a = setup(wk)
    code, out = hook(wk.root, "session-start", {"hook_event_name": "SessionStart", "source": "startup"})
    d = json.loads(out)["hookSpecificOutput"]
    assert code == 0 and d["hookEventName"] == "SessionStart" and a in d["additionalContext"]


def test_session_start_index_view_without_claim(wk):
    new(wk, "Something", "-g", "g1")
    code, out = hook(wk.root, "session-start", {})
    assert code == 0 and (not out or "additionalContext" in json.loads(out)["hookSpecificOutput"])


def test_post_tool(wk):
    a = setup(wk)
    code, out = hook(wk.root, "post-tool", {"tool_name": "Read", "tool_input": {"file_path": str(wk.root / "lib" / "a.txt")}})
    d = json.loads(out)["hookSpecificOutput"]
    assert d["hookEventName"] == "PostToolUse" and a in d["additionalContext"]
    assert hook(wk.root, "post-tool", {"tool_input": {"file_path": str(wk.root / "other.txt")}}) == (0, "")
    assert hook(wk.root, "post-tool", {"tool_input": {"file_path": str(wk.store / "config.toml")}}) == (0, "")
    assert hook(wk.root, "post-tool", {"tool_input": {}}) == (0, "")


def test_stop(wk):
    a = setup(wk)
    assert hook(wk.root, "stop", {}) == (0, "")
    break_item(wk, a)
    assert wk("check", "--mine").code != 0
    code, out = hook(wk.root, "stop", {})
    assert code == 0 and "wk problems" in json.loads(out)["systemMessage"] and a in out
    assert hook(wk.root, "stop", {"stop_hook_active": True}) == (0, "")


def test_install_idempotent_keeps_foreign(wk, tmp_path):
    s = wk.root / ".claude" / "settings.json"
    s.parent.mkdir()
    s.write_text(json.dumps({"permissions": {"allow": ["x"]},
                             "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "other-tool"}]}]}}))
    assert wk("hooks", "install", "--claude").code == 0
    first = s.read_text()
    assert wk("hooks", "install", "--claude").code == 0
    assert s.read_text() == first
    d = json.loads(first)
    assert d["permissions"] == {"allow": ["x"]}
    cmds = [h["command"] for g in d["hooks"]["Stop"] for h in g["hooks"]]
    assert cmds == ["other-tool", "wk hooks run stop"]
    assert d["hooks"]["PostToolUse"][0]["matcher"] == "Read|Edit|Write"
    assert wk("hooks", "uninstall", "--claude").code == 0
    d = json.loads(s.read_text())
    assert d["hooks"] == {"Stop": [{"hooks": [{"type": "command", "command": "other-tool"}]}]}
    assert d["permissions"] == {"allow": ["x"]}


def test_install_global(wk, tmp_path):
    assert wk("hooks", "install", "--claude", "--global").code == 0
    assert (tmp_path / "home" / ".claude" / "settings.json").exists()


def test_init_agent_files(repo, capsys):
    from conftest import Wk
    w = Wk(repo, capsys)
    (repo / "AGENTS.md").write_text("# Mine\nkeep this\n")
    assert w("init", "--prefix", "tp", "--agent-files").code == 0
    t = (repo / "AGENTS.md").read_text()
    assert t.startswith("# Mine\nkeep this\n") and t.count("<!-- wk:begin -->") == 1
    assert (repo / "CLAUDE.md").read_text() == "@AGENTS.md\n"
    (repo / "AGENTS.md").write_text(t + "\nafter text\n")
    assert w("init", "--agent-files").code == 0   # store exists: only the files are rewritten
    t2 = (repo / "AGENTS.md").read_text()
    assert t2 == t + "\nafter text\n" and t2.count("<!-- wk:begin -->") == 1


def test_check_mine(wk):
    a = new(wk, "Mine", "-g", "g1")
    b = new(wk, "Other", "-g", "g1")
    assert wk("claim", a).code == 0
    break_item(wk, a)
    break_item(wk, b)
    allp = wk.j("check")[1]["problems"]
    mine = wk.j("check", "--mine")[1]["problems"]
    assert {p["id"] for p in allp} >= {a, b} and {p["id"] for p in mine} == {a}


def test_session_start_in_linked_worktree_injects_its_item_with_resolvable_links(wk, tmp_path):
    """The item claimed in a linked worktree is found by the hook's cwd (git toplevel -> card worktree), not by the
    session's agent name; links in the injected text resolve from that cwd (the store is the main checkout's)."""
    import os
    import re
    from conftest import git
    other = new(wk, "Unrelated first item", "-g", "perf/startup")
    a = new(wk, "Fix the worktree bug", "-g", "perf/startup", "--summary", "the substance of the item")
    wt = tmp_path / "wt-a"
    git(wk.root, "worktree", "add", "-q", "-b", "feat/a", str(wt))
    env = {**os.environ, "WK_AGENT": "lead"}
    p = subprocess.run([sys.executable, "-m", "worktrack", "claim", a], cwd=wt, env=env, capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    code, out = hook(wt, "session-start", {"cwd": str(wt), "source": "startup"}, env={"WK_AGENT": "someone-else"})
    ctx = json.loads(out)["hookSpecificOutput"]["additionalContext"]
    assert ctx.startswith(f"## {a} ") and "the substance of the item" in ctx and other not in ctx.split("\n")[0]
    links = re.findall(r"\]\(([^)#]+)#", ctx)
    assert links and all(os.path.isabs(x) and os.path.exists(x) for x in links)
    code, out = hook(wk.root, "session-start", {"cwd": str(wk.root)}, env={"WK_AGENT": "someone-else"})
    ctx = json.loads(out)["hookSpecificOutput"]["additionalContext"]
    links = re.findall(r"\]\(([^)#]+)(?:#|\))", ctx)
    assert links and all(not os.path.isabs(x) and (wk.root / x).exists() for x in links)
