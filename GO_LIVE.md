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
SCRAPER_API_KEY=...
APIFY_MAX_ITEMS=5
APIFY_MAX_TOTAL_CHARGE_USD=0.05
SOURCE_ANALYSIS_CANDIDATE_LIMIT=2
```

Scout filters for current, high-engagement point/rally/match footage. It downloads
only the strongest metadata candidates, then uses ffprobe/FFmpeg to reject low
resolution, wrong duration, low frame rate, black footage, and weak motion. The
renderer preserves a complete 30–45 second action window, uses `object-fit:
contain`, and letterboxes horizontal footage instead of zooming away the court.
Ranking/countdown edits, persistent decorative text, obstructive graphics, and
ambiguous square/3:4/4:5 social crops are rejected rather than copied into a new
post. No watermark is added. Optional generated titles are neutral white-on-black
and disappear after 1.25 seconds; clip labels are capped at 1.5 seconds.

For stronger semantic filtering, install the optional local vision model:

```bash
ollama pull qwen2.5vl:3b
```

```dotenv
SOURCE_VISION_ENABLED=true
SOURCE_VISION_REQUIRED=true
SOURCE_VISION_MODEL=qwen2.5vl:3b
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
```

Then configure exactly one destination:

```dotenv
YOUTUBE_ACCESS_TOKEN=...
```

or:

```dotenv
TIKTOK_ACCESS_TOKEN=...
TIKTOK_PUBLISH_ENABLED=true
TIKTOK_PRIVACY_LEVEL=PUBLIC_TO_EVERYONE
```

Only list accounts for which you have documented permission covering the video,
audio, commentary, graphics, and redistribution. Approval does not create those
rights. A transactional SQLite ledger at `runs/publish_ledger.sqlite` prevents the
same source or rendered bytes from being published twice to one destination and
forces manual reconciliation after an ambiguous provider result.

## Operational notes

- Audit events are redacted, size-bounded, rotated, and retained for 30 days by
  default. Full current state is kept once in `runs/<thread>/latest_state.json`.
- Source downloads and scraper results are private local TTL caches under
  `runs/.cache/`; probing and rendering share the same acquired file.
- Remotion reuses a persistent bundle cache and serializes bundle writes across
  processes. Output is validated as a decodable 1080x1920, 30–45 second video
  with audio before approval.
- TikTok and YouTube extraction uses unofficial `yt-dlp` only after public-host
  and platform-host validation. Platform changes can still require an update.
- Real OAuth publication must be tested by the operator because an automated
  test would create a public post. TikTok also requires an approved app and the
  applicable direct-post scopes. The graph queries current creator permissions,
  shows the account/privacy/interactions at approval, and refuses publication if
  those permissions change before upload.
