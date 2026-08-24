# Open work

Ordered by impact on visible output. Written 2026-08-06, revised 2026-08-11 and
2026-08-13 after working the code items; what changed and why is recorded under
*Landed*.

The headline number to keep in view: **19 publish attempts have produced 7
visible posts.** Nine went up private (TikTok, see item 1) and three were
refused outright. Every visible post is YouTube; TikTok has produced nothing
since 24 July. Everything below is ordered by how much it moves that.

Two of those posts are new since the last revision, both via `tiktok_to_youtube`:
`example_creator_b_0` on 12 August and `example_creator_d` on 13 August. The route works. What it
now loses candidates to is the renderer, not discovery — item 10a, which was not
in this document before and is the largest measured loss in it.

## Blocked on the operator — nothing in the codebase can fix these

### 1. Submit the TikTok app for the Content Posting API audit

**This has got worse than the entry originally said, and it is now the only
thing standing between the pipeline and a TikTok post.** Publishing no longer
degrades to a private post — it is refused outright. Observed live on
2026-08-11 after a full approved cycle:

```
HTTPStatusError HTTP 403 Forbidden (unaudited_client_can_only_post_to_private_accounts)
```

Note what that error actually requires: the **account** must be private, not
the post. `TIKTOK_PRIVACY_LEVEL` is already `SELF_ONLY` and it did not help.
Nine July posts went up and were forced private, then 5 August failed twice and
11 August failed the same way, so the constraint tightened somewhere between
24 July and 5 August — either TikTok's enforcement or the account switching to
public.

Everything else on the route is healthy and verified the same day: a live
`creator_info` query returns `alcarazattack` with `PUBLIC_TO_EVERYONE` among its
privacy options, preflight passes, discovery finds candidates, the render
completes and the Telegram approval arrives. The 403 is the last step and the
only failing one.

Two ways out, and they are not equivalent:

