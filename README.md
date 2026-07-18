# Alcaraz Attack Pipeline

An approval-gated LangGraph pipeline for repurposing **authorized** short-form
tennis footage between YouTube Shorts and TikTok.

## What it does

1. Discovers recent YouTube Shorts from named profiles with cache-first local
   `yt-dlp`, or uses a charge-capped Apify Actor for TikTok profiles/search.
   After named YouTube profiles fail every quality gate, an optional bounded
   local search fallback can inspect fresh rally/point results. YouTube can fall
   back to Apify only when its separate paid switch is explicitly enabled.
2. Filters for current, high-engagement rallies, points, match points, hot shots,
   and complete emotional payoffs. When local segment mining is enabled, a
   metadata-qualified source up to 12 minutes long is downloaded once and scanned
   in overlapping windows; sustained motion, scene continuity, and late crowd or
   action peaks select one continuous 30–45 second candidate.
3. Rejects pre-edited rankings, persistent creator text, and obstructive graphics
   before they can reach the renderer. High-resolution 3:4/4:5 sources remain
   eligible only for contain/letterbox framing; local Ollama vision still confirms
   visible competitive tennis action.
4. Preserves the selected 30–45 second action window and renders it at 1080x1920
   with uniform contain scaling, clean letterboxing, no zoom, and no watermark.
   Optional generated titles use restrained white text for 1.25 seconds; clip
   labels are capped at 1.5 seconds.
5. Generates a grounded hook and destination metadata using free local Ollama.
6. Sends the exact video, metadata, account, privacy, and interaction settings to
   an authorized Telegram reviewer.
7. Publishes only after a digest-bound approval and records the typed provider
   result in a transactional deduplication ledger. Public posts include a
   verified permalink; private TikTok posts correctly remain URL-less.

The system ranks observable signals; it cannot guarantee virality. Live
publication is locked until reuse rights and an approved source-account list are
explicitly configured.

YouTube discovery requires no API key or scraper credits with the default
`YOUTUBE_DISCOVERY_PROVIDER=yt_dlp` and
`YOUTUBE_APIFY_FALLBACK_ENABLED=false`. The extractor is unofficial and can need
updating when YouTube changes its site.

`YOUTUBE_SEARCH_FALLBACK_ENABLED` is also free and credential-free. It is
disabled in the example configuration and enabled explicitly per deployment.
Search results still pass through metadata, publication-history, local vision,
and reuse-rights gates; live publishing cannot use a merely discovered channel
without an approved account and an active rights-ledger grant.
When local vision detects a creator/repost watermark on a YouTube candidate,
`YOUTUBE_CLEAN_SOURCE_SUBSTITUTION_ENABLED=true` performs at most two bounded
local metadata searches for the same tennis moment on reviewed official channels. The
original mark is never erased or covered. Any replacement runs through the same
quality, publication-history, and reuse-rights gates, and the search never calls
Apify or another paid API.
Fallback queries receive one deterministic marquee-tournament hint from a local
seasonal calendar, including a short post-event highlights window. No calendar
API is called. `YOUTUBE_SEARCH_TOURNAMENT_OVERRIDE` handles shifted schedules or
an event the target players are known to be attending. Calendar entries cover
only reviewed seasons; an override also requires its season year and an aware
expiry so stale event names cannot persist silently.

`SOURCE_SEGMENT_MINING_ENABLED=true` allows strong points inside longer match
highlights to reach the existing media gate instead of being discarded solely by
container duration. The scan is local and deterministic: FFmpeg samples motion
and one-second audio energy, isolated transition spikes are penalized, and two
non-overlapping windows share one eight-frame local Ollama vision request. Each
window receives a complete structured assessment, so a safely framed alternate
can replace an exciting but cropped first choice without increasing the per-source
vision-call count. The original source URL and timestamps remain intact, so the
renderer reuses the cached download and trims non-destructively. Mining never
bypasses account permissions, publication history, watermark, text, framing,
continuity, or human-approval checks.

