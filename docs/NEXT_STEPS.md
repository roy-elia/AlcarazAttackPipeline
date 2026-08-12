# Open work

Ordered by impact on visible output. Written 2026-08-06, revised 2026-08-11
after working the code items; what changed and why is recorded under *Landed*.

The headline number to keep in view: **17 publish attempts have produced 5
visible posts.** Nine went up private (TikTok, see item 1) and three were
refused outright. Every visible post is YouTube; TikTok has produced nothing
since 24 July. Everything below is ordered by how much it moves that.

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
which uploads to the creator's drafts for them to publish in the app. It is not
audit-gated, because a human finishes the post — which is the concern the audit
exists to address. Two things stand in the way:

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
`profile_restricted` ("the profile cannot be inspected anonymously"), **53
consecutive failures and zero candidates ever**, last checked 2026-08-11.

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

### 6. Capture a watermark template for `example_creator_a`

The account is now scraped and licensed (see *Landed*), but it is not in
`SOURCE_WATERMARK_CLEANUP_ACCOUNTS` and has no stored mark. Its TikTok
counterpart `example_creator_d` **is** in that list, so the same creator's uploads
very likely carry the same wordmark.

The creator's own branding is only tolerated for the official channels in
`YOUTUBE_CLEAN_REPLACEMENT_ALLOWED_ACCOUNTS`, so if these clips do carry it,
vision will read it as a foreign watermark and reject them. Without a template
there is nothing to repair with, and adding the account to the cleanup list
before capturing one would leave a repair that cannot succeed.

So the order matters:

1. Watch whether `example_creator_a` candidates start getting rejected for a creator
   mark. If they do not, nothing here is needed.
2. If they do, capture the mark against a real clip and only then add the
   account to `SOURCE_WATERMARK_CLEANUP_ACCOUNTS`:
   ```bash
   python manage_watermark_templates.py capture --account example_creator_a --video <clip.mp4> --timestamp <seconds> --box X:Y:W:H
   ```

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
forced private), W30 zero — the sleep outage — W31 three YouTube, W32 zero so
far.

The recommendation is to change nothing. The one healthy week already landed
three YouTube posts, which is inside the optimizer skill's 3-5/week guidance, on
the current setting. Cadence is not the binding constraint; supply and uptime
are. Lowering the target would make the configuration describe the shortfall
rather than fix it. Worth revisiting once item 10 has real data.

## Code work

### 10. Read the funnel and relax the binding gate

**The instrument is verified working and the ledger is now empty of junk. What
is left is waiting for barren runs.**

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

## Landed since 2026-08-06

Working the list turned up three premises that were wrong, so the fixes are not
what the entries described.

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
