# worktrack design

`wk` is a plain-text work tracker for projects where many AI agent sessions (and humans) work in
parallel. This document says why it is built the way it is. The exact byte-level formats are in
[FORMAT.md](FORMAT.md); where the two differ, FORMAT.md describes what the code does.

## 1. The problem

Several agent sessions work on one project at the same time, on different branches, machines and
git worktrees. Without a shared, disciplined record, the same things go wrong again and again:

- A session stops at its context limit and the next one does not know where it stopped.
- A task is skipped for something urgent, and nobody finds it again.
- Two sessions claim the same task, or one silently overwrites the other's notes.
- A status page says "done" for work that never reached the main line.
- A decision made in one place is not read by the session that later breaks it.
- Tracking files grow until reading them costs more than doing the work.

worktrack is built around three goals, in this order:

1. **Nothing is lost or overridden silently.** Every change is a journal event; every write is
   atomic and locked; a hand edit of structured data is refused, not merged by guesswork.
2. **Reading is cheap.** Most use is reading (resume, status, search). Each reader takes the smallest
   piece that answers its question, and every result names the exact line range to read.
3. **Plain text in git.** Everything is Markdown, TSV or JSON Lines. A human with `grep` and an editor
   can inspect and repair a store. No daemon, no database, no runtime dependency.

## 2. Vocabulary

- **Work tree**: `groups/` plus the cards in them, the full hierarchy of every item ever tracked.
  (Never "worktree": in git that word means a checkout of the code repository.)
- **Worklist**: the live slice of the work tree only, generated as `WORKLIST.md`. Closed items leave it
  at once.
- **Lane**: a parallel stream, one per agent or session, with a WIP limit (`[lanes]` in config).
- **Integration queue**: finished branches waiting to merge.
- **Git worktree**: a checkout of the code repository. One active item is one git worktree, one branch
  and one owner.

## 3. Layout

One folder, `.works/`, holds everything:

```
.works/
  config.toml            project settings and budgets
  WORKLIST.md            the worklist: the live slice of the work tree (generated)
  groups/<area>/<group>.md      cards of one group (an epic, a lane, an inbox)
  registers/<kind>/<area>.md    small kinds (questions, limits, facts, decisions): one card each
  journal/<YYYY-MM>/<writer>.jsonl   append-only events, one file per writer per month
  *.idx                  per-file sidecar index (local cache, gitignored)
  *.lock                 per-group lock files (transient, gitignored)
```

- **WORKLIST.md** is the record of what is live, not a read target. It has four sections: ACTIVE (by
  lane, with each item's git worktree, branch, owner and next step), QUEUE (open items in one global
  rank order, capped at `queue_lines`), BLOCKED / PARKED, and INTEGRATION QUEUE. It is generated from
  the group files and is only kept small by items leaving it when they close. Agents use `wk list`
  (the bare `wk`), `wk now` and `wk ls` instead of reading it. A legacy `WORKS.md` is reported by
  `wk fsck` as `legacy-worklist` and removed by `wk fsck --repair`.
- **Group files** are the unit of shared context: sessions working on one lane read one file and
  see their siblings. A group has a budget (40 live cards or 60 KB by default); above it the tool
  proposes `wk split`. An item has exactly one home group; its id never changes when it moves.
- **Registers** hold the small, long-lived kinds. They are grouped by kind and area with the same
  rules as groups.
- **The journal** has one file per writer (machine plus checkout) per month, so writers never
  append to the same file and git merges of journals never conflict.
- Cards refer to other items by id, never by path, so moves and splits do not rewrite pointers.

## 4. Reading tiers and "read ranges, not files"

| Tier | What | About | Used for |
|---|---|---|---|
| L0 | one worklist-style line | 25 tokens | lists, queues, search hits |
| L1 | card head: heading, structured lines, first Summary line, next step | 150 tokens | choosing what to do |
| L2 | the full live card | at most 1.5k tokens | resuming or doing the task |
| L3 | lineage pack: ancestors, siblings, governing decisions | at most 4k tokens | briefing another agent |
| L4 | journal or archive detail | on demand | audits, disputes |

