/**
 * Measure the sign-off's lockup in a rendered still.
 *
 * The design targets a 24px cap height in the 1080x1920 canvas, on one line.
 * That is a claim about pixels, so it gets checked against pixels rather than
 * against the constants that were supposed to produce it. A second band means
 * something is rendering that should not be.
 *
 * Usage: node scripts/measureMark.mjs <png> [alphaThreshold] [x0..x1]
 *
 * The third argument restricts the scan to a column range, which is how the
 * cap height gets measured without the bar — it overshoots the caps top and
 * bottom, so any row band that contains it reports the bar's height instead.
 *
 * The PNG is decoded here rather than through pngjs. The plan reached for
 * pngjs, but node_modules is a symlink to the main checkout and installing
 * into it to measure a still would leave the pipeline's tree dirty. A
 * non-interlaced 8-bit PNG is zlib plus five filter cases, so it is cheaper to
 * read it than to take the dependency.
 */
import { readFileSync } from "node:fs";
import { inflateSync } from "node:zlib";

/* ------------------------------------------------------------ png decode */

/** Channels per pixel, by PNG colour type. */
const CHANNELS = { 0: 1, 2: 3, 3: 1, 4: 2, 6: 4 };

const paeth = (a, b, c) => {
  const p = a + b - c;
  const pa = Math.abs(p - a);
  const pb = Math.abs(p - b);
  const pc = Math.abs(p - c);
  if (pa <= pb && pa <= pc) return a;
  return pb <= pc ? b : c;
};

/** Decode a non-interlaced 8-bit PNG to {width, height, data} in RGBA order. */
const readPng = (buffer) => {
  if (buffer.readUInt32BE(0) !== 0x89504e47) {
    throw new Error("not a PNG");
  }
  let width = 0;
  let height = 0;
  let depth = 0;
  let colorType = 0;
  const idat = [];
  let offset = 8;
  while (offset < buffer.length) {
    const length = buffer.readUInt32BE(offset);
    const type = buffer.toString("ascii", offset + 4, offset + 8);
    const body = buffer.subarray(offset + 8, offset + 8 + length);
    if (type === "IHDR") {
      width = body.readUInt32BE(0);
      height = body.readUInt32BE(4);
      depth = body[8];
      colorType = body[9];
      if (depth !== 8) throw new Error(`unsupported bit depth ${depth}`);
      if (body[12] !== 0) throw new Error("interlaced PNGs not supported");
    } else if (type === "IDAT") {
      idat.push(body);
    } else if (type === "IEND") {
      break;
    }
    offset += length + 12;
  }

  const channels = CHANNELS[colorType];
  if (!channels || colorType === 3) {
    throw new Error(`unsupported colour type ${colorType}`);
  }
  const raw = inflateSync(Buffer.concat(idat));
  const stride = width * channels;
  const out = Buffer.alloc(width * height * 4);
  let prior = Buffer.alloc(stride);

  for (let y = 0; y < height; y++) {
    const filter = raw[y * (stride + 1)];
    const line = Buffer.from(
      raw.subarray(y * (stride + 1) + 1, (y + 1) * (stride + 1)),
    );
    for (let x = 0; x < stride; x++) {
      const left = x >= channels ? line[x - channels] : 0;
      const up = prior[x];
      const upLeft = x >= channels ? prior[x - channels] : 0;
      if (filter === 1) line[x] = (line[x] + left) & 0xff;
      else if (filter === 2) line[x] = (line[x] + up) & 0xff;
      else if (filter === 3) line[x] = (line[x] + ((left + up) >> 1)) & 0xff;
      else if (filter === 4)
        line[x] = (line[x] + paeth(left, up, upLeft)) & 0xff;
      else if (filter !== 0) throw new Error(`bad filter ${filter}`);
    }
    for (let x = 0; x < width; x++) {
      const s = x * channels;
      const d = (y * width + x) << 2;
      if (channels >= 3) {
        out[d] = line[s];
        out[d + 1] = line[s + 1];
        out[d + 2] = line[s + 2];
        out[d + 3] = channels === 4 ? line[s + 3] : 255;
      } else {
        out[d] = out[d + 1] = out[d + 2] = line[s];
        out[d + 3] = channels === 2 ? line[s + 1] : 255;
      }
    }
    prior = line;
  }
  return { width, height, data: out };
};

/* --------------------------------------------------------------- measure */

const [, , file, thresholdArg, rangeArg] = process.argv;
if (!file) {
  console.error("usage: node scripts/measureMark.mjs <png> [threshold] [x0..x1]");
  process.exit(1);
}
const threshold = Number(thresholdArg ?? 40);

const png = readPng(readFileSync(file));
const [xFrom, xTo] = rangeArg
  ? rangeArg.split("..").map(Number)
  : [0, png.width - 1];

/** A pixel counts as ink when it is both opaque enough and bright enough. */
const inkAt = (x, y) => {
  const i = (png.width * y + x) << 2;
  const alpha = png.data[i + 3];
  const luma =
    0.299 * png.data[i] + 0.587 * png.data[i + 1] + 0.114 * png.data[i + 2];
  return alpha > threshold && luma > threshold;
};

/** Collapse a boolean array into its runs of true, as [start, end] pairs. */
const runsOf = (flags) => {
  const runs = [];
  let start = null;
  for (let i = 0; i < flags.length; i++) {
    if (flags[i] && start === null) start = i;
    else if (!flags[i] && start !== null) {
      runs.push([start, i - 1]);
      start = null;
    }
  }
  if (start !== null) runs.push([start, flags.length - 1]);
  return runs;
};

const rowInked = [];
for (let y = 0; y < png.height; y++) {
  let count = 0;
  for (let x = xFrom; x <= xTo; x++) {
    if (inkAt(x, y)) count++;
  }
  rowInked.push(count > 0);
}
const bands = runsOf(rowInked);

const colInked = [];
for (let x = 0; x < png.width; x++) {
  let count = 0;
  for (let y = 0; y < png.height; y++) {
    if (inkAt(x, y)) count++;
  }
  colInked.push(count > 0);
}
const columns = runsOf(colInked);

const range = rangeArg ? `, x ${xFrom}..${xTo}` : "";
console.log(`${file} (${png.width}x${png.height}, threshold ${threshold}${range})`);
console.log(`  bands: ${bands.length}`);
for (const [top, bottom] of bands) {
  console.log(`  band y ${top}..${bottom}  height ${bottom - top + 1}`);
}
for (let i = 1; i < bands.length; i++) {
  console.log(`  gap ${i}: ${bands[i][0] - bands[i - 1][1] - 1}px`);
}
if (columns.length > 0) {
  const left = columns[0][0];
  const right = columns[columns.length - 1][1];
  console.log(`  column runs: ${columns.length}`);
  console.log(`  ink spans x ${left}..${right}  width ${right - left + 1}`);
  for (const [from, to] of columns.slice(0, 20)) {
    console.log(`    run x ${from}..${to}  width ${to - from + 1}`);
  }
}
