"""Deterministic, identifier-free diagnostics for failed discovery runs."""

from __future__ import annotations

from collections.abc import Sequence


_REASON_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "no_sources_returned",
        (
            "source videos were returned",
            "search returned no candidates",
        ),
    ),
    (
        "view_floor",
        (
            "candidates below",
            "views.",
        ),
    ),
    (
        "already_used",
        (
            "already published or queued",
            "already seen in preferred-profile discovery",
        ),
    ),
    (
        "rights_excluded",
        (
            "approved reuse-rights account list",
            "excluded only by reuse-rights controls",
        ),
    ),
    (
        "high_edit_incoherent",
        (
            "high-edit transition safety ceiling",
            "high-edit source",
            "high-edit preview",
            "one coherent moment",
            "too many transitions",
        ),
    ),
    (
        "vision_unavailable",
        (
            "vision assessment is unavailable",
            "vision assessment is unavailable for preview",
            "stopped local analysis after the vision candidate limit",
        ),
    ),
    (
        "semantic_quality",
        (
            "without strong tennis action signals",
            "pre-edited ranking",
            "without vision-confirmed active tennis points",
            "does not show an active tennis point",
            "does not preserve a complete point",
            "ranking or list format",
            "large obstructive text",
        ),
    ),
    (
        "technical_quality",
        (
            "local media quality threshold",
            "combined media quality score is too low",
            "candidates outside",
            "source duration",
            "mineable duration",
            "older than",
            "weighted engagement threshold",
        ),
    ),
    (
        "watermark_repair_unavailable",
        (
            "foreign social watermark",
            "creator branding was detected",
            "clean-source substitution failed",
            "no safe local same-moment profile",
        ),
    ),
    (
        "local_analysis_failed",
        (
            "local analysis failed",
            "could not finalize its private cache state",
        ),
    ),
    (
        "provider_unavailable",
        (
            "scout discovery failed with",
            "fallback search failed with",
            "broad youtube search failed with",
        ),
    ),
)


def classify_discovery_failure_logs(
    logs: Sequence[object],
    *,
    limit: int = 8,
) -> tuple[str, ...]:
    """Map verbose private logs to a bounded set of safe operational codes."""

    if limit < 1:
        raise ValueError("diagnostic reason limit must be positive")
    combined = "\n".join(str(entry).casefold() for entry in logs)
    reasons = [
        code
        for code, patterns in _REASON_PATTERNS
        if any(pattern in combined for pattern in patterns)
    ]
    if (
        not reasons
        and "scout found no source videos that met the quality gates" in combined
    ):
        reasons.append("quality_gate_exhausted")
    return tuple(reasons[:limit])
