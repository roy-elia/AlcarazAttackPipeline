import React from "react";
import {
  AbsoluteFill,
  CalculateMetadataFunction,
  interpolate,
  OffthreadVideo,
  Sequence,
  Series,
  staticFile,
  useCurrentFrame,
} from "remotion";

import { AlcarazMadeBy } from "./AlcarazMadeBy";
import { AlcarazSubscribe } from "./AlcarazSubscribe";
import {
  channelMarkFrames,
  channelMarkFrameScale,
  channelMarkStartFrame,
  channelMarkTopOffset,
  planSegments,
  totalDurationInFrames,
} from "./editTiming";
import type { AlcarazEditClip, ChannelMarkAnchor } from "./editTiming";
import { subscribeCueFrames, subscribeCueStartFrame } from "./subscribeCue";

/** Band the subscribe cue lays out inside, matched to the sign-off's. */
const SUBSCRIBE_CUE_HEIGHT = 76;
/**
 * Sized so the name's cap height lands at 24px in the 1080x1920 canvas, which
 * is the reference mark's. Orbitron caps are 0.72 em, so 24 / 0.72.
 */
export const CHANNEL_MARK_FONT_SIZE = 33.33;
/**
 * Height of the box the tag is centred in.
 *
 * The tag is a two-line lockup: the MADE BY overline, 6px of air, the handle,
 * and a bar that overshoots the handle line top and bottom. Adding those up
 * would mean re-deriving where CSS puts a cap inside a line box, so the drawn
 * band was measured instead — scripts/measureMark.mjs over a hold frame of
 * AlcarazMadeBy-AtPipelineSize, which renders at this very font size on the
 * shipping canvas. It comes to 56px of ink against a 33.33px font, and 1.68 is
 * that ratio.
 *
 * It matters because channelMarkTopOffset subtracts this from the canvas to
 * place the box, and the tag centres inside it: too tall a box and the mark
 * floats away from the picture edge by half the slack. At the old * 2 — sized
 * for a two-line lockup back when only one line rendered — that was about 14px
 * of drift.
 *
 * The band is not quite centred on the box it sits in, because the bar is
 * centred on the handle line rather than on the lockup and so reaches 4.5px
 * further below the middle than the overline does above it. Sized to the band
 * rather than to twice its deeper half, which leaves the mark 4.5px nearer the
 * picture edge than the padding asks for — half the error that sizing for the
 * bar would leave as slack at the top.
 */
const CHANNEL_MARK_HEIGHT = CHANNEL_MARK_FONT_SIZE * 1.68;

/**
 * AlcarazEdit — the pipeline's real renderer.
 *
 * The Creative Strategist produces source-relative clip ranges totaling
 * 30-45 seconds. The normal plan preserves one complete point. This composition
 * uses contain framing so horizontal footage stays readable with black bars,
 * and it leaves the video free of pipeline watermarking.
 *
 * Everything is deterministic; the output is a vertical 1080x1920 MP4.
 */

/* ---------------------------------------------------------------- config */
// 60 was tried and reverted on 2026-08-17. The argument for it stands on the
// picture: the sources are 60 fps and the subject is fast enough that halving
// the frame rate is the most visible loss in the whole chain. It lost on the
// machine. Doubling the frames took the median successful render from 3.3 to
// 23.0 minutes against a 1200s timeout, so the median render no longer fit
// inside its own budget and the failure rate went 23% to 53% - and a failed
// render discards a candidate that already cost discovery, the quality gates,
// rights, vision and the strategist. Half the output was buying smoothness on
// the half that survived.
//
// Raise this again when renders are not the constraint - a quieter box, or the
// upscale rescue off - and not before. Every overlay timing below derives from
// this constant, so changing it retimes the composition intact; a 60 fps source
// simply drops to every other frame. `_RENDER_FPS` in services/renderer.py must
// change with it, and tests/test_render_fps_coupling.py enforces that.
export const ALCARAZ_EDIT_FPS = 30;
export const ALCARAZ_EDIT_WIDTH = 1080;
export const ALCARAZ_EDIT_HEIGHT = 1920;

const CONTEXT_SECONDS = 1.25;
const REPLAY_LABEL_SECONDS = 0.9;
const CLIP_OVERLAY_SECONDS = 1.5;
const MIN_SAFE_LETTERBOX_HEIGHT = 140;
const PREMOUNT_FRAMES = 15;
const TEXT_FONT = "Arial, Helvetica, sans-serif";

/* ----------------------------------------------------------------- props */
export type { AlcarazEditClip };

