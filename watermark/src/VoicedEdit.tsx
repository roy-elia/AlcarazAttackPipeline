import { Audio } from "@remotion/media";
import React, { useMemo } from "react";
import {
  AbsoluteFill,
  CalculateMetadataFunction,
  Easing,
  interpolate,
  OffthreadVideo,
  Series,
  staticFile,
  useCurrentFrame,
  useVideoConfig,
} from "remotion";

import type { Segment } from "./editTiming";
import { totalDurationInFrames } from "./editTiming";
import {
  BAND,
  beatGrid,
  captionAt,
  flashOpacityAt,
  flashTimes,
  FLASH_PEAK,
  nameTagOpacity,
  nameTagPlacement,
  playerAt,
  punchRect,
  punchScaleAt,
  selectPunchBeats,
  slowWindows,
  sourceToScreen,
  TAG_FONT,
  TAG_HEIGHT,
  tagWidth,
  captionPages,
  cropRectAt,
  LABEL_LETTER_SPACING_EM,
  LABEL_MAX_WIDTH,
  labelFontSize,
  labelCentreY,
  captionFontSize,
  labelLines,
  labelOpacity,
  placeInBand,
  planEdit,
  planVoicedSegments,
  sourceGainAt,
  sourceTimeAt,
  VOICED_FPS,
  VOICED_HEIGHT,
  VOICED_WIDTH,
  type Beat,
  type CaptionWord,
  type CropTrack,
  type NameTag,
  type Replay,
  type SlowMo,
  type VoicedClip,
  type VoicedLabel,
} from "./voicedTiming";

export { VOICED_FPS, VOICED_HEIGHT, VOICED_WIDTH };
export type { Beat, CaptionWord, CropTrack, NameTag, Replay, SlowMo, VoicedClip, VoicedLabel };

/* ------------------------------------------------------------------ style */
const FONT = "'Arial Black', 'Helvetica Neue', Arial, sans-serif";
const WHITE = "#FFFFFF";
const HIGHLIGHT = "#FFE14D";
const glow = (color: string, strength = 1) =>
  [
    `0 0 ${10 * strength}px ${color}`,
    `0 0 ${24 * strength}px ${color}`,
    "0 4px 10px rgba(0,0,0,0.85)",
  ].join(", ");
/** Labels glow harder than captions: four halo layers plus a drop shadow. */
const labelGlow = (color: string) =>
  [
    `0 0 6px ${color}`,
    `0 0 16px ${color}`,
    `0 0 34px ${color}`,
    `0 0 64px ${color}`,
    "0 5px 12px rgba(0,0,0,0.9)",
  ].join(", ");

/** Labels sit a little above the band's middle, where the net usually is. */
const LABEL_CENTRE_Y = BAND.top + BAND.height * 0.44;
/** Captions sit in the lower bar, centred in it. */
const CAPTION_CENTRE_Y = BAND.top + BAND.height + BAND.top / 2;

/* ------------------------------------------------------------------ props */
export type VoicedEditProps = {
  sourceSrc: string;
  sourceWidth: number;
  sourceHeight: number;
  clips: VoicedClip[];
  /** Follow-cam crop; null shows the whole source letterboxed in the band. */
  cropTrack: CropTrack | null;
  labels: VoicedLabel[];
  /** Word timings on the edit's timeline, for the voice captions. */
  captionWords: CaptionWord[];
  voiceSrc: string | null;
  musicSrc: string | null;
  musicVolume: number;
  /** Where in the track the edit starts (seconds), so its drop lands on the key moment. */
  musicStartSec: number;
  /** Music gain multiplier while the voice speaks (0..1). */
  musicVolumeUnderVoice: number;
  /** Source audio gain while the voice speaks (0..1). */
  sourceVolumeUnderVoice: number;
  /** Music tempo; beats come from the music manifest, or a placeholder grid. */
  bpm: number;
  beats: Beat[];
  /** Source-time windows to play slowed; each plays once, never replayed. */
  slowMo: SlowMo[];
  /** The source's own shot changes (source seconds), for flashes. */
  sourceCutsSec: number[];
  /** Player tags; names must come from grounded match facts, never a transcript. */
  nameTags: NameTag[];
  /** One slowed replay of the key shot before the closing shot, or null for none. */
  replay: Replay | null;
  /** Reviewer "labels higher/lower" presses; positive moves labels up. */
  labelOffsetSteps: number;
  /** Reviewer "captions bigger/smaller" presses. */
  captionScaleSteps: number;
};

export const DEFAULT_VOICED_EDIT_PROPS: VoicedEditProps = {
  sourceSrc: "voiced-sample.mp4",
  sourceWidth: 1080,
  sourceHeight: 1440,
  clips: [{ startInSeconds: 0, endInSeconds: 35.5, playbackRate: 1 }],
  cropTrack: null,
  labels: [
    { text: "*GOLD MEDAL MATCH*", highlightWord: "GOLD", startSec: 0.6, durationSec: 1.8 },
    { text: "WHAT A / RALLY", highlightWord: "RALLY", startSec: 31.5, durationSec: 1.8 },
  ],
  captionWords: [],
  voiceSrc: null,
  musicSrc: null,
  musicVolume: 0.35,
  musicStartSec: 0,
  musicVolumeUnderVoice: 0.35,
  sourceVolumeUnderVoice: 0.3,
  bpm: 120,
  beats: beatGrid(120, 45),
  slowMo: [],
  sourceCutsSec: [],
  nameTags: [],
  replay: null,
  labelOffsetSteps: 0,
  captionScaleSteps: 0,
};

