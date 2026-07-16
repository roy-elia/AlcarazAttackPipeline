# Going live safely

The pipeline supports two routes:

- `youtube_to_tiktok`: profile discovery from named YouTube channels.
- `tiktok_to_youtube`: TikTok tennis search by default, or named TikTok profiles.

Every run performs a route-aware preflight before discovery. Paid scraping is
single-launch, result-capped, charge-capped, cached for six hours, and limited to
one concurrent Actor run by default. Keep every public side effect mocked until
the preceding rung has passed repeatedly.

## Commands

YouTube profiles to TikTok:

```bash
python run_pipeline.py --route youtube_to_tiktok \
  --accounts example_creator_a example_creator_b --thread-id canary-youtube
python approval_worker.py --thread-id canary-youtube
```

TikTok tennis search to YouTube (uses curated rally/hot-shot/match-point queries):

```bash
python run_pipeline.py --route tiktok_to_youtube --thread-id canary-tiktok
python approval_worker.py --thread-id canary-tiktok
```

Named TikTok profiles instead:

```bash
python run_pipeline.py --route tiktok_to_youtube --discovery-mode profiles \
  --accounts account_one account_two --thread-id canary-profiles
```

## Unattended supervisor

Validate the exact scheduler and approval-worker commands without starting a
child process or spending scraper credit:

```bash
.venv/bin/python supervisor.py --dry-run -- \
  --route youtube_to_tiktok --accounts example_creator_a example_creator_b
```

Run one complete supervised cycle. Discovery, rendering, and Telegram delivery
start automatically; publication still requires an authorized button press:

```bash
.venv/bin/python supervisor.py --once -- \
  --route youtube_to_tiktok --accounts example_creator_a example_creator_b
```

After repeated private canaries, keep it running on the configured cadence:

```bash
.venv/bin/python supervisor.py --interval 3600 --jitter 300 -- \
  --route youtube_to_tiktok --accounts example_creator_a example_creator_b
```

Keep that terminal process running. Every cycle gets a fresh thread ID; a
cadence or budget skip sends no approval request. When `MOCK_SCRAPER=false`, an
authorized cycle may spend up to the configured Apify per-run ceiling. The
supervisor never bypasses daily budgets, reuse rights, private-first publishing,
or Telegram approval.

## Rung 1: Telegram only

Copy `.env.example` to `.env`, fill in the three Telegram values, and leave the
other services mocked:

```dotenv
MOCK_MODE=true
MOCK_TELEGRAM=false
TELEGRAM_BOT_TOKEN=...
TELEGRAM_CHAT_ID=...
TELEGRAM_ALLOWED_USER_IDS=...
```

The worker sends the actual rendered bytes plus a separate message containing the
full title, caption, hashtags, destination settings, and controls. The resume is
bound to SHA-256 fingerprints of both the video and those exact post details.
Files too large for an in-chat review fail closed.

For quality feedback, reply to the exact details message or tap **Add feedback**,
write what is wrong, and then tap **Reject**. The bot records the feedback and
confirms the recognized categories. Tap **Approve** only when the exact video and
post details are acceptable. Telegram text alone never resumes publishing.

## Rung 2: Local text models

No OpenAI key is required. Start Ollama and enable the two text agents:

```bash
ollama serve
ollama pull qwen2.5:7b
```

```dotenv
MOCK_STRATEGIST=false
MOCK_OPTIMIZER=false
LLM_PROVIDER=ollama
OLLAMA_MODEL=qwen2.5:7b
```

The LLM chooses only a short grounded hook. Clip timing is deterministic, which
keeps the prompt and local generation small and prevents malformed timelines.

## Rung 3: Discovery and local rendering

```dotenv
MOCK_SCRAPER=false
MOCK_RENDERER=false
SCRAPER_PROVIDER=apify
# Free YouTube profile discovery; no Apify request can occur on this route.
YOUTUBE_DISCOVERY_PROVIDER=yt_dlp
YOUTUBE_APIFY_FALLBACK_ENABLED=false
YOUTUBE_LOCAL_MAX_ITEMS=20
YOUTUBE_LOCAL_DISCOVERY_CONCURRENCY=2
YOUTUBE_SEARCH_FALLBACK_ENABLED=true
YOUTUBE_SEARCH_MAX_RESULTS_PER_QUERY=6
YOUTUBE_SEARCH_APPEND_CURRENT_YEAR=true
YOUTUBE_SEARCH_TOURNAMENT_CONTEXT_ENABLED=true
YOUTUBE_SEARCH_TOURNAMENT_OVERRIDE=
YOUTUBE_SEARCH_TOURNAMENT_OVERRIDE_YEAR=
YOUTUBE_SEARCH_TOURNAMENT_OVERRIDE_EXPIRES_AT=
YOUTUBE_SEARCH_TOURNAMENT_GRACE_DAYS=7
YOUTUBE_SEARCH_MAX_TOTAL_RESULTS=12
# Optional review allowlist. Live publication still requires the rights ledger.
YOUTUBE_SEARCH_ALLOWED_ACCOUNTS=
# SCRAPER_API_KEY is still required for TikTok discovery.
SCRAPER_API_KEY=...
APIFY_MAX_ITEMS=5
APIFY_MAX_TOTAL_CHARGE_USD=0.05
MIN_SOURCE_VIEW_COUNT=50000
SOURCE_ANALYSIS_CANDIDATE_LIMIT=10
SOURCE_VISION_CANDIDATE_LIMIT=3
SOURCE_SEGMENT_MINING_ENABLED=true
SOURCE_SEGMENT_MAX_DURATION_SECONDS=720
SOURCE_SEGMENT_TARGET_DURATION_SECONDS=36
SOURCE_SEGMENT_SCAN_STRIDE_SECONDS=3
SOURCE_SEGMENT_CANDIDATE_LIMIT=2
SOURCE_SEGMENT_VISUAL_CANDIDATE_COUNT=2
SOURCE_VISION_FRAME_COUNT=8
```

