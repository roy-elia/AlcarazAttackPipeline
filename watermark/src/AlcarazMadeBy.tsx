import React from "react";
import {
  AbsoluteFill,
  interpolate,
  random,
  useCurrentFrame,
} from "remotion";
import { loadFont as loadSaira } from "@remotion/google-fonts/Saira";
import { loadFont as loadInter } from "@remotion/google-fonts/Inter";

/**
 * AlcarazMadeBy — transparent "MADE BY @ALCARAZATTACK" sign-off tag, rebuilt
 * from a reference clip: a glossy chrome bold-italic name with a typewriter
 * cursor bar on the left and a decode/scramble effect.
 *
 * Sequence (30fps):
 *   0–10    cursor + "MADE BY" fade in
 *   10–55   name DECODES in left→right: each slot scrambles random glyphs,
 *           then locks to its real letter with a small brightness pop
 *   55–132  hold (readable); cursor blinks; a specular sheen drifts across
 *  132–164  ERASE back to the cursor right→left: each letter scrambles, then
 *           vanishes, collapsing toward the cursor
 *  164–188  cursor blinks a couple times, then fades out
 *
 * Colours match the reference (white / silver chrome), no background — a soft
 * outer glow + thin dark edge keep the white type legible over any footage.
 * Fully deterministic (remotion random()), no CSS animations, alpha-ready.
 */

const saira = loadSaira("italic", { weights: ["900"] });
const inter = loadInter("normal", { weights: ["600"] });

export const MADEBY_DURATION = 195;

/* --------------------------------------------------------------- timeline */
const TYPE_START = 10;
const TYPE_STEP = 2.6;
const SCRAMBLE_IN = 11;
const ERASE_START = 132;
const ERASE_STEP = 2.2;
const SCRAMBLE_OUT = 8;

const SCRAMBLE_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789@#%&*<>/".split("");

const cmap = (
  input: number,
  inR: readonly [number, number],
  outR: readonly [number, number],
  easing?: (n: number) => number,
): number =>
  interpolate(input, inR as [number, number], outR as [number, number], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
    ...(easing ? { easing } : {}),
  });

/** Chrome gradient fill (top highlight → silver → dark horizon band → shine). */
const CHROME =
  "linear-gradient(180deg, #FFFFFF 0%, #F3F6F9 14%, #C6CED6 36%, #8E97A2 49%," +
  " #6E7681 52%, #B9C1CA 60%, #FFFFFF 78%, #AEB7C1 100%)";

/**
 * The same chrome, lifted for use over video.
 *
 * The horizon band above bottoms out at #6E7681 — luma ~117, which is roughly
 * the luminance of a sunlit hard court and darker than the blue seating behind
 * it. Against that, most of the glyph carries no contrast at all and the tag
 * sinks. Here the ramp keeps its shape and its step at the horizon, so it still
 * reads as chrome, but its darkest stop is ~#AAB3BE (luma ~178): the type is
 * bright almost everywhere, and the dark edge below does the separating on the
 * bright backgrounds where a light fill alone would fail.
 */
const CHROME_OVER_FOOTAGE =
  "linear-gradient(180deg, #FFFFFF 0%, #FFFFFF 18%, #F2F5F8 40%, #DDE3EA 48%," +
  " #CBD3DC 52%, #EFF3F7 60%, #FFFFFF 80%, #E8EDF2 100%)";

type LetterState = {
  ch: string;
  opacity: number;
  bright: number;
};

