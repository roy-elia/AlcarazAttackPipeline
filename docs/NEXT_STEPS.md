# Next steps

Current as of 2026-09-06. This file is the short operational queue. Keep measured
history and expensive investigations in `FIELD_NOTES.md`; keep the architecture
map in `PIPELINE_REFERENCE.md`.

## External operator state

### Google OAuth Production status — completed 2026-09-06

The `alcarazattackpipeline` Google Auth audience now reports `In production`.
Its Branding page uses the existing public policy site at
`https://roy-elia.github.io/alcaraz-attack-policies/`, and the production
attestation is enabled in the deployed environment.

The existing token remains healthy. A fresh authorization was attempted after
the transition and stopped at Google's unverified-app warning; that screen was
not bypassed and the working token was left intact. Verification is required to
remove that warning for future authorizations, but it does not put the current
single-operator token back into Testing mode.

### TikTok publication path — operator action remains

Public Direct Post remains blocked until TikTok approves the Content Posting API
audit. `SELF_ONLY` is not a substitute for an audited client when TikTok requires
the destination account itself to be private.

For public Direct Post:

1. Resolve the product-policy concerns documented in
   `docs/tiktok-audit/APP_REVIEW_PAYLOAD.md` and submit the audit.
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
days, excludes the `local` test thread, and separates source access, source
processing, watermark removal, render, and output-validation failures. Use the
latest category to choose between `diagnose.py`, the per-thread audit, and
`diagnose_watermark.py`.

## Engineering status

The 2026-09-05 remediation closed the code-owned backlog:

1. Completed watermark scans are cached by source bytes, account, both scan
   windows, detector version, detector parameters and implementation bytes, and
   exact template bytes. Cache lookup happens before the shared render lock, is
   checked again after locking, and timeouts are never cached.
2. Render failures carry a stable failure class. Source-access failures skip a
   pointless same-source render retry and can return once to strategy for the
   next already-qualified source; compute failures retain the bounded retry.
3. Persistent low-contrast marks have a separate temporal-minimum template type
   (`.wmpersist.pgm`). Capture it only from verified source footage with
   `manage_watermark_templates.py capture --persistent`; no template means no
   scan and no edit.
4. YouTube courtesy credit is derived from the selected source account.
   Rights-grant attribution remains a separate, approval-bound licence line.
5. Source view floors can be configured per route, with the global floor as a
   fallback. The example deployment uses 15,000 for TikTok sources and 0 for the
   smaller YouTube source pool.
6. macOS Vision is the explicit production OCR engine. Representative creator
   caption and broadcast-text fixtures guard a deterministic caption rule, and
   positive OCR evidence cannot be cleared by the model's broadcast-graphics
   confirmation.
7. Non-terminal audit runs older than the grace period are reconciled to failed
   at startup unless a live scheduler or approval process owns their thread id.
8. The operations snapshot reports the subscribe-cue before/after cohort and
   stays `collecting` until ten settled post-change 72-hour observations exist.
9. The clean-plate backend decodes only the repair window plus donor margins and
   reconstructs independent target frames across four bounded workers. The old
   path computed the decode bounds but still dumped the entire source to PNG;
   a 5.75-second live repair produced 2.2 GB before this correction. The exact
   production replay now repairs all 301 target frames in about 210 seconds,
   retains 14 donors with minimum depth 10, and guesses 0.0% of repaired pixels.
10. Local Ollama text requests have a 300-second transport deadline. A server
    that stops producing without closing the response now fails inside the
    scheduler's hard cycle ceiling instead of consuming the rest of that window.
11. Source-rejection entries include the complete watermark repair-policy
    fingerprint. Changes to renderer/inpainting/verifier code, templates, backend,
    clean-plate thresholds, worker count, or timeout automatically reopen a stale
    `watermark_repair_unavailable` retirement.
12. The private marked-source canary exercises cold detection, clean-plate repair,
    Remotion, and final media validation. When enabled, LaunchAgent install/restart
    runs it before bootout; a failure leaves the current supervisor untouched and
    appears as `watermark_canary_not_ready` in operations status.

Do not retune the animated watermark IoU margins until a new real-media negative
set is assembled and checked for source duplication. The detector tests use
synthetic clean and marked fixtures, but copyrighted calibration clips remain
private operator material and are intentionally not committed.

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
or restarting a production supervisor. Keep the private fixture current with
`watermark_canary.py install`; deployment runs it automatically once
`SOURCE_WATERMARK_CANARY_ENABLED=true`.

## Sources of truth

- `AGENTS.md`: repository operating rules.
- `CODEX_MIGRATION.md`: Codex/worktree/deployment workflow.
- `FIELD_NOTES.md`: measured production evidence and resolved investigations.
- `PIPELINE_REFERENCE.md`: architecture and the dated 2026-09-05 review snapshot.
- `docs/tiktok-audit/APP_REVIEW_PAYLOAD.md`: TikTok product/audit constraints.
