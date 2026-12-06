/**
 * Pure layout and timing maths for VoicedEdit.
 *
 * No React or Remotion imports, so the crop, caption and ducking decisions can
 * be tested directly with `node --test`.
 */

import { planSegments, type Segment } from "./editTiming.ts";

export const VOICED_FPS = 30;
export const VOICED_WIDTH = 1080;
export const VOICED_HEIGHT = 1920;

/** The 4:5 picture band, centred vertically; the bars above and below hold text. */
export const BAND = {
  width: VOICED_WIDTH,
  height: 1350,
  top: (VOICED_HEIGHT - 1350) / 2,
} as const;
export const BAND_ASPECT = BAND.width / BAND.height;

/* ------------------------------------------------------------------ types */
export type VoicedClip = {
  startInSeconds: number;
  endInSeconds: number;
  playbackRate: number;
  /** The single permitted second showing of a moment. */
  replay?: boolean;
};

export type CropKeyframe = {
  /** Source time in seconds. */
  t: number;
  /** Crop centre as a fraction of source width / height. */
  cx: number;
  cy: number;
  /** Show the whole source frame here instead of the crop. */
  letterbox: boolean;
};

export type CropTrack = {
  /** Punch-in beyond the 4:5 cover crop; 1 = the largest 4:5 window. */
  zoom: number;
  keyframes: CropKeyframe[];
  /** Coarse player positions from the tracker; null entries mean unsure. */
  players?: PlayerKeyframe[];
};

export type VoicedLabel = {
  /** Upper-cased on screen; a "/" starts a new line. */
  text: string;
  highlightWord: string | null;
  startSec: number;
  durationSec: number;
};

export type CaptionWord = {
  word: string;
  startSec: number;
  endSec: number;
};

export type Rect = { x: number; y: number; w: number; h: number };

/* --------------------------------------------------------------- segments */
export const planVoicedSegments = (clips: VoicedClip[], fps: number): Segment[] =>
  planSegments(
    clips.map((clip) => ({
      startInSeconds: clip.startInSeconds,
      endInSeconds: clip.endInSeconds,
      playbackRate: clip.playbackRate,
      overlayText: null,
      role: clip.replay ? ("replay" as const) : ("primary" as const),
    })),
    fps,
  );

/** Source time shown at a frame inside a segment. */
export const sourceTimeAt = (
  segment: Segment,
  localFrame: number,
  fps: number,
): number => (segment.startFrame + localFrame * segment.playbackRate) / fps;

/* ------------------------------------------------------------------- crop */
export const fullFrame = (srcW: number, srcH: number): Rect => ({
  x: 0,
  y: 0,
  w: srcW,
  h: srcH,
});

/** The 4:5 window at a given zoom, centred on (cx, cy) and kept inside the source. */
export const coverCrop = (
  srcW: number,
  srcH: number,
  zoom: number,
  cx: number,
  cy: number,
): Rect => {
  const z = Math.max(1, zoom);
  const coverW = srcW / srcH > BAND_ASPECT ? srcH * BAND_ASPECT : srcW;
  const w = coverW / z;
  const h = w / BAND_ASPECT;
  const clamp = (v: number, lo: number, hi: number) =>
    Math.min(hi, Math.max(lo, v));
  const x = clamp(cx * srcW - w / 2, 0, srcW - w);
  const y = clamp(cy * srcH - h / 2, 0, srcH - h);
  return { x, y, w, h };
};

const keyframeRect = (
  k: CropKeyframe,
  zoom: number,
  srcW: number,
  srcH: number,
): Rect =>
  k.letterbox ? fullFrame(srcW, srcH) : coverCrop(srcW, srcH, zoom, k.cx, k.cy);

const lerp = (a: number, b: number, p: number) => a + (b - a) * p;

/**
 * Source rectangle to show at source time `t`. Interpolating whole rectangles
 * means a switch between follow and letterbox reads as a quick zoom, not a jump.
 * A null or empty track is the letterbox fallback.
 */
