import React from "react";
import { AbsoluteFill, useCurrentFrame } from "remotion";
import { loadFont as loadChakra } from "@remotion/google-fonts/ChakraPetch";

import { FIRE_TEXT_GRADIENT } from "./brandPalette.ts";
import {
  CHANNEL_HANDLE,
  barOpacityAt,
  cursorAt,
  slotAt,
} from "./madeBySweep.ts";

/**
 * AlcarazMadeBy — the "@ALCARAZATTACK" sign-off, rebuilt against the mark on
 * @example_creator_b.
 *
 * A single bar does the work. It fades in alone, runs out to the end of the
 * handle typing letters in behind it in the channel's fire ramp, then runs
 * back to the start hollowing each letter into a white outline as it passes,
 * and the handle clears left to right.
 *
 * The reference carries a "MADE BY" overline; this does not, by choice. The
 * handle is the only thing that has to land, and dropping the second line lets
 * it sit alone rather than as the larger half of a two-line block.
 *
 * Geometry is expressed against cap height rather than font size, because cap
 * height is what a viewer compares between two marks. Chakra Petch caps are
 * exactly 0.70 em, so a 24px cap — the reference's — is a 34.29px font.
 *
 * Fully deterministic, no CSS animation, alpha-ready.
 */

const chakraItalic = loadChakra("italic", { weights: ["700"] });

// Re-exported so Root.tsx can length its compositions off the tag itself
// rather than reaching past the component into the timing module. Written as a
// re-export rather than an import because nothing in this file reads it, and
// `noUnusedLocals` would reject importing it just to pass it on.
export { MADEBY_DURATION } from "./madeBySweep.ts";

/** Chakra Petch: sCapHeight 700 over unitsPerEm 1000. */
const CAP_RATIO = 0.7;

/* Everything below is a multiple of the name's cap height. */
/**
 * Bar geometry, measured off the reference mark rather than guessed.
 *
 * Its bar is 71px of core against a 42px two-line lockup — 1.69x what it
 * brackets. Ours brackets one 24px line, so the same ratio gives 1.7 here.
 * Width and gutter come straight across: a 9px bar and a 28px gap to the first
 * letter, against that mark's 24px cap.
 */
const BAR_HEIGHT = 1.7;
const BAR_WIDTH = 0.375;
/**
 * Space held to the left of the first letter for the parked bar to sit in.
 *
 * The bar is centred on the slot boundary at the start of this gutter, so the
 * visible gap is BAR_GUTTER - BAR_WIDTH / 2. Sized to leave the reference's
 * 1.17 caps of air between bar and letter.
 */
const BAR_GUTTER = 1.36;

/**
 * Legibility treatment.
 *
 * The hollow state is the whole risk in this design: an outlined glyph over a
 * sunlit hard court has almost no fill to carry it, so the dark contact edge
 * and the offset shadow are what keep it readable. The shadow is offset rather
 * than centred because a zero-offset blur floods the counters, and on hollow
 * type the counters are most of the letter.
 *
 * The two states shadow themselves by different mechanisms, and the reason is
 * a paint-order trap rather than a style preference.
 *
 * A `solid` glyph is not painted in its own colour — it is `transparent` text
 * over a `background-clip: text` gradient, so the fire ramp arrives as the
 * element's *background*. CSS paints backgrounds below text shadows, so a
 * `text-shadow` on this element lands on top of the ramp instead of behind the
 * letter, tinting the fill rather than separating it from the picture. The
 * shadow offsets are absolute pixels, so how much of the glyph they cover
 * depends on how big the glyph is: at the 67px cap the preview composition
 * uses they graze the bottom edge, and at the 24px cap that actually ships
 * they cover nearly the whole letter. Measured on a rendered still, that cost
 * the shipping-size fill two thirds of its brightness — peak luma 139 against
 * the 236 of the bar beside it, wearing the very same gradient — and the fire
 * ramp read as flat bronze. `filter: drop-shadow` applies to the element after
 * it is composited, so the shadow falls behind the ramp and the fill keeps its
 * colour; the same still then peaks at 220.
 *
 * An `outline` glyph has no background to protect, so `text-shadow` is correct
 * there and keeps the counters behaving as the note above describes.
 *
 * Both are expressed against cap height so neither changes character with
 * size, which is what went wrong with the fixed-pixel version.
 */
const contrastFor = (
  capHeight: number,
  overFootage: boolean,
): {
  edgeWidth: number;
  edgeColor: string;
  textShadow: string;
  solidShadow: string;
} =>
  overFootage
    ? {
        edgeWidth: Math.max(1.1, capHeight * 0.055),
        edgeColor: "rgba(10,14,20,0.86)",
        textShadow:
          "0 2px 3px rgba(0,0,0,0.65), 0 4px 12px rgba(0,0,0,0.38)," +
          " 0 0 18px rgba(255,180,90,0.22)",
        solidShadow:
          `drop-shadow(0 ${capHeight * 0.085}px ${capHeight * 0.125}px` +
          ` rgba(0,0,0,0.70)) drop-shadow(0 ${capHeight * 0.17}px` +
          ` ${capHeight * 0.5}px rgba(0,0,0,0.42))`,
      }
    : {
        edgeWidth: Math.max(0.8, capHeight * 0.035),
        edgeColor: "rgba(18,22,28,0.45)",
        textShadow:
          "0 1px 1px rgba(0,0,0,0.45), 0 3px 8px rgba(0,0,0,0.40)," +
          " 0 0 22px rgba(255,180,90,0.28)",
        solidShadow:
          `drop-shadow(0 ${capHeight * 0.042}px ${capHeight * 0.042}px` +
          ` rgba(0,0,0,0.45)) drop-shadow(0 ${capHeight * 0.125}px` +
          ` ${capHeight * 0.33}px rgba(0,0,0,0.40))`,
      };

