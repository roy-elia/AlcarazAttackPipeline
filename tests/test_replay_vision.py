"""Vision replay: collection, isolation and summary. No network, no Claude."""

from __future__ import annotations

import json
from pathlib import Path

from config import Settings
from replay_vision import ReplayOutcome, collect_items, main, replay_settings, summarise


def _state(url: str, decision: str, published: bool) -> dict:
    return {
        "approval_status": decision,
        "published_urls": ["https://youtube.com/shorts/x"] if published else [],
        "scouted_videos": [
            {
                "platform": "youtube_shorts",
                "origin_account": "example_creator_e",
                "video_url": url,
                "view_count": 1,
                "comment_count": 1,
                "save_count": 1,
                "audio_id": "a",
                "raw_transcript": "Alcaraz rally",
                "media_analysis": {
                    "duration_seconds": 30.0,
                    "width": 1080,
                    "height": 1920,
                    "fps": 30.0,
                    "bitrate_bps": 4_000_000,
                    "has_audio": True,
                    "technical_quality_score": 80,
                    "mean_motion_score": 0.2,
                    "peak_motion_score": 0.6,
                    "recommended_start_time": 0.0,
                    "recommended_end_time": 29.0,
                    "visual_assessment": {
                        "tennis_court_visible": True,
                        "active_point_visible": True,
                        "multiple_players_visible": True,
                        "shot_exchange_visible": True,
                        "point_payoff_visible": True,
                        "coherent_single_moment": True,
                        "scoreboard_or_match_context_visible": True,
                        "content_type": "live_match",
                        "action_score": 8,
                        "vertical_fit_score": 8,
                        "viral_moment_score": 8,
                        "video_quality_score": 8,
                        "large_obstructive_text": False,
                        "persistent_decorative_text": False,
                        "ranking_or_list_format": False,
                        "foreign_watermark_visible": False,
                        "summary": "A rally.",
                    },
                },
            }
        ],
    }


def _write(audit: Path, thread: str, state: dict) -> None:
    (audit / thread).mkdir(parents=True)
    (audit / thread / "latest_state.json").write_text(json.dumps(state))


def test_collects_recent_audited_verdicts_and_skips_test_threads(tmp_path) -> None:
    audit = tmp_path / "audit"
    _write(audit, "local", _state("https://example.com/local", "approved", False))
    _write(audit, "t1", _state("https://example.com/a", "approved", False))
    _write(audit, "t2", _state("https://example.com/b", "rejected", False))
    _write(audit, "t3", _state("https://example.com/a", "pending", True))
    items = collect_items(audit, limit=30)
    urls = sorted(str(item.source.video_url) for item in items)
    assert "https://example.com/local" not in urls
    assert len(urls) == len(set(urls)) == 2


def test_replay_settings_keep_every_cache_in_scratch(tmp_path) -> None:
    scratch = tmp_path / "scratch"
    settings = replay_settings(
        Settings(_env_file=None), scratch, tmp_path / "ledger.sqlite"
    )
    assert settings.source_vision_provider == "anthropic"
    assert settings.source_analysis_cache_enabled is False
    for path in (
        settings.source_cache_dir,
        settings.source_preview_cache_dir,
        settings.source_analysis_cache_dir,
    ):
        assert scratch in path.parents


def test_plan_only_spends_and_writes_nothing(tmp_path, capsys) -> None:
    audit = tmp_path / "audit"
    _write(audit, "t1", _state("https://example.com/a", "approved", False))
    ledger = tmp_path / "ledger.sqlite"
    assert main(["--audit-dir", str(audit), "--spend-ledger", str(ledger)]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["plan_only"] is True and plan["items"] == 1
    assert not ledger.exists()


def test_summary_counts_good_clips_each_gate_rejected() -> None:
    def outcome(good, ollama, claude, status="assessed"):
        return ReplayOutcome("t", "u", "approved", good, ollama, None, claude, None, status)

    summary = summarise(
        [
            outcome(True, True, True),
            outcome(True, True, False),
            outcome(False, False, False),
            outcome(True, True, False, "refused"),
            outcome(True, True, None, "unavailable:api_budget_exhausted"),
        ],
        {"charged_usd": "0.0100"},
    )
    assert summary["agreement"] == "2/4"
    assert summary["good_clips_rejected_by_claude"] == 2
    assert summary["good_clips_rejected_by_ollama"] == 0
    assert summary["refusals"] == 1
    assert summary["not_assessed"] == ["unavailable:api_budget_exhausted"]