- **Get the app audited** (<https://developers.tiktok.com/application/content-posting-api>),
  then set `TIKTOK_CLIENT_AUDITED=true` and
  `TIKTOK_PRIVACY_LEVEL=PUBLIC_TO_EVERYONE`. This is the one worth having.
- **Make the TikTok account private**, which satisfies the error literally and
  produces posts nobody can see. That is not a fix.

The scheduler's TikTok daily-post goal is gated behind the same flags
(`scheduler.py`, `_daily_goal_enabled`), so it cannot be switched on until then.

The route no longer burns a cycle to rediscover this. Preflight reads the last
refusal and stops before discovery, so nothing is rendered and no approval is
requested that cannot be honoured (see *Landed*). Setting
`TIKTOK_CLIENT_AUDITED=true` clears the block, and so does a later successful
post.

Until then, TikTok output is manual: the Telegram approval already carries the
finished MP4 and the caption, so a clip can be posted by hand.

**The draft route is the one automated way round the audit, and it is unbuilt.**
TikTok's Content Posting API has a second mode, `/v2/post/publish/inbox/video/init/`,
which uploads to the creator's TikTok **inbox** for them to publish in the app.
It is not audit-gated, because a human finishes the post — which is the concern
the audit exists to address. Note the destination carefully: TikTok stores the
file and sends an in-app notification, and the creator taps that notification to
open the editor. It never lands in Profile → Drafts, and calling it a "draft" in
anything the creator reads sends them to an empty screen. Two things stand in the way:

1. It needs the `video.upload` scope. The grant holds `user.info.basic` and
   `video.publish`; `services/tiktok_oauth.py` has never requested more:
   ```bash
   python authorize_tiktok.py --scopes user.info.basic video.publish video.upload
   ```
2. **A draft is not a publication.** The upload and polling are the same, but
   recording a draft as a success would put it in the publish ledger, the
   candidate queue and the 24/72-hour performance snapshots — corrupting the
   feedback loop with posts that may never go live. It needs its own outcome
   state across those three, which is the real work.

Do (1) first: it is two minutes, and it settles whether TikTok even allows the
endpoint for an unaudited client before (2) is worth building.

**Impact: this is the whole TikTok surface, and it is the only thing left
between the pipeline and a TikTok post.**

### 2. Move the Google OAuth consent screen from *Testing* to *In production*

Testing-mode refresh tokens expire every 7 days. When it lapses, all YouTube
publishing stops — and YouTube is currently the only channel producing visible
posts.

**This is no longer hypothetical. It has already fired at least once:** the
`tiktok_to_youtube` run at 2026-08-12T12:59Z ended at preflight with

```
Preflight failed: youtube OAuth refresh was rejected (HTTP 400)
```

It recovered by itself — the health row read `ready` again at 2026-08-13T20:06Z
and the route published that afternoon — so the cost was one cycle rather than
an outage. That is luck, not design: the 7-day clock is still running and the
next lapse is as likely to land on a run of cycles as on one.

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

### 4. Find `example_creator_h`'s live handle, or drop the account

This was filed as a config change — the account is in `APPROVED_SOURCE_ACCOUNTS`
and `SOURCE_WATERMARK_CLEANUP_ACCOUNTS`, has an active rights grant and a
watermark template, and appears in neither LaunchAgent's `--accounts`. Adding it
would have done nothing. The source registry has it as `unavailable`,
`profile_restricted` ("the profile cannot be inspected anonymously"), **81
consecutive failures and zero candidates ever**, last checked 2026-08-13. It was
53 failures on 2026-08-11, so the health worker is still retrying it every few
hours and it is still answering the same way.

Putting a handle that always fails into the plists is exactly the dead-handle
mistake the gotcha below warns about. On TikTok the creator moved from
`example_creator_a` to `example_creator_d` and from `example_creator_b` to `example_creator_b_0`; this account has
had no such correction. Either find the live handle or remove it from the
approved list, and only then add it.

Note that the drift is per platform — `example_creator_a` is dead on TikTok and is the
live *YouTube* channel, which is what item 6 is about.

**Gotcha, still true:** do not edit the agents with `uninstall` + `install`.
That regenerates the plists from defaults and previously pointed both agents at
dead handles. Use `manage_launch_agent.py install` with explicit `--route`,
`--discovery-mode`, `--accounts`, and `--no-sidecars` for the second route, then
confirm with `plutil -extract ProgramArguments json -o - <plist>`.

### 5. Reject another creator's finished edit

On 2026-08-12 a Kyrgios vs Čilić clip from Queen's reached the TikTok upload
page carrying a third party's burned-in captions — *"LOOKING INTO HIS BOX…"*,
*"ANOTHER MESSAGE TO HIS BOX"*, *"BRO'S PLANNING SOMETHING."* Two gates should
have stopped it and neither did:

- `REJECT_PREEDITED_SOURCE_FORMATS=true`, but `source_looks_preedited` reads
  title and description metadata, and the source was titled "Bro forgot he was
  in a real match 💀" — nothing about a compilation.
- Vision reported `large_obstructive_text: False` and
  `persistent_decorative_text: False`. The second pass,
  `_request_creator_text_confirmation`, exists to clear those flags when text is
  just broadcast furniture, and it cleared genuine creator captions.

The promising signal is that burned-in captions **OCR cleanly** — large, level,
high contrast — while broadcast noise OCRs as garbage, which is exactly what the
frame-by-frame dump showed. A deterministic check on the OCR text we already
extract could refuse to let the confirmation pass clear the flags.

Not built, deliberately: separating a creator caption from a sponsor board
needs calibration against more than the one contaminated example we have, and
an over-eager rule starves discovery. Collect a handful of known-bad and
known-good clips first.

### 6. ~~Capture a watermark template for `example_creator_a`~~ — measured, no mark to capture

The prediction here was reasonable and wrong. `example_creator_d` is in the cleanup
list, so the same creator's YouTube uploads "very likely carry the same
wordmark". They do not, and neither does `example_creator_d` itself.

Seventeen distinct clips across both accounts, checked with a detector validated
against a known mark AND against synthetic injected marks, found nothing. That
bounds the marked fraction at 15% of the catalogue at 95% confidence; a rate
like `@example_creator_b`'s is excluded at P = 2e-6. Ruling out 5% would need 49 clean
clips, which is not worth the runtime while every video passes a human gate.

What the same pass DID find is that four accounts previously cleared as unmarked
do carry marks, all transient and easy to miss:

| account | mark | note |
| --- | --- | --- |
| `@example_creator_b` | MADE BY example_creator_b | 2 of 4 clips, ~3s at t≈19-21s |
| `@example_creator_n` | TENNISPULSE | 4 of 4 |
| `@example_creator_k` | example_creator_k | 4 of 4 |
| `@example_creator_l` | ACETENNIS | 4 of 4 |
| `@example_creator_p` | Tennis$G | persistent, the only always-on mark found |

All five templates are installed and all five accounts are in
`SOURCE_WATERMARK_CLEANUP_ACCOUNTS`.

Three method notes, because each one cost a wrong answer first:

- These marks are semi-transparent, so the pixel under one is never frozen.
  Freeze-based and median-difference detectors miss them entirely while firing
  on slow motion. Persistent-edge lift works, because edges survive alpha
  blending.
- Validate a detector by **injecting** a synthetic mark, not only against a
  known one. A gate tuned to thin outlined text silently dropped bold text while
  the known-mark control still passed.
- A single-video check cannot establish "no watermark" on these accounts. One
  three-second mark past the 17s point is invisible to a clip that ends at 13s.

### 6a. The owned-post collector reads history now, and the Analytics API was off

The Analytics API had never been enabled for the Cloud project, so every
analytics column in every snapshot was null since the first run. 403 sat in the
optional-status set, which is right for one video and wrong for a project-wide
outage. `_snapshot_quality_score` weights retention and subscribers gained, so
both terms had always been zero and the learned instructions were ranking on
view count alone.

Windowed metrics now come from the Analytics **day series**, which is
historical, so a window opens once its days settle and never closes. Downtime
delays a measurement instead of destroying it. The eight windows on the five
published videos were backfilled, including two the July-August outage had
"permanently" lost. A project-wide 403 now raises and alerts.

Retention is measured for the first time. At n=4 it is a hint, not a finding,
but the plainest title - "Medvedev point" - leads on both retention and views.

### 6b. Curate the competitor roster, and mind the credit line

`competitor_worker.py` captures competing channels' titles, descriptions, real
keyword tags and view counts, and ranks patterns by **within-channel
outperformance** - a video against the median of its own channel, so channel
size cancels. `--audition` holds candidates to a production bar measured off
`example_creator_a` and `example_creator_b` rather than a hardcoded guess. `digest_worker.py`
turns all of it plus the publish ledger into one weekly Telegram report that
proposes and never applies.

Two open decisions:

- The roster is one broadcaster (Tennis TV) from a smoke test. It needs real
  peers before anything it says means much. Auditioned candidates all fail on
  frame rate - 60fps is the reference accounts' actual differentiator and no
  discovered peer matches it - but frame rate has little to do with whether a
  *title* works, so it should filter genre, not gate the roster.
- `YOUTUBE_CREDIT_LINE` defaults to a fixed `📸: @TennisTV @ATPTour` on every
  description. That was chosen deliberately, but the source roster is now eleven
  accounts, so a clip from `@example_creator_l` would carry a credit to a broadcaster
  with no connection to it. That is the same failure `f567ad2` fixed from the
  other direction. Either derive it from the source account or leave it empty.

### 7. Clear the three failed TikTok candidates

Two from 5 August and one from 11 August sit in `approved_candidates` as
`failed`, and their publish-ledger rows are `needs_reconciliation`. The ledger's
`UNIQUE (source_platform, source_key, destination_platform)` means those three
sources can never be attempted again while the rows stand.

Reconciliation needs you: the TikTok grant holds only `user.info.basic` and
`video.publish`, not `video.list`, so nothing here can ask TikTok whether the
posts exist. Check the account, then for each thread:

```bash
python retry_publish.py --thread-id <thread> --confirm-not-published
```

The 11 August one is `vfix6`, and its 403 came back before any upload, so
almost certainly nothing was created. Worth doing only once item 1 clears —
retrying now just reproduces the same 403.

### 8. Rebuild the negative fixture set

`scratchpad/wf/neg/N3_1.mp4` was byte-identical to a example_creator_i TikTok post and
served as clean footage in the detection gate. The clips are now gone from disk
and were never committed, so the set cannot be re-scored — it has to be
recaptured before the solo-bar margin is re-derived from it.

It did not disturb the calibration: the 0.346 margin came from `N2_4` against
example_creator_h, and `N3_1` was only ever scored against `example_creator_b_0` and
`example_creator_c`, whose marks it genuinely does not carry. The bar has not moved.
What was overstated — and is now corrected in `services/renderer.py` and
`tests/test_renderer_watermark.py` — was the claim that 0.346 held "against any
installed template" across eight clean negatives. It rests on seven.

### 9. Decide the publishing cadence

Configured for 1/day/platform. Measured: W28 one post, W29 nine (all TikTok, all
forced private), W30 zero — the sleep outage — W31 three YouTube, **W32 three
YouTube** (11, 12 and 13 August).

The recommendation is to change nothing, and it is now on two weeks of evidence
rather than one. Both healthy weeks landed three YouTube posts, inside the
optimizer skill's 3-5/week guidance, on the current setting. Cadence is not the
binding constraint; supply and uptime are. Lowering the target would make the
configuration describe the shortfall rather than fix it.

Note what the repeat tells you: two consecutive weeks at exactly three, against
a configured target of seven, is not noise. Roughly one cycle in four that
reaches the renderer is being lost there (item 10a), which is the same order as
the gap.

## Code work

### 10. Read the funnel and relax the binding gate

**The instrument is verified working and the ledger is now empty of junk. What
is left is waiting for barren runs — and as of 2026-08-13 none can arrive.**

Reasons are only written on a barren run (`exit 20`), and barren runs came
almost entirely from `youtube_to_tiktok`. Since the audit-refusal guard landed
in `services/preflight.py`, that route stops at preflight, never reaches
discovery, and records no reason. `tiktok_to_youtube` keeps finding candidates,
so it writes none either. **Zero barren runs since the recorder fix**, and the
reasons table is still empty as of 2026-08-13.

The funnel is therefore correct and idle, not broken. It starts filling again
when TikTok is unblocked (item 1), or whenever `tiktok_to_youtube` has a
genuinely barren cycle. Do not remove the guard to collect data — it exists to
stop rendering posts TikTok will refuse, which is the more expensive mistake.

**Correction to the paragraph above, which said the guard produces `exit 21`.**
It does, but so does everything else that fails: 21 is `EXIT_PIPELINE_ERROR`,
the fallback in `_terminal_exit_code` (`run_pipeline.py`) for any run that ends
`FAILED` without `SCOUT_NO_CANDIDATES_LOG` in its logs. It is not a preflight
code and cannot be read as one.

The ledger holds **nine** `exit 21` runs since 8 August, and six of them are
`tiktok_to_youtube`, which the TikTok guard cannot refuse. Reconstructed from
the per-thread audit, one code covers four unrelated conditions:

| cause | runs |
| --- | --- |
| render failed (item 10a) | 4 |
| TikTok unaudited preflight refusal — working as intended (item 1) | 2 |
| YouTube OAuth refresh rejected, HTTP 400 (item 2) | 1 |
| scout crashed with `RuntimeError`; preflight failed with an empty reason | 2 |

Three of those four are conditions somebody would want alerting on, and none of
them is distinguishable from the exit code, from the funnel row, or from the
scheduler's view. This is how a one-in-four render loss stayed invisible for
five days, and it is worth fixing before the next instrument is built: **a
generic error bucket is not a diagnosis, and the funnel inherits whatever the
exit code got wrong**, because `_record_discovery_funnel` derives
`found_candidate` from it.

Worth being precise about the limit this exposes: **the funnel instruments
discovery, and the binding constraint is downstream of discovery.** A full
reasons table would still not have shown item 10a. Do not expect this
instrument to answer "why is output low" — it answers "why did discovery come
back empty", which is a narrower question than the one being asked.

The entry that stood here said the instrument had been fixed and needed a day of
data. Both halves were right and the conclusion drawn from them was still wrong,
so it is worth recording what actually happened.

Reason codes had been substring-matched over the entire run log, so ordinary
progress lines registered as rejections and every barren run recorded the same
three codes. That was corrected on 2026-08-11. But reading the ledger afterwards
still showed the identical `view_floor` / `technical_quality` / `rights_excluded`
triple at one apiece, which looked like the fix had not taken.

It had. On 2026-08-12 the real `scout_node` was driven end to end with twelve
below-floor candidates and the ledger recorded `view_floor: 12`. Two things had
misled the reading:

- `runs/last_discovery_reasons.json` is **not** evidence about the funnel. Its
  filter keeps only lines containing `"ejected"` or `"no "`, so it drops every
  `Filtered N ...` line by construction and can never show them.
- The corrected recorder only reached the live tree at `13:02:38 UTC` on
  2026-08-12, and the newest reason row was `11:56:54 UTC`. Every row in the
  ledger predated the fix. Compare file mtimes against `observed_at` before
  concluding anything from this table.

All 32 pre-fix reason rows have been deleted (backup beside the ledger as
`discovery_funnel.sqlite.bak-prefix-rows-20260812`). The 24 `discovery_runs`
rows were kept, so barren-share history stays honest and those runs simply read
as reason-unknown.

What *was* broken, and is now fixed: three lines the filters actually write
matched no pattern and were discarded before any count — the negative-verdict
cache (now `previously_rejected`), the Telegram same-day rejection
(`reviewer_rejected`), and local media validation (folded into
`technical_quality`). The first is the one that matters. It runs on every repeat
cycle and can remove most of the pool, so while it went uncounted whichever
small live gate survived read as the binding one. It has its own code rather
than joining `already_used` because a pool suppressed by stale verdicts is a
supply problem and a pool cut by a threshold is a configuration problem.

An end-to-end guard now covers the chain from a real scout run to the ledger.
Both halves had been unit-tested and both passed while the live ledger filled
with ones, because nothing asserted that the scout's logs are what the recorder
is handed.

```bash
sqlite3 -column runs/.alcaraz-attack-pipeline-ledgers/discovery_funnel.sqlite "select reason_code, count(distinct run_id) runs, sum(candidate_count) candidates from discovery_run_reasons where observed_at >= datetime('now','-1 day') group by 1 order by candidates desc;"
```

Reasons are only written on a *barren* run, so this fills slowly and returns
nothing until one happens. Also in the operations snapshot as
`discovery.funnel_1d` / `funnel_7d`. `MIN_SOURCE_VIEW_COUNT=15000` remains the
likely candidate, and there is still no evidence for it — that was the whole
point. Tune it per route: it rejects all 12 of `example_creator_b_0`'s YouTube uploads and
costs nothing on `example_creator_a`. **Impact: the gap between ~0.3 and 1 post/day is
roughly 3x.**

### 10a. Renders are failing about one time in four

Found on 2026-08-13 while checking item 10's premises, and it is the largest
measured loss in this document that nothing was watching.

**4 of the 18 renders since 1 August failed outright** (13 of 62 all time). Each
failure is a candidate that had already passed preflight, discovery, the quality
gates, rights, vision and the strategist — the whole expensive part of a cycle —
and was thrown away at the last step. Since 8 August, three of the four are the
same error:

```
TimeoutError: source watermark timing analysis timed out
```

on 8, 11 and 13 August. The fourth is `TimeoutError: Remotion render timed out`
on 11 August.

The obvious explanation is wrong, so it is recorded here before someone spends a
day on it. Two of the three failing sources were HEVC and logged the re-encode,
which makes "HEVC decodes too slowly for the budget" the natural reading. It is
not true. Measured on this machine:

| | 24s of footage | mask pass |
| --- | --- | --- |
| 1080x1920 decode only | 0.5s | |
| 2160x3840 decode only | 1.7s | |
| 1080x1920 full pass | | 9.6s |
| 2160x3840 full pass | | 10.9s |

and over a full 72-second window, H.264 took 31.6s against HEVC's 31.6s.
**Decode is about 5% of the cost.** The per-pixel `geq` threshold dominates, and
it runs *after* the `scale` to 1080x1920, so neither the source codec nor its
resolution meaningfully changes the bill. `_WATERMARK_SCAN_REALTIME_FACTOR = 2.4`
is a good constant.

Which leaves contention as the only candidate. The window is capped at
`30s budget × 2.4 = 72s` of footage, costing ~31s on an idle machine against a
120s `SOURCE_ANALYSIS_TIMEOUT_SECONDS` — nearly 4x of headroom. Overrunning that
means the machine was busy, and it plainly is: two LaunchAgent routes, the
supervisor's workers, and ollama in the same logs failing with `timed out
waiting for llama-server to start`.

No constant survives that, which is why the fix is not a bigger number. On
overrun the scan now narrows to the window the edit actually draws from and
tries once more, failing the render only if that window cannot be scanned
either (see *Landed*). The guarantee is intact — footage outside that window
cannot reach the output — and the cost of a busy machine is a less thorough scan
of frames nobody will see, instead of a lost post.

**Impact: recovers the watermark-timeout half — 3 of the 4 August failures, so
about one render in six.** Not the 3x item 10 hopes for, and it should not be
sold as that. What makes it worth doing first is that the number is measured
rather than assumed, it needs no operator action, and it does not wait on data
that cannot arrive until item 1 clears.

Still open here, and deliberately not done:

- The `Remotion render timed out` half is unfixed in the committed tree. The
  uncommitted work in the main worktree raises `remotion_render_timeout_seconds`
  from 600 to 1200 alongside a move to 60 fps, which doubles the frame count;
  that is the right shape and it needs committing.
- Nothing alerts on a failed render. The funnel counts discovery, the ledger
  counts publishes, and a candidate that dies between them is recorded only in
  the per-thread audit. A render-failure count in the operations snapshot would
  have surfaced this on 8 August rather than 13 August.

## Landed since 2026-08-06

Working the list turned up three premises that were wrong, so the fixes are not
what the entries described. A fourth turned up on 2026-08-13.

- **A watermark scan that overruns no longer costs the whole post.**
  `_scan_source_watermark_regions` in `services/renderer.py` catches the timeout
  and retries against the approved window — the one `_source_scan_window`
  already falls back to for a source too long to scan whole — failing the render
  only when that window cannot be scanned either, because past that point the
  only thing left to give up is the guarantee that no other creator's mark
  reaches the output. The narrowing is recorded as a processing note, so a
  degraded scan is visible on the render rather than silent. Item 10a has the
  measurements behind it.

  What this does *not* do is make the scan faster, and it should not be read as
  making the machine's load acceptable. It converts a lost post into a scan that
  covers less of a source the viewer never sees. If the narrowed window starts
  timing out too, the answer is fewer things running at once, not another
  fallback.

- **A refused TikTok post no longer costs a cycle to rediscover.** Preflight
  reads the last terminal failure for the destination and refuses the route
  when it carries TikTok's `unaudited_client_can_only_post_to_private_accounts`.
  It reads the refusal rather than inferring one from `TIKTOK_CLIENT_AUDITED`,
  because the error asks for a private *account* and an unaudited client
  posting to one is evidently fine — presuming from the flag would take that
  setup dark. The block clears when the client is marked audited, or when a
  post succeeds. Config validation and the publisher still encode TikTok's
  older rule (`unaudited ⇒ SELF_ONLY`, `config.py` and `services/publisher.py`),
  which is now necessary but no longer sufficient; both are left alone because
  neither is wrong, only incomplete.

- **No TikTok post has been proposed since 5 August** — the `youtube_to_tiktok`
  route discovered, rejected everything and exited without ever reaching
  approval. Two guards decide the primary tier was blocked for a reason that
  forbids widening the search, and both were computed from the candidates left
  at the *end* of the chain rather than from what did the rejecting. "Excluded
  only by reuse-rights" counted the candidates that reached the rights filter —
  already past every quality gate — so whenever the last survivor happened to
  be unlicensed, the whole pool read as rights-only. "Held only by age" had the
  same shape. The live log: 12 below the view floor, 3 below the engagement
  floor, 6 past the age ceiling, 2 inside the min-age hold, and one Wimbledon
  clip without a grant. One rights rejection in 24, and the backup tier — which
  holds rights and yields 7 usable candidates when queried directly — was never
  tried, nor was the fallback search.

  The intent of both guards is unchanged and right: a rights rejection must
  never widen the search, and a scheduling hold is not exhaustion. Each now
  requires that the reason it names accounts for everything that went.

  **Verified end to end on 2026-08-11.** A full cycle on the fixed code:
  preflight passed, the scout selected a source from `example_creator_a` (engagement
  704917), local vision rejected one candidate and accepted another, the render
  completed, the optimizer produced TikTok metadata, the Telegram approval
  arrived and was approved, and the candidate reached the publish queue. Every
  stage the entries above were about now works. Only TikTok's own 403 stopped
  it — see item 1.
- **Half the primary tier of that route was fetching nothing** — both
  LaunchAgents name accounts in TikTok terms, and `example_creator_d` is a live
  TikTok handle that 404s on YouTube, where the channel is `example_creator_a`. The
  alias map in `run_pipeline.py` exists for exactly this and had no entry;
  `example_creator_a` is now in `APPROVED_SOURCE_ACCOUNTS` alongside the
  `youtube_shorts` grant it already held. Handle drift is per platform, so the
  mapping is YouTube-only and the plists still read in TikTok terms.

  Measured on the live route, primary tier: **12 fetched and 0 usable before,
  24 fetched and 11 through both the quality and rights gates after**, between
  500k and 4M views apiece.

  The other half is unchanged and is real evidence for item 10: every one of
  `example_creator_b_0`'s 12 YouTube uploads is below `MIN_SOURCE_VIEW_COUNT=15000`. That
  channel's YouTube presence is far smaller than its TikTok one, so the view
  floor genuinely binds there — but on `example_creator_a` it costs nothing, which is
  exactly why the floor should not be lowered globally on one route's evidence.

- **YouTube performance feedback loop** — was never broken. The store holds 6
  snapshots, not 2, and `{"collected": 0, "due": 0}` was the correct reading at
  the moment it was sampled: no window was open. The real defect was that a
  window closing unpolled was lost permanently, which cost 2 of 8 possible
  snapshots. Collection now stays open 48 hours past a window, and scoring is
  normalised by a snapshot's actual observed age so a late reading cannot
  outrank a punctual one on raw view growth.
- **Tournament / event name** — the OCR was working perfectly. Courts spell out
  the *title sponsor*, not the tournament: a real cached clip reads
  `"Western & Southern"` in four frames of four, and the event list held neither
  that sponsor nor Cincinnati. Events are now keyed on the branding actually
  visible on court, the calendar's stops are covered, and that clip resolves.
  There turned out to be **three** independently maintained lists of
  tournaments, all drifted: the grounding check could not recognise Toronto, so
  a correctly read tournament was dropped as ungrounded, and the same-moment
  search vocabulary had never heard of Cincinnati, so the tournament was
  discarded before reaching the one query that most needs it. All three now
  derive from one list, which lives in `services/tennis_calendar.py` because it
  depends on nothing and already owns tournament identity.
- **Tournament year in search** — carried with the event into the same-moment
  query, taken from the source's `published_at`, and only ever alongside a
  tournament, since a bare year narrows nothing. A courtside board reading
  `"Western & Southern"` now produces the search term `cincinnati 2026`.
  Broad fallback search already had its own calendar-driven tournament and year
  (`_effective_youtube_search_query`) and was never the gap.

  Worth recording that this was **not** a grounding problem, so nobody
  re-derives the dead end: the grounding check governs players, events and
  outcome terms only, so a bare year was never what got rejected. The missing
  tournament was.
- **Watermark detection time budget** — measured on a 32.4s 1080x1920 source:
  13.5s for the ffmpeg mask pass, which does not vary with template count, plus
  ~4.2s per template matched. The scan is now bounded by a wall-clock budget
  converted to seconds of footage, rather than by a 300-second duration cap that
  bought wildly different amounts of work depending on clip length.
- **Sleep guard** — confirmed as the root cause of both the funnel gap and the
  missing 72-hour snapshot: `pmset` shows the Mac slept unbroken from
  2026-08-09 23:48 to 2026-08-11 14:38, **39 hours**, on battery. A power
  assertion is now held for the supervisor's lifetime, tied to its pid. It
  cannot cover a closed lid or a machine on battery, so the gap is also
  reported: no alert can be sent from inside an outage, and the first cycle
  after a wake is the one moment it becomes reportable. A daily heartbeat covers
  the case where the machine never comes back.

## Parked branch

`claude/persistent-watermark` holds a working implementation of persistent
(always-on, low-contrast) watermark detection via a temporal-minimum signal.
Validated end to end — detects across a full clip, silent on every genuine
negative — but **not merged**: 10 tests are red, and one is a real design
conflict between `test_a_single_matching_frame_never_becomes_a_region` and the
solo-frame rule from `8c65276`. One has to give; which one is a judgement about
false-positive appetite, and it matters more now that a failed repair fails the
render. The branch commit message carries the full reasoning.
