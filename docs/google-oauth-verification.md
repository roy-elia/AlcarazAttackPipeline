# Google OAuth scope verification

Current as of 2026-09-12. The OAuth audience is in Production. Search Console
has auto-verified the exact public homepage URL-prefix using the deployed HTML
meta tag, and the three least-privilege scopes and their justification are saved
in Google Auth Platform. Google's automated branding retry still returns the
previous ownership finding. A manual appeal with the verified-property evidence
is staged in the combined verification form, but Google keeps `Confirm`
disabled until the required continuous demo-video URL is supplied. The existing
token is healthy; do not revoke or replace it merely to test the warning screen.

## Current console state

- Branding contains the app name, support email, homepage, privacy policy,
  terms, authorized domain and developer contact. The exact
  `https://roy-elia.github.io/alcaraz-attack-policies/` URL-prefix property is
  now registered to the signed-in operator and auto-verified by Search Console
  using the deployed HTML meta tag. Keep that tag deployed. Branding
  re-verification was retried after ownership succeeded, but the automated
  check returned the previous ownership finding. The manual appeal is staged as
  “The finding is incorrect” with the exact property, owner account and HTML-tag
  verification evidence. Do not treat it as submitted or approved until the
  required demo URL is added and Google accepts the combined submission. See
  Google's
  [ownership instructions](https://support.google.com/webmasters/answer/9008080).
- Data Access lists exactly the three default scopes below. The optional
  playlist scope is absent because playlist filing remains disabled. The saved
  justification describes one owner-controlled channel, digest-bound human
  approval, bounded analytics collection, 30-day raw-data retention, and the
  fail-closed derived-metric gate.
- Verification Center now correctly reports that sensitive-scope verification
  is required. Its combined preparation form is available, but submission is
  blocked by the required demo-video field.
- No continuous verification demo is stored in this repository yet. Record it
  with the configured desktop OAuth client, upload it as an unlisted YouTube
  video, add its URL to Data Access, and then confirm the staged appeal and
  scope-verification submission.

Do not mark either attestation complete from this checklist alone. Branding
re-verification, scope changes and the final submission are operator-visible
Google account changes.

## Exact scopes

Submit exactly the defaults in `services/youtube_oauth.py`:

| Scope | Why the pipeline needs it | Evidence to show |
| --- | --- | --- |
| `https://www.googleapis.com/auth/youtube.upload` | Upload the exact human-approved MP4 to the operator's channel. | Telegram approval, content digest, resumable upload, processing poll. |
| `https://www.googleapis.com/auth/youtube.readonly` | Confirm the authenticated channel before upload and read public statistics for pipeline-owned posts. | Expected-channel mismatch refusal and bounded `channels.list`/`videos.list` requests. |
| `https://www.googleapis.com/auth/yt-analytics.readonly` | Read 24-hour and 72-hour retention and subscriber metrics for pipeline-owned posts. | Performance worker query and local aggregate report. |
| `https://www.googleapis.com/auth/youtube.force-ssl` (optional) | Insert a successfully published Short into one configured channel playlist. It is requested only when `YOUTUBE_PLAYLIST_FILING_ENABLED=true`. | Opt-in configuration, playlist classification, configured playlist IDs, and the post-upload insert request. |

The broad `youtube` scope is no longer requested. Keep playlist filing disabled
unless its value justifies the additional `youtube.force-ssl` permission.

## Console submission

1. Verify ownership of the production domain used by the OAuth homepage,
   privacy-policy URL, and terms URL. All three must be public and linked from
   the homepage.
2. In Google Auth Platform, keep the app name, support email, developer contact,
   authorized domain, and exact scopes aligned with the deployed pages and this
   repository.
3. Provide a concise justification for each scope from the table above. State
   that the app operates one owner-controlled channel and does not sell, share,
   or advertise from Google user data.
4. Record one continuous demo: sign in, select the account, show the channel
   identity check, review the exact video in Telegram, approve it, upload it,
   show provider completion, then show the bounded performance report. If the
   optional playlist scope is included, also show playlist filing. Redact client
   secrets and tokens, but leave scope names, channel identity, and the
   approval-to-upload sequence visible.
5. Submit for verification. Set
   `YOUTUBE_OAUTH_SCOPE_VERIFICATION_COMPLETE=true` only after Google reports
   approval for the exact active scopes.
6. Run `authorize_youtube.py` only when a replacement token is actually needed.
   Then run `youtube_oauth_health_worker.py` and `operations.py status`.

## Evidence manifest

Attach or retain these items with the submission:

- OAuth client type and authorized loopback redirect URI.
- Commit hash used in the demo.
- Redacted authorization URL showing the exact scopes and PKCE parameters.
- Test output for `tests/test_youtube_oauth.py`, `tests/test_oauth_tokens.py`,
  `tests/test_publisher_local_upload.py`, and `tests/test_youtube_performance.py`.
- Public homepage, privacy-policy, and terms links.
- A redacted audit event sequence showing the render digest, explicit approval,
  channel recheck, upload, playlist filing, and terminal publication ID.
- A separate YouTube Data API compliance-audit submission for the Analytics and
  Reporting Additional Policy. Keep
  `YOUTUBE_DERIVED_METRICS_COMPLIANCE_ACCEPTED=false` until written acceptance;
  the product suppresses every derived metric while it is false.

Google's current verification overview and sensitive-scope requirements are:

- https://support.google.com/cloud/answer/13464321
- https://support.google.com/cloud/answer/13461325
- https://support.google.com/cloud/answer/7454865