export type AlcarazEditProps = {
  /** Basename resolved via staticFile(), or an http(s) URL (Studio preview). */
  sourceSrc: string;
  /** Probed display dimensions used to size the source without distortion. */
  sourceWidth: number | null;
  sourceHeight: number | null;
  clips: AlcarazEditClip[];
  hookText: string;
  contextText: string;
  muteSource: boolean;
  /**
   * Output frame the sign-off tag appears on, chosen upstream as the calmest
   * stretch of the edit. Clamped so the tag always finishes; 0 means "as early
   * as possible" and is what a caller that has not measured anything gets.
   */
  markStartInFrames: number;
  /**
   * Which edge of the picture the tag sits on, chosen upstream by measuring
   * which band is quieter during the moment it appears. Sources carry burned-in
   * captions and scorebugs in different places, so a fixed corner lands on top
   * of them on some videos and not others.
   */
  markAnchor: ChannelMarkAnchor;
};

export const DEFAULT_ALCARAZ_EDIT_PROPS: AlcarazEditProps = {
  sourceSrc: "sample.mp4",
  sourceWidth: 1920,
  sourceHeight: 1080,
  hookText: "",
  contextText: "",
  muteSource: false,
  markStartInFrames: 0,
  markAnchor: "bottom",
  clips: [
    {
      startInSeconds: 0,
      endInSeconds: 30,
      overlayText: null,
      role: "primary",
      playbackRate: 1,
    },
  ],
};

export const fitSourceInsideCanvas = (
  sourceWidth: number | null,
  sourceHeight: number | null,
): {width: number; height: number} => {
  if (
    sourceWidth === null ||
    sourceHeight === null ||
    !Number.isFinite(sourceWidth) ||
    !Number.isFinite(sourceHeight) ||
    sourceWidth <= 0 ||
    sourceHeight <= 0
  ) {
    return {width: ALCARAZ_EDIT_WIDTH, height: ALCARAZ_EDIT_HEIGHT};
  }
  const scale = Math.min(
    ALCARAZ_EDIT_WIDTH / sourceWidth,
    ALCARAZ_EDIT_HEIGHT / sourceHeight,
  );
  return {
    width: Math.max(2, Math.floor((sourceWidth * scale) / 2) * 2),
    height: Math.max(2, Math.floor((sourceHeight * scale) / 2) * 2),
  };
};

/**
 * The animated sign-off tag, sitting at the bottom of the picture.
 *
 * Anchored off the measured letterbox bar rather than a fixed y, so it never
 * lands on the black on a source with a different aspect ratio, and rendered
 * with the over-footage contrast treatment because the tag settles into a
 * hollow outline that has almost no fill of its own to carry it over a sunlit
 * hard court — the dark contact edge and the offset shadow are the whole of
 * what keeps it readable. AlcarazMadeBy's contrastFor has the long version.
 */
const ChannelMark: React.FC<{ topOffset: number; frameScale: number }> = ({
  topOffset,
  frameScale,
}) => (
  <AbsoluteFill>
    {/* AlcarazMadeBy renders its own AbsoluteFill and centres inside it, so it
        needs a positioned box of its own to sit in rather than the canvas.
        No scrim: at this size, over a quiet stretch, the dark contact edge and
        offset shadow carry the type on their own, and a wash behind it reads
        as a smudge on the picture. */}
    <div
      style={{
        position: "absolute",
        top: topOffset,
        left: 0,
        right: 0,
        height: CHANNEL_MARK_HEIGHT,
      }}
    >
      <AlcarazMadeBy
        fontSize={CHANNEL_MARK_FONT_SIZE}
        frameScale={frameScale}
        overFootage
      />
    </div>
  </AbsoluteFill>
);

export const calculateAlcarazEditMetadata: CalculateMetadataFunction<
  AlcarazEditProps
> = ({ props }) => {
  const segments = planSegments(props.clips, ALCARAZ_EDIT_FPS);
  return {
    durationInFrames: Math.max(1, totalDurationInFrames(segments)),
    fps: ALCARAZ_EDIT_FPS,
    width: ALCARAZ_EDIT_WIDTH,
    height: ALCARAZ_EDIT_HEIGHT,
  };
};

