import assert from "node:assert/strict";
import test from "node:test";

import {
  CHANNEL_HANDLE,
  MADEBY_DURATION,
  SCRAMBLE_CHARS,
  letterAt,
} from "./madeByDecode.ts";
import type { RandomFn } from "./madeByDecode.ts";

/**
 * The sign-off tag is a channel watermark, so the one thing it must never do is
 * spell a handle that is not ours. Each slot scrambles before it locks, and the
 * slots around it have already locked - which is what made a stray letter read
 * as a misspelling of the channel rather than as decode noise. The tag used to
 * spend more frames showing a wrong handle than the right one.
 *
 * These tests pin the property that makes that impossible, for every draw the
 * generator can produce rather than only the one Remotion happens to make.
 */

const ALPHANUMERIC = /[A-Za-z0-9]/;

/** Every frame the tag can be on screen. */
const everyFrame = (): number[] =>
  Array.from({ length: MADEBY_DURATION + 1 }, (_, frame) => frame);

/**
 * Generators that between them reach every glyph in the alphabet, so the
 * property is proven across the whole scramble set and not one sample of it.
 */
const generators: {name: string; randomFn: RandomFn}[] = [
  { name: "lowest draw", randomFn: () => 0 },
  { name: "highest draw", randomFn: () => 0.999999 },
  { name: "midpoint draw", randomFn: () => 0.5 },
  {
    name: "sweeping draw",
    randomFn: (seed: string) => {
      let hash = 0;
      for (const ch of String(seed)) {
        hash = (hash * 31 + ch.charCodeAt(0)) % 9973;
      }
      return hash / 9973;
    },
  },
];

/** What the name line renders as, ignoring slots that are fully transparent. */
const renderedName = (frame: number, randomFn: RandomFn): string => {
  const letters = CHANNEL_HANDLE.split("");
  return letters
    .map((real, i) => {
      const state = letterAt(real, i, letters.length, frame, randomFn);
      return state.opacity > 0 ? state.ch : "";
    })
    .join("");
};

test("the scramble alphabet holds nothing a handle could be made of", () => {
  for (const glyph of SCRAMBLE_CHARS) {
    assert.equal(
      ALPHANUMERIC.test(glyph) || glyph === "@",
      false,
      `"${glyph}" can appear inside a handle and must not be a scramble glyph`,
    );
  }
});

test("no frame ever renders a handle that is not ours", () => {
  for (const { name, randomFn } of generators) {
    for (const frame of everyFrame()) {
      const shown = renderedName(frame, randomFn);
      const readsAsAHandle =
        shown.length > 0 &&
        shown.split("").every((ch) => ALPHANUMERIC.test(ch) || ch === "@");
      if (!readsAsAHandle) {
        continue;
      }
      assert.ok(
        CHANNEL_HANDLE.startsWith(shown),
        `${name}: frame ${frame} renders "${shown}", which reads as a handle but is not ${CHANNEL_HANDLE}`,
      );
    }
  }
});

test("a scrambled slot never shows a letter or a digit", () => {
  const letters = CHANNEL_HANDLE.split("");
  for (const { name, randomFn } of generators) {
    for (const frame of everyFrame()) {
      letters.forEach((real, i) => {
        const state = letterAt(real, i, letters.length, frame, randomFn);
        if (state.ch === real || state.opacity === 0) {
          return;
        }
        assert.equal(
          ALPHANUMERIC.test(state.ch),
          false,
          `${name}: frame ${frame} slot ${i} shows "${state.ch}" where "${real}" belongs`,
        );
      });
    }
  }
});

test("the handle still resolves in full and holds", () => {
  const held = everyFrame().filter(
    (frame) => renderedName(frame, generators[0].randomFn) === CHANNEL_HANDLE,
  );
  assert.ok(
    held.length > 60,
    `the correct handle should hold for most of the tag, held ${held.length} frames`,
  );
});

test("the decode still scrambles, so the effect is preserved", () => {
  const letters = CHANNEL_HANDLE.split("");
  const scrambled = everyFrame().filter((frame) =>
    letters.some((real, i) => {
      const state = letterAt(real, i, letters.length, frame, generators[0].randomFn);
      return state.opacity > 0 && state.ch !== real;
    }),
  );
  assert.ok(
    scrambled.length > 20,
    `the decode should still be visible, scrambled on ${scrambled.length} frames`,
  );
});
