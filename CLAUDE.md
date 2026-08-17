# Working in this repository

## Work in your own worktree, never in the main checkout

`~/AlcarazAttackPipeline` is not a workspace. launchd runs both
pipeline supervisors from it, so edits there change code that is executing.

Start every session with:

```bash
./new-worktree.sh <short-name>
```

That branches from `claude/review-fixes`, not `main`, and symlinks `.env`.

Two sessions sharing the main checkout on 2026-08-17 produced, in one hour: a
duplicated commit doing the same thing twice, one session committing another's
half-finished files, and a merge conflict on a file both had edited. Nothing was
lost, but only because someone was watching.

A `PreToolUse` hook enforces this: Edit/Write/NotebookEdit against a path inside
the main checkout is denied, while anything under `.claude/worktrees/` passes.
If you are the session deliberately merging or deploying, set
`ALCARAZ_ALLOW_MAIN_EDIT=1` in the environment. The hook lives at
`.claude/hooks/block-main-checkout-edits.sh` and fails open — a malformed
payload or a missing path never blocks.

## `main` is empty. Branch from `claude/review-fixes`

`origin/main` is a single "Initial commit" holding one README. A worktree cut
from it contains no project at all — no `graph.py`, no `services/`, nothing.
Three worktrees were sitting in exactly that state. `claude/review-fixes` is the
live branch and the one that gets deployed.

## `runs/` and `.env` are resolved against the current directory

Settings like `RUN_BUDGET_PATH`, `COMPETITOR_INTELLIGENCE_LEDGER_PATH` and
`AUDIT_RUNS_DIR` are **relative paths**, and `config.py` reads `env_file=".env"`
relative to the process's cwd. Consequences worth knowing before they confuse
you:

- A worktree gets its own `runs/`. Ledgers, audit logs and captured data written
  there do not appear in the main checkout. That is the isolation working — do
  not read one and conclude the other is empty.
- Production data lives in the **main checkout's** `runs/`. Read it there.
- `new-worktree.sh` symlinks `.env`; without it a worktree silently falls back to
  defaults, and `Settings` is `extra="ignore"`, so nothing tells you.

## `Settings(extra="ignore")` will not catch a typo

A mistyped field in `Settings(...)` is silently dropped and the store falls back
to its **production** default path. A test doing that reads and writes live data.
Two fixtures did exactly this. Check the field name against `config.py`; the real
ones are `competitor_intelligence_ledger_path` and
`youtube_performance_ledger_path`, not the shorter names you would guess.

## Do not run the full test suite while the pipeline is rendering

The suite loads a 16 GB M1 enough to trip the scheduler's own
`machine_saturated` gate (`load_per_core` over 4.0), which starves renders and
makes gate tests fail on ambient load rather than on their subject. If you need
the suite during a cycle, expect both.

## Before claiming something is fixed

`ruff check .` and the full suite both have to be green — CI runs `ruff check .`,
and `from __future__ import annotations` hides missing imports from everything
except the linter.

Check the memory directory before re-deriving a measurement. Several expensive
findings are recorded there, including which watermark timeout actually fires
and why raising it is the wrong fix.
