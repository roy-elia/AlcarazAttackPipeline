---
owner: roy-elia
status: active
last_updated: 2026-11-24
source_of_truth: local
tags: [decision, rendering]
---
# Decision: keep the black letterbox bars

- Date: 2026-08-16
- Decided by: roy-elia (owner)
- Status: active

## Context

The composition contain-fits every source into 1080×1920 with uniform scaling
and no zoom (`README.md`, `docs/pipeline-reference.md`). A 3:4 source therefore
carries about 25 % black bars, and a 4:3 landscape source about 58 %.

## Options considered

- Keep plain black bars.
- A blurred backdrop of the same footage behind the picture.
- Branded bars.
- Crop to fill the frame.

## Decision

Keep the black bars. Do not re-propose the alternatives unprompted.

## Evidence

| Claim | Source | Provenance |
|---|---|---|
| The owner was offered the three alternatives and chose to keep the bars | Claude auto-memory note, promoted 2026-11-24 | verbal |
| Rendering uses uniform contain scaling, clean letterboxing and no zoom | `README.md` | documented |
| 3:4 and 4:5 sources are allowed only via contain/letterbox, never zoom-crop | `docs/pipeline-reference.md` | documented |

## What would reopen this decision

The owner asking for it, for example if measured retention shows the bars cost
viewers.

## Consequences

- The render path keeps contain-fit; crop-to-fill stays out of the composition.
- Source framing that removes a watermark by cropping a strip of the frame is a
  separate mechanism and is not affected (`docs/field-notes.md`, Watermarks:
  removal).
