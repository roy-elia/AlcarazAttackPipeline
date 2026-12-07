import assert from "node:assert/strict";
import test from "node:test";

import {
  applySlowMo,
  BAND,
  beatGrid,
  coverCrop,
  flashOpacityAt,
  flashTimes,
  FLASH_FRAMES,
  nameTagOpacity,
  nameTagPlacement,
  outputDurationSec,
  OUTPUT_MAX_SEC,
  OUTPUT_MIN_SEC,
  planVoicedSegments,
  playerAt,
  PUNCH_FRAMES,
  PUNCH_PEAK,
  punchRect,
  punchScaleAt,
  selectPunchBeats,
  slowWindows,
  snapToBeat,
  sourceToOutputSec,
  sourceToScreen,
  TAG_BOTTOM_MARGIN,
  TAG_HEIGHT,
  type NameTag,
  type PlayerKeyframe,
} from "./voicedTiming.ts";

const near = (a: number, b: number, eps = 1e-6) =>
  assert.ok(Math.abs(a - b) < eps, `${a} != ${b}`);

/* beats */
test("120 BPM grid has a beat every 0.5 s and a strong beat every 2 s", () => {
  const beats = beatGrid(120, 4);
  assert.equal(beats.length, 9);
  near(beats[1].timeSec, 0.5);
  assert.deepEqual(
    beats.filter((b) => b.strength === 1).map((b) => b.timeSec),
    [0, 2, 4],
  );
});

test("snapping moves to the nearest beat only within 0.25 s", () => {
  const beats = beatGrid(120, 10);
  near(snapToBeat(3.8, beats), 4.0);
  near(snapToBeat(3.2, beats), 3.0);
  near(snapToBeat(3.25, beats), 3.0); // a tie stays on the first nearest beat
  near(snapToBeat(3.6, [{ timeSec: 3.0, strength: 1 }]), 3.6); // too far: unchanged
});

/* punch-ins */
test("punches use strong beats at least 2 s apart and skip slow windows", () => {
  const beats = beatGrid(240, 10); // strong every 1 s
  const punches = selectPunchBeats(beats, 2, [{ startSec: 4, endSec: 6.5 }]);
  for (let i = 1; i < punches.length; i++) assert.ok(punches[i] - punches[i - 1] >= 2 - 1e-9);
  assert.ok(!punches.some((t) => t >= 4 && t < 6.5));
});

test("punch pulse peaks at 1.08 and is back to 1 after 8 frames", () => {
  const fps = 30;
  let peak = 1;
  for (let f = 0; f < 12; f++) peak = Math.max(peak, punchScaleAt(2 + f / fps, [2], fps));
  near(peak, PUNCH_PEAK);
  assert.equal(punchScaleAt(2 + PUNCH_FRAMES / fps, [2], fps), 1);
  assert.equal(punchScaleAt(1.99, [2], fps), 1);
});

test("a punch never pushes the crop past the source edge", () => {
  const edge = coverCrop(1080, 1440, 1.15, 0, 1); // pinned to the bottom-left corner
  const r = punchRect(edge, PUNCH_PEAK, 1080, 1440);
  assert.ok(r.x >= 0 && r.y >= 0);
  assert.ok(r.x + r.w <= 1080 + 1e-9 && r.y + r.h <= 1440 + 1e-9);
  near(r.w, edge.w / PUNCH_PEAK);
});

/* slow motion */
test("slow-mo splits the clip once, in order, with no repeated footage", () => {
  const clips = applySlowMo(
    [{ startInSeconds: 0, endInSeconds: 35.5, playbackRate: 1 }],
    [{ startSec: 17.1, endSec: 18.6, rate: 0.5 }],
  );
  assert.deepEqual(
    clips.map((c) => [c.startInSeconds, c.endInSeconds, c.playbackRate]),
    [
      [0, 17.1, 1],
      [17.1, 18.6, 0.5],
      [18.6, 35.5, 1],
    ],
  );
  for (let i = 1; i < clips.length; i++) {
    assert.equal(clips[i].startInSeconds, clips[i - 1].endInSeconds);
  }
});

test("slow-mo duration maths: 1.5 s at 0.5x adds 1.5 s and stays within 20-45 s", () => {
  const clips = applySlowMo(
    [{ startInSeconds: 0, endInSeconds: 35.5, playbackRate: 1 }],
    [{ startSec: 17.1, endSec: 18.6, rate: 0.5 }],
  );
  const d = outputDurationSec(clips, 30);
  near(d, 37.0, 0.05);
  assert.ok(d >= OUTPUT_MIN_SEC && d <= OUTPUT_MAX_SEC);
});

