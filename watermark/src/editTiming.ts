/**
 * Integer frame planning for AlcarazEdit.
 *
 * Kept free of React and Remotion imports so the arithmetic that decides how
 * much source each segment reads can be exercised directly, without a renderer.
 */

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

export type Segment = {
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
export const planSegments = (
  clips: AlcarazEditClip[],
  fps: number,
): Segment[] =>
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
      // Remotion trims source frames before applying playbackRate, so both
      // endpoints are SOURCE frames and the window is exactly the clip the
      // strategist asked for. Deriving the end from durationInFrames instead
      // mixes output frames into a source measurement: a slowed clip then
      // reads past its own end into the footage that follows it (the next
      // scene replays), and a sped-up clip runs out of source partway and
      // freezes on its last frame.
      mediaTrimBeforeFrame: startFrame,
      mediaTrimAfterFrame: endFrame,
      durationInFrames,
      overlayText: clip.overlayText,
      role: clip.role,
      playbackRate,
    };
  });

export const totalDurationInFrames = (segments: Segment[]): number =>
  segments.reduce((sum, segment) => sum + segment.durationInFrames, 0);

/* ----------------------------------------------------------- channel mark */
/** Seconds the @alcarazattack handle stays on screen. */
export const CHANNEL_MARK_SECONDS = 5;
/** Seconds the handle spends fading in, and again fading out. */
export const CHANNEL_MARK_FADE_SECONDS = 0.4;
/** Gap between the bottom of the top letterbox bar and the top of the handle. */
export const CHANNEL_MARK_TOP_PADDING = 40;

/**
 * Frames the handle is mounted for: five seconds, or the whole edit when the
 * edit is shorter than that.
 */
export const channelMarkFrames = (
  compositionDurationInFrames: number,
  fps: number,
): number =>
  Math.max(
    1,
    Math.min(
      Math.round(CHANNEL_MARK_SECONDS * fps),
      compositionDurationInFrames,
    ),
  );

/**
 * Distance from the top of the canvas to the top of the handle. Anchored to the
 * measured bar so the mark lands inside the picture on every source aspect —
 * a hardcoded offset would sit on the black as soon as the bar height changed.
 */
export const channelMarkTopOffset = (letterboxHeight: number): number =>
  Math.max(0, letterboxHeight) + CHANNEL_MARK_TOP_PADDING;
