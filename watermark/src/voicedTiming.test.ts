import assert from "node:assert/strict";
import test from "node:test";

import {
  BAND,
  captionAt,
  captionPages,
  coverCrop,
  cropRectAt,
  fullFrame,
  LABEL_MAX_FONT,
  LABEL_MAX_WIDTH,
  LABEL_MIN_FONT,
  labelFontSize,
  labelLines,
  lineWidthEm,
  labelOpacity,
  placeInBand,
  planVoicedSegments,
  sourceGainAt,
  sourceTimeAt,
  type CaptionWord,
  type CropTrack,
  CAPTION_BASE_FONT,
  LABEL_STEP_PX,
  captionFontSize,
  labelCentreY,
} from "./voicedTiming.ts";

const near = (a: number, b: number, eps = 1e-6) =>
  assert.ok(Math.abs(a - b) < eps, `${a} != ${b}`);

test("band is 4:5 and centred in 1080x1920", () => {
  assert.equal(BAND.width / BAND.height, 0.8);
  assert.equal(BAND.top * 2 + BAND.height, 1920);
});

test("cover crop of a 16:9 source is a full-height 4:5 window", () => {
  const r = coverCrop(1920, 1080, 1, 0.5, 0.5);
  near(r.w, 864);
  near(r.h, 1080);
  near(r.x, (1920 - 864) / 2);
});

test("cover crop stays inside the source at the edges", () => {
  const left = coverCrop(1920, 1080, 1, 0, 0.5);
  const right = coverCrop(1920, 1080, 1, 1, 0.5);
  near(left.x, 0);
  near(right.x + right.w, 1920);
});

test("zoom shrinks the window and keeps 4:5", () => {
  const r = coverCrop(1080, 1440, 1.25, 0.5, 0.5);
  near(r.w, 864);
  near(r.h, 1080);
});

test("null track is the letterbox fallback", () => {
  assert.deepEqual(cropRectAt(null, 3, 1920, 1080), fullFrame(1920, 1080));
});

test("track interpolates between keyframes and clamps outside them", () => {
  const track: CropTrack = {
    zoom: 1,
    keyframes: [
      { t: 0, cx: 0.3, cy: 0.5, letterbox: false },
      { t: 2, cx: 0.7, cy: 0.5, letterbox: false },
    ],
  };
  const a = coverCrop(1920, 1080, 1, 0.3, 0.5);
  const b = coverCrop(1920, 1080, 1, 0.7, 0.5);
  near(cropRectAt(track, 1, 1920, 1080).x, (a.x + b.x) / 2);
  near(cropRectAt(track, -1, 1920, 1080).x, a.x);
  near(cropRectAt(track, 9, 1920, 1080).x, b.x);
});

test("switching to letterbox widens the rectangle gradually", () => {
  const track: CropTrack = {
    zoom: 1,
    keyframes: [
      { t: 0, cx: 0.5, cy: 0.5, letterbox: false },
      { t: 1, cx: 0.5, cy: 0.5, letterbox: true },
    ],
  };
  const mid = cropRectAt(track, 0.5, 1920, 1080);
  assert.ok(mid.w > 864 && mid.w < 1920);
});

test("a 4:5 crop fills the band exactly", () => {
  const rect = coverCrop(1920, 1080, 1, 0.5, 0.5);
  const p = placeInBand(rect, 1920, 1080);
  near(p.height, BAND.height);
  near(p.top, 0);
  near(p.left + rect.x * (BAND.height / 1080), 0);
});

test("letterboxed 16:9 is full band width with bars inside the band", () => {
  const p = placeInBand(fullFrame(1920, 1080), 1920, 1080);
  near(p.width, BAND.width);
  near(p.left, 0);
  near(p.height, 607.5);
  near(p.top, (BAND.height - 607.5) / 2);
});

test("source time follows playback rate within a segment", () => {
  const [seg] = planVoicedSegments(
    [{ startInSeconds: 2, endInSeconds: 4, playbackRate: 0.5 }],
    30,
  );
  assert.equal(seg.durationInFrames, 120);
  near(sourceTimeAt(seg, 0, 30), 2);
  near(sourceTimeAt(seg, 60, 30), 3);
});

