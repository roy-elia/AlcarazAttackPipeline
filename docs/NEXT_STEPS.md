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

### 4. Fill in the two playlist IDs and re-authorize YouTube

The optimizer now picks a playlist per video and the publisher files it, but
both halves need the operator once:

- Paste the IDs into `YOUTUBE_PLAYLIST_ID_NEXT_GEN` and
  `YOUTUBE_PLAYLIST_ID_GOAT_MOMENTS`. Each is the `<ID>` in
  `studio.youtube.com/playlist/<ID>/videos`.
- Re-run `authorize_youtube.py`. `playlistItems.insert` needs the
  `youtube` scope, which tokens minted before this change do not carry.

Until both are done, uploads still succeed and the run log says the video went
unfiled. It is reported, never silent.

### 5. The video settings YouTube's API will not accept

These are set from the API and covered by tests: category (Sports), made for
kids, the altered-content disclosure, licence, embedding, and video language.

These have **no `videos.insert` field at all** and stay at whatever the channel
default is, so change them once in Studio's upload defaults rather than
per-video: age restriction, paid promotion, automatic chapters, featured places,
automatic concepts, Shorts remixing, and comment settings. No amount of pipeline
work reaches them; the Data API simply does not expose them.

## Code work

### 6. ~~Turn on the YouTube performance feedback loop~~ — done, and it was not what this said

This item claimed the collector was dead: 2 rows, `{"collected": 0, "due": 0}`.
Both readings were misdiagnoses, and acting on them would have rewritten a
working component.

`{"collected": 0, "due": 0}` is what a *healthy* poll returns. A window opened
24h after publish and stayed open 24h, so at ~0.3 posts/day a video was due
during roughly 2 of every 168 polls. Nearly every poll correctly reported zero.

What was actually broken was invisible in that number: the **Analytics API was
never enabled for the Cloud project**, so every analytics column in every
snapshot was null. 403 sat in `_ANALYTICS_OPTIONAL_STATUS_CODES`, which is right
for one video the channel cannot report on and wrong for a project-wide outage,
so it degraded silently from the first run. `_snapshot_quality_score` weights
retention and subscribers gained; both terms had always evaluated to zero, which
means the "learned instructions" were ranking on view count alone.

Fixed together:

- Windowed metrics now come from the Analytics **day series**, which is
  historical. A window opens once its days settle and never closes, so downtime
  delays a measurement instead of destroying it. This removes the dependency on
  item 11 entirely.
- The eight windows on the five published videos were backfilled, including the
  two that item 11's outages had "permanently" lost.
- A project-wide 403 now raises `AnalyticsNotEnabledError` and alerts, rather
  than counting as a per-video degrade.

Retention is measured for the first time. Early and far too small to act on
(n=4), the plainest title — "Medvedev point" — leads on both retention and
views over the emoji-and-adjective ones.

### 7. Curate the competitor roster

`competitor_worker.py` captures competing channels' public metadata — titles,
descriptions, the real keyword tags, views, likes, subscriber counts — into a
private ledger, and ranks patterns by **within-channel outperformance**: a
video's views over the median of its own channel. That normalization is the
point. Ranking on raw views just re-discovers which channels are large, which is
true and useless.

Two things need a human:

- **Pick peers, not broadcasters.** The smoke test captured Tennis TV (2.1M
  subs). Their titles work because they are Tennis TV. Channels near your own
  size are where a title is the variable rather than the brand. Set
  `COMPETITOR_INTELLIGENCE_CHANNELS` and `COMPETITOR_INTELLIGENCE_ENABLED=true`.
- **Decide the yt-dlp posture.** Competitor tags are not available from the
  official Data API at all — it returns `tags` only for videos you own. yt-dlp
  reads them, and scraping is against YouTube's ToS. The pipeline already
  depends on yt-dlp for discovery, so this is not a new posture, but it is a
  choice rather than a free lunch. Capture is off by default for that reason.

Not wired into the supervisor: at a weekly cadence it is a command, not a
daemon, and adding an automatic scraper to a LaunchAgent is a decision worth
taking deliberately.

`digest_worker.py` reads this ledger, the performance ledger and the publish
ledger into one weekly report, and `--send` delivers it to Telegram. It proposes
and never applies: at four measured posts an auto-tuner would be fitting noise,
and a change to the optimizer's guidance is a judgement worth keeping human. It
also labels a thin sample as provisional rather than presenting a median of four
in the same shape as a median of forty.

The proposals only fire on a *contrast* — a pattern that outperforms elsewhere
**and** differs from what this channel already does. On the first real run it
correctly stayed silent: competitors' medium-length titles run 1.23x, and ours
already median six words, so there was nothing to raise.

Thresholds worth knowing, because silence usually means one of them: a channel
needs 5+ captured videos before its median is worth normalizing against, a
pattern needs 3+ videos, and a pattern on more than 80% of a channel's videos is
dropped as boilerplate. That last one matters — on the Tennis TV capture, 25 of
25 videos carried the same eighteen tags, each scoring exactly 1.00x, and they
filled the entire report until they were excluded.

### 8. Add `example_creator_h` to the agents' scraped accounts

It is in `APPROVED_SOURCE_ACCOUNTS` and `SOURCE_WATERMARK_CLEANUP_ACCOUNTS`, has
an active rights grant and now has a watermark template — but appears in neither
LaunchAgent's `--accounts` nor `--backup-accounts`, so it is never scraped.

**Gotcha:** do not fix this with `uninstall` + `install`. That regenerates the
plists from defaults and previously pointed both agents at dead handles. Use
`manage_launch_agent.py install` with explicit `--route`, `--discovery-mode` and
`--accounts`, then confirm with `plutil -extract ProgramArguments json -o - <plist>`.

**Impact: ~25% more source supply for a config change** — the other half of the
funnel problem instrumented in item 11 below.

### 9. Extract the tournament / event name

`visible_event_text` was `None` on every sampled run, so searches and metadata
both lose "wimbledon 2026"-style specificity. Costs discovery hit-rate and the
passive search floor (~6% of lifetime views).

### 10. Put a time budget on watermark detection

Measured 61-65s for one clip against one template. With four templates a single
candidate can cost ~2 minutes before rendering starts. Bound it so more
candidates can be evaluated per posting window.

### 11. Read the discovery funnel and relax the binding gate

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

### 12. Guard against the Mac sleeping

Everything runs on one machine via LaunchAgents; a sleep or reboot means silent
zero output. This already cost eleven days (25 July - 5 August). Add a power
assertion plus a daily heartbeat to Telegram.

Downgraded from the performance side: measurement no longer depends on being
awake at a particular hour (item 6), and the two windows this outage cost have
been recovered. What sleep still costs is *publishing* — a run that never starts
is a post that never happens, and that is the constraint on everything.

### 13. Replace the contaminated negative fixture

`scratchpad/wf/neg/N3_1.mp4` is byte-identical to a example_creator_i TikTok post — same
sha256, same size, same 25.541950s duration — and has been serving as clean
footage in the detection gate.

It did not disturb the calibrations that used it: the 0.346 solo-bar margin came
from `N2_4`, and the 26-pair gate only scored `N3_1` against `example_creator_b_0` and
`example_creator_c`, whose marks it genuinely does not carry. Replace it before
trusting the negative set again.

### 14. Decide the publishing cadence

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