With `SOURCE_PREVIEW_ENABLED=true`, known long-form candidates are first acquired
as bounded 360p private previews. Motion and local vision choose a window there;
only a passing preview can trigger the full-quality download. The exact timestamps
are then rechecked against the full file with a second bounded local-vision call,
failed preview and full candidates are deleted, and only a source that passes the
final media gate remains cached.

When local analysis rejects an otherwise strong YouTube source for creator
branding, `YOUTUBE_SAME_MOMENT_MATCH_ENABLED=true` captures a compact local frame
fingerprint and allowlisted tennis names before deleting the branded file. The
pipeline uses those terms for one bounded search across reviewed official channels,
applies cheap metadata gates before downloading at most three 360p previews, and
searches each eligible preview for a contiguous temporal visual match. A verified
replacement can use older official footage because the current creator post already
establishes recency, but every other discovery route keeps the normal age limit.
Candidate previews are always deleted. This path uses FFmpeg and macOS Vision
locally, adds no cloud-model request, and never edits, covers, publishes, or retains
the branded source.

When the underlying point exists only from a different camera angle,
`YOUTUBE_OFFICIAL_ALTERNATIVE_ENABLED=true` may instead mine a distinct point from
the same player/event on a reviewed official channel. It is explicitly logged as
an alternative, receives no same-moment claim, and must still pass the normal local
media, Telegram approval, publication-history, and live reuse-rights gates.

## Quick verification

```bash
.venv/bin/python -m pytest -q
npm run --prefix watermark lint
.venv/bin/python simulate_pipeline.py --local-llm
.venv/bin/python supervisor.py --dry-run -- --accounts example_creator_a
```

The full local render integration is opt-in because it renders 900 frames:

```bash
RUN_RENDER_INTEGRATION=1 .venv/bin/python -m pytest -q \
  tests/test_renderer_integration.py
```

The real ProPainter path is separately opt-in and uses only a five-second
synthetic FFmpeg fixture. The repository, dependencies, and weights must already
be installed; the test performs no network downloads:

```bash
RUN_PROPAINTER_INTEGRATION=1 \
PROPAINTER_REPO_DIR=/absolute/path/to/ProPainter \
PROPAINTER_PYTHON_BIN=/absolute/path/to/propainter/python \
.venv/bin/python -m pytest -q tests/test_video_inpainting_integration.py
```

On a Mac, `VIDEO_INPAINTING_BACKEND=propainter_remote` keeps CUDA inference on a
dedicated GPU host. The pipeline sends only bounded crop and mask PNG sequences
through a private SSH tunnel after the renderer verifies the active rights grant.
The worker requires that grant reference, rejects replayed or oversized archives,
and returns signed repaired frames. Any tunnel, worker, GPU, timeout, or
output-validation failure falls back to clean source windows without publishing a
partially repaired asset.

See [GO_LIVE.md](GO_LIVE.md) for the staged mock-to-live procedure and
[.env.example](.env.example) for safe configuration defaults.

## Unattended approval flow

`supervisor.py` closes the manual gap between scheduled discovery and Telegram.
Each authorized cycle receives a unique LangGraph thread, runs through the
budget-aware scheduler, and automatically starts `approval_worker.py` only when
the pipeline succeeds. Cadence skips produce no approval message. The supervisor
cannot approve a post: an allowed Telegram user must still press Approve or
Reject before the graph can publish.

### Phone quality feedback

On each Telegram review, tap **Add feedback** or reply directly to the post-details
message. Describe the problems in normal language, then tap **Reject**. The bot
confirms the fixed quality categories it recognized and sends a completion update
to the same chat. A rejection requires feedback; feedback text by itself can never
approve or publish a video.

Sanitized feedback is kept in a private local SQLite database. Later runs use only
fixed categories, plus a small capped signal from approved source accounts, to
improve source ranking, framing, overlay suppression, hooks, and metadata. Raw
Telegram prose is never inserted into prompts, commands, API URLs, or publish
payloads.
