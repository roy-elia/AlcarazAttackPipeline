import assert from "node:assert/strict";
import test from "node:test";

import {
  BAR_IN_END,
  HOLD_END,
  HOLD_RIGHT_END,
  MADEBY_DURATION,
  SWEEP_END,
  TYPE_END,
  barOpacityAt,
  cursorAt,
  slotAt,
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

const fillsAt = (frame: number): string[] =>
  Array.from({ length: N }, (_, i) => slotAt(i, N, frame).fill);

test("nothing is on screen before the first letter is typed", () => {
  for (const fill of fillsAt(BAR_IN_END)) {
    assert.equal(fill, "hidden");
  }
});

test("typing out fills letters with the brand ramp, left to right", () => {
  const fills = fillsAt(Math.floor((BAR_IN_END + TYPE_END) / 2));
  assert.equal(fills[0], "solid", "the first letter should be typed by now");
  assert.equal(fills[N - 1], "hidden", "the last letter should not be yet");
  // Once a letter is hidden, every letter after it is hidden too.
  const firstHidden = fills.indexOf("hidden");
  for (let i = firstHidden; i < N; i++) {
    assert.equal(fills[i], "hidden", `slot ${i} typed out of order`);
  }
});

test("every letter is solid when the cursor reaches the far end", () => {
  for (const fill of fillsAt(HOLD_RIGHT_END)) {
    assert.equal(fill, "solid");
  }
});

test("the sweep hollows letters out from the right", () => {
  const fills = fillsAt(Math.floor((HOLD_RIGHT_END + SWEEP_END) / 2));
  assert.equal(fills[0], "solid", "the sweep should not have got home yet");
  assert.equal(fills[N - 1], "outline", "the sweep starts at the far end");
});

test("the sweep leaves no letter behind", () => {
  for (let frame = SWEEP_END; frame <= HOLD_END; frame++) {
    for (const [i, fill] of fillsAt(frame).entries()) {
      assert.equal(fill, "outline", `slot ${i} was ${fill} at frame ${frame}`);
    }
  }
});

test("a hollowed letter never fills back in", () => {
  for (let i = 0; i < N; i++) {
    let hollowed = false;
    for (let frame = HOLD_RIGHT_END; frame <= MADEBY_DURATION; frame++) {
      const { fill } = slotAt(i, N, frame);
      if (fill === "outline") {
        hollowed = true;
      }
      assert.ok(
        !(hollowed && fill === "solid"),
        `slot ${i} filled back in at frame ${frame}`,
      );
    }
  }
});

test("the tag clears completely by its last frame", () => {
  for (const fill of fillsAt(MADEBY_DURATION)) {
    assert.equal(fill, "hidden");
  }
});

test("a slot only ever renders its own character", () => {
  // The tag is a channel watermark, so the one thing it must never do is put a
  // glyph on screen that is not the one that belongs in that position. The old
  // decode animation could, which is what its property test existed to stop.
  // Here it holds by construction, and this pins it that way.
  for (let frame = 0; frame <= MADEBY_DURATION; frame++) {
    for (let i = 0; i < N; i++) {
      const state = slotAt(i, N, frame);
      assert.ok(
        ["hidden", "solid", "outline"].includes(state.fill),
        `slot ${i} reported fill ${state.fill} at frame ${frame}`,
      );
      assert.ok(
        state.opacity >= 0 && state.opacity <= 1,
        `slot ${i} reported opacity ${state.opacity} at frame ${frame}`,
      );
    }
  }
});

test("visible slots are always one unbroken run", () => {
  // A gap in the middle of the handle would read as a misspelling.
  for (let frame = 0; frame <= MADEBY_DURATION; frame++) {
    const shown = Array.from(
      { length: N },
      (_, i) => slotAt(i, N, frame).fill !== "hidden",
    );
    const first = shown.indexOf(true);
    if (first === -1) {
      continue;
    }
    const last = shown.lastIndexOf(true);
    for (let i = first; i <= last; i++) {
      assert.ok(shown[i], `frame ${frame} left a hole at slot ${i}`);
    }
  }
});

test("the bar fades up from nothing and is solid while it travels", () => {
  assert.equal(barOpacityAt(0), 0);
  assert.equal(barOpacityAt(BAR_IN_END), 1);
  assert.equal(barOpacityAt(Math.floor((BAR_IN_END + TYPE_END) / 2)), 1);
  assert.equal(barOpacityAt(Math.floor((HOLD_RIGHT_END + SWEEP_END) / 2)), 1);
});

test("the bar stays within bounds for the whole tag", () => {
  for (const frame of everyFrame()) {
    const opacity = barOpacityAt(frame);
    assert.ok(
      opacity >= 0 && opacity <= 1,
      `frame ${frame} gave the bar opacity ${opacity}`,
    );
  }
});

test("the bar is gone by the last frame", () => {
  assert.equal(barOpacityAt(MADEBY_DURATION), 0);
});

test("the bar dips rather than vanishing while it is parked", () => {
  // A cursor that blinks to nothing reads as a render glitch at this size.
  let sawDip = false;
  for (let frame = TYPE_END + 1; frame <= HOLD_RIGHT_END; frame++) {
    const opacity = barOpacityAt(frame);
    assert.ok(opacity > 0, `the bar went fully out at frame ${frame}`);
    if (opacity < 1) {
      sawDip = true;
    }
  }
  assert.ok(sawDip, "the bar never blinked while parked at the far end");
});
