---
name: worktrack
description: Use when a project has a .works store (wk work tracker) or the user mentions work items, claims, parking or closing work. Tells an agent how to read context, claim, note, park and close items with wk.
---

# Working with wk

The project's work items live in `.works/` and change only through `wk`.

1. Context first: work context is injected at session start; otherwise run `wk context` (the entry view) or
   `wk context <id>` for one item. Follow the links and `more:` pointers it prints.
2. Never read, grep or edit `.works` files directly; `wk show <id> -l 0|1|2` and `wk find "<text>"` are the reads.
3. Claim before you start: `wk claim <id>` (from your own git worktree; in a shared checkout or a remote run add
   `--no-worktree --why "<why>"`). As a subagent, use your own name: `WK_AGENT=<name>` or `wk --agent <name> ...`.
   Do not take over another agent's claim; to give one back without parking: `wk release <id> --why "<why>"`.
4. While working: `wk note <id> "<finding>"`, and keep the Resume current: `wk resume <id> --set "<where it stands; next step>"`.
5. Stopping early: `wk park <id> --reason "<why>" --resume "<...>" --until <trigger>` (or `--blocked-by <id>`).
6. Done: `wk close <id> --reason done --proof commit:<sha>|test:<file>|trailer:<ref>`; commits carry `Work: <id>`.
7. New work you discover: `wk new "<title>"`. Every error prints a `fix:` command; run it. Run `wk check --mine` before ending.
