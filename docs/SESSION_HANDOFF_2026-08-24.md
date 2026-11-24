---
owner: roy-elia
status: active
last_updated: 2026-08-26
source_of_truth: local
tags: []
---
# Handoff — Alcaraz Attack Pipeline, 2026-08-24

Written at the end of a remote session that had no filesystem access to the
Mac; every command was run by the operator and pasted back. A local session
can run these directly.

---

## 1. Live configuration (already applied, verified)

| Setting | Value | Was |
|---|---|---|
| `TELEGRAM_APPROVAL_TIMEOUT_SECONDS` | `21600` (6 h) | `3600` |
| `SOURCE_ANALYSIS_TIMEOUT_SECONDS` | `600` | unset (default `120`) |
| `ALLOW_PUBLIC_POSTS` | `true` | unchanged |
| `YOUTUBE_PRIVACY_STATUS` | `public` | unchanged |
| Route | `tiktok_to_youtube`, `--discovery-mode search` | `youtube_to_tiktok` + accounts |
| Interval / jitter | 900 / 60 | unchanged |

LaunchAgent label is `com.alcarazattack.pipeline.youtube-to-tiktok`. That name
is now a **misnomer** — the route is TikTok discovery → YouTube Shorts. It was
kept deliberately: reinstalling under a new label would leave the old plist
loaded as an orphan.

---

## 2. What was fixed, and what it was

Commits on the local branch `claude/review-fixes`:

| Commit | Change |
|---|---|
| `d8bc9cb` | Feedback worker no longer confirms approval taps away |
| `fbc835e` | `diagnose.py` restored (message says "budget" — it does not; the budget patch failed that round) |
| `14f4e8c` | `yt-dlp` → `2026.8.19` |
| `0c3dc38` | `RunBudget(reservation_ttl_seconds=...)` + 4 tests |
| `a159d94` | Budget accounting fix — **plus 11 unrelated files** (see §5) |
| `e15ff6c` | Restored `CLAUDE.md` and the 47 MB watermark asset |
| `bb14c26` | Failed-run alerts name the cause |

### The original complaint and its actual cause

Reported as "renders used up, no video processed, 20 alerts". The renders were
not consumed by failures — they were spent on videos that rendered
successfully, went to Telegram, and were discarded when nobody pressed the
button inside the then-1-hour window. Six `approval_worker_timeout` events on
2026-08-22 alone. Two compounding bugs:

1. **`approval_worker.py` gave up after `telegram_approval_timeout_seconds`**
   and exited. Telegram's buttons stay on screen forever, so tapping later
   looked like it should work — nothing was listening.
2. **`feedback_worker.poll_once` advanced the shared Telegram update cursor
   past every update**, including the `callback_query` approvals it does not
   handle. Telegram deletes every update below the offset a client sends, so a
   late tap was destroyed and could never be replayed.

Both closed. Zero `approval_worker_timeout` since 2026-08-22 17:51.

---

## 3. OPEN — reservation TTL is inert

`0c3dc38` added the `reservation_ttl_seconds` parameter to `RunBudget`, but the
**scheduler was never changed to pass it**. It defaults to `None`, so an
orphaned reservation still holds the day's ceiling. Verify:

```bash
grep -c RESERVATION_TTL_MARGIN_SECONDS scheduler.py    # expect 0 = unapplied
```

The patcher is on the remote branch and is verified, idempotent, and
refuse-on-mismatch (tested end to end on a clean tree: 635 passed):

```bash
git fetch origin claude/alcaraz-pipeline-render-limits-n0gunf
git checkout origin/claude/alcaraz-pipeline-render-limits-n0gunf -- apply_reservation_ttl_wiring.py
.venv/bin/python apply_reservation_ttl_wiring.py
.venv/bin/python -m pytest -q
```

It adds `RESERVATION_TTL_MARGIN_SECONDS = 300.0`, a `_reservation_ttl_seconds(config)`
helper deriving the TTL from `timeout_seconds + terminate_grace_seconds + margin`,
passes it at the `RunBudget(...)` construction, and — only if the SQL matches —
applies the same rule to the cadence-slot query. Then `manage_launch_agent.py restart`.

---

## 4. OPEN — the real bottleneck: watermark timing analysis

Two-day funnel (2026-08-23 → 24), 25 runs:

```
started            25
scout              12 completed   13 FAILED
strategy           12
render              6 completed    8 FAILED
approval decisions  6 (5 completed)
published           2
revisions planned  56
```

### 4a. All 8 render failures are one error

```
TimeoutError: source watermark timing analysis timed out
provider: remotion, output_path: null, attempts: 2
```

Raised at `services/renderer.py:563`, in `_detect_source_watermark_regions`,
called sequentially from `renderer.py:207` behind `_should_clean_source_watermark(brief)`.
That gate is why the other 6 renders succeed: sources needing no cleanup skip
the analysis entirely. When it *is* reached it fails every time, on both attempts.

Only **4 distinct source ids** account for all 8 failures:
`2-ULRP8zchU`, `7564008762403589398`, `7618947961103371542`, `7573641972934610198`.
Deterministic and source-specific — not load-dependent.

### Hypotheses eliminated by measurement

| Hypothesis | Verdict |
|---|---|
| `geq` after full-frame `scale` is slow; reorder `fps=4` first | **Wrong.** 1.85s → 1.28s. 1.4×, not 10×. |
| Raw-video `pipe:1` deadlocks the reader | **Wrong.** `communicate()` drains both pipes concurrently. |
| Wrong ffmpeg binary / stripped env via `_resolve_runtime_executable` | **Wrong.** Production path: 1.58s, rc=0, 10.3 MB read. |
| CPU contention with a Remotion render | **Wrong.** Single sequential `await`, before any render; and failures are source-specific, not random. |

