# Original creator-analysis format

The next format should reduce dependence on third-party match footage rather
than make reuse edits more aggressive. Build it as a separate route so the
existing rights and publishing gates stay unchanged.

## Proposed episode

- 60–90 seconds, vertical.
- One original presenter or licensed voice explains one current tennis idea.
- The opening states the claim in the first two seconds.
- Three short sections: context, evidence, conclusion.
- Visuals are operator-owned recordings, licensed stills/data, or original
  diagrams. Third-party match footage remains subject to the rights ledger.
- The final sentence gives one grounded takeaway, not an engagement-bait
  question.

## Delivery path

1. Add an `original_analysis` source type whose provenance record points to
   operator-owned script, voice, and visual assets.
2. Generate a fact-checked script and a shot list before rendering.
3. Render through a dedicated Remotion composition so highlight-specific
   watermark, crop, and source-window logic cannot leak into this route.
4. Keep the existing Telegram approval, metadata grounding, private-first
   publish, and performance-retention controls.
5. Run a ten-post private/unlisted canary, then compare settled retention and
   subscriber conversion against the highlight baseline only after Google has
   accepted derived-metric use.

## Implemented decisions

- operator-recorded voice only;
- operator-owned visuals or original diagrams only;
- 60–90 seconds, weekly;
- a separate series, never a fallback for a dry highlight route.

Create a JSON manifest with four ordered sections (`hook`, `context`,
`evidence`, `conclusion`), an operator voice file, SHA-256 checksums for every
asset, and at least one fact-check reference. Validate it before rendering:

```bash
.venv/bin/python prepare_original_analysis.py validate episode.json
.venv/bin/python prepare_original_analysis.py render episode.json \
  --output runs/original-analysis/episode.mp4
```

The manifest rejects remote assets, paths outside its directory, modified
assets, synthetic or third-party voices, non-original visual kinds, hooks over
two seconds, and durations outside 60–90 seconds. The dedicated Remotion
composition contains none of the highlight crop, replay, watermark-repair, or
source-audio logic. Rendering produces the review candidate plus an adjacent
`.provenance.json` sidecar containing the validated manifest. It does not
publish or silently enter the highlight route.

Run ten outputs through private/unlisted review before considering a scheduled
publisher. Performance comparison remains blocked until Google accepts derived
metric use.