export const cropRectAt = (
  track: CropTrack | null,
  t: number,
  srcW: number,
  srcH: number,
): Rect => {
  if (!track || track.keyframes.length === 0) return fullFrame(srcW, srcH);
  const ks = track.keyframes;
  if (t <= ks[0].t) return keyframeRect(ks[0], track.zoom, srcW, srcH);
  const last = ks[ks.length - 1];
  if (t >= last.t) return keyframeRect(last, track.zoom, srcW, srcH);
  let hi = 1;
  while (ks[hi].t < t) hi++;
  const a = ks[hi - 1];
  const b = ks[hi];
  const p = b.t === a.t ? 1 : (t - a.t) / (b.t - a.t);
  const ra = keyframeRect(a, track.zoom, srcW, srcH);
  const rb = keyframeRect(b, track.zoom, srcW, srcH);
  return {
    x: lerp(ra.x, rb.x, p),
    y: lerp(ra.y, rb.y, p),
    w: lerp(ra.w, rb.w, p),
    h: lerp(ra.h, rb.h, p),
  };
};

/**
 * Where to draw the whole source so `rect` is contained, centred, in the band.
 * Coordinates are relative to the band's top-left corner.
 */
export const placeInBand = (
  rect: Rect,
  srcW: number,
  srcH: number,
): { left: number; top: number; width: number; height: number } => {
  const scale = Math.min(BAND.width / rect.w, BAND.height / rect.h);
  return {
    left: (BAND.width - rect.w * scale) / 2 - rect.x * scale,
    top: (BAND.height - rect.h * scale) / 2 - rect.y * scale,
    width: srcW * scale,
    height: srcH * scale,
  };
};

/* ----------------------------------------------------------------- labels */
export const LABEL_FADE_IN_SEC = 0.15;
export const LABEL_FADE_OUT_SEC = 0.2;

export type LabelToken = { text: string; highlight: boolean };