/* --------------------------------------------------------------- overlays */
const textOpacity = (frame: number, durationInFrames: number): number => {
  if (durationInFrames <= 2) {
    return 1;
  }
  const last = durationInFrames - 1;
  const fade = Math.max(1, Math.min(5, Math.floor((durationInFrames - 1) / 2)));
  const fadeInEnd = fade;
  const fadeOutStart = last - fade;
  if (fadeOutStart <= fadeInEnd) {
    const mid = Math.max(1, Math.floor(last / 2));
    return interpolate(frame, [0, mid, last], [0, 1, 0], {
      extrapolateLeft: "clamp", extrapolateRight: "clamp",
    });
  }
  return interpolate(frame, [0, fadeInEnd, fadeOutStart, last], [0, 1, 1, 0], {
    extrapolateLeft: "clamp", extrapolateRight: "clamp",
  });
};

const ClipOverlay: React.FC<{
  text: string;
  durationInFrames: number;
}> = ({ text, durationInFrames }) => {
  const frame = useCurrentFrame();
  return (
    <AbsoluteFill
      style={{
        justifyContent: "flex-end",
        alignItems: "center",
        paddingBottom: 72,
        opacity: textOpacity(frame, durationInFrames),
      }}
    >
      <div
        style={{
          fontFamily: TEXT_FONT,
          fontSize: 42,
          fontWeight: 700,
          lineHeight: 1.12,
          color: "#FFFFFF",
          textAlign: "center",
          letterSpacing: 0,
          maxWidth: "92%",
          padding: "16px 26px",
          backgroundColor: "rgba(0, 0, 0, 0.84)",
          border: "1px solid rgba(255, 255, 255, 0.22)",
          borderRadius: 4,
        }}
      >
        {text}
      </div>
    </AbsoluteFill>
  );
};

const LetterboxContext: React.FC<{
  text: string;
  durationInFrames: number;
  barHeight: number;
}> = ({ text, durationInFrames, barHeight }) => {
  const frame = useCurrentFrame();
  return (
    <AbsoluteFill
      style={{
        height: barHeight,
        justifyContent: "center",
        alignItems: "center",
        opacity: textOpacity(frame, durationInFrames),
      }}
    >
      <div
        style={{
          fontFamily: TEXT_FONT,
          fontSize: 46,
          fontWeight: 700,
          lineHeight: 1.12,
          color: "#FFFFFF",
          textAlign: "center",
          letterSpacing: 0,
          maxWidth: "86%",
          padding: "12px 8px",
          borderBottom: "2px solid rgba(255, 255, 255, 0.72)",
        }}
      >
        {text}
      </div>
    </AbsoluteFill>
  );
};

const ReplayLabel: React.FC<{
  durationInFrames: number;
  barHeight: number;
}> = ({ durationInFrames, barHeight }) => {
  const frame = useCurrentFrame();
  return (
    <AbsoluteFill
      style={{
        height: barHeight,
        justifyContent: "center",
        alignItems: "center",
        opacity: textOpacity(frame, durationInFrames),
      }}
    >
      <div
        style={{
          fontFamily: TEXT_FONT,
          fontSize: 26,
          fontWeight: 700,
          lineHeight: 1,
          color: "rgba(255, 255, 255, 0.88)",
          letterSpacing: 0,
          padding: "9px 14px",
          borderTop: "1px solid rgba(255, 255, 255, 0.52)",
          borderBottom: "1px solid rgba(255, 255, 255, 0.52)",
        }}
      >
        REPLAY
      </div>
    </AbsoluteFill>
  );
};