test("slow-mo rate is floored at 0.5x and windows outside the clip are ignored", () => {
  const clips = applySlowMo(
    [{ startInSeconds: 0, endInSeconds: 10, playbackRate: 1 }],
    [
      { startSec: 2, endSec: 3, rate: 0.1 },
      { startSec: 20, endSec: 21, rate: 0.5 },
    ],
  );
  assert.equal(clips.length, 3);
  assert.equal(clips[1].playbackRate, 0.5);
});

test("source seconds map to output seconds across a slowed segment", () => {
  const segs = planVoicedSegments(
    applySlowMo(
      [{ startInSeconds: 0, endInSeconds: 10, playbackRate: 1 }],
      [{ startSec: 2, endSec: 4, rate: 0.5 }],
    ),
    30,
  );
  near(sourceToOutputSec(segs, 30, 1)!, 1);
  near(sourceToOutputSec(segs, 30, 3)!, 4);
  near(sourceToOutputSec(segs, 30, 5)!, 7);
  assert.equal(sourceToOutputSec(segs, 30, 11), null);
  assert.deepEqual(slowWindows(segs, 30), [{ startSec: 2, endSec: 6 }]);
});

/* flashes */
test("flashes land on boundaries and source cuts, snapped to beats", () => {
  const segs = planVoicedSegments(
    applySlowMo(
      [{ startInSeconds: 0, endInSeconds: 35.5, playbackRate: 1 }],
      [{ startSec: 17.1, endSec: 18.6, rate: 0.5 }],
    ),
    30,
  );
  const flashes = flashTimes(segs, 30, [33.233], beatGrid(120, 45));
  // Boundaries at 17.1 and 20.1 snap to 17.0 and 20.0; the cut at 34.733 snaps to 34.5.
  assert.deepEqual(flashes, [17, 20, 34.5]);
});

test("flash peaks at 0.5 and fades out over its frames", () => {
  const fps = 30;
  assert.equal(flashOpacityAt(5, [5], fps), 0.5);
  assert.equal(flashOpacityAt(5 + FLASH_FRAMES / fps, [5], fps), 0);
  assert.equal(flashOpacityAt(4.99, [5], fps), 0);
});

/* name tags */
const players: PlayerKeyframe[] = [
  { t: 0, near: { x: 0.5, y: 0.8 }, far: null },
  { t: 0.2, near: { x: 0.6, y: 0.8 }, far: { x: 0.3, y: 0.3 } },
  { t: 0.4, near: null, far: { x: 0.32, y: 0.3 } },
];

test("player position interpolates and hides when a neighbour is unsure", () => {
  near(playerAt(players, "near", 0.1)!.x, 0.55);
  assert.equal(playerAt(players, "near", 0.3), null);
  assert.equal(playerAt(players, "far", 0.1), null);
  near(playerAt(players, "far", 0.3)!.x, 0.31);
  assert.equal(playerAt(players, "near", 5), null);
  assert.equal(playerAt(undefined, "near", 0.1), null);
});

test("tag sits right of the player and flips left at the frame edge", () => {
  const right = nameTagPlacement({ x: 300, y: 900 }, 300)!;
  assert.ok(right.left > 300);
  const flipped = nameTagPlacement({ x: 1000, y: 900 }, 300)!;
  assert.ok(flipped.left + 300 < 1000);
});

test("tag never enters the captions band", () => {
  const low = nameTagPlacement({ x: 400, y: BAND.top + BAND.height + 50 }, 300)!;
  assert.ok(low.top + TAG_HEIGHT <= BAND.top + BAND.height - TAG_BOTTOM_MARGIN);
  const high = nameTagPlacement({ x: 400, y: BAND.top - 200 }, 300)!;
  assert.ok(high.top >= BAND.top);
});

test("tag is hidden when the player is unsure or off screen", () => {
  assert.equal(nameTagPlacement(null, 300), null);
  const rect = coverCrop(1080, 1440, 1.15, 0.5, 0.57);
  assert.equal(sourceToScreen({ x: 0.01, y: 0.5 }, rect, 1080, 1440), null);
  assert.ok(sourceToScreen({ x: 0.5, y: 0.6 }, rect, 1080, 1440));
});

test("tag fades in and out over its window", () => {
  const tag: NameTag = { name: "X", flag: "", side: "near", startSec: 1, durationSec: 2.5 };
  assert.equal(nameTagOpacity(tag, 0.9), 0);
  near(nameTagOpacity(tag, 1.125), 0.5);
  assert.equal(nameTagOpacity(tag, 2), 1);
  assert.equal(nameTagOpacity(tag, 3.5), 0);
});

test("no tag is drawn for a player the source already labels", () => {
  const tag: NameTag = {
    name: "X",
    flag: "",
    side: "near",
    startSec: 1,
    durationSec: 2.5,
    sourceAlreadyLabels: true,
  };
  for (const t of [1, 1.5, 2, 3]) assert.equal(nameTagOpacity(tag, t), 0);
});
