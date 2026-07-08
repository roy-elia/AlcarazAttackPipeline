"""Self-hosted Remotion video rendering wrapper.

The live path downloads the scraped source MP4 to a per-run directory, invokes
the Remotion render bridge (watermark/scripts/renderEdit.mjs) as a subprocess,
and returns a RenderedAsset pointing at the local output file. Rendering uses
Remotion's bundled ffmpeg, so the broken system ffmpeg is never touched.
"""

from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential

from config import Settings, get_settings
from models import (
    CreativeBrief,
    MAX_TARGET_RENDER_SECONDS,
    MAX_PACING_SECONDS,
    MIN_TARGET_RENDER_SECONDS,
    MIN_PACING_SECONDS,
    RenderProvider,
    RenderedAsset,
)


RETRYABLE_HTTP_STATUS_CODES = {408, 409, 425, 429, 500, 502, 503, 504}
CHANNEL_HANDLE = "@alcarazattack"


def _is_retryable_exception(exc: BaseException) -> bool:
    """Return True when an outbound request should be retried."""

    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in RETRYABLE_HTTP_STATUS_CODES
    return isinstance(exc, (httpx.TimeoutException, httpx.TransportError))


def _raise_for_retryable_status(response: httpx.Response) -> None:
    """Raise only for status codes that tenacity should retry."""

    if response.status_code in RETRYABLE_HTTP_STATUS_CODES:
        raise httpx.HTTPStatusError(
            f"retryable HTTP status {response.status_code}",
            request=response.request,
            response=response,
        )