Phase 1 implements L0 to L2 (`wk ls`, `wk show -l 0|1|2`, `wk resume`, `wk find`). L3 is `wk brief`
(phase 2). L4 is read through the tool, never by hand.

The rule for agents: **read ranges, not files.** Every result prints `file:start-end` (1-based,
inclusive, heading to sentinel). An agent that needs a card's text reads only that range. It never
reads `WORKLIST.md`, `journal/` or a whole group file. This is what keeps the cost of a session start
flat while the store grows. The per-group `.idx` sidecar is what makes the range exact without a
search index.

## 5. The journal: audit trail and repair source

Every change made through `wk` appends one event (JSON Lines): who (writer, session, agent), when,
what operation, the full structured fields of the card at the new revision, the changed free-text
sections, an optional reason, and a log line. The journal is:

- the **audit trail**: "who changed what, when and why" is read from it, and the Log section of a
  card is only its last ten entries;
- the **write-ahead intent** of every transaction (section 8);
- the **repair source**: `wk fsck --repair` replays events through the same function that applied
  them live (`apply_event`), so a card half-written by a killed process, a card damaged by a hand
  edit of a structured line, or a card missing from its file is rebuilt exactly;
- the future **merge-repair source** between machines (phase 2, `wk sync`).

Nothing is deleted from the journal. Months older than a year may be compacted later; that is not
in phase 1.

## 6. Lifecycle: expand and shrink

States: `open`, `active`, `review`, `pending-merge`, `parked`, `blocked` (live), and `done`,
`dropped`, `superseded`, `duplicate` (closed).

- **Claim.** One claim wins. A claim records the lane, the git worktree (the git toplevel) and the
  branch, and sets `active`; any later write by the owner refreshes `active`. It has a lease (2 h by
  default). Another writer can take it over only with `--takeover --why <reason>`, and if the lease
  has not ended also `--force`. The takeover is journalled, the displaced writer is named in the
  result, and the newcomer receives the card's Resume. A claim is refused (exit 5) when the lane is at
  its WIP limit (the fix is `wk park ...`) or when a blocked-by item is still live, and refused
  (exit 4) when another active item already uses the same git worktree and branch.
- **Lanes.** `wk alloc <id> --lane L` (lead) allocates an item to a lane; `wk reassign <id> --lane L
  --why ...` (lead) moves it, releases the claim and is journalled. `wk lanes` shows each lane's load
  against its limit (`default_wip = 1`, or `<lane> = N` in `[lanes]`).
- **Order.** Rank is one global fractional key across all groups, so there is one queue. `wk order
  <id> up|down|top|bottom` or `--before/--after <id>` moves an item (journalled).
- **Submit.** `wk submit <id> --waits-on owner-word|gate|review|none` puts the item's branch into the
  integration queue (state `review`, or `pending-merge`), releases the claim and frees the lane's WIP
  slot. `wk queue` shows the integration queue.
- **Park and block.** Work that is set aside keeps its full card. Parking is refused unless the card
  has a Resume written since the claim (or `--resume` is given) **and** a resurface trigger
  (`date:`, `after:<id>`, `event:<text>`). `--reason` records why it is parked (shown in the
  worklist). `--blocked-by <ids>` implies the state `blocked` and a trigger of `after:<first id>`.
  Skipped work is why the cards exist, so a card cannot be
  set aside without saying where to pick it up and when it comes back.
- **Close.** `done` needs every close-when criterion proven and at least one proof. `dropped` needs
  a reason; `duplicate` and `superseded` need `--by <id>`. A closed card keeps its outcome, proof,
  dates and optional "learned" line, and leaves the worklist.
- **Proofs are typed.** A commit (resolved to its full hash), a commit found by its `Work: <id>`
  trailer (survives squash and cherry-pick), the hash of a test-result file, or a bench record id.
  Free text is allowed but stored as `unverified:<text>` and shown as such everywhere.
- **Size budgets are rules.** Summary 8 lines, Resume 15, Log 10 entries, a card 1.5k tokens, a
  group 40 live cards, WORKLIST.md 600 lines (`worklist_lines`; the old key `works_lines` is still accepted) and its QUEUE 100 lines (`queue_lines`, then a "... N more" line). `wk check` reports every breach with the fix command.
  The pressure goes toward finishing or parking work, not toward a longer file.