const ReplayFlash: React.FC = () => {
  const frame = useCurrentFrame();
  const opacity = interpolate(frame, [0, 2, 6], [0.22, 0.1, 0], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  return <AbsoluteFill style={{backgroundColor: "#FFFFFF", opacity}} />;
};

/* ------------------------------------------------------------- component */
export const AlcarazEdit: React.FC<AlcarazEditProps> = ({
  sourceSrc,
  sourceWidth,
  sourceHeight,
  clips,
  hookText,
  contextText,
  muteSource,
  markStartInFrames,
  markAnchor,
}) => {
  const segments = planSegments(clips, ALCARAZ_EDIT_FPS);
  const source = sourceSrc.startsWith("http") ? sourceSrc : staticFile(sourceSrc);
  const fittedSource = fitSourceInsideCanvas(sourceWidth, sourceHeight);
  const contextFrames = Math.min(
    Math.round(CONTEXT_SECONDS * ALCARAZ_EDIT_FPS),
    Math.max(1, totalDurationInFrames(segments)),
  );
  const topLetterboxHeight = Math.max(
    0,
    Math.floor((ALCARAZ_EDIT_HEIGHT - fittedSource.height) / 2),
  );
  const hasSafeLetterbox = topLetterboxHeight >= MIN_SAFE_LETTERBOX_HEIGHT;
  const markFrames = channelMarkFrames(
    Math.max(1, totalDurationInFrames(segments)),
    ALCARAZ_EDIT_FPS,
  );
  const cueFrames = subscribeCueFrames(
    Math.max(1, totalDurationInFrames(segments)),
    ALCARAZ_EDIT_FPS,
  );
  const markStart = channelMarkStartFrame(
    markStartInFrames,
    markFrames,
    Math.max(1, totalDurationInFrames(segments)),
  );
  const cueStart = subscribeCueStartFrame(
    Math.max(1, totalDurationInFrames(segments)),
    cueFrames,
    markStart,
    markFrames,
  );
  const openingText = contextText || hookText;

  return (
    <AbsoluteFill style={{ backgroundColor: "#000000" }}>
      <Series>
        {segments.map((segment, index) => (
          <Series.Sequence
            key={index}
            durationInFrames={segment.durationInFrames}
            premountFor={PREMOUNT_FRAMES}
          >
            <AbsoluteFill
              style={{
                alignItems: "center",
                justifyContent: "center",
                overflow: "hidden",
              }}
            >
              <OffthreadVideo
                src={source}
                trimBefore={segment.mediaTrimBeforeFrame}
                trimAfter={segment.mediaTrimAfterFrame}
                muted={muteSource}
                playbackRate={segment.playbackRate}
                style={{
                  width: fittedSource.width,
                  height: fittedSource.height,
                  objectFit: "contain",
                  flex: "0 0 auto",
                }}
              />
              {segment.overlayText ? (
                <Sequence
                  durationInFrames={Math.min(
                    segment.durationInFrames,
                    Math.round(CLIP_OVERLAY_SECONDS * ALCARAZ_EDIT_FPS),
                  )}
                  layout="none"
                >
                  <ClipOverlay
                    text={segment.overlayText}
                    durationInFrames={Math.min(
                      segment.durationInFrames,
                      Math.round(CLIP_OVERLAY_SECONDS * ALCARAZ_EDIT_FPS),
                    )}
                  />
                </Sequence>
              ) : null}
              {segment.role === "replay" && hasSafeLetterbox ? (
                <>
                  <Sequence durationInFrames={7} layout="none">
                    <ReplayFlash />
                  </Sequence>
                  <Sequence
                    durationInFrames={Math.min(
                      segment.durationInFrames,
                      Math.round(REPLAY_LABEL_SECONDS * ALCARAZ_EDIT_FPS),
                    )}
                    layout="none"
                  >
                    <ReplayLabel
                      barHeight={topLetterboxHeight}
                      durationInFrames={Math.min(
                        segment.durationInFrames,
                        Math.round(REPLAY_LABEL_SECONDS * ALCARAZ_EDIT_FPS),
                      )}
                    />
                  </Sequence>
                </>
              ) : null}
            </AbsoluteFill>
          </Series.Sequence>
        ))}
      </Series>

      {openingText && hasSafeLetterbox ? (
        <Sequence durationInFrames={contextFrames} layout="none">
          <LetterboxContext
            text={openingText}
            durationInFrames={contextFrames}
            barHeight={topLetterboxHeight}
          />
        </Sequence>
      ) : null}

      <Sequence
        from={markStart}
        durationInFrames={markFrames}
        layout="none"
      >
        <ChannelMark
          frameScale={channelMarkFrameScale(markFrames)}
          topOffset={channelMarkTopOffset(
            topLetterboxHeight,
            ALCARAZ_EDIT_HEIGHT,
            CHANNEL_MARK_HEIGHT,
            markAnchor,
          )}
        />
      </Sequence>

      {/* The ask. Placed against the sign-off's window rather than beside it,
          so the two never share seconds; see subscribeCue for the rule. It is
          anchored to the opposite edge from the tag as a second guard, because
          a short edit can still force them together in time. */}
      <Sequence from={cueStart} durationInFrames={cueFrames} layout="none">
        <AlcarazSubscribe
          durationInFrames={cueFrames}
          height={SUBSCRIBE_CUE_HEIGHT}
          topOffset={channelMarkTopOffset(
            topLetterboxHeight,
            ALCARAZ_EDIT_HEIGHT,
            SUBSCRIBE_CUE_HEIGHT,
            markAnchor === "bottom" ? "top" : "bottom",
          )}
        />
      </Sequence>
    </AbsoluteFill>
  );
};

export default AlcarazEdit;