/** The edit's clips; throws (fails the render) when the plan breaks a duration rule. */
const plannedClips = (props: VoicedEditProps, fps: number): VoicedClip[] => {
  const plan = planEdit(props.clips, props.slowMo, props.replay, props.sourceCutsSec, fps);
  if (plan.problem) throw new Error(`VoicedEdit plan rejected: ${plan.problem}`);
  return plan.clips;
};

export const calculateVoicedEditMetadata: CalculateMetadataFunction<
  VoicedEditProps
> = async ({ props }) => ({
  durationInFrames: Math.max(
    1,
    totalDurationInFrames(planVoicedSegments(plannedClips(props, VOICED_FPS), VOICED_FPS)),
  ),
});

/* ---------------------------------------------------------------- picture */
const VIGNETTE =
  "radial-gradient(ellipse 75% 70% at 50% 48%, rgba(0,0,0,0) 55%, rgba(0,0,0,0.42) 100%)";
const GRADE = "contrast(1.08) saturate(1.06)";

type EditPlan = { punches: number[]; flashes: number[] };

const Tag: React.FC<{
  tag: NameTag;
  tOut: number;
  screen: { x: number; y: number } | null;
}> = ({ tag, tOut, screen }) => {
  const opacity = nameTagOpacity(tag, tOut);
  const width = tagWidth(tag);
  const place = nameTagPlacement(screen, width);
  if (opacity <= 0 || !place) return null;
  return (
    <div
      style={{
        position: "absolute",
        left: place.left,
        top: place.top,
        width,
        height: TAG_HEIGHT,
        opacity,
        display: "flex",
        alignItems: "center",
        gap: 10,
        whiteSpace: "nowrap",
        fontFamily: FONT,
        fontWeight: 900,
        fontSize: TAG_FONT,
        color: WHITE,
        textShadow: glow("rgba(255,255,255,0.6)", 0.8),
      }}
    >
      <span>{tag.name.toUpperCase()}</span>
      <span style={{ fontSize: TAG_FONT * 0.9, textShadow: "none" }}>{tag.flag}</span>
    </div>
  );
};

const FollowVideo: React.FC<{
  segment: Segment;
  segmentStartFrame: number;
  props: VoicedEditProps;
  plan: EditPlan;
}> = ({ segment, segmentStartFrame, props, plan }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const t = sourceTimeAt(segment, frame, fps);
  const tOut = (segmentStartFrame + frame) / fps;
  const followRect = cropRectAt(props.cropTrack, t, props.sourceWidth, props.sourceHeight);
  const rect = punchRect(
    followRect,
    punchScaleAt(tOut, plan.punches, fps),
    props.sourceWidth,
    props.sourceHeight,
  );
  const place = placeInBand(rect, props.sourceWidth, props.sourceHeight);
  const flash = flashOpacityAt(tOut, plan.flashes, fps);
  const hasVoice = props.voiceSrc !== null;
  const slowed = segment.playbackRate < 1;
  return (
    <>
      <div
        style={{
          position: "absolute",
          left: 0,
          top: BAND.top,
          width: BAND.width,
          height: BAND.height,
          overflow: "hidden",
          backgroundColor: "black",
        }}
      >
        <OffthreadVideo
          src={staticFile(props.sourceSrc)}
          trimBefore={segment.mediaTrimBeforeFrame}
          trimAfter={segment.mediaTrimAfterFrame}
          playbackRate={segment.playbackRate}
          volume={(f) =>
            // Slowed audio sounds broken; the music carries slow motion.
            slowed
              ? 0
              : sourceGainAt(
                  (segmentStartFrame + f) / fps,
                  props.captionWords,
                  hasVoice,
                  props.sourceVolumeUnderVoice,
                )
          }
          style={{
            position: "absolute",
            left: place.left,
            top: place.top,
            width: place.width,
            height: place.height,
            maxWidth: "none",
            filter: `${GRADE} blur(${((flash / FLASH_PEAK) * 6).toFixed(2)}px)`,
          }}
        />
        <AbsoluteFill style={{ background: VIGNETTE }} />
        <AbsoluteFill style={{ backgroundColor: "white", opacity: flash }} />
      </div>
      {props.nameTags.map((tag, i) => {
        const player = playerAt(props.cropTrack?.players, tag.side, t);
        const screen = player
          ? sourceToScreen(player, rect, props.sourceWidth, props.sourceHeight)
          : null;
        return <Tag key={i} tag={tag} tOut={tOut} screen={screen} />;
      })}
    </>
  );
};

