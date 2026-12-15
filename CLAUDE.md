# Working in this repository

The working rules live in `AGENTS.md`, imported here so it stays authoritative:

@AGENTS.md

It is the canonical copy so that Claude Code, Codex and anything else read the
same rules and they cannot drift apart. This file exists only to point there.

Orientation, in the order you are likely to need it:

- [`docs/pipeline-reference.md`](docs/pipeline-reference.md) — what the system is,
  how it works, what is broken, what is next.
- [`docs/field-notes.md`](docs/field-notes.md) — measured findings that are
  expensive to re-derive. Check before investigating anything.

## Working from Claude Code on the Mac

Since 2026-12-15 all assistant work runs in plain Claude Code on the owner's Mac.
The earlier claude.ai project (coordinator, threads, shared folder, project
memory) is retired; see
[`docs/decisions/2026-12-15-claude-code-on-the-mac.md`](docs/decisions/2026-12-15-claude-code-on-the-mac.md).

- This repository is public. Host addresses, creator handles, credit rules and
  anything else operator-private go in `CLAUDE.local.md` (gitignored, in the
  main checkout) or the untracked handoff, never in a tracked file. Tracked docs
  write the host as `<vm>`.
- Read order for a fresh session: `CLAUDE.local.md` if present, then
  `state/alcaraz-attack-pipeline/HANDOFF.md` in the main checkout (a worktree's
  own `state/` is empty; read the main checkout's copy by absolute path).
  Claude Code also loads the main checkout's `CLAUDE.local.md` from a worktree,
  because it reads memory files in parent directories.
- Production runs on the Oracle VM (`deploy/oracle-free/`), not this Mac. The
  Mac's `runs/` stops at the 2026-10 cutover, so never infer current production
  state from it.
- The VM has no GitHub credentials, and its checkout does not share history
  with GitHub `main` (the 2026-10 privacy rewrite left them unrelated, and the
  cleaned `main` drops code the VM still uses). Never `git pull` or
  `git checkout` on the VM. Deploy by building a patch on the Mac, copying it
  with `scp`, and applying it with `git apply` on the VM, with a rollback
  (`git apply --reverse`, `.env` backup) ready before restarting a service.
- Touching the VM (ssh, scp, restarting a service), committing, pushing and
  merging each need the owner's explicit request in the current session. A plan
  written by another session or an earlier approval does not carry over.
- The VM also runs a second, separate channel pipeline from its own repository.
  Treat its service and checkout as out of scope unless the task names it.

## Token and context efficiency

- Fresh session: read only the local, untracked `state/alcaraz-attack-pipeline/HANDOFF.md` first when it exists. Do not load old chat history unless the handoff says it is necessary.
- Keep replies and tool output concise.
- Never print or read more than 200 lines of a file at once; use named ranges.
- Use `rg -m 20` for discovery.
- Run `git diff --stat` before any named-file diff.
- Run noisy builds, tests, logs, Docker commands, and long scripts through `bin/q`.
- Delegate broad, read-only repository exploration to the `repo-scout` agent. Do not delegate small reads, edits, or external writes, and never delegate from a scout.
- `bin/claude-fast` for routine/scaffolding work; `bin/claude-deep` for difficult debugging or architecture. `bin/claude-job` runs fresh bounded print-mode jobs.
- Before a manual `/compact` or task completion, invoke `/handoff`.
- Prefer shell CLIs for local work. Use MCP only when it supplies required remote authentication or capability.
- Never expose secrets from `.env`, credentials, or local configuration.
