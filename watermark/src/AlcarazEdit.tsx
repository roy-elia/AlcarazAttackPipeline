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

const HOOK_SECONDS = 1.25;
const CLIP_OVERLAY_SECONDS = 1.5;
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
};

export type AlcarazEditProps = {
  /** Basename resolved via staticFile(), or an http(s) URL (Studio preview). */
  sourceSrc: string;
  clips: AlcarazEditClip[];
  hookText: string;
  muteSource: boolean;
};

export const DEFAULT_ALCARAZ_EDIT_PROPS: AlcarazEditProps = {
  sourceSrc: "sample.mp4",
  hookText: "",
  muteSource: false,
  clips: [
    {
      startInSeconds: 0,
      endInSeconds: 30,
      overlayText: null,
    },
  ],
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

const HookOverlay: React.FC<{
  text: string;
  durationInFrames: number;
}> = ({ text, durationInFrames }) => {
  const frame = useCurrentFrame();
  return (
    <AbsoluteFill
      style={{
        justifyContent: "flex-start",
        alignItems: "center",
        paddingTop: 72,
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
          maxWidth: "92%",
          padding: "18px 28px",
          backgroundColor: "rgba(0, 0, 0, 0.88)",
          border: "1px solid rgba(255, 255, 255, 0.24)",
          borderRadius: 4,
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
                style={{ width: "100%", height: "100%", objectFit: "contain" }}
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
            </AbsoluteFill>
          </Series.Sequence>
        ))}
      </Series>

      {hookText ? (
        <Sequence durationInFrames={hookFrames} layout="none">
          <HookOverlay text={hookText} durationInFrames={hookFrames} />
        </Sequence>
      ) : null}
    </AbsoluteFill>
  );
};

export default AlcarazEdit;