Scout reads and privately caches only a bounded metadata projection from the
latest YouTube Shorts. It filters for current, high-engagement point/rally/match
footage, downloads only the strongest metadata candidates, then uses
ffprobe/FFmpeg to reject low
resolution, wrong duration, low frame rate, black footage, and weak motion. The
renderer preserves a complete 30–45 second action window, uses `object-fit:
contain`, and letterboxes horizontal footage instead of zooming away the court.
Ranking/countdown edits, persistent decorative text, obstructive graphics, and
ambiguous square/3:4/4:5 social crops are rejected rather than copied into a new
post. No watermark is added. Optional generated titles are neutral white-on-black
and disappear after 1.25 seconds; clip labels are capped at 1.5 seconds.

With segment mining enabled, the normal 90-second source cap remains the fast
path while sources up to the separate 720-second ceiling can enter bounded local
analysis. FFmpeg scans each source once for motion and one-second audio energy,
then ranks overlapping 36-second windows. Sustained play and a late crowd/action
payoff are rewarded; isolated cut spikes are penalized. The strongest two
non-overlapping survivors split the same eight-frame budget in one local vision
request. If the preferred window is cropped, obstructed, watermarked, or missing
a complete point, a fully assessed safe alternate can replace it. Black intros
outside the selected window do not contaminate its score. The selected timestamps
remain subject to every existing rejection gate. Keep the maximum and candidate
count bounded because longer media increases local download, disk, and CPU time
even though it consumes no API credits.

When the configured profiles produce no clip that survives those gates, the
optional YouTube fallback runs up to three operator-controlled searches with
hard per-query and total result caps. It uses local `yt-dlp`, never Apify, and
adds the current UTC year plus one locally resolved marquee-tournament label to
season-neutral queries before deduplicating profile results. Recently completed
events remain eligible for seven days because final highlights often arrive
after the trophy ceremony. Set `YOUTUBE_SEARCH_TOURNAMENT_OVERRIDE` when the
annual schedule shifts; the override is validated as plain search text and never
used as a URL or command. Overrides require a season year and timezone-aware
expiry, and changing one requires restarting the process because settings are
cached. Unsupported calendar seasons safely fall back to year-only queries. The
same analyzer instance and
vision allowance are shared across both pools. If live candidates are excluded
only because reuse rights are missing, search is not used to route around that
failure.

For stronger semantic filtering, install the optional local vision model:

```bash
ollama pull qwen2.5vl:3b
```

```dotenv
SOURCE_VISION_ENABLED=true
SOURCE_VISION_REQUIRED=true
SOURCE_VISION_MODEL=qwen2.5vl:3b
SOURCE_VISION_MIN_VERTICAL_FIT_SCORE=7
```

This rejects talking heads, slideshows, non-point footage, obstructive text, and
foreign social watermarks using sampled local frames. It costs no API credits but
uses additional disk, memory, and compute.

## Rung 4: One authorized live destination

Live publishing is deliberately locked behind all of these controls:

```dotenv
MOCK_PUBLISHER=false
SOURCE_RIGHTS_CONFIRMED=true
APPROVED_SOURCE_ACCOUNTS=account_with_documented_permission
DESTINATION_TERRITORY=cyprus
ALLOW_PUBLIC_POSTS=false
```

Add the matching, time-bounded permission to the private rights ledger. The
grant must explicitly cover the destination platform, territory, derivative
editing, commercial use, audio, and graphics; the command refuses incomplete
records.

Then configure exactly one destination:

```dotenv
YOUTUBE_ACCESS_TOKEN=...
```

or:

```dotenv
TIKTOK_ACCESS_TOKEN=...
TIKTOK_PUBLISH_ENABLED=true
TIKTOK_POST_OPTIONS_CONFIRMED=true
TIKTOK_PRIVACY_LEVEL=SELF_ONLY
```

Keep the first authorized post private. Public visibility additionally requires
an audited TikTok client and `ALLOW_PUBLIC_POSTS=true`; even then, the ledger
forces the first post to remain private. Commercial-content and brand toggles
must truthfully match the exact post and are included in the approval digest.

Only list accounts for which you have documented permission covering the video,
audio, commentary, graphics, territory, and redistribution. Approval does not
create those rights. The configured SQLite paths are migrated into marked,
application-owned private directories beneath `runs/`; the publish ledger
prevents the same source or rendered bytes from being published twice to one
destination and forces manual reconciliation only after an upload may actually
have started.

## Operational notes

- Audit events are redacted, size-bounded, rotated, and retained for 30 days by
  default in a marked private audit directory. Full current state is kept once
  per thread.
- Source downloads and scraper results are private local TTL caches under
  `runs/.cache/`; probing and rendering share the same acquired file.
- Remotion reuses a persistent bundle cache and serializes bundle writes across
  processes. Output is validated as a decodable 1080x1920, 30–45 second video
  with audio before approval.
- YouTube profile discovery and TikTok/YouTube media extraction use unofficial
  `yt-dlp` with bounded, shell-free subprocesses. Discovery accepts only plain
  ASCII YouTube handles and stores no signed extractor media URLs. Platform
  changes can still require a pinned dependency update.
- Real OAuth publication must be tested by the operator because an automated
  test would create a public post. TikTok also requires an approved app and the
  applicable direct-post scopes. The graph queries current creator permissions,
  shows the account/privacy/interactions at approval, and refuses publication if
  those permissions change before upload.
