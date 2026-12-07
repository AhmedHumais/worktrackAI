import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
J = lambda p: json.loads((ROOT / p).read_text())


def test_manifests():
    pl, mk = J(".claude-plugin/plugin.json"), J(".claude-plugin/marketplace.json")
    assert re.fullmatch(r"[a-z0-9-]+", pl["name"]) and pl["version"] == "0.4.0"
    assert isinstance(pl["author"], dict) and pl["author"]["name"] and pl["description"] and pl["repository"]
    assert mk["owner"]["name"] and mk["name"]
    assert [p["name"] for p in mk["plugins"]] == [pl["name"]] and mk["plugins"][0]["source"] == "./"


def test_paths_and_hooks():
    text = (ROOT / "hooks/hooks.json").read_text() + (ROOT / ".mcp.json").read_text()
    paths = re.findall(r"\$\{CLAUDE_PLUGIN_ROOT\}/([^\"\s\\]+)", text)
    assert paths
    for p in paths:
        assert (ROOT / p).exists(), p
    assert os.access(ROOT / "bin/wk-run", os.X_OK)
    h = J("hooks/hooks.json")["hooks"]
    assert set(h) <= {"SessionStart", "PostToolUse", "Stop"} and set(h) == {"SessionStart", "PostToolUse", "Stop"}
    assert J(".mcp.json")["mcpServers"]["worktrack"]["args"] == ["mcp"]


def test_skill_frontmatter():
    t = (ROOT / "skills/worktrack/SKILL.md").read_text()
    head = t.split("---")[1]
    assert "name: worktrack" in head and "description:" in head


def test_wk_run_without_runners(tmp_path):
    sh = shutil.which("sh")
    env = {"PATH": str(tmp_path)}
    r = subprocess.run([sh, str(ROOT / "bin/wk-run"), "hooks", "run", "stop"], env=env, capture_output=True, text=True)
    assert r.returncode == 0 and r.stdout == ""
    r = subprocess.run([sh, str(ROOT / "bin/wk-run"), "mcp"], env=env, capture_output=True, text=True)
    assert r.returncode == 127 and r.stderr


@pytest.mark.skipif(not shutil.which("claude"), reason="claude not on PATH")
def test_claude_validate():
    r = subprocess.run(["claude", "plugin", "validate", str(ROOT)], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr
