---
owner: roy-elia
status: active
last_updated: 2026-12-15
source_of_truth: local
tags: [decision, tooling]
---
# Decision: run assistant work in plain Claude Code on the Mac

- Date: 2026-12-15
- Decided by: roy-elia (owner)
- Status: decided. The claude.ai project is retired once this lands.

## Context

From 2026-10 to 2026-12 most assistant work ran in a claude.ai project: a
coordinator session, one thread per task, a shared file folder and a project
memory. Threads reached this Mac over Remote Control. That kept context outside
the repository, so a plain Claude Code session started without the project
memory, the open-thread state or the shared files.

## Decision

All assistant work moves to plain Claude Code sessions started from the main
checkout, working in worktrees as `AGENTS.md` §1 requires. Context lives in:

- `CLAUDE.md` and `AGENTS.md` (tracked, public): rules and working conventions.
- `CLAUDE.local.md` (gitignored, main checkout only): operator-private facts
  such as the host address, service names, approved-source notes and creator
  credit rules. The repository is public, so these never go in a tracked file.
- `state/alcaraz-attack-pipeline/HANDOFF.md` (untracked, main checkout): open
  work, one section per unfinished task carried over from the project.
- `state/alcaraz-attack-pipeline/claude-ai-project-archive/` (untracked): a copy
  of the project's shared folder and its memory export.

## Consequences

- Nothing in the project memory is lost, but it is no longer loaded
  automatically unless the main checkout holds `CLAUDE.local.md`.
- Steps that touch the VM still need the owner's explicit request in the
  session. Claude Code's auto mode may block ssh to the VM even with an allow
  rule, in which case the session prepares one self-contained command for the
  owner to run.
- Artifacts published from the project (plans, scripts, research docs) stay on
  claude.ai; the handoff lists their links.