/** Resolve what a single slot shows at the current frame. */
const letterAt = (
  realChar: string,
  i: number,
  n: number,
  frame: number,
): LetterState => {
  const inRev = TYPE_START + i * TYPE_STEP;
  const inLock = inRev + SCRAMBLE_IN;
  // erase right→left: the last letter (highest i) goes first
  const outRev = ERASE_START + (n - 1 - i) * ERASE_STEP;
  const outGone = outRev + SCRAMBLE_OUT;

  // not yet typed
  if (frame < inRev) return { ch: realChar, opacity: 0, bright: 1 };

  // decoding in
  if (frame < inLock) {
    const bucket = Math.floor(frame / 2);
    const ch =
      SCRAMBLE_CHARS[
        Math.floor(random(`in-${i}-${bucket}`) * SCRAMBLE_CHARS.length)
      ];
    return { ch, opacity: cmap(frame, [inRev, inRev + 3], [0, 1]), bright: 1 };
  }

  // locked & holding
  if (frame < outRev) {
    // small brightness pop right as it locks
    const bright = cmap(frame, [inLock, inLock + 5], [1.9, 1]);
    return { ch: realChar, opacity: 1, bright };
  }

  // scrambling out
  if (frame < outGone) {
    const bucket = Math.floor(frame / 2);
    const ch =
      SCRAMBLE_CHARS[
        Math.floor(random(`out-${i}-${bucket}`) * SCRAMBLE_CHARS.length)
      ];
    return {
      ch,
      opacity: cmap(frame, [outGone - 4, outGone], [1, 0]),
      bright: 1.3,
    };
  }

  // erased
  return { ch: realChar, opacity: 0, bright: 1 };
};

/**
 * Legibility treatment for the glyphs.
 *
 * On black the chrome fill reads fine on its own, but its middle band is a
 * mid-grey (#8E97A2 → #6E7681) that sinks straight into bright footage — a
 * sunlit court, a white line, a pale crowd. Over video the type therefore gets
 * a heavier dark contact edge and a blurred dark halo, which darkens only the
 * pixels immediately around each letter. That buys contrast against anything
 * underneath without a plate or box behind the tag, so it still reads as part
 * of the picture rather than something pasted onto it.
 */
const glyphContrast = (
  fontSize: number,
  overFootage: boolean,
): { strokeWidth: number; strokeColor: string; textShadow: string } =>
  overFootage
    ? {
        // A crisp dark edge separates the bright fill from bright footage.
        // The halo stays tight and light: text-shadow is painted behind a
        // background-clip:text fill, so wide dense blurs at zero offset flood
        // the counters and read as dark lettering instead of chrome.
        strokeWidth: Math.max(1.2, fontSize * 0.018),
        strokeColor: "rgba(10,14,20,0.86)",
        // Offset, not centred: an offset shadow lifts the type off the picture
        // while leaving the counters clear, where a zero-offset blur fills them.
        textShadow:
          "0 2px 3px rgba(0,0,0,0.65), 0 4px 12px rgba(0,0,0,0.38)," +
          " 0 0 18px rgba(200,225,255,0.25)",
      }
    : {
        strokeWidth: Math.max(0.8, fontSize * 0.012),
        strokeColor: "rgba(18,22,28,0.45)",
        textShadow:
          "0 1px 1px rgba(0,0,0,0.45), 0 3px 8px rgba(0,0,0,0.40)," +
          " 0 0 22px rgba(200,225,255,0.30)",
      };