/**
 * The bar, as a zero-width flex item.
 *
 * Width zero and an absolutely positioned child mean it can be dropped between
 * any two letters without moving them, which is what lets it travel through
 * the word instead of shoving it along.
 */
const Bar: React.FC<{
  capHeight: number;
  opacity: number;
}> = ({ capHeight, opacity }) => {
  const width = capHeight * BAR_WIDTH;
  const height = capHeight * BAR_HEIGHT;
  return (
    <span
      // Zero width is what lets the bar sit between two letters without moving
      // them. Its vertical placement leans on the row's `alignItems: center`
      // just as hard: this span is empty and so zero-height, and centring that
      // box on the flex line is what makes `top: -height / 2` below resolve to
      // the line's middle. Switch the row back to `stretch` and the bar flies
      // off the top.
      style={{
        position: "relative",
        width: 0,
        flexShrink: 0,
      }}
    >
      <div
        style={{
          position: "absolute",
          left: -width / 2,
          top: -height / 2,
          width,
          height,
          borderRadius: width * 0.3,
          opacity,
          background: FIRE_TEXT_GRADIENT,
          boxShadow:
            "0 0 14px rgba(255,170,60,0.75), 0 2px 6px rgba(0,0,0,0.45)",
        }}
      />
    </span>
  );
};

const NameLine: React.FC<{
  text: string;
  frame: number;
  capHeight: number;
  overFootage: boolean;
}> = ({ text, frame, capHeight, overFootage }) => {
  const letters = text.split("");
  const n = letters.length;
  const contrast = contrastFor(capHeight, overFootage);
  const barOpacity = barOpacityAt(frame);
  // Ceil, not round: slotAt reveals and fills a slot once the cursor is past
  // its left edge, so the count of live letters is ceil(cursor). Rounding put
  // the bar a whole letter behind that boundary on half the sweep-back frames
  // — a fire-filled letter sitting to the right of the cursor that was
  // supposedly hollowing it out, with no opacity ramp there to disguise it.
  const slot = Math.ceil(cursorAt(frame, n));

  const glyphStyle = (fill: "solid" | "outline"): React.CSSProperties =>
    fill === "solid"
      ? {
          backgroundImage: FIRE_TEXT_GRADIENT,
          WebkitBackgroundClip: "text",
          backgroundClip: "text",
          color: "transparent",
          WebkitTextStrokeWidth: contrast.edgeWidth,
          WebkitTextStrokeColor: contrast.edgeColor,
          filter: contrast.solidShadow,
        }
      : {
          color: "transparent",
          WebkitTextStrokeWidth: contrast.edgeWidth,
          WebkitTextStrokeColor: "rgba(255,255,255,0.96)",
          textShadow: contrast.textShadow,
        };

  return (
    <div
      style={{
        display: "flex",
        alignItems: "center",
        fontFamily: chakraItalic.fontFamily,
        fontWeight: 700,
        fontStyle: "italic",
        fontSize: capHeight / CAP_RATIO,
        lineHeight: 1,
        whiteSpace: "pre",
      }}
    >
      {slot === 0 ? <Bar capHeight={capHeight} opacity={barOpacity} /> : null}
      <span
        style={{ width: capHeight * BAR_GUTTER, flexShrink: 0 }}
        aria-hidden
      />
      {letters.map((ch, i) => {
        const state = slotAt(i, n, frame);
        return (
          <React.Fragment key={i}>
            <span
              style={{
                display: "inline-block",
                opacity: state.opacity,
                ...(state.fill === "hidden"
                  ? { visibility: "hidden" as const }
                  : glyphStyle(state.fill)),
              }}
            >
              {ch}
            </span>
            {slot === i + 1 ? (
              <Bar capHeight={capHeight} opacity={barOpacity} />
            ) : null}
          </React.Fragment>
        );
      })}
    </div>
  );
};

export const AlcarazMadeBy: React.FC<{
  name?: string;
  /** Name size in px. The whole tag scales off this. */
  fontSize?: number;
  /**
   * Multiplier applied to the current frame before any timing is read. Every
   * constant in madeBySweep is expressed in 30fps frames, so a 60fps
   * composition passes 0.5 to play the tag at its designed speed.
   */
  frameScale?: number;
  /** Strengthen the dark edge and halo for legibility over video. */
  overFootage?: boolean;
}> = ({
  name = CHANNEL_HANDLE,
  fontSize = 96,
  frameScale = 1,
  overFootage = false,
}) => {
  const frame = useCurrentFrame() * frameScale;
  const capHeight = fontSize * CAP_RATIO;

  // No whole-tag fade. madeBySweep already brings the bar up from nothing and
  // clears every letter before the last rendered frame, so a fade on top of it
  // would double-dim the entry and smear the left-to-right wipe on the way out.
  // Timing lives in one place; this component only draws what it is told.
  return (
    <AbsoluteFill style={{ justifyContent: "center", alignItems: "center" }}>
      <NameLine
        text={name}
        frame={frame}
        capHeight={capHeight}
        overFootage={overFootage}
      />
    </AbsoluteFill>
  );
};

export default AlcarazMadeBy;
