/**
 * Timeline for the AlcarazMadeBy sign-off tag.
 *
 * Kept free of React and Remotion imports, like editTiming.ts, so the rule
 * that decides where the bar is and what each letter looks like can be
 * exercised directly.
 *
 * One cursor drives the whole animation. It runs out to the end of the handle
 * typing letters in, then runs back to the start hollowing them out, and every
 * other piece of state is read off its position rather than tracked alongside
 * it — so the bar and the letters cannot disagree about how far the sweep got.
 */

/** The channel handle this tag signs off with. */
export const CHANNEL_HANDLE = "@ALCARAZATTACK";

/**
 * Authored length, in frames of the 30fps timeline it is written against.
 *
 * This is also the length of the window AlcarazEdit gives it, which makes
 * channelMarkFrameScale exactly 1.0. The previous tag was authored at 195 and
 * shown in 120, so it always ran 1.6x fast and was never seen at its own pace.
 */
export const MADEBY_DURATION = 120;

/* --------------------------------------------------------------- timeline */
/** The bar has finished fading in, alone, and typing can start. */
export const BAR_IN_END = 8;
/** The last letter is on screen and the cursor has cleared it. */
export const TYPE_END = 47;
/** The cursor stops resting at the far end and starts back. */
export const HOLD_RIGHT_END = 57;
/** The cursor is home and every letter has been hollowed out. */
export const SWEEP_END = 94;
/** The lockup stops holding and starts clearing. */
export const HOLD_END = 107;

/** Clamped linear map; nothing here eases, so this is interpolate's rule. */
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

/**
 * Where the bar is, in slot units: 0 is before every letter, n is past the
 * last one.
 */
export const cursorAt = (frame: number, n: number): number => {
  if (frame <= BAR_IN_END) {
    return 0;
  }
  if (frame <= TYPE_END) {
    return clampMap(frame, [BAR_IN_END, TYPE_END], [0, n]);
  }
  if (frame <= HOLD_RIGHT_END) {
    return n;
  }
  if (frame <= SWEEP_END) {
    return clampMap(frame, [HOLD_RIGHT_END, SWEEP_END], [n, 0]);
  }
  return 0;
};

/**
 * What a slot looks like.
 *
 * `solid` is the brand ramp, `outline` is the hollowed-out white the tag
 * settles into. The bar's outward trip fills; its return trip hollows.
 */
export type SlotFill = "hidden" | "solid" | "outline";

export type SlotState = {
  fill: SlotFill;
  opacity: number;
};

/** Resolve what a single slot shows at the current frame. */
export const slotAt = (i: number, n: number, frame: number): SlotState => {
  // Clearing: slots go out left to right, collapsing toward the far edge.
  if (frame > HOLD_END) {
    const cleared = clampMap(frame, [HOLD_END, MADEBY_DURATION], [0, n]);
    if (cleared >= i + 1) {
      return { fill: "hidden", opacity: 0 };
    }
    return { fill: "outline", opacity: clampMap(cleared, [i, i + 1], [1, 0]) };
  }

  const cursor = cursorAt(frame, n);

  // Sweeping back and holding: a slot hollows once the cursor has passed it
  // on the way home, and there is no path back to solid from here.
  if (frame > HOLD_RIGHT_END) {
    return cursor <= i
      ? { fill: "outline", opacity: 1 }
      : { fill: "solid", opacity: 1 };
  }

  // Typing out: a slot appears once the cursor has cleared its right edge.
  if (cursor <= i) {
    return { fill: "hidden", opacity: 0 };
  }
  return { fill: "solid", opacity: clampMap(cursor, [i, i + 1], [0, 1]) };
};

/** Frames per blink phase while the bar is parked. */
const BLINK_PERIOD = 7;
/** How far the bar dims on the off beat — a dip, not a disappearance. */
const BLINK_LOW = 0.25;

const blink = (frame: number): number =>
  Math.floor(frame / BLINK_PERIOD) % 2 === 0 ? 1 : BLINK_LOW;

/**
 * The bar: fades up alone, holds solid whenever it is moving, blinks at each
 * end of its trip, and clears with the first letter.
 */
export const barOpacityAt = (frame: number): number => {
  if (frame <= BAR_IN_END) {
    return clampMap(frame, [0, BAR_IN_END], [0, 1]);
  }
  if (frame <= TYPE_END) {
    return 1;
  }
  if (frame <= HOLD_RIGHT_END) {
    return blink(frame);
  }
  if (frame <= SWEEP_END) {
    return 1;
  }
  if (frame <= HOLD_END) {
    return blink(frame);
  }
  return clampMap(frame, [HOLD_END, HOLD_END + 6], [1, 0]);
};
