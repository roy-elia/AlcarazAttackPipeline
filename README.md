# Alcaraz Attack Pipeline

An approval-gated LangGraph pipeline for repurposing **authorized** short-form
tennis footage between YouTube Shorts and TikTok.

## What it does

1. Discovers recent videos from named YouTube/TikTok profiles or performs a
   bounded TikTok tennis search.
2. Filters for current, high-engagement rallies, points, match points, hot shots,
   and complete emotional payoffs.
3. Rejects pre-edited rankings, persistent creator text, obstructive graphics,
   and ambiguous 3:4/4:5 social crops before they can reach the renderer. It
   downloads only the strongest remaining candidates; local Ollama vision then
   confirms visible competitive tennis action.
4. Preserves one complete 30–45 second action window and renders it at 1080x1920
   with uniform contain scaling, clean letterboxing, no zoom, and no watermark.
   Optional generated titles use restrained white text for 1.25 seconds; clip
   labels are capped at 1.5 seconds.
5. Generates a grounded hook and destination metadata using free local Ollama.
6. Sends the exact video, metadata, account, privacy, and interaction settings to
   an authorized Telegram reviewer.
7. Publishes only after a digest-bound approval and records the confirmed
   permalink in a transactional deduplication ledger.

The system ranks observable signals; it cannot guarantee virality. Live
publication is locked until reuse rights and an approved source-account list are
explicitly configured.

## Quick verification

```bash
.venv/bin/python -m pytest -q
npm run --prefix watermark lint
.venv/bin/python simulate_pipeline.py --local-llm
```

The full local render integration is opt-in because it renders 900 frames:

```bash
RUN_RENDER_INTEGRATION=1 .venv/bin/python -m pytest -q \
  tests/test_renderer_integration.py
```

See [GO_LIVE.md](GO_LIVE.md) for the staged mock-to-live procedure and
[.env.example](.env.example) for safe configuration defaults.