const NameLine: React.FC<{
  text: string;
  frame: number;
  fontSize: number;
  overFootage: boolean;
}> = ({ text, frame, fontSize, overFootage }) => {
  const contrast = glyphContrast(fontSize, overFootage);
  const letters = text.split("");
  const n = letters.length;

  // specular sheen sweep during the hold
  const sheenActive = frame >= 58 && frame <= ERASE_START;
  const sheenPos = sheenActive
    ? interpolate(frame, [58, 120], [-2, n + 2], {
        extrapolateLeft: "clamp",
        extrapolateRight: "clamp",
      })
    : -99;

  return (
    <div
      style={{
        display: "flex",
        fontFamily: saira.fontFamily,
        fontWeight: 900,
        fontStyle: "italic",
        fontSize,
        lineHeight: 1,
        letterSpacing: fontSize * 0.005,
        whiteSpace: "pre",
      }}
    >
      {letters.map((real, i) => {
        const st = letterAt(real, i, n, frame);
        const sheen =
          sheenPos < -50 ? 0 : Math.exp(-((i - sheenPos) ** 2) / 1.6);
        const bright = st.bright + sheen * 0.7;
        return (
          <span
            key={i}
            style={{
              position: "relative",
              display: "inline-block",
              opacity: st.opacity,
            }}
          >
            {/* invisible real char reserves a stable slot width (no jitter) */}
            <span style={{ visibility: "hidden" }}>{real === " " ? " " : real}</span>
            {/* visible glyph (scramble or locked), chrome-filled */}
            <span
              style={{
                position: "absolute",
                left: "50%",
                top: 0,
                transform: "translateX(-50%)",
                backgroundImage: overFootage ? CHROME_OVER_FOOTAGE : CHROME,
                WebkitBackgroundClip: "text",
                backgroundClip: "text",
                color: "transparent",
                WebkitTextStrokeWidth: contrast.strokeWidth,
                WebkitTextStrokeColor: contrast.strokeColor,
                filter: bright > 1.01 ? `brightness(${bright.toFixed(3)})` : undefined,
                textShadow: contrast.textShadow,
              }}
            >
              {st.ch === " " ? " " : st.ch}
            </span>
          </span>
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
   * constant above is expressed in 30fps frames, so a 60fps composition passes
   * 0.5 to play the tag at its designed speed instead of double time.
   */
  frameScale?: number;
  /** Strengthen the dark edge and halo for legibility over video. */
  overFootage?: boolean;
}> = ({
  name = "@ALCARAZATTACK",
  fontSize = 96,
  frameScale = 1,
  overFootage = false,
}) => {
  const frame = useCurrentFrame() * frameScale;

  const nameSize = fontSize;
  const cursorH = nameSize * 0.86;
  const cursorW = nameSize * 0.1;

  // cursor: solid while typing/erasing, blinks during hold & after, fades out
  const typing = frame >= TYPE_START && frame < ERASE_START;
  const blink = Math.floor(frame / 14) % 2 === 0 ? 1 : 0.12;
  const cursorBase = typing ? 1 : blink;
  const cursorFade = cmap(frame, [MADEBY_DURATION - 14, MADEBY_DURATION - 4], [1, 0]);
  const cursorIn = cmap(frame, [0, 8], [0, 1]);
  const cursorOpacity = cursorBase * cursorFade * cursorIn;

  // "MADE BY" overline
  const madeByOpacity =
    cmap(frame, [2, 12], [0, 1]) *
    cmap(frame, [ERASE_START + 6, ERASE_START + 22], [1, 0]);

  // whole-tag fades
  const fadeIn = cmap(frame, [0, 6], [0, 1]);
  const fadeOut = cmap(frame, [MADEBY_DURATION - 10, MADEBY_DURATION - 1], [1, 0]);

  return (
    <AbsoluteFill style={{ justifyContent: "center", alignItems: "center" }}>
      <div
        style={{
          position: "relative",
          opacity: fadeIn * fadeOut,
          display: "flex",
          flexDirection: "column",
          alignItems: "flex-start",
        }}
      >
        {/* MADE BY overline — sits above, indented past the cursor */}
        <div
          style={{
            fontFamily: inter.fontFamily,
            fontWeight: 600,
            fontSize: nameSize * 0.3,
            letterSpacing: nameSize * 0.12,
            color: "rgba(255,255,255,0.92)",
            textShadow: overFootage
              ? "0 1px 2px rgba(0,0,0,0.75), 0 0 10px rgba(0,0,0,0.65)," +
                " 0 0 22px rgba(0,0,0,0.40), 0 0 14px rgba(200,225,255,0.22)"
              : "0 1px 3px rgba(0,0,0,0.5), 0 0 14px rgba(200,225,255,0.25)",
            marginLeft: cursorW + 22 + nameSize * 0.12,
            marginBottom: nameSize * 0.12,
            opacity: madeByOpacity,
          }}
        >
          MADE BY
        </div>

        {/* cursor + decoding name */}
        <div style={{ display: "flex", alignItems: "center" }}>
          <div
            style={{
              width: cursorW,
              height: cursorH,
              marginRight: 22,
              borderRadius: cursorW * 0.28,
              opacity: cursorOpacity,
              background:
                "linear-gradient(180deg, #FFFFFF 0%, #EAEFF4 45%, #FFFFFF 55%, #CDD5DE 100%)",
              boxShadow:
                "0 0 14px rgba(220,235,255,0.75), 0 2px 6px rgba(0,0,0,0.45)",
            }}
          />
          <NameLine
            text={name}
            frame={frame}
            fontSize={nameSize}
            overFootage={overFootage}
          />
        </div>
      </div>
    </AbsoluteFill>
  );
};

export default AlcarazMadeBy;
