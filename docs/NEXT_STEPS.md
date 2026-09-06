# Next steps

Current as of 2026-09-05. This file is the short operational queue. Keep measured
history and expensive investigations in `FIELD_NOTES.md`; keep the architecture
map in `PIPELINE_REFERENCE.md`.

## External operator blockers

### 1. Publish the Google OAuth consent screen

The consent screen is still in Testing. A token can pass the health check while
its refresh token remains subject to Testing-mode expiry, so token health does
not prove this step is complete.

1. In Google Cloud Console, publish the OAuth consent screen to Production.
2. Run `.venv/bin/python authorize_youtube.py` once more.
3. Set `YOUTUBE_OAUTH_CONSENT_IN_PRODUCTION=true` in `.env`.
4. Restart the supervisors and run `.venv/bin/python operations.py status`.

Do not set the attestation before the console change is complete.

### 2. Choose the TikTok publication path

Public Direct Post remains blocked until TikTok approves the Content Posting API
audit. `SELF_ONLY` is not a substitute for an audited client when TikTok requires
the destination account itself to be private.

For public Direct Post:

1. Resolve the product-policy concerns documented in
   `tiktok-audit/APP_REVIEW_PAYLOAD.md` and submit the audit.
2. After approval, set `TIKTOK_CLIENT_AUDITED=true`,
   `ALLOW_PUBLIC_POSTS=true`, and
   `TIKTOK_PRIVACY_LEVEL=PUBLIC_TO_EVERYONE`.
3. Reauthorize only if TikTok changed the approved scopes, then rerun route
   preflight.

The current deployment has the already-built inbox/draft route enabled. It is
the viable unaudited path: it requires `video.upload`, leaves final publication
to the operator through TikTok's Inbox notification, and records the pipeline
result as `drafted`, not `success`. Check the Inbox for each approved upload;
Profile -> Drafts remains empty for this API flow.

## LaunchAgent topology

Local TikTok discovery supports named profiles. It does not support search, and
the paid search fallback is disabled by the zero-dollar scraper budget. Never
install an unattended TikTok route with `--discovery-mode search` under the
current deployment.

Desired supervisors after both destinations pass preflight:

```bash
.venv/bin/python manage_launch_agent.py \
  --label com.alcarazattack.pipeline.youtube-to-tiktok \
  install --route youtube_to_tiktok --discovery-mode profiles \
  --accounts example_creator_a example_creator_b --interval 900 --jitter 60

.venv/bin/python manage_launch_agent.py \
  --label com.alcarazattack.pipeline.tiktok-to-youtube \
  install --route tiktok_to_youtube --discovery-mode profiles \
  --accounts example_creator_d example_creator_b_0 --backup-accounts example_creator_c \
  --interval 900 --jitter 60 --no-sidecars
```

The first supervisor owns the shared sidecars. If it is intentionally disabled
while TikTok publication is blocked, install the TikTok-to-YouTube supervisor
without `--no-sidecars` so the feedback worker, queue workers, OAuth health
worker, and operations dashboard continue to run.

`manage_launch_agent.py` rejects either production label when paired with the
wrong route, defaults to profile discovery, and never invents account names.

## Failure triage

Run these before reading raw logs:

```bash
.venv/bin/python manage_launch_agent.py status
.venv/bin/python diagnose.py
.venv/bin/python operations.py status
```

Failed cycles write a sanitized terminal diagnosis to
`runs/last_discovery_reasons.json`, including route, thread, stage, category,
summary, and exit code. The scheduler accepts it only when the thread and exit
code match the child it launched. Telegram therefore distinguishes preflight,
discovery, render, and watermark-removal failures even though process exit 21
remains the generic pipeline error.

The operations snapshot counts production render outcomes over the last seven
days, excludes the `local` test thread, and separates ordinary render failures
from watermark-removal failures. Use the latest category to choose between
`diagnose.py`, the per-thread audit, and `diagnose_watermark.py`.

## Engineering backlog

Ordered by current evidence, after the external blockers above:

1. Reduce watermark timing failures through lower machine contention or the
   designed persistent scan cache. Do not raise the watermark scan budget; the
   measured timeout is the broader source-analysis deadline.
2. Derive YouTube credit from the actual source account instead of the fixed
   `YOUTUBE_CREDIT_LINE`.
3. Measure subscribe-cue conversion again after at least ten post-change Shorts.
4. Tune the source-view floor per route. The current global floor rejects the
   smaller YouTube source disproportionately.
5. Rebuild the watermark negative fixture set before changing detector margins.
6. Decide the parked persistent-watermark branch after resolving its solo-frame
   false-positive policy.
7. Calibrate a deterministic burned-in-caption/OCR gate with representative
   positive and negative clips before enabling it.
8. Prune completed worktrees only after confirming their branches are merged or
   intentionally abandoned.

## Verification

Before merging a change:

```bash
ruff check .
.venv/bin/python -m pytest -q
npm run --prefix watermark lint
npm test --prefix watermark
.venv/bin/python simulate_pipeline.py --local-llm
```

Do not run the full suite while `renderEdit.mjs` is active. Always run route
preflight with the exact accounts and destination configuration before installing
or restarting a production supervisor.

## Sources of truth

- `AGENTS.md`: repository operating rules.
- `CODEX_MIGRATION.md`: Codex/worktree/deployment workflow.
- `FIELD_NOTES.md`: measured production evidence and resolved investigations.
- `PIPELINE_REFERENCE.md`: architecture and the dated 2026-09-05 review snapshot.
- `tiktok-audit/APP_REVIEW_PAYLOAD.md`: TikTok product/audit constraints.
