/**
 * Decode-animation state for the AlcarazMadeBy sign-off tag.
 *
 * Kept free of React and Remotion imports, like editTiming.ts, so the rule that
 * decides what each slot shows can be exercised directly. The source of
 * randomness is injected rather than imported for the same reason.
 */

/** The channel handle this tag signs off with. */
export const CHANNEL_HANDLE = "@ALCARAZATTACK";

export const MADEBY_DURATION = 195;

/* --------------------------------------------------------------- timeline */
export const TYPE_START = 10;
export const TYPE_STEP = 2.6;
export const SCRAMBLE_IN = 11;
export const ERASE_START = 132;
export const ERASE_STEP = 2.2;
export const SCRAMBLE_OUT = 8;

/**
 * Glyphs a slot may show before it locks.
 *
 * Symbols only, deliberately: this tag is a channel watermark, and a slot that
 * scrambled through the alphabet would spell a real-looking but wrong handle.
 * The surrounding slots lock first, so a single stray letter reads as a
 * misspelling of the channel rather than as decode noise - the tag used to
 * spend more of its life showing a wrong handle than the right one. Symbols
 * cannot be misread as part of a handle, so the effect survives and the
 * misspelling cannot happen.
 */
export const SCRAMBLE_CHARS = "#%&*<>/+=~^:;!?|".split("");

export type LetterState = {
  ch: string;
  opacity: number;
  bright: number;
};

/** Deterministic unit-interval source, seeded by string (Remotion's random). */
export type RandomFn = (seed: string) => number;

/** Clamped linear map; the decode never eases, so this is interpolate's rule. */
const clampMap = (
  input: number,
  [inFrom, inTo]: readonly [number, number],
  [outFrom, outTo]: readonly [number, number],
): number => {
  if (inTo === inFrom) {
    return outTo;
  }
  const t = Math.min(1, Math.max(0, (input - inFrom) / (inTo - inFrom)));
  return outFrom + (outTo - outFrom) * t;
};

const scrambleGlyph = (seed: string, randomFn: RandomFn): string => {
  const index = Math.floor(randomFn(seed) * SCRAMBLE_CHARS.length);
  return SCRAMBLE_CHARS[Math.min(SCRAMBLE_CHARS.length - 1, Math.max(0, index))];
};

/** Resolve what a single slot shows at the current frame. */
export const letterAt = (
  realChar: string,
  i: number,
  n: number,
  frame: number,
  randomFn: RandomFn,
): LetterState => {
  const inRev = TYPE_START + i * TYPE_STEP;
  const inLock = inRev + SCRAMBLE_IN;
  // erase right→left: the last letter (highest i) goes first
  const outRev = ERASE_START + (n - 1 - i) * ERASE_STEP;
  const outGone = outRev + SCRAMBLE_OUT;

  // not yet typed
  if (frame < inRev) {
    return { ch: realChar, opacity: 0, bright: 1 };
  }

  // decoding in
  if (frame < inLock) {
    const bucket = Math.floor(frame / 2);
    return {
      ch: scrambleGlyph(`in-${i}-${bucket}`, randomFn),
      opacity: clampMap(frame, [inRev, inRev + 3], [0, 1]),
      bright: 1,
    };
  }

  // locked & holding
  if (frame < outRev) {
    // small brightness pop right as it locks
    return {
      ch: realChar,
      opacity: 1,
      bright: clampMap(frame, [inLock, inLock + 5], [1.9, 1]),
    };
  }

  // scrambling out
  if (frame < outGone) {
    const bucket = Math.floor(frame / 2);
    return {
      ch: scrambleGlyph(`out-${i}-${bucket}`, randomFn),
      opacity: clampMap(frame, [outGone - 4, outGone], [1, 0]),
      bright: 1.3,
    };
  }

  // erased
  return { ch: realChar, opacity: 0, bright: 1 };
};