/* ----------------------------------------------------------------- labels */
const Label: React.FC<{ label: VoicedLabel; t: number; offsetSteps: number }> = ({
  label,
  t,
  offsetSteps,
}) => {
  const opacity = labelOpacity(label, t);
  if (opacity <= 0) return null;
  const lines = labelLines(label.text, label.highlightWord);
  const fontSize = labelFontSize(lines);
  const pop = interpolate(t - label.startSec, [0, 0.18], [0.9, 1], {
    easing: Easing.out(Easing.back(2)),
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  return (
    <div
      style={{
        position: "absolute",
        left: (VOICED_WIDTH - LABEL_MAX_WIDTH) / 2,
        right: (VOICED_WIDTH - LABEL_MAX_WIDTH) / 2,
        top: labelCentreY(LABEL_CENTRE_Y, offsetSteps),
        transform: `translateY(-50%) scale(${pop})`,
        opacity,
        textAlign: "center",
        fontFamily: FONT,
        fontWeight: 900,
        fontSize,
        lineHeight: 1.05,
        letterSpacing: LABEL_LETTER_SPACING_EM * fontSize,
      }}
    >
      {lines.map((line, i) => (
        <div key={i} style={{ whiteSpace: "nowrap" }}>
          {line.map((token, j) => (
            <span
              key={j}
              style={{
                color: token.highlight ? HIGHLIGHT : WHITE,
                textShadow: labelGlow(token.highlight ? "rgba(255,214,40,0.9)" : "rgba(255,255,255,0.75)"),
              }}
            >
              {j > 0 ? " " : ""}
              {token.text}
            </span>
          ))}
        </div>
      ))}
    </div>
  );
};

/* --------------------------------------------------------------- captions */
const Captions: React.FC<{ words: CaptionWord[]; t: number; scaleSteps: number }> = ({
  words,
  t,
  scaleSteps,
}) => {
  const pages = useMemo(() => captionPages(words), [words]);
  const current = captionAt(pages, t);
  if (!current) return null;
  return (
    <div
      style={{
        position: "absolute",
        left: 50,
        right: 50,
        top: CAPTION_CENTRE_Y,
        transform: "translateY(-50%)",
        textAlign: "center",
        fontFamily: FONT,
        fontWeight: 900,
        fontSize: captionFontSize(scaleSteps),
        lineHeight: 1.1,
        textTransform: "uppercase",
      }}
    >
      {current.page.map((w, i) => {
        const active = i === current.activeIndex;
        return (
          <span
            key={`${w.startSec}-${i}`}
            style={{
              display: "inline-block",
              margin: "0 12px",
              color: active ? HIGHLIGHT : WHITE,
              transform: active ? "scale(1.08)" : "scale(1)",
              textShadow: glow(active ? "rgba(255,225,77,0.7)" : "rgba(255,255,255,0.4)", active ? 1 : 0.7),
            }}
          >
            {w.word}
          </span>
        );
      })}
    </div>
  );
};

const Overlays: React.FC<{ props: VoicedEditProps }> = ({ props }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const t = frame / fps;
  return (
    <AbsoluteFill>
      {props.labels.map((label, i) => (
        <Label key={i} label={label} t={t} offsetSteps={props.labelOffsetSteps} />
      ))}
      <Captions words={props.captionWords} t={t} scaleSteps={props.captionScaleSteps} />
    </AbsoluteFill>
  );
};

/* ------------------------------------------------------------- composition */
export const VoicedEdit: React.FC<VoicedEditProps> = (props) => {
  const { fps } = useVideoConfig();
  const segments = useMemo(
    () => planVoicedSegments(plannedClips(props, fps), fps),
    [props, fps],
  );
  const plan = useMemo<EditPlan>(
    () => ({
      punches: selectPunchBeats(props.beats, undefined, slowWindows(segments, fps)),
      flashes: flashTimes(segments, fps, props.sourceCutsSec, props.beats),
    }),
    [segments, fps, props.beats, props.sourceCutsSec],
  );
  const starts = segments.reduce<number[]>(
    (acc, s, i) => [...acc, i === 0 ? 0 : acc[i - 1] + segments[i - 1].durationInFrames],
    [],
  );
  return (
    <AbsoluteFill style={{ backgroundColor: "black" }}>
      <Series>
        {segments.map((segment, i) => (
          <Series.Sequence
            key={i}
            durationInFrames={segment.durationInFrames}
            premountFor={fps}
          >
            <FollowVideo
              segment={segment}
              segmentStartFrame={starts[i]}
              props={props}
              plan={plan}
            />
          </Series.Sequence>
        ))}
      </Series>
      <Overlays props={props} />
      {props.voiceSrc ? <Audio src={staticFile(props.voiceSrc)} /> : null}
      {props.musicSrc ? (
        <Audio
          src={staticFile(props.musicSrc)}
          trimBefore={Math.max(0, Math.round(props.musicStartSec * fps))}
          volume={(f) =>
            props.musicVolume *
            sourceGainAt(
              f / fps,
              props.captionWords,
              props.voiceSrc !== null,
              props.musicVolumeUnderVoice,
            )
          }
        />
      ) : null}
    </AbsoluteFill>
  );
};