## 7. Stale detection

`wk now` lists stale cards first, and `wk check` reports them (exit 6). A live card is stale when:

- it is claimed and has had no event for `stale_hours` (4 by default) (`stale-claim`);
- it is parked or blocked with no resurface trigger (`parked-no-trigger`);
- it records a branch that no longer exists in the code repository (`ref-missing`);
- its lease has ended (`lease-expired`): it is never taken over silently; the fix is the owner
  re-claiming, or `wk reassign`;
- its git worktree no longer exists (`worktree-missing`).

`wk check` also reports `orphan-worktree`: a linked git worktree with no active item (the main
checkout and the store's own checkout are exempt).

Each report carries the command that fixes it. Stale work is the main defence against sessions that
die at their context limit: the next session sees the claim, reads the Resume and either continues
or takes over with a logged reason.

## 8. Concurrency and crash safety

Many sessions on one machine share one store (a linked git worktree finds the main checkout's
store). Each write is a transaction:

1. **Per-group lock.** An `O_EXCL` lock file per group (and one for WORKLIST.md), taken in sorted
   order. It works on local disks, NTFS, NFS and in containers; it is not `flock`, and it is not
   global, so sessions on different groups never wait for each other. The lock file records pid,
   host and time. A lock is stale if its process is gone (same host) or it is older than 120 s. A
   stale lock is taken over, and the takeover is itself a journal event.
2. **Journal intent first.** All events of the transaction are appended to the journal in one write
   and fsynced **before** any file they change is touched. The lock file is marked with the
   transaction id and the journal path.
3. **Group files** are written to a temp file in the same folder, fsynced, then renamed over the
   target.
4. **Derived files** (`.idx` sidecars, WORKLIST.md) are written the same way but not fsynced; they are
   rebuilt by `wk fsck --repair`.
5. **Auto-commit** of the store (section 10).

If a process dies between steps, the next writer that takes over its stale lock finds the
transaction id, reads the intent from the journal and applies whatever the files lack (idempotent:
an event is skipped when the card is already at that revision). `wk fsck --repair` does the same
for the whole store.

Lost updates between sessions are prevented by **`rev` and a hash**. Each card carries a revision
that increases on every write and a hash of its structured data. `--if-rev N` makes a write fail
(exit 4) with a merge hint if the card moved since it was read. Free text changes by append by
default (`wk note`, `wk resume --append`).

**Hand edits.** The structured lines and the Close when list change only through `wk`. A mismatch
between a card's hash and its content is a **refused** write (exit 5) naming `wk fsck --repair`,
which restores the structured data from the journal. Edits to the free-text sections (Summary,
Resume, Log, Links) are allowed: the next command **absorbs** them, journalling the changed
sections as an `absorb` event, so even a hand edit leaves a trace.

## 9. Acceptance tests (tests/test_acceptance.py, tests/test_worklist.py)

The numbers keep the identity of the checks from the original plan; some numbers are not used in
phase 1.

- **AT2** `wk check` flags a claim whose branch is gone, a claim with no recent event, and a parked
  card without a resurface trigger.
- **AT9** Parallel `new` calls produce unique ids; a collision extends the id by one character.
- **AT11** `done` needs typed proof; free text is stored as `unverified`; the reason vocabulary is
  closed.
- **AT17** Concurrent claims: one wins. A stale lock is taken over and the takeover is logged. After
  the lease, a takeover is allowed, logged, and the newcomer gets the Resume.
- **AT19** Work squash-merged or cherry-picked is still found by its `Work:` trailer.
- **AT20** A parked task is resumed by a fresh agent from `wk resume` alone, within the L2 budget.
- **AT22** Closing 500 items shrinks the worklist; every closed card is still found by `wk find` and
  `wk show`. (Phase 1 checks the flag only; see section 11.)
- **AT24** A hand edit of a structured line is refused; a hand edit of Summary is absorbed as a note
  event.

Worklist tests (`tests/test_worklist.py`):

- **WL1** The worklist has four sections and closed items leave it at once.
- **WL2** A claim shows lane, git worktree, branch, owner and next step.
- **WL3** A claim is refused at the lane's WIP limit; `wk park` frees the slot.
- **WL4** One active item per git worktree and branch.
- **WL5** An item with a live blocked-by cannot be claimed.
- **WL6** `alloc`, `order` and `reassign` are journalled.
- **WL7** The integration queue (`wk submit`, `wk queue`).
- **WL8** `wk check` reports `orphan-worktree` and `lease-expired`.
- **WL9** `wk list` is the default view and `--lane` filters it.
- **WL10** A legacy `WORKS.md` is reported and migrated.

Crash tests (`tests/test_crash.py`) kill the process at fixed points (`WK_CRASH_AT`) and verify that
`wk fsck --repair` leaves a consistent store.

## 10. The store as its own repository, or embedded

- **Own (default).** `.works/` is its own git repository, ignored by the code repository (through
  `.git/info/exclude`). Every git worktree and session of the project shares it, on any code branch.
  This keeps tracking data out of code history and lets the tracking repo have its own visibility:
  a private store can serve a public code repository. The code repository carries only `Work: <id>`
  commit trailers, which tie commits to items. `wk` auto-commits the store after every write.
- **Embedded.** `.works/` is tracked by the code repository itself (`wk init --embedded`).
  Auto-commit is off by default; if enabled, it commits only the `.works` path.

Either way the store can be cloned alone and used. The `.gitignore` inside the store excludes
locks, temp files and `.idx` caches.

## 11. Phases

### Phase 1 (this code)

Ships: the formats (card, sentinel, `.idx`, WORKLIST.md, journal), ids, atomic writes with per-group
locks, rev checks, and the commands `init new show resume ls list lanes queue now claim park close
prove note mv split find check fsck alloc reassign order submit trailers`; the section-budget lint; stale detection; typed-or-unverified
proofs; every command with `--json`, fixed exit codes and a printed fix for every error.

Where phase 1 **deviates from the design**:

- **Close flags the state only.** A closed card stays, in full, in its group file. It leaves
  the worklist. There is no archive folder and no shrink to a short closed card yet.
- **Rank is a global fractional key on the card** (`rank:`, a Decimal string with a 7-digit integer
  part), one queue across groups; the worklist is regenerated in that order. `new` appends at the end
  and `wk order` moves an item (`mv` re-ranks to the end).
- **`.idx` sidecars are gitignored local caches**, rebuilt from the group files. They are never
  authoritative, and are not synced.
- **Only the journal and the group files are fsynced.** WORKLIST.md, `.idx` and lock marks are
  derived and are not.
- **WORKLIST.md is generated** by lane and rank (not by goal), without per-line pointers. There is no
  generated `NOW.md` file; `wk now` prints the view.
- **Stale detection** covers stale claims, missing triggers and missing branches. "Branch has
  commits newer than the last Resume" is not implemented.
- **Proof** is checked for existence (the commit exists, the test file is readable), not for
  ancestry on a target line.
- **Not in phase 1:** `wk trim`, `wk brief`, `wk sync`, `wk merge`, `wk branches`, search by SQLite
  (search is a scan of the group files), and agent hooks.

### Phase 2: many machines, hooks, briefs

- `wk sync`: pull, rebase, push with retries; on a git conflict, rebuild a file's structured lines
  from the merged journal and keep both free-text versions, marked for resolution.
- Leases with a recorded clock-skew tolerance; the displaced writer is told at its next command.
- Agent hooks (session start prime, pre-compaction checkpoint, stop check) and a rules block for
  agent instruction files.
- `wk brief` (L3, hard token budget), `wk trim` (overflow of a section to a sidecar file),
  `wk merge`, `wk branches` (branches with no card, the check that finds stranded work).
- The archive move on close: shrink in place to a short closed card, full card to
  `archive/<year>/...`, folded groups, reopen. Re-planning and resurfacing views.

### Phase 3 and 4

- Proof checks by ancestry and patch-id, so a revert reopens an item as `regressed`; "cold" parked
  items; evidence folders.
- A SQLite full-text index only if `wk find` exceeds roughly 200 ms on real data (the sidecars and a
  scan are the baseline).
- Importers for existing trackers, an HTML dashboard (timeline, progress, orphans, decision ledger),
  a daily digest, journal compaction, and packaging for other projects.