class VideoRenderService:
    """Render CreativeBrief supercuts into local MP4s via self-hosted Remotion."""

    def __init__(
        self,
        settings: Settings | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._client = client or httpx.AsyncClient(timeout=self.settings.request_timeout_seconds)
        self._owns_client = client is None

    async def __aenter__(self) -> "VideoRenderService":
        return self

    async def __aexit__(self, *_exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close the owned HTTP client."""

        if self._owns_client:
            await self._client.aclose()

    async def render_video(
        self,
        brief: CreativeBrief,
        *,
        run_dir: Path | str | None = None,
    ) -> RenderedAsset:
        """Validate a CreativeBrief and render it into a local MP4."""

        self._validate_brief_for_render(brief)
        render_id = f"mock-render-{uuid4().hex[:12]}"
        if self.settings.use_mock_renderer:
            await asyncio.sleep(1)
            mock_dir = self.settings.render_output_dir / render_id
            mock_dir.mkdir(parents=True, exist_ok=True)
            mock_path = (mock_dir / f"{render_id}.mp4").resolve()
            self._write_mock_output(mock_path)
            return RenderedAsset(
                provider=self.settings.render_provider,
                render_id=render_id,
                output_path=str(mock_path),
            )

        render_id = f"remotion-{uuid4().hex[:12]}"
        work_dir = (
            Path(run_dir)
            if run_dir is not None
            else self.settings.render_output_dir / render_id
        ).resolve()
        work_dir.mkdir(parents=True, exist_ok=True)
        output_path = work_dir / f"{render_id}.mp4"
        source_path = work_dir / "source.mp4"
        job_path = work_dir / "job.json"

        try:
            await self._download_source(str(brief.source.video_url), source_path)
            job = {
                "compositionId": self.settings.remotion_composition_id,
                "outputPath": str(output_path),
                "publicDir": str(work_dir),
                "inputProps": self._map_brief_to_props(brief, source_path.name),
                "timeoutMs": int(self.settings.remotion_render_timeout_seconds * 1000),
            }
            result = await self._invoke_remotion(job, job_path)
        except Exception as exc:  # noqa: BLE001 - surfaced as a RenderedAsset error
            return RenderedAsset(
                provider=RenderProvider.REMOTION,
                render_id=render_id,
                error_message=f"{type(exc).__name__}: {exc}",
            )
        finally:
            self._cleanup(source_path, job_path)

        if result.get("status") != "success" or not output_path.exists():
            return RenderedAsset(
                provider=RenderProvider.REMOTION,
                render_id=render_id,
                error_message=str(
                    result.get("message") or "Remotion render did not produce an output file"
                ),
            )

        return RenderedAsset(
            provider=RenderProvider.REMOTION,
            render_id=render_id,
            output_path=str(output_path),
        )

    def _validate_brief_for_render(self, brief: CreativeBrief) -> None:
        """Re-check render-critical timing constraints before dispatch."""

        total_duration = sum(clip.duration_seconds for clip in brief.clips)
        if total_duration < MIN_TARGET_RENDER_SECONDS:
            raise ValueError(
                f"render duration must be at least {MIN_TARGET_RENDER_SECONDS} seconds"
            )
        if total_duration > MAX_TARGET_RENDER_SECONDS:
            raise ValueError(
                f"render duration must not exceed {MAX_TARGET_RENDER_SECONDS} seconds"
            )

        for clip in brief.clips:
            if not (MIN_PACING_SECONDS <= clip.duration_seconds <= MAX_PACING_SECONDS):
                raise ValueError(
                    "clip duration must stay within the "
                    f"{MIN_PACING_SECONDS}-{MAX_PACING_SECONDS} second pacing cadence"
                )

    def _map_brief_to_props(
        self,
        brief: CreativeBrief,
        source_basename: str,
    ) -> dict[str, Any]:
        """Translate a CreativeBrief into AlcarazEdit composition input props."""

        return {
            "sourceSrc": source_basename,
            "hookText": brief.hook_text,
            "handle": CHANNEL_HANDLE,
            "muteSource": False,
            "clips": [
                {
                    "startInSeconds": clip.start_time,
                    "endInSeconds": clip.end_time,
                    "overlayText": clip.overlay_text,
                }
                for clip in brief.clips
            ],
        }

    def _write_mock_output(self, output_path: Path) -> None:
        """Populate a mock render with a small real placeholder video.

        A real file lets the approval and publishing paths run end-to-end during
        the canary rungs where only some services are live (e.g. real Telegram
        review over mocked rendering).
        """

        fixture = self.settings.remotion_project_dir / "fixtures" / "mock_render.mp4"
        if fixture.exists():
            shutil.copyfile(fixture, output_path)
        else:
            output_path.write_bytes(b"\x00")

    @retry(
        retry=retry_if_exception(_is_retryable_exception),
        wait=wait_exponential(multiplier=1, min=1, max=30),
        stop=stop_after_attempt(3),
        reraise=True,
    )
    async def _download_source(self, url: str, dest: Path) -> Path:
        """Stream the scraped source MP4 to a local file, capping the size."""

        max_bytes = self.settings.publisher_max_video_bytes
        async with self._client.stream("GET", url) as response:
            _raise_for_retryable_status(response)
            response.raise_for_status()
            content_length = response.headers.get("Content-Length")
            if content_length and int(content_length) > max_bytes:
                raise ValueError("source video exceeds configured maximum download size")

            total = 0
            with dest.open("wb") as handle:
                async for chunk in response.aiter_bytes():
                    total += len(chunk)
                    if total > max_bytes:
                        raise ValueError("source video exceeds configured maximum download size")
                    handle.write(chunk)

        if dest.stat().st_size == 0:
            raise ValueError("source video download returned no bytes")
        return dest

    async def _invoke_remotion(
        self,
        job: dict[str, Any],
        job_path: Path,
    ) -> dict[str, Any]:
        """Run the Remotion render bridge as a subprocess and parse its result."""

        job_path.write_text(json.dumps(job), encoding="utf-8")
        project_dir = self.settings.remotion_project_dir.resolve()
        script = project_dir / "scripts" / "renderEdit.mjs"
        if not script.exists():
            raise FileNotFoundError(f"Remotion render script not found: {script}")

        process = await asyncio.create_subprocess_exec(
            self.settings.remotion_node_bin,
            str(script),
            str(job_path),
            cwd=str(project_dir),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(
                process.communicate(),
                timeout=self.settings.remotion_render_timeout_seconds + 30,
            )
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()
            raise TimeoutError("Remotion render timed out")

        parsed = self._parse_render_result(stdout)
        if parsed is not None:
            return parsed
        if process.returncode != 0:
            tail = stderr.decode("utf-8", errors="replace").strip()[-500:]
            return {"status": "error", "message": tail or "Remotion render failed"}
        return {"status": "error", "message": "Remotion render returned no result"}

    @staticmethod
    def _parse_render_result(stdout: bytes) -> dict[str, Any] | None:
        """Return the last JSON result line printed by the render bridge."""

        for line in reversed(stdout.decode("utf-8", errors="replace").splitlines()):
            candidate = line.strip()
            if not candidate:
                continue
            try:
                payload = json.loads(candidate)
            except json.JSONDecodeError:
                continue
            if isinstance(payload, dict) and "status" in payload:
                return payload
        return None

    @staticmethod
    def _cleanup(*paths: Path) -> None:
        """Best-effort removal of intermediate render inputs (keeps the output)."""

        for path in paths:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
