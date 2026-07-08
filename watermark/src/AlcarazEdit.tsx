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
import { loadFont } from "@remotion/google-fonts/Anton";
import { AlcarazAttackTextMark } from "./AlcarazAttackTextMark";

/**
 * AlcarazEdit — the pipeline's real renderer.
 *
 * The Creative Strategist produces a list of source-relative clip ranges
 * ([start,end] seconds within the scraped source video, 1.5-2.0s each,
 * 30-45s total). This composition plays those ranges back-to-back — a
 * "supercut" — burns per-clip overlay text, front-loads the hook for the
 * first ~3s, and composites the channel handle watermark on top.
 *
 * Everything is deterministic; the output is a vertical 1080x1920 MP4.
 */

const { fontFamily } = loadFont();

/* ---------------------------------------------------------------- config */
export const ALCARAZ_EDIT_FPS = 30;
export const ALCARAZ_EDIT_WIDTH = 1080;
export const ALCARAZ_EDIT_HEIGHT = 1920;

const HOOK_SECONDS = 3;
const PREMOUNT_FRAMES = 15;

/* ----------------------------------------------------------------- props */
export type AlcarazEditClip = {
  /** Clip start time in seconds within the source video. */
  startInSeconds: number;
  /** Clip end time in seconds within the source video. */
  endInSeconds: number;
  /** Optional burned-in text shown during this clip. */
  overlayText: string | null;
};

export type AlcarazEditProps = {
  /** Basename resolved via staticFile(), or an http(s) URL (Studio preview). */
  sourceSrc: string;
  clips: AlcarazEditClip[];
  hookText: string;
  handle: string;
  muteSource: boolean;
};

export const DEFAULT_ALCARAZ_EDIT_PROPS: AlcarazEditProps = {
  sourceSrc: "sample.mp4",
  hookText: "ALCARAZ RETURN WINNER",
  handle: "@alcarazattack",
  muteSource: false,
  clips: Array.from({ length: 15 }, (_, index) => ({
    startInSeconds: index * 2,
    endInSeconds: (index + 1) * 2,
    overlayText: `Beat ${index + 1}`,
  })),
};

/* ------------------------------------------------------- integer planning */
type Segment = {
  startFrame: number;
  endFrame: number;
  durationInFrames: number;
  overlayText: string | null;
};

/**
 * Round each endpoint to an integer frame (not the duration) so the summed
 * segment durations exactly equal the composition duration — no drift.
 */
const planSegments = (clips: AlcarazEditClip[], fps: number): Segment[] =>
  clips.map((clip) => {
    const startFrame = Math.round(clip.startInSeconds * fps);
    const endFrame = Math.round(clip.endInSeconds * fps);
    return {
      startFrame,
      endFrame,
      durationInFrames: Math.max(1, endFrame - startFrame),
      overlayText: clip.overlayText,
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
const ClipOverlay: React.FC<{ text: string }> = ({ text }) => {
  return (
    <AbsoluteFill
      style={{
        justifyContent: "flex-end",
        alignItems: "center",
        paddingBottom: 320,
      }}
    >
      <div
        style={{
          fontFamily,
          fontSize: 84,
          lineHeight: 1.05,
          color: "#FFFFFF",
          textTransform: "uppercase",
          textAlign: "center",
          letterSpacing: 1,
          maxWidth: "86%",
          padding: "0 40px",
          textShadow:
            "0 3px 8px rgba(0,0,0,0.85), 0 0 2px rgba(0,0,0,0.9), 0 8px 30px rgba(0,0,0,0.5)",
        }}
      >
        {text}
      </div>
    </AbsoluteFill>
  );
};

const HookOverlay: React.FC<{ text: string }> = ({ text }) => {
  const frame = useCurrentFrame();
  const opacity = interpolate(frame, [0, 8], [0, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  return (
    <AbsoluteFill
      style={{
        justifyContent: "flex-start",
        alignItems: "center",
        paddingTop: 220,
        opacity,
      }}
    >
      <div
        style={{
          fontFamily,
          fontSize: 128,
          lineHeight: 0.98,
          color: "#F5FF61",
          textTransform: "uppercase",
          textAlign: "center",
          letterSpacing: 1,
          maxWidth: "90%",
          padding: "0 32px",
          textShadow:
            "0 4px 0 #1A1A00, 0 6px 18px rgba(0,0,0,0.65), 0 0 3px rgba(0,0,0,0.9)",
        }}
      >
        {text}
      </div>
    </AbsoluteFill>
  );
};

/* ------------------------------------------------------------- component */
export const AlcarazEdit: React.FC<AlcarazEditProps> = ({
  sourceSrc,
  clips,
  hookText,
  muteSource,
}) => {
  const segments = planSegments(clips, ALCARAZ_EDIT_FPS);
  const source = sourceSrc.startsWith("http") ? sourceSrc : staticFile(sourceSrc);
  const hookFrames = Math.min(
    Math.round(HOOK_SECONDS * ALCARAZ_EDIT_FPS),
    Math.max(1, totalDurationInFrames(segments)),
  );

  return (
    <AbsoluteFill style={{ backgroundColor: "#000000" }}>
      <Series>
        {segments.map((segment, index) => (
          <Series.Sequence
            key={index}
            durationInFrames={segment.durationInFrames}
            premountFor={PREMOUNT_FRAMES}
          >
            <AbsoluteFill>
              <OffthreadVideo
                src={source}
                trimBefore={segment.startFrame}
                trimAfter={segment.endFrame}
                muted={muteSource}
                style={{ width: "100%", height: "100%", objectFit: "cover" }}
              />
              {segment.overlayText ? (
                <ClipOverlay text={segment.overlayText} />
              ) : null}
            </AbsoluteFill>
          </Series.Sequence>
        ))}
      </Series>

      {hookText ? (
        <Sequence from={0} durationInFrames={hookFrames} layout="none">
          <HookOverlay text={hookText} />
        </Sequence>
      ) : null}

      <AlcarazAttackTextMark placement="corner" fontSize={48} />
    </AbsoluteFill>
  );
};

export default AlcarazEdit;
