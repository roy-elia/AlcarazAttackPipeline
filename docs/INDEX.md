---
owner: roy-elia
status: active
last_updated: 2026-11-24
source_of_truth: local
tags: [index]
---
# docs index

Purpose: shared, durable context for AlcarazAttackPipeline. Read this before
placing or finding a file. The root router is `AGENTS.md`.

## Reference and operations

| File | Summary (one line) | Read when | Owner |
|---|---|---|---|
| `PIPELINE_REFERENCE.md` | What the system is, how it works, what runs where, what is broken, what is next | New to the project, or changing architecture | roy-elia |
| `FIELD_NOTES.md` | Measured findings, eliminated hypotheses and gotchas, dated | Before any investigation or measurement | roy-elia |
| `NEXT_STEPS.md` | Short operational queue (current as of 2026-09-11; parts stale) | Picking the next task | roy-elia |
| `working-rules-reference.md` | Background, traps and command table behind the `AGENTS.md` rules (moved from it) | A rule in `AGENTS.md` points there, or you need a command | roy-elia |
| `CODEX_MIGRATION.md` | What was tied to Claude Code, what carries over, what protection is lost | New machine or new agent tool | roy-elia |
| `PRIVATE_BACKUPS.md` | Encrypted private-state backups: key handling, create, verify, drill | Taking, checking or restoring a backup | roy-elia |
| `WARM_RECOVERY.md` | Off-machine recovery kit and quarterly test | Planning disaster recovery | roy-elia |
| `VM_SERVICE_USER_PLAN.md` | Plan (not implemented) to run the VM service as a no-login user | Hardening the Oracle VM | roy-elia |
| `archive/2026-08-24-session-handoff.md` | Dated handoff from a remote session; historical record (superseded by `state/alcaraz-attack-pipeline/HANDOFF.md`) | Tracing what was true on 2026-08-24 | roy-elia |

## Sources, rights and content formats

| File | Summary (one line) | Read when | Owner |
|---|---|---|---|
| `SOURCE_SCOUT.md` | `scout_measure.py`: metadata-only measurement of public TikTok profiles | Ranking new source candidates | roy-elia |
| `SOURCE_ONBOARDING_BUNDLE.md` | Private per-creator JSON bundle required before activating an account | Onboarding a creator | roy-elia |
| `SOURCE_PERMISSION_REQUEST.md` | Template for a source permission request (operator sends it) | Drafting a rights request | roy-elia |
| `RIGHTS_OUTREACH.md` | Outreach tracker, separate from the rights ledger | Recording licensing correspondence | roy-elia |
| `CREATOR_ORIGINAL_PILOT.md` | Separate five-video test for creator-supplied footage | Working on the creator-original route | roy-elia |
| `ORIGINAL_ANALYSIS_FORMAT.md` | Original creator-analysis format as a separate route | Working on original analysis | roy-elia |
| `GROWTH_OPTIMIZATION_PLAN.md` | Scope and success criteria for supply, retention and metadata work | Planning growth work | roy-elia |
| `NEXT_LEVEL_CONTROLS.md` | Planning and recovery controls that do not widen publication authority | Adding operational controls | roy-elia |

## Platform compliance and public policies

| File | Summary (one line) | Read when | Owner |
|---|---|---|---|
| `google-oauth-verification.md` | Google OAuth scope-verification status and resubmission steps | Touching YouTube OAuth or scopes | roy-elia |
| `YOUTUBE_COMPLIANCE_AUDIT.md` | Draft answers for the YouTube API Services audit (operator submits) | Preparing the YouTube audit | roy-elia |
| `tiktok-audit/APP_REVIEW_PAYLOAD.md` | TikTok Direct Post app-review payload; currently blocked | Preparing the TikTok audit | roy-elia |
| `PRIVACY_POLICY.md` | Privacy policy text (effective 2026-09-11) | Changing data handling or the public policy | roy-elia |
| `TERMS_OF_SERVICE.md` | Terms of service text (effective 2026-09-11) | Changing the public terms | roy-elia |

## Decisions (`decisions/`)

| File | Summary (one line) | Read when | Owner |
|---|---|---|---|
| `decisions/2026-08-16-keep-letterbox-bars.md` | Keep black letterbox bars; blurred, branded and crop-to-fill were declined | Before proposing a framing change | roy-elia |
| `decisions/2026-10-10-oracle-always-free-host.md` | Run on an Oracle Always Free VM; reverses the 2026-08-16 assessment | Touching hosting or the VM | roy-elia |

## Design specs and implementation plans (`superpowers/`)