/** Lines of upper-cased tokens; the highlight word may span several tokens. */
export const labelLines = (
  text: string,
  highlightWord: string | null,
): LabelToken[][] => {
  const highlight = new Set(
    (highlightWord ?? "")
      .toUpperCase()
      .split(/\s+/)
      .filter(Boolean),
  );
  return text
    .toUpperCase()
    .split("/")
    .map((line) => line.trim())
    .filter(Boolean)
    .map((line) =>
      line.split(/\s+/).map((word) => ({
        text: word,
        highlight: highlight.has(word.replace(/[^A-Z0-9'-]/g, "")),
      })),
    );
};

export const LABEL_MAX_FONT = 84;
export const LABEL_MIN_FONT = 44;
/** Usable label width inside the 1080 frame. */
export const LABEL_MAX_WIDTH = 960;
export const LABEL_LETTER_SPACING_EM = 0.012;
const SPACE_EM = 0.33;

/**
 * Advance width of one character of the heavy caps face, in em. A coarse table
 * that errs wide so the estimate never undershoots and wraps; the label also
 * sets white-space: nowrap.
 */
export const charWidthEm = (ch: string): number => {
  if (ch === " ") return SPACE_EM;
  if ("IJ1*.,'!:;|".includes(ch)) return 0.45;
  if ("MW".includes(ch)) return 1.0;
  return 0.8;
};

export const lineWidthEm = (line: LabelToken[]): number => {
  const text = line.map((t) => t.text).join(" ");
  let em = 0;
  for (const ch of text) em += charWidthEm(ch) + LABEL_LETTER_SPACING_EM;
  return em;
};

/** Largest font size (within bounds) at which every label line fits on one line. */
export const labelFontSize = (
  lines: LabelToken[][],
  maxWidth = LABEL_MAX_WIDTH,
): number => {
  const widest = Math.max(0, ...lines.map(lineWidthEm));
  if (widest === 0) return LABEL_MAX_FONT;
  return Math.max(
    LABEL_MIN_FONT,
    Math.min(LABEL_MAX_FONT, Math.floor(maxWidth / widest)),
  );
};

/** 0..1 visibility of a label at time `t`. */
export const labelOpacity = (label: VoicedLabel, t: number): number => {
  const end = label.startSec + label.durationSec;
  if (t < label.startSec || t >= end) return 0;
  const fadeIn = Math.min(1, (t - label.startSec) / LABEL_FADE_IN_SEC);
  const fadeOut = Math.min(1, (end - t) / LABEL_FADE_OUT_SEC);
  return Math.max(0, Math.min(fadeIn, fadeOut));
};

/* --------------------------------------------------------------- captions */
export const CAPTION_MAX_WORDS = 4;
export const CAPTION_MAX_GAP_SEC = 0.45;
export const CAPTION_HOLD_SEC = 0.3;

/** Group words into short on-screen pages, breaking on pauses and at sentence ends. */
export const captionPages = (
  words: CaptionWord[],
  maxWords = CAPTION_MAX_WORDS,
  maxGap = CAPTION_MAX_GAP_SEC,
): CaptionWord[][] => {
  const pages: CaptionWord[][] = [];
  let page: CaptionWord[] = [];
  for (const word of words) {
    const prev = page[page.length - 1];
    const breakHere =
      page.length >= maxWords ||
      (prev !== undefined &&
        (word.startSec - prev.endSec > maxGap || /[.!?]$/.test(prev.word)));
    if (breakHere && page.length > 0) {
      pages.push(page);
      page = [];
    }
    page.push(word);
  }
  if (page.length > 0) pages.push(page);
  return pages;
};

/**
 * The page on screen at `t` and the index of the spoken word in it (-1 while
 * holding after the last word). A page holds briefly after its last word
 * unless the next page has started.
 */
export const captionAt = (
  pages: CaptionWord[][],
  t: number,
): { page: CaptionWord[]; activeIndex: number } | null => {
  for (let i = 0; i < pages.length; i++) {
    const page = pages[i];
    const start = page[0].startSec;
    const nextStart = i + 1 < pages.length ? pages[i + 1][0].startSec : Infinity;
    const end = Math.min(page[page.length - 1].endSec + CAPTION_HOLD_SEC, nextStart);
    if (t >= start && t < end) {
      let activeIndex = -1;
      for (let w = 0; w < page.length; w++) {
        if (t >= page[w].startSec && t < page[w].endSec) activeIndex = w;
      }
      if (activeIndex === -1) {
        // Between words: keep the last word that started lit until the hold.
        for (let w = page.length - 1; w >= 0; w--) {
          if (t >= page[w].startSec && t < page[w].endSec + CAPTION_MAX_GAP_SEC) {
            activeIndex = w;
            break;
          }
        }
      }
      return { page, activeIndex };
    }
  }
  return null;
};

/* ------------------------------------------------------------------ audio */
export const DUCK_RAMP_SEC = 0.25;

/**
 * Source audio gain at `t`: full volume, ramped down to `underVoice` while the
 * voice is speaking (any caption word within the ramp).
 */
export const sourceGainAt = (
  t: number,
  words: CaptionWord[],
  hasVoice: boolean,
  underVoice: number,
): number => {
  if (!hasVoice || words.length === 0) return 1;
  let distance = Infinity;
  for (const w of words) {
    if (t >= w.startSec && t < w.endSec) return underVoice;
    distance = Math.min(distance, Math.abs(t - w.startSec), Math.abs(t - w.endSec));
  }
  if (distance >= DUCK_RAMP_SEC) return 1;
  return underVoice + (1 - underVoice) * (distance / DUCK_RAMP_SEC);
};

/* ------------------------------------------------------------------ beats */
export type Beat = { timeSec: number; strength: number };

/** Placeholder grid until the music manifest supplies real beats: every 4th beat is strong. */
export const beatGrid = (
  bpm: number,
  durationSec: number,
  offsetSec = 0,
  strongEvery = 4,
): Beat[] => {
  if (bpm <= 0) return [];
  const step = 60 / bpm;
  const beats: Beat[] = [];
  for (let i = 0; offsetSec + i * step <= durationSec + 1e-9; i++) {
    beats.push({
      timeSec: Math.round((offsetSec + i * step) * 1000) / 1000,
      strength: i % strongEvery === 0 ? 1 : 0.5,
    });
  }
  return beats;
};

export const BEAT_SNAP_SEC = 0.25;

/** The nearest beat if it is within `tolerance`, otherwise `t` unchanged. */
export const snapToBeat = (
  t: number,
  beats: Beat[],
  tolerance = BEAT_SNAP_SEC,
): number => {
  let best = t;
  let bestDistance = Infinity;
  for (const beat of beats) {
    const d = Math.abs(beat.timeSec - t);
    if (d < bestDistance) {
      bestDistance = d;
      best = beat.timeSec;
    }
  }
  return bestDistance <= tolerance ? best : t;
};

/* ------------------------------------------------------------- punch-ins */
export const PUNCH_PEAK = 1.08;
export const PUNCH_FRAMES = 8;
const PUNCH_RISE_FRAMES = 3;
export const PUNCH_MIN_GAP_SEC = 2;

/** Strong beats, at least `minGap` apart, that are not inside `avoid` windows. */
export const selectPunchBeats = (
  beats: Beat[],
  minGap = PUNCH_MIN_GAP_SEC,
  avoid: Array<{ startSec: number; endSec: number }> = [],
): number[] => {
  const times: number[] = [];
  for (const beat of beats) {
    if (beat.strength < 1) continue;
    if (avoid.some((w) => beat.timeSec >= w.startSec && beat.timeSec < w.endSec)) continue;
    const last = times[times.length - 1];
    if (last === undefined || beat.timeSec - last >= minGap - 1e-9) {
      times.push(beat.timeSec);
    }
  }
  return times;
};

/** Zoom multiplier at output time `t`: a quick rise to PUNCH_PEAK and an eased fall. */
export const punchScaleAt = (t: number, punches: number[], fps: number): number => {
  let scale = 1;
  for (const p of punches) {
    const f = (t - p) * fps;
    if (f < 0 || f >= PUNCH_FRAMES) continue;
    const shape =
      f < PUNCH_RISE_FRAMES
        ? f / PUNCH_RISE_FRAMES
        : 1 - (f - PUNCH_RISE_FRAMES) / (PUNCH_FRAMES - PUNCH_RISE_FRAMES);
    const eased = Math.sin((Math.max(0, shape) * Math.PI) / 2);
    scale = Math.max(scale, 1 + (PUNCH_PEAK - 1) * eased);
  }
  return scale;
};

/** Shrink `rect` about its centre by `scale` and keep it inside the source. */
export const punchRect = (rect: Rect, scale: number, srcW: number, srcH: number): Rect => {
  const s = Math.max(1, scale);
  const w = rect.w / s;
  const h = rect.h / s;
  const cx = rect.x + rect.w / 2;
  const cy = rect.y + rect.h / 2;
  const x = Math.min(srcW - w, Math.max(0, cx - w / 2));
  const y = Math.min(srcH - h, Math.max(0, cy - h / 2));
  return { x, y, w, h };
};

/* -------------------------------------------------------------- slow-mo */
export type SlowMo = { startSec: number; endSec: number; rate: number };
export const SLOW_MO_MIN_RATE = 0.5;
export const OUTPUT_MIN_SEC = 20;
export const OUTPUT_MAX_SEC = 45;

/**
 * Split clips at slow-motion windows (source time) so each piece plays once,
 * in order, at its own rate. Nothing is repeated.
 */
export const applySlowMo = (clips: VoicedClip[], slowMo: SlowMo[]): VoicedClip[] => {
  const windows = [...slowMo]
    .filter((w) => w.endSec > w.startSec)
    .sort((a, b) => a.startSec - b.startSec);
  const out: VoicedClip[] = [];
  for (const clip of clips) {
    let cursor = clip.startInSeconds;
    for (const w of windows) {
      const start = Math.max(w.startSec, cursor);
      const end = Math.min(w.endSec, clip.endInSeconds);
      if (end <= start) continue;
      if (start > cursor) {
        out.push({ startInSeconds: cursor, endInSeconds: start, playbackRate: clip.playbackRate });
      }
      out.push({
        startInSeconds: start,
        endInSeconds: end,
        playbackRate: Math.max(SLOW_MO_MIN_RATE, Math.min(1, w.rate)),
      });
      cursor = end;
    }
    if (cursor < clip.endInSeconds) {
      out.push({ startInSeconds: cursor, endInSeconds: clip.endInSeconds, playbackRate: clip.playbackRate });
    }
  }
  return out;
};

export const outputDurationSec = (clips: VoicedClip[], fps: number): number =>
  planVoicedSegments(clips, fps).reduce((sum, s) => sum + s.durationInFrames, 0) / fps;

/** Output-timeline second at which a source second plays, or null if it is not in the edit. */
export const sourceToOutputSec = (
  segments: Segment[],
  fps: number,
  sourceSec: number,
): number | null => {
  let start = 0;
  for (const s of segments) {
    if (s.role === "replay") {
      start += s.durationInFrames;
      continue;
    }
    const srcStart = s.startFrame / fps;
    const srcEnd = srcStart + (s.durationInFrames * s.playbackRate) / fps;
    if (sourceSec >= srcStart && sourceSec < srcEnd) {
      return (start + ((sourceSec - srcStart) / s.playbackRate) * fps) / fps;
    }
    start += s.durationInFrames;
  }
  return null;
};

/** Output-time windows of slowed segments, for keeping punch-ins out of them. */
export const slowWindows = (
  segments: Segment[],
  fps: number,
): Array<{ startSec: number; endSec: number }> => {
  const out: Array<{ startSec: number; endSec: number }> = [];
  let start = 0;
  for (const s of segments) {
    if (s.playbackRate < 1) {
      out.push({ startSec: start / fps, endSec: (start + s.durationInFrames) / fps });
    }
    start += s.durationInFrames;
  }
  return out;
};

/* --------------------------------------------------------------- flashes */
export const FLASH_FRAMES = 6;
export const FLASH_PEAK = 0.5;

/**
 * Flash moments on the output timeline: every segment boundary plus the
 * source's own cuts, each snapped to a beat within BEAT_SNAP_SEC, and merged
 * when closer than half a second.
 */
export const flashTimes = (
  segments: Segment[],
  fps: number,
  sourceCutsSec: number[],
  beats: Beat[],
): number[] => {
  const raw: number[] = [];
  let start = 0;
  segments.forEach((s, i) => {
    if (i > 0) raw.push(start / fps);
    start += s.durationInFrames;
  });
  for (const cut of sourceCutsSec) {
    const t = sourceToOutputSec(segments, fps, cut);
    if (t !== null && t > 0) raw.push(t);
  }
  const snapped = raw.map((t) => snapToBeat(t, beats)).sort((a, b) => a - b);
  const merged: number[] = [];
  for (const t of snapped) {
    if (merged.length === 0 || t - merged[merged.length - 1] >= 0.5) merged.push(t);
  }
  return merged;
};

/** White-flash opacity at `t`: instant peak, linear fade over FLASH_FRAMES. */
export const flashOpacityAt = (t: number, flashes: number[], fps: number): number => {
  let o = 0;
  for (const f of flashes) {
    const frames = (t - f) * fps;
    if (frames < 0 || frames >= FLASH_FRAMES) continue;
    o = Math.max(o, FLASH_PEAK * (1 - frames / FLASH_FRAMES));
  }
  return o;
};

/* ------------------------------------------------------------- name tags */
export type PlayerPoint = { x: number; y: number };
export type PlayerKeyframe = { t: number; near: PlayerPoint | null; far: PlayerPoint | null };
export type NameTag = {
  /** Must come from grounded match facts, never from a transcript. */
  name: string;
  flag: string;
  side: "near" | "far";
  startSec: number;
  durationSec: number;
  /** The source already burns in a tag for this player: draw none, never a duplicate. */
  sourceAlreadyLabels?: boolean;
};

/**
 * Interpolated player position at source time `t`. Null when either
 * neighbouring keyframe is unsure, or `t` is outside the track: unsure means
 * hide, never guess.
 */
export const playerAt = (
  players: PlayerKeyframe[] | undefined,
  side: "near" | "far",
  t: number,
): PlayerPoint | null => {
  if (!players || players.length === 0) return null;
  if (t < players[0].t || t > players[players.length - 1].t) return null;
  let hi = 0;
  while (hi < players.length - 1 && players[hi].t < t) hi++;
  const b = players[hi];
  const a = hi > 0 ? players[hi - 1] : b;
  const pa = a[side];
  const pb = b[side];
  if (!pa || !pb) return null;
  const p = b.t === a.t ? 1 : (t - a.t) / (b.t - a.t);
  return { x: lerp(pa.x, pb.x, p), y: lerp(pa.y, pb.y, p) };
};

/** Composition pixel position of a source point, or null if it is outside the visible band. */
export const sourceToScreen = (
  point: PlayerPoint,
  rect: Rect,
  srcW: number,
  srcH: number,
): { x: number; y: number } | null => {
  const place = placeInBand(rect, srcW, srcH);
  const x = place.left + point.x * place.width;
  const y = BAND.top + place.top + point.y * place.height;
  if (x < 0 || x > BAND.width || y < BAND.top || y > BAND.top + BAND.height) return null;
  return { x, y };
};

export const TAG_FONT = 40;
export const TAG_HEIGHT = 52;
export const TAG_GAP = 34;
/** Tags sit this far above the player's motion centre, at about head height. */
export const TAG_LIFT = 120;
/** Keep this much clear above the captions band. */
export const TAG_BOTTOM_MARGIN = 40;
export const TAG_FADE_SEC = 0.25;

export const tagWidth = (tag: NameTag): number =>
  Math.ceil(tag.name.length * 0.72 * TAG_FONT + 1.6 * TAG_FONT);

/**
 * Where to draw a tag beside a player: right of them, flipped left if it would
 * leave the frame, clamped inside the picture band so it never reaches the
 * captions band. Null when the player is not on screen.
 */
export const nameTagPlacement = (
  player: { x: number; y: number } | null,
  width: number,
): { left: number; top: number } | null => {
  if (!player) return null;
  let left = player.x + TAG_GAP;
  if (left + width > VOICED_WIDTH - 24) left = player.x - TAG_GAP - width;
  left = Math.max(24, Math.min(VOICED_WIDTH - 24 - width, left));
  const minTop = BAND.top + 16;
  const maxTop = BAND.top + BAND.height - TAG_BOTTOM_MARGIN - TAG_HEIGHT;
  const top = Math.max(minTop, Math.min(maxTop, player.y - TAG_LIFT));
  return { left, top };
};

export const nameTagOpacity = (tag: NameTag, t: number): number => {
  if (tag.sourceAlreadyLabels) return 0;
  const end = tag.startSec + tag.durationSec;
  if (t < tag.startSec || t >= end) return 0;
  return Math.max(0, Math.min(1, (t - tag.startSec) / TAG_FADE_SEC, (end - t) / TAG_FADE_SEC));
};

/* ----------------------------------------------------------------- replay */
export type Replay = { sourceStartSec: number; sourceEndSec: number; rate: number };
export const REPLAY_MIN_RATE = 0.5;

export type EditPlanResult = {
  clips: VoicedClip[];
  /** Seconds of first-time footage: what the minimum-length rule is judged on. */
  primarySec: number;
  totalSec: number;
  replayIncluded: boolean;
  /** Why the plan cannot be used, or null when it can. */
  problem: string | null;
};

const sumSec = (clips: VoicedClip[], fps: number) => outputDurationSec(clips, fps);

/**
 * Slow-mo, then at most one replay, inserted where the closing shot starts
 * (the last source cut inside the clips), or at the very end when there is no
 * such cut. The replay never counts toward OUTPUT_MIN_SEC, so it cannot make a
 * too-short edit pass; it is dropped if it would push the edit past
 * OUTPUT_MAX_SEC.
 */
export const planEdit = (
  clips: VoicedClip[],
  slowMo: SlowMo[],
  replay: Replay | null,
  sourceCutsSec: number[],
  fps: number,
): EditPlanResult => {
  const base = applySlowMo(
    clips.map((c) => ({ ...c, replay: false })),
    slowMo,
  );
  const primarySec = sumSec(base, fps);
  const check = (planned: VoicedClip[], included: boolean): EditPlanResult => {
    const totalSec = sumSec(planned, fps);
    let problem: string | null = null;
    if (primarySec < OUTPUT_MIN_SEC - 1e-9) {
      problem = `first-time footage is ${primarySec.toFixed(2)} s, under ${OUTPUT_MIN_SEC} s`;
    } else if (totalSec > OUTPUT_MAX_SEC + 1e-9) {
      problem = `edit is ${totalSec.toFixed(2)} s, over ${OUTPUT_MAX_SEC} s`;
    }
    return { clips: planned, primarySec, totalSec, replayIncluded: included, problem };
  };
  if (!replay || replay.sourceEndSec <= replay.sourceStartSec) return check(base, false);
  const covered = base.some(
    (c) => replay.sourceStartSec >= c.startInSeconds && replay.sourceEndSec <= c.endInSeconds,
  );
  if (!covered) return check(base, false);
  const replayClip: VoicedClip = {
    startInSeconds: replay.sourceStartSec,
    endInSeconds: replay.sourceEndSec,
    playbackRate: Math.max(REPLAY_MIN_RATE, Math.min(1, replay.rate)),
    replay: true,
  };
  const last = base[base.length - 1];
  const closingCut = [...sourceCutsSec]
    .filter((t) => t > replay.sourceEndSec && t > last.startInSeconds && t < last.endInSeconds)
    .sort((a, b) => b - a)[0];
  let planned: VoicedClip[];
  if (closingCut === undefined) {
    planned = [...base, replayClip];
  } else {
    planned = [
      ...base.slice(0, -1),
      { ...last, endInSeconds: closingCut },
      replayClip,
      { ...last, startInSeconds: closingCut },
    ];
  }
  if (sumSec(planned, fps) > OUTPUT_MAX_SEC + 1e-9) return check(base, false);
  return check(planned, true);
};

/* ------------------------------------------------------- reviewer layout */
/** One "labels higher/lower" press moves labels this far (output pixels). */
export const LABEL_STEP_PX = 110;
/** Labels stay this far inside the video band, whatever the steps say. */
export const LABEL_BAND_MARGIN_PX = 150;
export const CAPTION_BASE_FONT = 66;
/** One "captions bigger/smaller" press scales captions by this fraction. */
export const CAPTION_STEP = 0.15;

const clampSteps = (steps: number, limit: number) =>
  Math.max(-limit, Math.min(limit, Math.round(Number.isFinite(steps) ? steps : 0)));

/** Label centre after the reviewer's higher/lower presses (positive = higher). */
export const labelCentreY = (baseY: number, offsetSteps: number): number => {
  const y = baseY - clampSteps(offsetSteps, 3) * LABEL_STEP_PX;
  return Math.max(BAND.top + LABEL_BAND_MARGIN_PX, Math.min(BAND.top + BAND.height - LABEL_BAND_MARGIN_PX, y));
};

/** Caption size after the reviewer's bigger/smaller presses. */
export const captionFontSize = (scaleSteps: number): number =>
  Math.round(CAPTION_BASE_FONT * (1 + clampSteps(scaleSteps, 2) * CAPTION_STEP));
