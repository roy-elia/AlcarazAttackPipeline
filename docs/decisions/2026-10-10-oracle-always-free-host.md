---
owner: roy-elia
status: active
last_updated: 2026-11-24
source_of_truth: local
tags: [decision, hosting]
---
# Decision: run the pipeline on an Oracle Always Free VM

- Date: 2026-10-10
- Decided by: roy-elia (owner)
- Status: decided and deployed 2026-10-14. Whether to keep the VM or roll back
  to the Mac is a separate, open decision
  (`state/alcaraz-attack-pipeline/ORACLE_MIGRATION_NOTES.md`).

## Context

The pipeline ran only on one MacBook, so nothing ran while the laptop was off,
asleep or unplugged (`docs/FIELD_NOTES.md`, Host and environment). On 2026-08-16
always-on free hosting was assessed and declined: Oracle Always Free was the only
viable free host, but it is CPU-only and yt-dlp from a datacenter IP needs a
workaround.

## Options considered

- Oracle Cloud Always Free ARM (Ampere A1) VM.
- A used Mac mini.
- Stay on the laptop.

## Decision

Use Oracle Always Free ARM as the always-on host, reversing the 2026-08-16
assessment. The reason was zero monthly cost; the owner accepted slower,
CPU-only renders.

## Evidence

| Claim | Source | Provenance |
|---|---|---|
| Owner chose Oracle over a used Mac mini on 2026-10-10, for zero monthly cost | Claude auto-memory note, promoted 2026-11-24 | verbal |
| A real Remotion render took 2.3× longer on the VM than on the Mac | `docs/FIELD_NOTES.md` (External blockers) | documented |
| Datacenter IPs need TikTok impersonation; YouTube yt-dlp is bot-walled | `docs/FIELD_NOTES.md` (External blockers) | documented |
| Cutover, publisher-host record and service start on 2026-10-14 | `state/alcaraz-attack-pipeline/ORACLE_MIGRATION_NOTES.md` | documented |

## What would reopen this decision

- TikTok listing or download from the VM's IP staying unreliable. On 2026-10-14
  it succeeded on 2 of 9 attempts even with impersonation, and source-health
  quarantine then throttles output.
- The tenancy costing money (confirm $0 in Oracle Cost Analysis; the cost preview
  ignores free-tier pricing).
- Oracle reducing the Always Free allowance further.

## Consequences

- Deployment lives in `deploy/oracle-free/`, with a runbook that orders
  stop → release → backup → restore → claim → install → enable.
- Only one machine may publish at a time. Locks are local, and a second Telegram
  poller steals approvals, so the publisher-host record (`manage_publisher_host.py`)
  guards preflight and publishing.
- A configured OCR engine that cannot run on the host (macOS Vision off macOS)
  now blocks preflight instead of reading as "no text".
- Restores onto a new machine hit the storage-marker gap in
  `docs/PRIVATE_BACKUPS.md`.
- When giving commands, always say which machine (Mac or VM) they are for.
