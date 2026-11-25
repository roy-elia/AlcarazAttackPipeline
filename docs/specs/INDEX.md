---
owner: roy-elia
status: active
last_updated: 2026-11-24
source_of_truth: local
tags: [index]
---
# docs/specs index

Purpose: Design specs written before the work. Rows moved from `docs/INDEX.md` on 2026-11-24.

## Files

| File | Summary (one line) | Read when | Owner |
|---|---|---|---|
| `2026-08-12-telegram-notifications-commands-design.md` | Telegram notification format, weekly report and reply commands | Changing Telegram messages or commands | roy-elia |
| `2026-08-13-reject-reason-revision-loop-design.md` | Reject-with-reason revision loop (implemented) | Changing the reject or revision flow | roy-elia |
| `2026-08-16-external-uptime-ping-design.md` | External uptime ping design | Changing uptime monitoring | roy-elia |
| `2026-08-18-madeby-sweep-design.md` | Bar-sweep rebuild of the sign-off tag | History of the sign-off asset | roy-elia |
| `2026-08-18-watermark-scan-cache-design.md` | Caching the source watermark scan | Changing the scan or its cache | roy-elia |
| `2026-08-18-weekly-digest-deep-analysis-design.md` | Weekly digest that says what to change | Changing the weekly digest | roy-elia |

## Local rules

- File names are `YYYY-MM-DD-<topic>.md`.
- Plans and specs are dated records. Several still name claude/review-fixes; read it
  as `main` (`../working-rules-reference.md` §2).
- Dated records stay as written; correct them with a dated note, not a rewrite.
- Every file starts with front matter (`owner`, `status`, `last_updated`, `source_of_truth`).

## Owner

roy-elia
