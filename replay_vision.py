"""Replay recent vision-gate decisions through Claude Haiku, without side effects.

The media-analysis cache keeps verdicts, not the frames that produced them, and
source MP4s are deleted after analysis. So the replay rebuilds each input: it
takes recent candidates from the audit store (URL, analysed window, stored
Ollama verdict, and the human's approval decision), re-downloads each source
into a scratch directory, builds the same contact sheet the gate builds, and
asks Claude for a fresh verdict. Both verdicts go through the current gate
thresholds, so they are judged by the same rule.

Nothing is written to production caches: the source, preview and analysis
caches all point into the scratch directory, which is deleted at the end. Real
API spend is recorded in the spend ledger under one run id, as it should be.

    # free: list what would be replayed and the worst-case cost
    .venv/bin/python replay_vision.py --audit-dir RUNS/.alcaraz-attack-pipeline-audit

    # spends real money (cents): run only after the operator says so
    .venv/bin/python replay_vision.py --audit-dir ... --execute

The sample is biased in a known way: the audit store holds the candidates the
Ollama gate accepted, so this measures how many of those Claude would reject,
and how many of those were clips a human approved.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import sys
import tempfile
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from config import Settings, get_settings
from models import SourceMediaAnalysis, SourceVideoAsset
from services.api_spend import (
    IMAGE_TOKEN_CEILING,
    estimate_request,
    ledger_from_settings,
    set_current_run_id,
)

# One single-window assessment plus up to three focused confirmations.
_MAX_REQUESTS_PER_ITEM = 4


@dataclass(frozen=True)
class ReplayItem:
    thread_id: str
    source: SourceVideoAsset
    stored: SourceMediaAnalysis
    human_decision: str
    published: bool

    @property
    def good_clip(self) -> bool:
        """A clip a human approved, or one that was published."""

        return self.human_decision == "approved" or self.published


@dataclass
class ReplayOutcome:
    thread_id: str
    video_url: str
    human_decision: str
    good_clip: bool
    ollama_passed: bool
    ollama_reason: str | None
    claude_passed: bool | None
    claude_reason: str | None
    claude_status: str


def collect_items(audit_dir: Path, limit: int) -> list[ReplayItem]:
    """Most recent audited candidates with a stored vision verdict, newest first."""

    states = sorted(
        (
            path
            for path in audit_dir.glob("*/latest_state.json")
            # The test suite writes to the same store under thread "local".
            if path.parent.name != "local" and not path.is_symlink()
        ),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    items: list[ReplayItem] = []
    seen: set[str] = set()
    for path in states:
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        decision = str(state.get("approval_status") or "pending")
        published = bool(state.get("published_urls"))
        for raw in state.get("scouted_videos") or []:
            analysis = (raw or {}).get("media_analysis") or {}
            if not analysis.get("visual_assessment"):
                continue
            try:
                source = SourceVideoAsset.model_validate(raw)
                stored = SourceMediaAnalysis.model_validate(analysis)
            except ValueError:
                continue
            key = str(source.video_url)
            if key in seen:
                continue
            seen.add(key)
            items.append(
                ReplayItem(path.parent.name, source, stored, decision, published)
            )
            if len(items) >= limit:
                return items
    return items


def replay_settings(base: Settings, scratch: Path, ledger_path: Path) -> Settings:
    return base.model_copy(
        update={
            "source_vision_provider": "anthropic",
            "source_vision_enabled": True,
            "source_cache_dir": scratch / "sources",
            "source_preview_cache_dir": scratch / "previews",
            "source_analysis_cache_enabled": False,
            "source_analysis_cache_dir": scratch / "analysis",
            "anthropic_spend_ledger_path": ledger_path,
        }
    )


def worst_case_usd(settings: Settings, count: int) -> Decimal:
    per_request = estimate_request(
        model=settings.anthropic_vision_model,
        texts=["x" * 4000],
        image_count=1,
        max_output_tokens=settings.anthropic_vision_max_tokens,
        cache_ttl=None,
    ).cost_usd
    return per_request * count * _MAX_REQUESTS_PER_ITEM


async def replay(items: list[ReplayItem], settings: Settings) -> list[ReplayOutcome]:
    # Imported here so a plan-only run never constructs the analysis service.
    from services.downloader import SourceDownloadService
    from services.media_analysis import (
        SourceMediaAnalysisService,
        VisionAssessmentUnavailable,
        VisionRefusal,
    )

    outcomes: list[ReplayOutcome] = []
    downloader = SourceDownloadService(settings=settings)
    service = SourceMediaAnalysisService(settings=settings, downloader=downloader)
    try:
        for item in items:
            ollama_reason = service._rejection_reason(item.stored)
            status = "assessed"
            claude_reason: str | None = None
            claude_passed: bool | None = None
            try:
                path = await downloader.download_to_cache(item.source)
                assessment = await service._assess_with_local_vision(
                    path=path,
                    source=item.source,
                    start_time=item.stored.recommended_start_time,
                    end_time=item.stored.recommended_end_time,
                )
                replayed = item.stored.model_copy(update={"visual_assessment": assessment})
                claude_reason = service._rejection_reason(replayed)
                claude_passed = claude_reason is None
            except VisionRefusal as exc:
                status, claude_passed, claude_reason = "refused", False, str(exc)
            except VisionAssessmentUnavailable as exc:
                status = f"unavailable:{exc.reason}"
                if exc.stops_cycle:
                    outcomes.append(_outcome(item, ollama_reason, None, None, status))
                    break
            except Exception as exc:  # noqa: BLE001 - one bad source must not stop the replay
                status = f"error:{type(exc).__name__}"
            outcomes.append(_outcome(item, ollama_reason, claude_passed, claude_reason, status))
    finally:
        await service.aclose()
        await downloader.aclose()
    return outcomes


def _outcome(
    item: ReplayItem,
    ollama_reason: str | None,
    claude_passed: bool | None,
    claude_reason: str | None,
    status: str,
) -> ReplayOutcome:
    return ReplayOutcome(
        thread_id=item.thread_id,
        video_url=str(item.source.video_url),
        human_decision=item.human_decision,
        good_clip=item.good_clip,
        ollama_passed=ollama_reason is None,
        ollama_reason=ollama_reason,
        claude_passed=claude_passed,
        claude_reason=claude_reason,
        claude_status=status,
    )


def summarise(outcomes: list[ReplayOutcome], usage: dict[str, Any]) -> dict[str, Any]:
    assessed = [item for item in outcomes if item.claude_passed is not None]
    agree = sum(item.claude_passed == item.ollama_passed for item in assessed)
    return {
        "items": len(outcomes),
        "assessed": len(assessed),
        "agreement": f"{agree}/{len(assessed)}",
        "ollama_rejected": sum(not item.ollama_passed for item in assessed),
        "claude_rejected": sum(not item.claude_passed for item in assessed),
        "good_clips": sum(item.good_clip for item in assessed),
        "good_clips_rejected_by_ollama": sum(
            item.good_clip and not item.ollama_passed for item in assessed
        ),
        "good_clips_rejected_by_claude": sum(
            item.good_clip and not item.claude_passed for item in assessed
        ),
        "refusals": sum(item.claude_status == "refused" for item in outcomes),
        "not_assessed": [
            item.claude_status for item in outcomes if item.claude_passed is None
        ],
        "usage": usage,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--audit-dir", type=Path, required=True)
    parser.add_argument("--limit", type=int, default=30)
    parser.add_argument(
        "--spend-ledger",
        type=Path,
        help="Spend ledger to charge (default: ANTHROPIC_SPEND_LEDGER_PATH).",
    )
    parser.add_argument("--execute", action="store_true", help="Spend real money.")
    parser.add_argument("--output", type=Path, help="Write per-item results here.")
    args = parser.parse_args(argv)

    base = get_settings()
    items = collect_items(args.audit_dir.expanduser(), args.limit)
    ledger_path = (args.spend_ledger or base.anthropic_spend_ledger_path).expanduser()
    plan = {
        "items": len(items),
        "good_clips": sum(item.good_clip for item in items),
        "model": base.anthropic_vision_model,
        "effort": base.anthropic_vision_effort,
        "image_token_ceiling": IMAGE_TOKEN_CEILING,
        "worst_case_usd": format(worst_case_usd(base, len(items)), "f"),
        "spend_ledger": str(ledger_path),
    }
    if not args.execute:
        print(json.dumps({"plan_only": True, **plan}, indent=2))
        return 0

    run_id = f"vision-replay-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}"
    set_current_run_id(run_id)
    scratch = Path(tempfile.mkdtemp(prefix="vision-replay-"))
    try:
        settings = replay_settings(base, scratch, ledger_path)
        outcomes = asyncio.run(replay(items, settings))
        usage = ledger_from_settings(settings).run_summary(run_id)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    report = {"run_id": run_id, **plan, **summarise(outcomes, usage)}
    if args.output is not None:
        args.output.write_text(
            json.dumps([asdict(item) for item in outcomes], indent=2), encoding="utf-8"
        )
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
