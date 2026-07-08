// Node render bridge for the Python pipeline.
//
// Reads a job JSON file, bundles the Remotion project, renders the requested
// composition to a local MP4, and prints exactly one JSON result line to
// stdout: {"status":"success","outputPath":...,"durationInFrames":n} or
// {"status":"error","message":...}. Non-zero exit on error.
//
// Uses Remotion's bundled ffmpeg (via @remotion/renderer) — the broken system
// ffmpeg is never invoked. The config file (remotion.config.ts) does not apply
// to these Node APIs, so the tailwind override and overwrite are set here.

import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { bundle } from "@remotion/bundler";
import { renderMedia, selectComposition } from "@remotion/renderer";
import { enableTailwind } from "@remotion/tailwind-v4";

const emit = (payload) => process.stdout.write(JSON.stringify(payload) + "\n");

const main = async () => {
  const jobPath = process.argv[2];
  if (!jobPath) {
    throw new Error("usage: node renderEdit.mjs <job.json>");
  }

  const job = JSON.parse(readFileSync(jobPath, "utf8"));
  const {
    compositionId,
    outputPath,
    publicDir,
    inputProps = {},
    timeoutMs,
    concurrency,
  } = job;

  if (!compositionId || !outputPath) {
    throw new Error("job requires compositionId and outputPath");
  }

  const scriptDir = path.dirname(fileURLToPath(import.meta.url));
  const entryPoint = path.resolve(scriptDir, "..", "src", "index.ts");

  const serveUrl = await bundle({
    entryPoint,
    webpackOverride: enableTailwind,
  });

  // staticFile() resolves against publicDir at render time, so the source MP4
  // downloaded into the per-run directory is used without re-bundling it.
  const publicDirOption = publicDir ? { publicDir } : {};

  const composition = await selectComposition({
    serveUrl,
    id: compositionId,
    inputProps,
    ...publicDirOption,
  });

  await renderMedia({
    composition,
    serveUrl,
    codec: "h264",
    outputLocation: outputPath,
    inputProps,
    overwrite: true,
    ...publicDirOption,
    ...(timeoutMs ? { timeoutInMilliseconds: timeoutMs } : {}),
    ...(concurrency ? { concurrency } : {}),
  });

  emit({
    status: "success",
    outputPath,
    durationInFrames: composition.durationInFrames,
  });
};

main().catch((error) => {
  emit({
    status: "error",
    message: String(error && error.stack ? error.stack : error),
  });
  process.exit(1);
});
