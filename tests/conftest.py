"""Shared fixtures: a synthetic code repository with a fresh store, and an in-process `wk` runner."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from worktrack import cli

GIT_ENV = {
    "GIT_AUTHOR_NAME": "Test Author", "GIT_AUTHOR_EMAIL": "author@example.org",
    "GIT_COMMITTER_NAME": "Test Author", "GIT_COMMITTER_EMAIL": "author@example.org",
    "GIT_CONFIG_NOSYSTEM": "1",
}


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class Result:
    def __init__(self, code, out, err):
        self.code, self.out, self.err = code, out, err

    @property
    def json(self):
        return json.loads(self.out)

    def __repr__(self):
        return f"Result(code={self.code}, out={self.out[:400]!r}, err={self.err[:400]!r})"


class Wk:
    """Runs `wk` in-process (fast) or as a subprocess (for crash and concurrency tests)."""

    def __init__(self, root, capsys):
        self.root, self.capsys = Path(root), capsys

    def __call__(self, *args):
        self.capsys.readouterr()
        code = cli.main([str(a) for a in args])
        out, err = self.capsys.readouterr()
        return Result(code, out, err)

    def j(self, *args):
        r = self(*args, "--json")
        return r.code, r.json

    def proc(self, *args, env=None, **kw):
        e = dict(os.environ)
        e.update(env or {})
        return subprocess.Popen([sys.executable, "-m", "worktrack", *map(str, args)], cwd=self.root, env=e,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, **kw)

    def run(self, *args, env=None):
        p = self.proc(*args, env=env)
        out, err = p.communicate(timeout=60)
        return Result(p.returncode, out, err)

    @property
    def store(self):
        return self.root / ".works"


@pytest.fixture
def repo(tmp_path, monkeypatch):
    for k, v in GIT_ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("WK_WRITER", "hostA-proj")
    monkeypatch.setenv("WK_AGENT", "agent1")
    monkeypatch.setenv("WK_SESSION", "s1")
    monkeypatch.delenv("WK_NOW", raising=False)
    monkeypatch.delenv("WK_STORE", raising=False)
    monkeypatch.delenv("WK_CRASH_AT", raising=False)
    code = tmp_path / "proj"
    code.mkdir()
    git(code, "init", "-q", "-b", "main")
    (code / "README.txt").write_text("synthetic project\n")
    git(code, "add", "-A")
    git(code, "commit", "-q", "-m", "initial")
    monkeypatch.chdir(code)
    return code


@pytest.fixture
def wk(repo, capsys):
    w = Wk(repo, capsys)
    r = w("init", "--prefix", "tp", "--name", "testproj")
    assert r.code == 0, r
    return w


def new(wk, title, *args):
    code, data = wk.j("new", title, *args)
    assert code == 0, data
    return data["id"]
