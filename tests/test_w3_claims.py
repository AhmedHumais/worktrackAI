"""Wave 3 claims: claims without a git worktree, --worktree, release, role change, agent naming (FORMAT 15.16)."""
import getpass
import io
import json
import sys

from conftest import git, new
from worktrack import config
from worktrack.card import clean
from worktrack.commands import hooks


def _cfg(wk, table, line):
    p = wk.store / "config.toml"
    t = p.read_text()
    t = t.replace(f"[{table}]\n", f"[{table}]\n{line}\n", 1)
    p.write_text(t)


def test_shared_checkout_needs_reason_then_two_agents_share_it(wk, monkeypatch):
    a, b = new(wk, "first"), new(wk, "second")
    assert wk("claim", a).code == 0
    monkeypatch.setenv("WK_AGENT", "agent2")
    r = wk("claim", b)
    assert r.code != 0 and "--no-worktree" in r.err  # the conflict names the way out
    r = wk("claim", b, "--no-worktree")
    assert r.code != 0 and "needs a reason" in r.err
    code, d = wk.j("claim", b, "--no-worktree", "--why", "shared checkout")
    assert code == 0, d
    card = wk("show", b, "-l", "2").out
    assert "worktree:" not in card.split("## Log")[0] or "worktree: " not in card
    assert "no worktree" in wk("show", b, "-l", "2").out  # the log line names where it was claimed


def test_unbound_kinds_and_bind_off(wk, monkeypatch):
    _cfg(wk, "claims", 'unbound_kinds = ["idea", "experiment"]')
    a = new(wk, "bound work")
    e = new(wk, "a run", "--kind", "experiment")
    assert wk("claim", a).code == 0
    monkeypatch.setenv("WK_AGENT", "agent2")
    code, d = wk.j("claim", e)  # no flag, no reason: the kind is unbound
    assert code == 0, d
    rows = json.loads(wk("show", e, "--json").out)
    assert not rows.get("fields", rows).get("worktree")


def test_bind_worktree_false(wk, monkeypatch):
    _cfg(wk, "claims", "bind_worktree = false")
    a, b = new(wk, "one"), new(wk, "two")
    assert wk("claim", a).code == 0
    monkeypatch.setenv("WK_AGENT", "agent2")
    assert wk("claim", b).code == 0
    assert wk("check").code == 0


def test_claim_for_another_worktree_and_hint(wk, repo, monkeypatch, tmp_path):
    a, b = new(wk, "one"), new(wk, "two")
    other = tmp_path / "wt2"
    git(repo, "worktree", "add", "-q", str(other), "-b", "side")
    code, d = wk.j("claim", b, "--worktree", other, "--lane", "l2")
    assert code == 0, d
    show = wk("show", b, "-l", "2").out
    assert str(other) in show and "side" in show
    # the main checkout: claim a; then another agent tries b from the main checkout -> hint points at b's worktree
    assert wk("claim", a).code == 0
    assert wk("park", b, "--resume", "next", "--until", "event:later").code == 0  # keeps its worktree
    monkeypatch.setenv("WK_AGENT", "agent2")
    r = wk("claim", b)  # from the main checkout, where a is active: the hint names b's own worktree
    assert r.code != 0 and f"cd {other}" in r.err and f"--worktree {other}" in r.err, r
    assert wk("claim", b, "--worktree", other).code == 0
    assert wk("claim", a, "--worktree", tmp_path / "nope").code != 0


def test_release_keeps_resume_and_lane(wk, monkeypatch):
    a = new(wk, "one")
    assert wk("claim", a, "--lane", "l1").code == 0
    assert wk("note", a, "--section", "Resume", "next: step two").code == 0
    assert wk("release", a).code != 0  # --why is required
    code, d = wk.j("release", a, "--why", "switching tasks")
    assert code == 0 and d["state"] == "open" and d["lane"] == "l1", d
    show = wk("show", a, "-l", "2").out
    assert "next: step two" in show and "claim: " not in show and "released" in show
    assert wk("release", a, "--why", "again").code != 0  # not claimed
    # another agent's running claim needs --force
    assert wk("claim", a).code == 0
    monkeypatch.setenv("WK_AGENT", "agent2")
    assert wk("release", a, "--why", "x").code != 0
    assert wk("release", a, "--why", "x", "--force").code == 0


def test_role_change_same_writer_is_not_a_takeover(wk, monkeypatch):
    a = new(wk, "one")
    monkeypatch.delenv("WK_AGENT")
    assert wk("claim", a).code == 0
    monkeypatch.setenv("WK_AGENT", "reviewer")
    code, d = wk.j("claim", a)
    assert code == 0 and d["claim"].startswith("reviewer@") and "displaced" not in d, d
    assert "role change" in wk("show", a, "-l", "2").out
    # between two named roles it is still a takeover
    monkeypatch.setenv("WK_AGENT", "coder")
    assert wk("claim", a).code != 0


def test_default_identity_hint_on_wip_limit(wk, monkeypatch):
    a, b = new(wk, "one"), new(wk, "two")
    monkeypatch.delenv("WK_AGENT")
    assert wk("claim", a).code == 0
    r = wk("claim", b, "--no-worktree", "--why", "x")
    assert r.code != 0 and "WK_AGENT" in r.err


def test_global_agent_option(wk, monkeypatch):
    a = new(wk, "one")
    code, d = wk.j("--agent", "sub-1234", "claim", a)
    assert code == 0 and d["claim"].startswith("sub-1234@"), d
    import os
    assert os.environ["WK_AGENT"] == "agent1"  # restored


def _hook(payload, monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    class A: event = "pre-tool"
    hooks.cmd_run(A)
    out = capsys.readouterr().out
    return json.loads(out) if out else None


def test_pretool_names_subagents(monkeypatch, capsys):
    base = {"hook_event_name": "PreToolUse", "tool_name": "Bash"}
    assert _hook({**base, "tool_input": {"command": "wk claim x"}}, monkeypatch, capsys) is None  # main session
    sub = {**base, "agent_id": "a32f544fdaf14ead7", "agent_type": "general-purpose"}
    o = _hook({**sub, "tool_input": {"command": "wk claim x --why 'a b'", "description": "d"}}, monkeypatch, capsys)
    hs = o["hookSpecificOutput"]
    assert hs["updatedInput"] == {"command": "wk --agent general-purpose-a32f544f claim x --why 'a b'", "description": "d"}
    assert hs["permissionDecision"] == "allow"
    for cmd in ("wk claim x && rm -rf y", "echo wk", "WK_AGENT=me wk claim x", "wk --agent me claim x", "wk $(x)"):
        assert _hook({**sub, "tool_input": {"command": cmd}}, monkeypatch, capsys) is None, cmd
    o = _hook({**sub, "tool_input": {"command": "wk-run"}}, monkeypatch, capsys)
    assert o["hookSpecificOutput"]["updatedInput"]["command"] == "wk-run --agent general-purpose-a32f544f"


def test_hooks_install_at_code_root(wk, repo, monkeypatch):
    sub = repo / "deep" / "er"
    sub.mkdir(parents=True)
    monkeypatch.chdir(sub)
    assert wk("hooks", "install", "--claude").code == 0
    s = json.loads((repo / ".claude" / "settings.json").read_text())
    assert "PreToolUse" not in s["hooks"] and not (sub / ".claude").exists()
    assert wk("hooks", "install", "--claude", "--agent-ids").code == 0
    s = json.loads((repo / ".claude" / "settings.json").read_text())
    assert s["hooks"]["PreToolUse"][0]["matcher"] == "Bash"
