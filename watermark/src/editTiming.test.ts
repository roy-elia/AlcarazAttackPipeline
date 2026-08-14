import assert from "node:assert/strict";
import test from "node:test";

import {
  channelMarkFrames,
  channelMarkTopOffset,
  planSegments,
  totalDurationInFrames,
} from "./editTiming.ts";
import type { AlcarazEditClip } from "./editTiming.ts";

const FPS = 60;

const clip = (
  startInSeconds: number,
  endInSeconds: number,
  playbackRate: number,
): AlcarazEditClip => ({
  startInSeconds,
  endInSeconds,
  overlayText: null,
  role: "primary",
  playbackRate,
});

/**
 * OffthreadVideo's trim window is measured in SOURCE frames, while a segment's
 * length is measured in OUTPUT frames. Playing `d` output frames at rate `r`
 * consumes `d * r` source frames, so the trim window must be that wide — no
 * wider, or the clip reads past its own end into whatever follows it in the
 * source, and no narrower, or it runs out of footage before the segment ends.
 */
const sourceWindow = (segment: {
  mediaTrimBeforeFrame: number;
  mediaTrimAfterFrame: number;
}) => segment.mediaTrimAfterFrame - segment.mediaTrimBeforeFrame;

test("consumes exactly the clip's source window at normal speed", () => {
  const [segment] = planSegments([clip(0, 2, 1)], FPS);

  assert.equal(segment.durationInFrames, 120);
  assert.equal(sourceWindow(segment), 120);
  assert.equal(segment.mediaTrimAfterFrame, 120);
});

test("consumes the whole source window when the clip is sped up", () => {
  const [segment] = planSegments([clip(0, 2, 2)], FPS);

  // 120 source frames played at 2x occupy 60 output frames.
  assert.equal(segment.durationInFrames, 60);
  assert.equal(sourceWindow(segment), 120);
  assert.equal(segment.mediaTrimAfterFrame, 120);
});

test("does not read past the clip end when the clip is slowed down", () => {
  const [segment] = planSegments([clip(0, 2, 0.5)], FPS);

  // 120 source frames played at 0.5x stretch to 240 output frames, but the
  // window read from the source is still only the clip's own 120 frames.
  assert.equal(segment.durationInFrames, 240);
  assert.equal(sourceWindow(segment), 120);
  assert.equal(segment.mediaTrimAfterFrame, 120);
});

test("never reads beyond the clip's own end frame at any rate", () => {
  for (const rate of [0.5, 0.75, 1, 1.5, 2]) {
    const [segment] = planSegments([clip(3, 7, rate)], FPS);
    const endFrame = Math.round(7 * FPS);

    assert.ok(
      segment.mediaTrimAfterFrame <= endFrame,
      `rate ${rate} reads to frame ${segment.mediaTrimAfterFrame}, past the clip end ${endFrame}`,
    );
    assert.equal(
      sourceWindow(segment),
      Math.round(segment.durationInFrames * rate),
      `rate ${rate} window does not match the frames the segment will consume`,
    );
  }
});

test("the channel mark shows for exactly five seconds", () => {
  assert.equal(channelMarkFrames(1950, FPS), 300);
  assert.equal(channelMarkFrames(300, FPS), 300);
});

test("the channel mark never outlives a shorter edit", () => {
  assert.equal(channelMarkFrames(120, FPS), 120);
  assert.equal(channelMarkFrames(1, FPS), 1);
});

test("the channel mark clears the letterbox bar", () => {
  // A 1080x1440 source inside 1080x1920 leaves a 240px bar; the mark must sit
  // below it, inside the picture, never on the black.
  assert.ok(channelMarkTopOffset(240) > 240);
  assert.equal(channelMarkTopOffset(240), 280);
  // No bar at all (a full-frame vertical source) still gets breathing room.
  assert.ok(channelMarkTopOffset(0) > 0);
});

test("summed segment durations equal the composition duration", () => {
  const segments = planSegments(
    [clip(0, 2, 1), clip(2, 3.5, 0.5), clip(10, 12.25, 2)],
    FPS,
  );

  assert.equal(
    totalDurationInFrames(segments),
    segments.reduce((sum, s) => sum + s.durationInFrames, 0),
  );
  assert.equal(totalDurationInFrames(segments), 120 + 180 + 68);
});
