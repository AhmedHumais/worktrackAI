# worktrack (`wk`)

A plain-text work tracker for software projects where many AI agent sessions (and humans) work in
parallel. Nothing is silently lost or overridden: every change is a journal event, every write is
atomic and locked, a hand edit of structured data is refused, and parked work cannot be parked
without a note on how to resume it.

- **Plain files in git.** A `.works/` folder holds the *work tree* (group files of cards, the full
  hierarchy), registers for questions/limits/facts/decisions, an append-only journal, and the
  *worklist* `WORKLIST.md`: the live slice only, in four bounded sections (ACTIVE by lane, QUEUE,
  BLOCKED / PARKED, INTEGRATION QUEUE). Closed items leave it at once.
- **Lanes.** Parallel streams, one per agent or session, each with a WIP limit. One active item =
  one git worktree = one branch = one owner. A lead allocates (`wk alloc`), an agent claims with a
  lease (`wk claim`); an expired lease shows as STALE and is never taken over silently.
- **Cheap to read.** Reading tiers: a one-line item (~25 tokens), a card head (~150), a full card
  (<= 1.5k). Every result carries `file:start-end`, so agents read exact line ranges, never whole files.
- **Safe with many writers.** Per-group lock files (O_EXCL, stale takeover is logged), write-ahead
  journal, temp-file + fsync + rename, card revisions, `wk fsck --repair` after a crash.
- **Stdlib only.** Python >= 3.10, no runtime dependencies.

Status: phase 1 (formats and the local core). Sync between machines, agent hooks and the archive
move are phase 2. See [docs/DESIGN.md](docs/DESIGN.md) and [docs/FORMAT.md](docs/FORMAT.md).

Licence: **not chosen yet** (pending the owner's decision). Until a licence is added, no rights are granted.

## Install

```sh
pipx install git+https://github.com/AhmedHumais/worktrackAI.git     # or, from a clone:
pip install -e .
```

## Quick start

```sh
cd my-project
wk init --prefix mp                 # creates .works/ (its own git repo; auto-commits every write)
wk new "Cache the config parse" -g perf/startup -s "Startup spends 40% parsing config." \
       -w "startup under 200 ms on the sample project"
wk list                             # the worklist (also: bare `wk`); wk now = stale work first
wk alloc mp-7k2qf3 --lane alpha     # lead: allocate to a lane (WIP limits in config.toml [lanes])
wk claim mp-7k2qf3                  # from the lane's git worktree; one claim wins, others get exit 4
wk note mp-7k2qf3 "parse is 160 ms of 410 ms"
wk park mp-7k2qf3 --resume "Next: invalidate the cache on mtime in loader.load()" --until date:2026-02-01
wk resume mp-7k2qf3                 # card + ancestors + recent events + live git state
wk prove mp-7k2qf3 1 commit:abc1234
wk submit mp-7k2qf3 --waits-on review                    # into the integration queue (wk queue)
wk close mp-7k2qf3 --reason done --proof trailer:main   # commit carrying 'Work: mp-7k2qf3'
```

Commands: `init new show resume list lanes queue ls now alloc claim reassign order park submit
close prove note mv split find check fsck trailers` (bare `wk` = `wk list`).
Every command takes `--json`. Exit codes: 0 ok, 1 internal error, 2 usage, 3 not found,
4 conflict (lock, claim, revision), 5 refused (a rule), 6 problems found (`check`, `fsck`).
Every error prints the command that fixes it.

## Agent setup

The short block below goes in `AGENTS.md` (`wk init --agent-files` writes it between `<!-- wk:begin -->` and
`<!-- wk:end -->` markers, idempotently, and adds `@AGENTS.md` to a missing `CLAUDE.md`):

```markdown
Work context is injected at session start; otherwise run `wk context` (or `wk context <id>`). Follow the links it
prints; never grep or read .works files directly.
```

**Claude Code** (plugin: hooks, skill and MCP server):

```
/plugin marketplace add AhmedHumais/worktrackAI
/plugin install worktrack@worktrack
```

Or without the plugin: `wk hooks install --claude` (project; add `--global` for all projects;
`wk hooks uninstall --claude` removes only wk's entries) and `claude mcp add worktrack -- wk mcp`.

**Codex, Gemini CLI, Cursor** (no hooks; MCP server plus the AGENTS.md block above):

```json
{"mcpServers": {"worktrack": {"command": "wk", "args": ["mcp"]}}}
```

Put it in the tool's MCP config (Codex `~/.codex/config.toml` `[mcp_servers.worktrack]` with `command = "wk"`,
`args = ["mcp"]`; Gemini `.gemini/settings.json`; Cursor `.cursor/mcp.json`).

## Rules block for AGENTS.md

Paste this into your project's `AGENTS.md` (or `CLAUDE.md`):

```markdown
## Work tracking (wk)
- All work items live in `.works/` and change only through `wk` (it locks, journals and commits).
- Start of a session: `wk list --lane <your lane>` (or `wk now`). Continue your active item, or claim
  the item allocated to your lane: `wk claim <id>` from your own git worktree (one active item = one
  git worktree = one branch = one owner). A lane at its WIP limit cannot claim: park first.
- Read the smallest tier: `wk show <id> -l 0|1|2`, `wk resume <id>` to continue an item,
  `wk find "<text>"`, `wk ls --mine|--group G|--state S`. Never read WORKLIST.md, `journal/` or a
  whole group file; when you need a card's text, read only the `file:start-end` range wk prints.
- Write only your own cards. The lead allocates (`wk alloc`), reorders (`wk order`) and reassigns
  (`wk reassign --why`); never take over another agent's claim yourself.
- While working: `wk note <id> "<finding>"`; keep the Resume current:
  `wk resume <id> --set "<where it stands; the next step; branch; commands>"`.
- Stopping before done: `wk park <id> --reason "<why>" --resume "<...>" --until date:YYYY-MM-DD|after:<id>|event:<text>`
  (or `--blocked-by <id>`). Branch finished: `wk submit <id> --waits-on review|gate|owner-word`.
- Done: `wk close <id> --reason done --proof commit:<sha>|trailer:<ref>|test:<file>|bench:<id>`.
  Free-text proof is `unverified:<text>` and shows as unverified. Prove each close-when criterion
  with `wk prove <id> <n> <proof>`. Other reasons: dropped (--why), superseded/duplicate (--by <id>).
- Commits for an item carry the trailer `Work: <id>`.
- New work you discover: `wk new "<title>"` (lands in the inbox group); never keep a private TODO list.
- On any wk error, run the `fix:` command it prints. Run `wk check` before ending a session.
```

## Development

```sh
pip install -e '.[test]'
git config core.hooksPath .githooks         # commit-msg and deny-list pre-commit hooks
export WK_DENYLIST=/path/outside/the/repo/denylist.txt
pytest -q
```

The pre-commit hook refuses staged content that contains any string of the deny-list file named by
`WK_DENYLIST` (kept outside the repository). The commit-msg hook refuses AI attribution lines.
Fixtures and tests are synthetic.
