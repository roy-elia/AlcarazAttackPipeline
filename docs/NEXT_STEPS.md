# Open work

Ordered by impact on visible output. Written 2026-08-06.

The headline number to keep in view: **13 publish attempts have produced 3
visible posts.** Nine went up private (TikTok, see item 1) and two failed.
Everything below is ordered by how much it moves that.

## Blocked on the operator — nothing in the codebase can fix these

### 1. Submit the TikTok app for the Content Posting API audit

Nine of ten July posts published successfully and were forced private, because
TikTok restricts every post from an unaudited client to private viewing. This
is TikTok's documented behaviour, not a configuration mistake:
<https://developers.tiktok.com/application/content-posting-api>

The credentials are healthy — a live `creator_info` query returns the account —
so nothing else is wrong with the route. Once approved, set
`TIKTOK_CLIENT_AUDITED=true` and `TIKTOK_PRIVACY_LEVEL=PUBLIC_TO_EVERYONE`. The
scheduler's TikTok daily-post goal is gated behind the same flags
(`scheduler.py`, `_daily_goal_enabled`), so it cannot be switched on until then.

**Impact: doubles the reachable surface from one platform to two.**

### 2. Move the Google OAuth consent screen from *Testing* to *In production*

Testing-mode refresh tokens expire every 7 days. When it lapses, all YouTube
publishing stops — and YouTube is currently the only channel producing visible
posts.

**Impact: prevents a total outage of the only working channel.**

### 3. Decide the 25 August timezone transition

`SCHEDULER_TIMEZONE_TRANSITION_AT=2026-08-25T04:00:00Z` flips the posting window
from `Asia/Nicosia` to `America/Toronto`. Measured effect:

| | window (local) | actual UTC |
| --- | --- | --- |
| before | 17:00-20:00 | 14:00-17:00 |
| after | 17:00-20:00 | 21:00-00:00 |

Correct if the relocation is real; a silent 7-hour miss against the audience's
peak if not.

## Code work

### 4. Turn on the YouTube performance feedback loop

`youtube_performance_snapshots` holds **2 rows**, and status output reports
`{"collected": 0, "due": 0}`. Every title, tag and hook decision is currently
unmeasured, which means the metadata work has no closing loop.

Start at `performance_worker.py` and `services/youtube_performance.py` and find
why nothing is ever due. **Impact: compounding — it is what makes every later
metadata change measurable rather than a guess.**

### 5. Add `example_creator_h` to the agents' scraped accounts

It is in `APPROVED_SOURCE_ACCOUNTS` and `SOURCE_WATERMARK_CLEANUP_ACCOUNTS`, has
an active rights grant and now has a watermark template — but appears in neither
LaunchAgent's `--accounts` nor `--backup-accounts`, so it is never scraped.

**Gotcha:** do not fix this with `uninstall` + `install`. That regenerates the
plists from defaults and previously pointed both agents at dead handles. Use
`manage_launch_agent.py install` with explicit `--route`, `--discovery-mode` and
`--accounts`, then confirm with `plutil -extract ProgramArguments json -o - <plist>`.

**Impact: ~25% more source supply for a config change** — the other half of the
funnel problem instrumented in item 8 below.

### 6. Extract the tournament / event name

`visible_event_text` was `None` on every sampled run, so searches and metadata
both lose "wimbledon 2026"-style specificity. Costs discovery hit-rate and the
passive search floor (~6% of lifetime views).

### 7. Put a time budget on watermark detection

Measured 61-65s for one clip against one template. With four templates a single
candidate can cost ~2 minutes before rendering starts. Bound it so more
candidates can be evaluated per posting window.

### 8. Read the discovery funnel and relax the binding gate

The ledger added in `060a85a` (`services/discovery_funnel.py`) counts why runs
find nothing, with successful runs as the denominator. It starts empty; after a
day of cycling (~96 runs) it will name the gate that is actually rejecting
everything.

```bash
sqlite3 -column runs/.alcaraz-attack-pipeline-ledgers/discovery_funnel.sqlite "select reason_code, count(distinct run_id) runs from discovery_run_reasons where observed_at >= datetime('now','-1 day') group by 1 order by runs desc;"
```

Also exposed in the operations snapshot as `discovery.funnel_1d` / `funnel_7d`.
Likely candidate is `view_floor` (`MIN_SOURCE_VIEW_COUNT=15000`), but the point
is not to guess. **Impact: the gap between ~0.3 and 1 post/day is roughly 3x.**

### 9. Guard against the Mac sleeping

Everything runs on one machine via LaunchAgents; a sleep or reboot means silent
zero output. This already cost eleven days (25 July - 5 August). Add a power
assertion plus a daily heartbeat to Telegram.

### 10. Replace the contaminated negative fixture

`scratchpad/wf/neg/N3_1.mp4` is byte-identical to a example_creator_i TikTok post — same
sha256, same size, same 25.541950s duration — and has been serving as clean
footage in the detection gate.

It did not disturb the calibrations that used it: the 0.346 solo-bar margin came
from `N2_4`, and the 26-pair gate only scored `N3_1` against `example_creator_b_0` and
`example_creator_c`, whose marks it genuinely does not carry. Replace it before
trusting the negative set again.

### 11. Decide the publishing cadence

Configured for 1/day/platform, achieving ~0.3. The optimizer skill's guidance is
that 3-5 posts/week signals an active channel and earns more distribution than
sporadic bangers. Worth deciding deliberately once supply is fixed, rather than
inheriting the current default.

## Parked branch

`claude/persistent-watermark` holds a working implementation of persistent
(always-on, low-contrast) watermark detection via a temporal-minimum signal.
Validated end to end — detects across a full clip, silent on every genuine
negative — but **not merged**: 10 tests are red, and one is a real design
conflict between `test_a_single_matching_frame_never_becomes_a_region` and the
solo-frame rule from `8c65276`. One has to give; which one is a judgement about
false-positive appetite, and it matters more now that a failed repair fails the
render. The branch commit message carries the full reasoning.
