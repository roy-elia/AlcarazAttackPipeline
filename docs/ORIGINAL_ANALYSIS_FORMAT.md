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

## Decisions required before implementation

- presenter: operator on camera, licensed synthetic presenter, or voice-only;
- voice and likeness rights, including the exact approved provider terms;
- reusable visual kit and evidence for every non-original asset;
- target duration and publishing cadence;
- whether this is a new channel series or a replacement for one highlight slot.

Until those are chosen, implementation would invent brand and rights decisions.
The current pipeline should continue treating this as a separate future route,
not as a fallback that silently publishes when licensed sources run dry.
