# Telegram notification formatting, weekly report, and reply commands

Date: 2026-08-12
Branch: `claude/telegram-notifications-commands-08610e`

## Problem

Three gaps in the Telegram surface:

1. Every alert is an unformatted prose paragraph sent as `[kind] message` with no
   `parse_mode`. There is no visual hierarchy, so a publish failure and a routine
   heartbeat look identical on a phone.
2. Failure reasons are buried inside that prose. The producer knows the exit code
   and the stage, but only ships a sentence.
3. Replies are recorded as quality feedback and nothing else. `/retry a1b2c3`
   is stored as review prose about the video's content.

There is no weekly report of any kind.

## Constraints

- Publishing requires an explicit Approve button press. A text command must not
  become a second, weaker path to publishing.
- `send_operational_alert` is how the operator learns the pipeline is broken. A
  formatting defect must never be able to suppress an alert.
- `feedback_worker` holds a singleton lock on the Telegram update stream. Command
  handling belongs there; a second poller would steal updates.
- Single notifications target 200 characters. Weekly reports are exempt.
- No invented data. A required field that is absent renders `[MISSING: field]`.

## Design

### `services/telegram_format.py` (pure)

Takes a typed `NotificationEvent`, returns a message string.

- `escape_html(text)` — escapes `&`, `<`, `>`. HTML rather than MarkdownV2 because
  MarkdownV2 reserves 18 characters that appear routinely in exception text and
  exit codes; a missed escape there is a 400 and a lost alert.
- `Severity` → emoji and label.
- `render_event(event)` — labeled lines, most significant first.
- Length budget: target 200 characters. When the required fields do not fit, all
  of them are kept and the message is marked extended rather than truncated.
  Optional context is dropped first.
- `render_weekly_report(summary)` — same visual grammar, no length cap.

### `services/telegram_commands.py` (pure)

`parse_command(text)` returns one of:

- `RecognizedCommand(instruction)` where `instruction` is an `ActionInstruction`
- `AmbiguousCommand(reason)` — asks the operator to clarify
- `None` — not a command, falls through to the existing feedback path

`ActionInstruction` is a `StrictSchema` serializing to the specified JSON shape:
`{"action": "process_video", "video_id": "67890"}`.

Two execution tiers:

| Command | Tier |
|---|---|
| `/status [id]`, `/search [keywords]`, `/report`, `/help` | executes immediately |
| `/approve`, `/reject`, `/retry` | records the instruction, still requires the button |

The second tier is state-changing or outward-facing. Recording the instruction and
replying with what is needed preserves the approval gate.

Arguments are validated against a charset allowlist with length caps and are never
passed to a shell.

### `services/weekly_report.py`

Aggregates a `WeeklySummary` from `AuditService`, `CandidateQueue`,
`PublishLedger`, and `TelegramReviewRegistry`: totals, successes, failures, and
failures grouped by reason so the report explains itself.

### Video targeting

Two paths, per the operator's choice:

- Replying to a review message resolves through the existing
  `TelegramReviewRegistry.message_id` link.
- A short ID (a `render_id` prefix) works anywhere in the chat. Prefix lookup
  returns ambiguous on collision instead of guessing.

### Wiring

`feedback_worker.poll_once` checks for a command before the feedback path. A
non-command update behaves exactly as it does today.

Existing `notify(kind, message)` producers in `supervisor.py` and `scheduler.py`
pass prose with no video id or failure code. An adapter maps them onto
`NotificationEvent` so all of them render cleaner without being edited. Only the
`approval_worker.py` sites that hold a real video are upgraded to typed fields.

### Error handling

- Telegram rejects the formatted message → resend as plain text.
- Unknown command → help text, nothing executed.
- Ambiguous command or ambiguous short ID → ask for clarification.
- Unauthorized sender → ignored by the existing authorization checks.

### Testing

Escaper; length budget including the extended case; `[MISSING:]` rendering;
command parser across valid, ambiguous, unknown, and hostile input; short-ID
collision; weekly aggregation including the empty week; plain-text fallback.

## Out of scope

Executing `/approve`, `/reject`, or `/retry` without a button press. Rewriting the
supervisor and scheduler notification call sites.