test("label lines split on slash and mark the highlight word", () => {
  const lines = labelLines("One leg / no problem", "problem");
  assert.equal(lines.length, 2);
  assert.deepEqual(
    lines[1].map((t) => [t.text, t.highlight]),
    [
      ["NO", false],
      ["PROBLEM", true],
    ],
  );
  assert.equal(labelLines("*MATCH POINT*", "POINT")[0][1].highlight, true);
});

test("label fades in and out within its window", () => {
  const label = { text: "X", highlightWord: null, startSec: 1, durationSec: 1.5 };
  assert.equal(labelOpacity(label, 0.9), 0);
  near(labelOpacity(label, 1.075), 0.5);
  assert.equal(labelOpacity(label, 1.8), 1);
  assert.equal(labelOpacity(label, 2.5), 0);
});

const words: CaptionWord[] = [
  { word: "Four", startSec: 0.5, endSec: 0.8 },
  { word: "all", startSec: 0.8, endSec: 1.0 },
  { word: "in", startSec: 1.0, endSec: 1.1 },
  { word: "the", startSec: 1.1, endSec: 1.2 },
  { word: "second.", startSec: 1.2, endSec: 1.6 },
  { word: "Watch", startSec: 2.5, endSec: 2.8 },
];

test("caption pages break at max words, sentence ends and pauses", () => {
  const pages = captionPages(words);
  assert.deepEqual(
    pages.map((p) => p.map((w) => w.word)),
    [["Four", "all", "in", "the"], ["second."], ["Watch"]],
  );
});

test("caption lights the spoken word and holds briefly after", () => {
  const pages = captionPages(words);
  assert.equal(captionAt(pages, 0.85)?.activeIndex, 1);
  assert.equal(captionAt(pages, 1.7)?.page[0].word, "second.");
  assert.equal(captionAt(pages, 2.2), null);
  assert.equal(captionAt(pages, 0.2), null);
});

test("source audio ducks under the voice with a ramp", () => {
  assert.equal(sourceGainAt(0.9, words, true, 0.25), 0.25);
  assert.equal(sourceGainAt(5, words, true, 0.25), 1);
  assert.equal(sourceGainAt(0.9, words, false, 0.25), 1);
  const ramp = sourceGainAt(0.4, words, true, 0.25);
  assert.ok(ramp > 0.25 && ramp < 1);
});

test("long label shrinks to fit one line, short label keeps full size", () => {
  const long = labelLines("*GOLD MEDAL MATCH*", "GOLD");
  const size = labelFontSize(long);
  assert.ok(size < LABEL_MAX_FONT);
  assert.ok(lineWidthEm(long[0]) * size <= LABEL_MAX_WIDTH);
  assert.equal(labelFontSize(labelLines("ACE", null)), LABEL_MAX_FONT);
});

test("multi-line label is sized by its widest line", () => {
  const lines = labelLines("WHAT A / RALLY", "RALLY");
  const size = labelFontSize(lines);
  for (const line of lines) assert.ok(lineWidthEm(line) * size <= LABEL_MAX_WIDTH);
});

test("label font never drops below the minimum", () => {
  const huge = labelLines("SUPERCALIFRAGILISTICEXPIALIDOCIOUS WINNER DOWN THE LINE", null);
  assert.equal(labelFontSize(huge), LABEL_MIN_FONT);
});

test("reviewer layout presses move labels and resize captions within bounds", () => {
  const base = BAND.top + BAND.height * 0.44;
  assert.equal(labelCentreY(base, 0), base);
  assert.equal(labelCentreY(base, 1), base - LABEL_STEP_PX);
  assert.equal(labelCentreY(base, -1), base + LABEL_STEP_PX);
  // Steps beyond three are clamped, and labels never leave the video band.
  assert.equal(labelCentreY(base, 9), labelCentreY(base, 3));
  assert.ok(labelCentreY(base, 3) >= BAND.top + 150);
  assert.ok(labelCentreY(BAND.top + BAND.height - 10, -3) <= BAND.top + BAND.height - 150);
  assert.equal(labelCentreY(base, Number.NaN), base);
  assert.equal(captionFontSize(0), CAPTION_BASE_FONT);
  assert.equal(captionFontSize(1), Math.round(CAPTION_BASE_FONT * 1.15));
  assert.equal(captionFontSize(-2), Math.round(CAPTION_BASE_FONT * 0.7));
  assert.equal(captionFontSize(5), captionFontSize(2));
});