| File | Summary (one line) | Read when | Owner |
|---|---|---|---|
| `superpowers/specs/2026-08-12-telegram-notifications-commands-design.md` | Telegram notification format, weekly report and reply commands | Changing Telegram messages or commands | roy-elia |
| `superpowers/specs/2026-08-13-reject-reason-revision-loop-design.md` | Reject-with-reason revision loop (implemented) | Changing the reject or revision flow | roy-elia |
| `superpowers/plans/2026-08-13-reject-reason-revision-loop-phase-1.md` | Task plan for phase 1 of the revision loop | Tracing how the loop was built | roy-elia |
| `superpowers/specs/2026-08-16-external-uptime-ping-design.md` | External uptime ping design | Changing uptime monitoring | roy-elia |
| `superpowers/specs/2026-08-18-madeby-sweep-design.md` | Bar-sweep rebuild of the sign-off tag | History of the sign-off asset | roy-elia |
| `superpowers/plans/2026-08-18-madeby-sweep.md` | Task plan for the sign-off sweep | History of the sign-off asset | roy-elia |
| `superpowers/plans/2026-08-18-source-mark-cover-ladder.md` | Plan: remove the source mark first, cover with the channel mark, crop last | Changing the watermark ladder | roy-elia |
| `superpowers/specs/2026-08-18-watermark-scan-cache-design.md` | Caching the source watermark scan | Changing the scan or its cache | roy-elia |
| `superpowers/specs/2026-08-18-weekly-digest-deep-analysis-design.md` | Weekly digest that says what to change | Changing the weekly digest | roy-elia |
| `superpowers/plans/2026-08-18-weekly-digest-deep-analysis.md` | Task plan for the weekly digest | Tracing how the digest was built | roy-elia |

Plans and specs are dated records. Several still name claude/review-fixes; read it
as `main` (`working-rules-reference.md` §2).

## Whole-repository document index

Moved verbatim from `AGENTS.md` on 2026-11-24. Paths in this table and the next
are from the repository root.

| Need | File | Read when |
|---|---|---|
| Current state and next actions | `state/alcaraz-attack-pipeline/HANDOFF.md` | Start of every session |
| Every docs file, placement table, sources of truth | `docs/INDEX.md` | Placing or finding any file |
| What the system is and how it works | `docs/PIPELINE_REFERENCE.md` | New to the project, or changing architecture |
| Measured findings and eliminated hypotheses | `docs/FIELD_NOTES.md` | Before any investigation or measurement |
| Open work | `docs/NEXT_STEPS.md` | Picking the next task (parts are stale) |
| Owner decisions and why | `docs/decisions/` | Before reopening a settled choice |
| Feature-level docs and settings | `README.md` | Changing a feature or a setting |
| Mock-to-live canary ladder | `GO_LIVE.md` | Before any live canary |
| Host paths, Python versions, Codex move | `docs/CODEX_MIGRATION.md` | New machine or new agent tool |
| Oracle VM deployment and rollback | `deploy/oracle-free/README.md` | Touching the VM or the publisher-host guard |
| Clean-plate watermark repair tool | `tools/README-clean-plate.md` | Running or tuning `tools/clean_plate.py` |
| Remotion project and sign-off asset | `watermark/README.md`, `watermark/READ_ME_watermark.md` | Editing compositions or the channel mark |
| Agent helper scripts | `bin/README.md` | Using `bin/q`, `bin/claude-fast`, `bin/claude-job` |

## Task-to-context routing

| Request type | Read first | Load if needed |
|---|---|---|
| Low output, failed cycles, exit 21 | `docs/FIELD_NOTES.md` (Reading the instruments, Renders) | `docs/PIPELINE_REFERENCE.md` (§17 "Fast orientation") |
| Watermark detection or removal | `docs/FIELD_NOTES.md` (Watermarks) | `tools/README-clean-plate.md`, `.claude/agents/watermark-qualifier.md` |
| Remotion render or composition | `watermark/README.md` | `remotion-best-practices` skill, `docs/FIELD_NOTES.md` (Renders, sign-off asset) |
| Discovery, sources, rights | `docs/SOURCE_SCOUT.md`, `docs/SOURCE_ONBOARDING_BUNDLE.md` | `docs/RIGHTS_OUTREACH.md`, `docs/SOURCE_PERMISSION_REQUEST.md` |
| Publishing, OAuth, platform audits | `docs/FIELD_NOTES.md` (Publishing, External blockers) | `docs/google-oauth-verification.md`, `docs/YOUTUBE_COMPLIANCE_AUDIT.md`, `docs/tiktok-audit/APP_REVIEW_PAYLOAD.md` |
| Telegram review and feedback | `docs/FIELD_NOTES.md` (Review, feedback and Telegram) | `docs/superpowers/specs/2026-08-13-reject-reason-revision-loop-design.md` |
| Hosting, VM, deploy | `deploy/oracle-free/README.md` | `state/alcaraz-attack-pipeline/ORACLE_MIGRATION_NOTES.md`, `docs/VM_SERVICE_USER_PLAN.md` |
| Backups and recovery | `docs/PRIVATE_BACKUPS.md` | `docs/WARM_RECOVERY.md` |
| Original content and growth | `docs/GROWTH_OPTIMIZATION_PLAN.md` | `docs/CREATOR_ORIGINAL_PILOT.md`, `docs/ORIGINAL_ANALYSIS_FORMAT.md`, `docs/NEXT_LEVEL_CONTROLS.md` |
| Weekly metadata engine | `deploy/metadata-engine/README.md` | `metadata_engine/` |
| Broad read-only exploration | `.claude/agents/repo-scout.md` | none |

