# Going live — the canary ladder

The pipeline is fully built and verified in **mock mode** (33 tests green + a full
mock end-to-end run). This guide walks it live **one service at a time** so a
failure is always isolated and the Telegram human gate protects every step.

Turn on exactly one new rung at a time. Watch it. Only then climb.

## How the switches work

Each service reads `MOCK_MODE` as its default and can be overridden individually:

- `MOCK_MODE=true` → everything mocked (default).
- `MOCK_<SERVICE>=false` flips just that service live (`SCRAPER`, `STRATEGIST`,
  `OPTIMIZER`, `RENDERER`, `TELEGRAM`, `PUBLISHER`).

Two safety rules are enforced at startup (`config.py`):
- Live Telegram (`MOCK_TELEGRAM=false`) requires `TELEGRAM_ALLOWED_USER_IDS`.
- You cannot combine mock approval with a live publisher.

Every run is two processes sharing a checkpoint DB:

```bash
python run_pipeline.py --accounts <acct> --platform youtube_shorts --thread-id <id>
python approval_worker.py --thread-id <id>          # sends the render to Telegram, resumes on your tap
```

Audit artifacts (events, latest state, publish ledger) land under `runs/<id>/`.

---

## Rung 1 — the Telegram approval loop  *(no source, no posting)*

Proves the real approve/reject round-trip end to end. Rendering is mocked, but the
mock renderer now writes a **small placeholder video**, so Telegram actually
receives a clip and your button tap really drives the graph.

`.env`:
```
MOCK_MODE=true
MOCK_TELEGRAM=false
TELEGRAM_BOT_TOKEN=<your bot token>
TELEGRAM_CHAT_ID=<your chat id>
TELEGRAM_ALLOWED_USER_IDS=<your telegram user id>
```
Run it, then in Telegram tap **Approve** (and later, a second run, **Reject**):
```bash
python run_pipeline.py --accounts example_creator_e --platform youtube_shorts --thread-id canary1
python approval_worker.py --thread-id canary1
```
✅ Pass = approve resumes to "published" (mock URL); reject stops at "rejected";
only your user id can decide (others get "Unauthorized").

## Rung 2 — Ollama brains  *(real strategist + optimizer)*

Adds the real LLM. Judge the **creative output**: read the `CreativeBrief` and the
title/caption in the Telegram message and in `runs/<id>/latest_state.json`.

Prereq: `ollama serve` running with the model pulled (`ollama pull qwen2.5:7b`).

Add to `.env`:
```
MOCK_STRATEGIST=false
MOCK_OPTIMIZER=false
LLM_PROVIDER=ollama
OLLAMA_MODEL=qwen2.5:7b
OLLAMA_BASE_URL=http://localhost:11434
```
✅ Pass = a valid brief + on-brand metadata generate without touching the network
for source/render/publish. If Ollama returns malformed JSON, the run fails loudly
(no bad data slips through) — retry or adjust the model.

## Rung 3 — real render  *(real source + real Remotion edit, still no posting)*

The big one: produce a **real edit** and review it in Telegram. No publish yet.

Prereq: a scraping provider key so Scout can fetch a real, downloadable source MP4.
> ⚠️ You listed Ollama + Telegram + publishing as ready, but **not a scraper**.
> Rung 3 needs `SCRAPER_API_KEY` (+ a provider that returns a direct MP4 URL).
> Until then you can still eyeball the renderer standalone:
> `cd watermark && npx remotion studio` → open **AlcarazEdit**, or
> `npx remotion render src/index.ts AlcarazEdit out.mp4` against a source you drop
> into `watermark/public/`.

Add to `.env`:
```
MOCK_SCRAPER=false
MOCK_RENDERER=false
SCRAPER_API_KEY=<provider key>
```
The rendered MP4 lands at `runs/<id>/<render_id>/<render_id>.mp4` and is sent to
Telegram for review.
✅ Pass = the edit plays, overlays/hook/watermark read well, and the 9:16 crop
keeps the action (see Limitations if the source is 16:9).

## Rung 4 — publish to YouTube  *(first real post)*

Only after a rung-3 render looks good. Start with **YouTube Shorts only**.

Add to `.env`:
```
MOCK_PUBLISHER=false
YOUTUBE_ACCESS_TOKEN=<oauth token>
```
Run with `--platform youtube_shorts`, review the real edit in Telegram, tap
**Approve**. The publish ledger (`runs/<id>/publish_ledger.json`) guards against
double-posting: an interrupted publish forces manual reconciliation rather than a
blind retry.
> Tip: consider flipping the code's `privacyStatus` to `unlisted` for the very
> first post (`services/publisher.py`, `_create_resumable_upload_session`), then
> back to `public`.
✅ Pass = one Short goes live and its URL is recorded in `published_urls`.

## Rung 5 — TikTok  *(after its own verification)*

TikTok uses a different upload flow (`FILE_UPLOAD`) that could not be tested here.
It is gated off by default. Enable only when ready to verify it live:
```
TIKTOK_ACCESS_TOKEN=<oauth token>
TIKTOK_PUBLISH_ENABLED=true
```
Run with `--platform tiktok`. Confirm your app's granted scope matches the
direct-post endpoint (`/v2/post/publish/video/init/`); if it only has
`video.upload`, switch `TIKTOK_PUBLISH_PATH` to the inbox/draft endpoint.

---

## Known limitations & follow-ups

- **Clip selection is not yet "smart."** `SourceVideoAsset` has no per-moment
  timestamps or duration, so the strategist plans a fixed opening timeline, not a
  true best-moments supercut. Fix: have the scraper return a timestamped
  transcript / shot list. (Noted in `agents/strategist.py`.)
- **Aspect ratio.** A 16:9 source is center-cropped to 9:16 and can clip the
  action. Real Shorts/TikTok sources are usually already vertical; otherwise add a
  blurred-pad background in `AlcarazEdit.tsx`.
- **TikTok** end-to-end (init → pre-signed PUT → async `publish_id` → share URL)
  is real-token-only and unverified — hence the gate.
- **Checkpoint migration.** A thread paused under the old code carries a `url`
  interrupt; the worker now expects `output_path` and will refuse it with a clear
  message. Drain in-flight approvals before/after upgrading.
- **Telegram > 50 MB** renders fall back to a text approval (no inline preview);
  30–45s vertical clips normally sit well under that.

## Rollback

Every phase is a separate commit on `feat/remotion-local-render`. To undo the
render/publish rewrite entirely, reset to the baseline snapshot:
```bash
git log --oneline           # find "Snapshot existing pipeline implementation as baseline"
git checkout <that-sha> -- .
```
