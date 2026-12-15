import assert from "node:assert/strict";
import test from "node:test";

import {
  flashTimes,
  OUTPUT_MAX_SEC,
  planEdit,
  planVoicedSegments,
  sourceToOutputSec,
  beatGrid,
} from "./voicedTiming.ts";

const near = (a: number, b: number, eps = 0.05) =>
  assert.ok(Math.abs(a - b) < eps, `${a} != ${b}`);

const sample = [{ startInSeconds: 0, endInSeconds: 35.5, playbackRate: 1 }];
const slow = [{ startSec: 17.1, endSec: 18.6, rate: 0.5 }];
const replay = { sourceStartSec: 17.1, sourceEndSec: 18.6, rate: 0.5 };

test("replay goes in once, before the closing shot", () => {
  const plan = planEdit(sample, slow, replay, [0.667, 33.233], 30);
  assert.equal(plan.problem, null);
  assert.equal(plan.replayIncluded, true);
  const replays = plan.clips.filter((c) => c.replay);
  assert.equal(replays.length, 1);
  const i = plan.clips.findIndex((c) => c.replay);
  near(plan.clips[i - 1].endInSeconds, 33.233, 1e-9);
  near(plan.clips[i + 1].startInSeconds, 33.233, 1e-9);
  near(plan.clips[plan.clips.length - 1].endInSeconds, 35.5, 1e-9);
  near(plan.totalSec, 40.0);
  near(plan.primarySec, 37.0);
});

test("without a closing cut the replay goes at the end", () => {
  const plan = planEdit(sample, [], replay, [], 30);
  assert.equal(plan.clips[plan.clips.length - 1].replay, true);
});

test("null replay leaves the edit unchanged", () => {
  const plan = planEdit(sample, slow, null, [33.233], 30);
  assert.equal(plan.replayIncluded, false);
  assert.ok(plan.clips.every((c) => !c.replay));
});

test("a replay never makes a too-short edit pass", () => {
  const short = [{ startInSeconds: 0, endInSeconds: 18, playbackRate: 1 }];
  const plan = planEdit(short, [], { sourceStartSec: 5, sourceEndSec: 7, rate: 0.5 }, [], 30);
  assert.ok(plan.totalSec >= 20); // the replay would lift it over 20 s...
  assert.ok(plan.problem?.includes("first-time footage")); // ...but it is still rejected
});

test("a replay that would pass 45 s is dropped", () => {
  const long = [{ startInSeconds: 0, endInSeconds: 43, playbackRate: 1 }];
  const plan = planEdit(long, [], { sourceStartSec: 10, sourceEndSec: 12, rate: 0.5 }, [], 30);
  assert.equal(plan.replayIncluded, false);
  assert.equal(plan.problem, null);
  assert.ok(plan.totalSec <= OUTPUT_MAX_SEC);
});

test("an over-long edit is rejected even without a replay", () => {
  const plan = planEdit([{ startInSeconds: 0, endInSeconds: 50, playbackRate: 1 }], [], null, [], 30);
  assert.ok(plan.problem?.includes("over 45"));
});

test("a replay outside the clips is ignored", () => {
  const plan = planEdit(sample, [], { sourceStartSec: 40, sourceEndSec: 41, rate: 0.5 }, [], 30);
  assert.equal(plan.replayIncluded, false);
});

test("replay plays slowed and flashes mark its edges", () => {
  const plan = planEdit(sample, slow, replay, [0.667, 33.233], 30);
  const segs = planVoicedSegments(plan.clips, 30);
  const r = segs.find((s) => s.role === "replay")!;
  assert.equal(r.playbackRate, 0.5);
  assert.equal(segs.filter((s) => s.role === "replay").length, 1);
  // Source cuts map to the first showing, not the replay.
  near(sourceToOutputSec(segs, 30, 17.5)!, 17.9);
  const flashes = flashTimes(segs, 30, [0.667, 33.233], beatGrid(120, 45));
  // Into the replay at ~34.73 snaps to 34.5; out of it at ~37.73 snaps to 37.5.
  assert.ok(flashes.includes(34.5) && flashes.includes(37.5));
});