## Where does X go

| I am producing | Put it in | Owning skill | Tracked |
|---|---|---|---|
| Pipeline code | Top-level entry points, `services/`, `agents/`, `metadata_engine/` | manual | Yes |
| Tests | `tests/` | manual | Yes |
| Remotion compositions and render scripts | `watermark/src/`, `watermark/scripts/` | remotion-best-practices | Yes |
| One-off analysis or repair tool | `tools/` | manual | Yes |
| Deployment files for a host | `deploy/<target>/` | manual | Yes |
| Tracked configuration | `config/` | manual | Yes |
| A measured finding or eliminated hypothesis | `docs/FIELD_NOTES.md`, in the section that owns the topic | manual | Yes |
| Design spec or implementation plan | `docs/superpowers/specs/` or `docs/superpowers/plans/`, `YYYY-MM-DD-<topic>.md` | manual | Yes |
| A decision and its reasoning | `docs/decisions/YYYY-MM-DD-<topic>.md` | manual | Yes |
| Session handoff | `state/alcaraz-attack-pipeline/HANDOFF.md` | handoff | Yes |
| Migration or coordinator log for a host move | `state/alcaraz-attack-pipeline/` | manual | Yes |
| Runtime state, ledgers, audit data, watermark templates | `runs/` (ignored; production copy is the main checkout's) | pipeline | No |
| Credentials and keys | `.env` and the Keychain (never tracked) | manual | No |
| Exploratory draft | `output/` (created on first use) | any | No |
| Scratch or pulled copy of an external page | `temp/` (created on first use) | any | No |

### Short version (moved from `AGENTS.md`)

- Pipeline code: top-level entry points, `services/`, `agents/`, `metadata_engine/`. Tests: `tests/`.
- Render project: `watermark/` (launchd renders from it; see `docs/FIELD_NOTES.md` before deleting anything there).
- One-off tools: `tools/`. Deployment targets: `deploy/`. Tracked configuration: `config/`.
- Measured findings: `docs/FIELD_NOTES.md`. Design specs and plans: `docs/superpowers/specs/` and `docs/superpowers/plans/`, date-prefixed.
- Decisions: `docs/decisions/YYYY-MM-DD-<topic>.md`.
- Session handoff: `state/alcaraz-attack-pipeline/HANDOFF.md`.
- Runtime state, ledgers, templates and audit data stay in `runs` (ignored). Drafts go in `output/`, scratch in `temp/` (both ignored, created on first use).
- Full lookup table and sources of truth: `docs/INDEX.md` ("Where does X go").

## Sources of truth

| Content | System of record | Role of this repo | Link recorded in |
|---|---|---|---|
| Code, docs, decisions, field notes | This repository | Owner record | none |
| Production runtime state (ledgers, audit store, templates) | The publishing host's `runs/` folder and encrypted backups | Not stored; read on the host | `docs/PRIVATE_BACKUPS.md` |
| Published videos and their metrics | YouTube and TikTok | Ledger rows and snapshots on the host only | `docs/PIPELINE_REFERENCE.md` |
| Review decisions and reviewer feedback | Telegram review flow, persisted to the host's feedback store | Not stored | `docs/FIELD_NOTES.md` |
| Public privacy policy and terms | Owner question: this repo's `docs/` or the public alcaraz-attack-policies site | Text copy | `docs/google-oauth-verification.md` |
| Platform audit and verification status | Google Cloud console, TikTok developer portal | Drafts and status notes | `docs/google-oauth-verification.md`, `docs/tiktok-audit/APP_REVIEW_PAYLOAD.md` |
| Tickets and bugs | Owner question (GitHub Issues not evidenced) | `docs/NEXT_STEPS.md` holds the operational queue | none |

## Rules for this folder

- Every Markdown file here starts with front matter (`owner`, `status`,
  `last_updated`, `source_of_truth`).
- Dated records stay as written; correct them with a dated note, not a rewrite.
- No code reads files under `docs/`; only string references to their paths exist
  (`services/operations_status.py`, code comments), so renaming a doc means
  updating those strings.
