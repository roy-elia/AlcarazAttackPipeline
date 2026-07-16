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
export type AlcarazEditClip = {
  /** Clip start time in seconds within the source video. */
  startInSeconds: number;
  /** Clip end time in seconds within the source video. */
  endInSeconds: number;
  /** Optional burned-in text shown during this clip. */
  overlayText: string | null;
  /** Typed editorial treatment; replay labels never alter source geometry. */
  role: "primary" | "replay";
  /** Source playback speed; replay emphasis may be slower than real time. */
  playbackRate: number;
};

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
};

export const DEFAULT_ALCARAZ_EDIT_PROPS: AlcarazEditProps = {
  sourceSrc: "sample.mp4",
  sourceWidth: 1920,
  sourceHeight: 1080,
  hookText: "",
  contextText: "",
  muteSource: false,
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

/* ------------------------------------------------------- integer planning */
type Segment = {
  startFrame: number;
  endFrame: number;
  mediaTrimBeforeFrame: number;
  mediaTrimAfterFrame: number;
  durationInFrames: number;
  overlayText: string | null;
  role: "primary" | "replay";
  playbackRate: number;
};

/**
 * Round each endpoint to an integer frame (not the duration) so the summed
 * segment durations exactly equal the composition duration — no drift.
 */
const planSegments = (clips: AlcarazEditClip[], fps: number): Segment[] =>
  clips.map((clip) => {
    const startFrame = Math.round(clip.startInSeconds * fps);
    const endFrame = Math.round(clip.endInSeconds * fps);
    const sourceDurationInFrames = Math.max(1, endFrame - startFrame);
    const playbackRate = Math.min(2, Math.max(0.5, clip.playbackRate));
    const durationInFrames = Math.max(
      1,
      Math.round(sourceDurationInFrames / playbackRate),
    );
    return {
      startFrame,
      endFrame,
      // Remotion trims source frames before applying playbackRate.
      mediaTrimBeforeFrame: startFrame,
      // OffthreadVideo's internal Sequence still needs the stretched timeline
      // endpoint or a slowed segment becomes blank before its parent ends.
      mediaTrimAfterFrame: startFrame + durationInFrames,
      durationInFrames,
      overlayText: clip.overlayText,
      role: clip.role,
      playbackRate,
    };
  });

const totalDurationInFrames = (segments: Segment[]): number =>
  segments.reduce((sum, segment) => sum + segment.durationInFrames, 0);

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
    </AbsoluteFill>
  );
};

export default AlcarazEdit;
