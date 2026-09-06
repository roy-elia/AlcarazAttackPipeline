# Alcaraz Attack Pipeline Privacy Policy

Effective date: September 6, 2026

Alcaraz Attack Pipeline is a private content-management and publishing tool run
by a single operator on their own machine. This policy explains the information
it handles — both for the connected publishing account and for the third-party
material the pipeline reads.

## Information handled

**Connected account.** The basic TikTok or YouTube profile information and
account identifier returned by the platform, OAuth access and refresh tokens, the
videos and captions selected for publishing, and publishing results.

The service requests permissions for account connection, content posting,
channel identity checks, playlist filing, and read-only analytics for posts it
owns. The exact Google scopes and their uses are listed in
`google-oauth-verification.md`. It does not sell personal information or use
connected account data for targeted advertising.

**Third-party creators.** The pipeline reads publicly listed videos from source
accounts the operator has named. It records the creator's public account handle,
the source platform, and public metadata about the account's recent videos —
candidate counts, tennis-relevant candidate counts, and the highest view count
seen — plus health and relevance labels, timestamps, and failure reason codes. It
does not collect private profile data, contact details, follower lists, or
anything not visible on the public listing.

**Publication history.** Each publishing attempt is recorded against the source
it came from: source platform, source key, source video id, originating account
handle, the generated hook and title, duration, the render and content digests,
the destination platform, the resulting post id and URL, and the outcome. These
records exist to prevent the same source video from being published twice.

**Engagement metrics.** For published videos, the pipeline stores periodic
performance snapshots of the operator's own posts: video id, views, likes,
comments, estimated minutes watched, average view duration and percentage, and
subscribers gained, each tied back to the source video and originating handle.

**Reviewer messages.** Approval happens over Telegram. The pipeline stores the
reviewer's written feedback text after sanitization, the quality categories
derived from it, the approve/reject decision, and the mapping between Telegram
message identifiers and the render under review. Raw reviewer prose is never
inserted into prompts, commands, API URLs, or publish payloads.

**Operational records.** Run artifact directories, rendered video files, audit
event logs, budget and queue records, and LangGraph checkpoint databases needed to
resume or diagnose a run.

## How information is used

Information is used to authenticate the connected account, decide which public
source videos are worth processing, prepare and submit authorized content, report
publishing status, prevent duplicate or unauthorized publication, improve future
source ranking and metadata from the operator's own review decisions, and
maintain the security and reliability of the pipeline.

## Where information is stored

Everything above is stored locally, on the operator's own machine. The ledgers are
private SQLite databases under the project's `runs/` directory, created with
owner-only file permissions. Refreshable OAuth tokens live in an owner-only
token vault under `runs/.secrets/`; client credentials live in a `.env` file.
Both locations are excluded from the source-code repository. There is no hosted
backend and no shared database.

Information is shared with TikTok or YouTube only as needed to authenticate the
account and perform requested publishing operations, and with Telegram to deliver
the approval message to the operator's own chat. Optional components — a rented
GPU host for watermark removal — receive only bounded image crops and masks;
source audio, full videos, platform tokens, and publishing credentials never
leave the operator's machine.

Encrypted backups of this state can be created with AES-256-GCM; the encryption
key is held by the operator.

## Retention and deletion

Some records are pruned automatically. The defaults, all operator-configurable:

| Record | Setting | Default |
| --- | --- | --- |
| Rendered video output directories | `RENDER_OUTPUT_RETENTION_DAYS` | 3 days |
| Approved but unpublished candidates | `CANDIDATE_QUEUE_RETENTION_DAYS` | 7 days |
| Run artifact directories and audit trail | `AUDIT_RETENTION_DAYS` | 30 days |
| Telegram reviewer feedback | `REVIEWER_FEEDBACK_RETENTION_DAYS` | 365 days |

Other records have **no automatic expiry** and persist until the operator deletes
them: the publication-history ledger, the source-account health and prospect
registry, and the published-video performance snapshots. These are retained so
that a source video is never republished and so ranking decisions stay
reproducible.

Deletion is manual. Tokens can be revoked through TikTok or YouTube, which ends
the pipeline's access to the connected account. Local records are deleted by the
operator removing the relevant rows or SQLite files under `runs/`. There is no
automated request-and-erase workflow, and no way for a third party to delete
records directly; a creator who wants their handle and the associated public
metadata removed should contact the operator using the details below.

## Security

Reasonable technical and organizational safeguards are used, including restricted
credentials, owner-only file permissions on private state, private configuration,
authorization checks on every approval, and disabled-by-default live publishing.
No system can guarantee absolute security.

## Children

The service is not directed to children and is not intended to collect personal
information from children.

## Changes and contact

This policy may be updated when the service or applicable platform requirements
change. Questions, removal requests, or deletion requests may be submitted through
the project operator's GitHub profile: https://github.com/roy-elia
