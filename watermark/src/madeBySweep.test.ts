import assert from "node:assert/strict";
import test from "node:test";

import {
  BAR_IN_END,
  HOLD_RIGHT_END,
  MADEBY_DURATION,
  SWEEP_END,
  TYPE_END,
  cursorAt,
} from "./madeBySweep.ts";

const N = 14; // "@ALCARAZATTACK"

const everyFrame = (): number[] =>
  Array.from({ length: MADEBY_DURATION + 1 }, (_, frame) => frame);

test("the cursor never leaves the word", () => {
  for (const frame of everyFrame()) {
    const cursor = cursorAt(frame, N);
    assert.ok(
      cursor >= 0 && cursor <= N,
      `frame ${frame} put the cursor at ${cursor}, outside [0, ${N}]`,
    );
  }
});

test("the cursor rests at the left before the first letter is typed", () => {
  for (let frame = 0; frame <= BAR_IN_END; frame++) {
    assert.equal(cursorAt(frame, N), 0);
  }
});

test("the cursor only advances while typing out", () => {
  for (let frame = BAR_IN_END; frame < TYPE_END; frame++) {
    assert.ok(
      cursorAt(frame + 1, N) >= cursorAt(frame, N),
      `the cursor went backwards between frames ${frame} and ${frame + 1}`,
    );
  }
});

test("typing out reaches the end of the word and parks there", () => {
  assert.equal(cursorAt(TYPE_END, N), N);
  assert.equal(cursorAt(HOLD_RIGHT_END, N), N);
});

test("the cursor only retreats while sweeping back", () => {
  for (let frame = HOLD_RIGHT_END; frame < SWEEP_END; frame++) {
    assert.ok(
      cursorAt(frame + 1, N) <= cursorAt(frame, N),
      `the cursor went forwards between frames ${frame} and ${frame + 1}`,
    );
  }
});

test("the sweep returns the cursor all the way home", () => {
  assert.equal(cursorAt(SWEEP_END, N), 0);
  assert.equal(cursorAt(MADEBY_DURATION, N), 0);
});
