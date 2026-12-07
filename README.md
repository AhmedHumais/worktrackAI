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

| Command | What it does |
|---|---|
| `init` | create a .works store here |
| `new` | create an item |
| `show` | show a card at a reading tier: -l 0 line, 1 head, 2 full card |
| `resume` | the resume read (card, ancestors, events, git state), or --set/--append |
| `ls` | list items (live by default) |
| `now` | what needs attention: stale work first, then claims, review, resurfacing, open |
| `claim` | claim an item (one claim wins; takeover needs --takeover --why); `--worktree <path>` claims for another git worktree, `--no-worktree --why` binds none (shared checkout, remote run) |
| `release` | drop a claim without parking: back to open, Resume and lane kept (`--why`; another agent's running claim needs `--force`) |
| `park` | park (or block) an item: needs a Resume and a resurface trigger |
| `close` | close an item: done (with proof), dropped, superseded or duplicate |
| `merged` | close a queued item as done once its branch is merged into the integration target |
| `prove` | mark close-when criterion N as proven |
| `note` | append a log note (or --when criterion, --link) |
| `mv` | move an item to another group (its id never changes) |
| `split` | move cards from one group to a new one, by parent or by ids |
| `find` | search cards (ids, titles, text); prints L0 lines with file:range |
| `check` | lint: budgets, hand edits, stale work (exit 6 on problems) |
| `fsck` | verify the store; --repair finishes interrupted writes and rebuilds from the journal |
| `list` | the worklist: ACTIVE by lane, QUEUE, BLOCKED / PARKED, INTEGRATION QUEUE |
| `lanes` | per-lane load against its WIP limit |
| `queue` | the integration queue: finished branches waiting to merge |
| `alloc` | (lead) allocate an item to a lane |
| `reassign` | (lead) move an item to another lane, releasing its claim (journalled) |
| `block` | mark an unclaimed item blocked by other items (no Resume needed) |
| `order` | move an item in the queue (journalled) |
| `submit` | put the item's branch into the integration queue |
| `trailers` | list commits carrying 'Work: <id>' trailers |
| `idea` | put an idea in the pool (= new --option --kind idea) |
| `commit` | commit a pool item (option or shelved) to the queue: it becomes open |
| `pool` | list options by score (--all adds shelved ones with their trigger) |
| `verdict` | set a hypothesis verdict (open, supported, refuted, inconclusive) with confidence |
| `evidence` | record a finding as evidence for or against a hypothesis |
| `reviewed` | clear review-due (one --cause "<cause> <id>", or all) |
| `score` | score an item: --value/--odds/--cost/--info (1-5) and --mode, journalled with --why |
| `rerank` | suggest or apply moves that sort scored items by score (queue or pool) |
| `changes` | list state, rank, verdict, confidence, lane, claim and review-due changes |
| `portfolio` | count active and open items by mode against the explore target |
| `tree` | an item and its descendants by parent, indented (--depth N, default 6) |
| `research` | hypotheses with verdict, confidence trend and evidence counts |
| `import` | import rows of a CSV or Markdown table as items (source keeps re-runs idempotent; `--show-map-fields` lists the allowed fields and sections) |
| `reopen` | reopen a closed item (restores the archived card) or move a shelved item back to option |
| `link` | link an item to a file span (--ref path[#anchor]) or to another item/group (--related) |
| `unlink` | remove a ref or related link (needs --why) |
| `measure` | log a measurement or piece of evidence as an append-only record, with its conditions |
| `context` | budgeted context for an item, group:<g>, --topic or --path (no argument: the entry index) |
| `mcp` | run the MCP server on stdio (the same commands as MCP tools and resources) |
| `hooks` | agent hooks: run <event> (stdin JSON), install/uninstall --claude |
| `brief` | agent brief for one item: its governing decisions first, then the budgeted context |
| `sync` | fetch, merge (journal-aware) and push the store's repository; fails loudly if anything is unpushed |
| `proofs` | check the commit proofs of done items against the integration target (patch-id, reverts); --apply records |
| `branches` | branches no live item names; items whose branch is gone |
| `trim` | safe cleanup (dry run; --apply clears branch/worktree of closed items whose branch is gone) |
| `digest` | a short Markdown summary for a phone (--since, --out stdout, file:<path> or gh-issue:<n>) |
| `mirror` | regenerate the configured mirror files (generated views kept as files); --add/--remove/--show/--force |

Bare `wk` = `wk list`. Every command takes `--json`. Exit codes: 0 ok, 1 internal error, 2 usage, 3 not found,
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
It writes the project's settings at the code root, from any subfolder. With subagents, add `--agent-ids`: a
PreToolUse hook then rewrites a plain `wk ...` call inside a subagent to `wk --agent <type>-<id> ...`, so each
subagent claims in its own lane (Claude Code exposes the subagent's id only to hooks, not to its shell); without it,
give every subagent its own `WK_AGENT=<name>` (or `wk --agent <name> <command>`).
Use one of the two, not both, or every hook runs twice. The plugin runs `wk` through `uvx` pinned to a release
tag (override with `WK_TAG`), or a `wk` on `PATH` when `uvx` is missing; its hooks do nothing in a project
without `.works/`.

Store discovery: `$WK_STORE`, else the nearest `.works/` at or above the working directory, else the main
checkout's `.works/` when you run inside a linked git worktree, so every agent worktree shares one store. The
session-start hook injects `wk context` of the item claimed in the session's worktree (else the item claimed by
`WK_AGENT`, else the entry index); links in hook, MCP and `wk context` output resolve from the caller's directory.
A slow command? `WK_TIMING=1 wk <command>` prints one stderr line (total time, lock waits, git calls and fsyncs) and the slowest git calls with their milliseconds.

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
  Each agent (and each subagent) has its own name: `WK_AGENT=<name>` or `wk --agent <name> ...`.
  Shared checkout or remote run: `wk claim <id> --no-worktree --why "<why>"`; drop a claim: `wk release <id> --why`.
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

## Projects that may not commit, or need one tracker file

- Backup of the store: `[git] autopush = true` in `config.toml` pushes the store branch after each autocommit, in a detached background process that coalesces bursts (a write never waits for it; `wk check` reports `unpushed` when it fails).

- No commits in the code repository: `wk init --store ~/stores/proj` creates the store outside it, with
  autocommit off (add `--git` and the store directory becomes its own small repository). Nothing is written
  into the code repository (no `.gitignore` or exclude edit, no commit). The journal stays the audit trail.
- Find the store with `export WK_STORE=~/stores/proj` (in the shell, or the agent harness environment);
  `config.toml` keeps `[project] code_root` so refs and branches still resolve.
- One tracker file kept current: `wk mirror --add notes/IDEAS.md "pool --all"` regenerates that file from a
  view after every write (views: list, pool, research, now, tree, context, evidence ls).
- A mirror file starts with a `wk-mirror sha=...` line. If someone edits it by hand, wk will not overwrite
  it: `wk check` reports `mirror-edited`; see the difference with `wk mirror --show <path>`, copy the edit
  into wk (`wk note ...`), then `wk mirror --force <path>`.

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
