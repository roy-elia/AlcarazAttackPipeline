# YouTube Analytics and Reporting compliance audit

Submit this only through Google's official YouTube API Services audit process.
The operator must confirm every account, legal, and contact field; repository
automation must not submit it.

Official form:
https://support.google.com/youtube/contact/yt_api_form?hl=en

Before starting the form, the operator must supply the request type (additional
quota or a requested re-audit), full legal name, legal/contact address, business
classification, expected API volume, and the required public-page and product
screenshots. The form also requires the operator to personally acknowledge the
additional derived-metric and data-storage terms. Do not infer those fields from
repository data or unrelated account records.

## Product statement

Alcaraz Attack Pipeline is a single-operator local publishing tool for one
owner-controlled channel. It stores bounded raw performance observations for
videos published by the tool. It does not sell Google user data, serve ads from
that data, expose a public analytics product, or combine user data across
unrelated accounts.

The application can independently calculate subscriber conversion, relative
lift, weighted retention, composite quality scores, source-account tie-breakers,
and creative-experiment winners. All of those outputs are fail-closed behind
`YOUTUBE_DERIVED_METRICS_COMPLIANCE_ACCEPTED=false`. Before written acceptance,
the product retains raw API-provided counts only for the default 30-day window
and displays no derived result or derived optimization guidance. After
acceptance, each derived output is labelled “Independently calculated; not
supplied by YouTube” and retained for no more than 36 months, subject to
recurring authorization and video-existence checks.

## Evidence to attach

- The commit used for the audit demo and a clean targeted test receipt.
- The public homepage, Privacy Policy, and Terms of Service.
- A redacted OAuth authorization URL containing only the three default scopes.
- A continuous demo of account authorization, channel identity confirmation,
  Telegram review, digest-bound approval, private upload, processing completion,
  raw performance collection, and the blocked derived-metric views.
- A second local-only demo setting the compliance attestation true to show the
  independent-calculation label. Do not deploy that setting before acceptance.
- `youtube_data_lifecycle.py audit` and a dry-run `reconcile` receipt showing the
  30-day retention window, authorization check, and video-existence check.
- Tests covering `youtube_performance`, `creative_experiments`,
  `source_scorecard`, `youtube_data_lifecycle`, OAuth, and publisher payloads.

## Acceptance and deployment

Archive Google's written acceptance with the audit evidence. Then set
`YOUTUBE_DERIVED_METRICS_COMPLIANCE_ACCEPTED=true`, restart the performance and
pipeline LaunchAgents, run `operations.py status`, and verify that every derived
view carries the independent-calculation label. If acceptance is withdrawn or
the product changes beyond the submitted use, set the flag false immediately;
raw collection can continue while every derived output becomes unavailable.