Three benchmarks all landed at ~1.6s. **Every one used the wrong input** — a
finished 1080×1920 render or cleanplate, never a real cached download. That
mistake was made three times; do not repeat it.

### Leading hypothesis

The recorded `duration_seconds` values (30–41s) are almost certainly *brief*
durations — `render_duration_seconds = sum(clip.duration_seconds ...)`, the
length of the Short being produced. But the ffmpeg command has **no `-ss` or
`-t`**: it scans the entire downloaded file. If `2-ULRP8zchU` (a YouTube id) is
a ten-minute highlight reel that a 41-second Short is cut from, the scan is
15–20× anything benchmarked. Combined with higher source resolution, 75× is
reachable.

**If confirmed, the fix is to bound the scan** with `-ss`/`-t` to the window the
brief actually cuts from, which would make it faster than the 600s timeout can
ever matter.

### How to confirm

```bash
git checkout origin/claude/alcaraz-pipeline-render-limits-n0gunf -- diagnose_watermark.py
.venv/bin/python diagnose_watermark.py
```

Finds the source cache (configured and relocated paths), ffprobes every cached
download for codec/resolution/fps/duration/size, lists the source ids whose
renders failed from the audit trail, then times the analysis through the
production path against each real source with a 900s ceiling, flagging anything
over 120s. Read-only.

**Cache TTL is 24 hours** (`source_cache_ttl_seconds`). The Aug 23–24 downloads
are likely already swept — the script says so rather than measuring the wrong
file. If so, run it immediately after the next `render_failed`.

If the durations come back at 30–40s, the duration hypothesis dies too, and the
next step is instrumenting: log elapsed time around `renderer.py:207` and wait.

---

## 5. Other open items

- **`scout_failed` on 13 of 25 runs, payload `{}`.** Half of all cycles die at
  discovery with no diagnostic whatsoever. `bb14c26` records the log tail for
  exit 21 going forward, but the `scout_failed` audit event itself carries
  nothing. Worth giving it a payload.
- **Revision treadmill: 56 `revision_planned` against 6 completed renders.**
  Roughly 9 revisions per render, unchanged from the ~9-per-approval ratio
  measured earlier (335 vs 37 lifetime).
- **TikTok is bypassed, not fixed.** `vfix6` failed with HTTP 403
  `unaudited_client_can_only_post_to_private_accounts`, with `SELF_ONLY`
  already set — so the *account* must be private, not the post. Options: submit
  the app for TikTok audit, make `@alcarazattack` private, or stay on YouTube
  Shorts (chosen). Publishing to TikTok will 403 until one of the first two.
- **`a159d94` swept in unrelated work.** 11 files of in-progress publish-ledger
  changes (`approval_worker.py`, `config.py`, `graph.py`, `models.py`,
  `publish_queue_worker.py`, `retry_publish.py`, `services/publisher.py`,
  `services/weekly_digest.py` + 4 tests) plus deletions of `CLAUDE.md` and the
  watermark `.mov`, because the commit used `git add -u`. The deletions were
  reverted in `e15ff6c`. The 11 files are legitimate and tests pass, but they
  are committed under a message about the budget fix.
- **~18 stale worktrees** under `.claude/worktrees/`, each a full checkout
  including the 47 MB watermark asset — roughly a gigabyte, and they pollute
  every recursive grep. `git worktree list`, then prune the dead ones.

---

## 6. Gotchas that cost real time this session

- **Do not merge `claude/alcaraz-pipeline-render-limits-n0gunf`.** Its base is
  far behind the local tree (656 tests vs 1686); merging conflicts across eight
  files and drags back old versions of rewritten code. Use single-file
  `git checkout origin/<branch> -- <file>` instead — that works cleanly.
- **Never `git add -u`.** Name the files. See §5.
- **Guard every command chain with `&&`.** An unguarded block once ran
  `manage_launch_agent.py restart` after a failed cherry-pick, starting the
  supervisor against a tree full of `>>>>>>>` markers; it crash-looped with
  `SyntaxError` until `git cherry-pick --abort`.
- **zsh needs quoted globs**: `grep -r --include="*.py"`, not `--include=*.py`.
- **`pipeline_completed` has two writers with different meanings.**
  `run_pipeline.py:431` = finished without ever reaching approval (payload
  `completed_without_interrupt`). `approval_worker.py:296` = the approval worker
  resumed the graph and it ran to the end (payload `approved`). Reading the
  event type alone will mislead.
- **Audit trail lives at** `runs/.alcaraz-attack-pipeline-audit/<thread>/events.jsonl`
  — relocated by `dedicated_storage_path`, not at the configured `runs/` path.
  A diagnostic that checks the un-redirected path will report things missing
  that are present. That produced one false "MISSING ledger" conclusion.

---

## 7. Fastest way to check health

```bash
.venv/bin/python manage_launch_agent.py status
.venv/bin/python diagnose.py
```

Then the funnel, which is what actually tells you where runs are dying:

```bash
.venv/bin/python - <<'EOF'
import json, pathlib, collections
root = pathlib.Path("runs/.alcaraz-attack-pipeline-audit")
rows = []
for p in root.glob("*/events.jsonl"):
    for line in p.read_text().splitlines():
        try:
            e = json.loads(line)
        except Exception:
            continue
        if e.get("timestamp", "") >= "2026-08-23":
            rows.append(e)
for k, v in collections.Counter(e.get("event_type") for e in rows).most_common():
    print(f"{v:5d}  {k}")
EOF
```

Healthy looks like: no `approval_worker_timeout`, `approval_worker_decision`
appearing after each Telegram tap, and `publish_completed` naming
`youtube_shorts`. Current rate is 2 publishes in 2 days against a goal of one
per day — met, but with heavy waste upstream.
