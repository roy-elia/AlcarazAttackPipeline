"""The weekly story slot (``STORY_SLOT_WEEKDAYS``)."""

from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

import run_pipeline
from config import Settings
from services.story_slot import STORY_SLOT_CACHE_DIRNAME, story_slot

# Saturday 2026-12-19, 15:00 UTC = 10:00 in Toronto.
SATURDAY = datetime(2026, 12, 19, 15, 0, tzinfo=timezone.utc)
# Sunday 2026-12-20, 02:00 UTC is still Saturday 21:00 in Toronto.
SATURDAY_NIGHT_TORONTO = datetime(2026, 12, 20, 2, 0, tzinfo=timezone.utc)


def _settings(tmp_path: Path, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "source_vision_enabled": True,
        "scheduler_timezone": "America/Toronto",
        "source_analysis_cache_dir": tmp_path / "analysis",
        "story_slot_weekdays": "sat",
        "_env_file": None,
        **overrides,
    }
    return Settings(**values)


def test_weekdays_parse_from_the_environment_form(tmp_path: Path) -> None:
    settings = _settings(tmp_path, story_slot_weekdays="Sat, sunday")
    assert settings.story_slot_weekdays == frozenset({"sat", "sun"})
    assert _settings(tmp_path, story_slot_weekdays="").story_slot_weekdays == frozenset()
    with pytest.raises(ValidationError, match="STORY_SLOT_WEEKDAYS"):
        _settings(tmp_path, story_slot_weekdays="weekend")


def test_the_slot_is_off_by_default(tmp_path: Path) -> None:
    settings = Settings(_env_file=None)
    assert settings.story_slot_weekdays == frozenset()
    slot = story_slot(settings, SATURDAY)
    assert not slot.open and slot.reason == "off" and slot.environment == {}


def test_the_slot_opens_only_on_its_local_weekday(tmp_path: Path) -> None:
    settings = _settings(tmp_path)

    assert story_slot(settings, SATURDAY).open
    assert story_slot(settings, SATURDAY_NIGHT_TORONTO).open
    friday = story_slot(settings, datetime(2026, 12, 18, 15, 0, tzinfo=timezone.utc))
    assert not friday.open and friday.reason == "not_slot_day" and friday.weekday == "fri"


def test_without_vision_the_slot_stays_shut(tmp_path: Path) -> None:
    slot = story_slot(_settings(tmp_path, source_vision_enabled=False), SATURDAY)
    assert not slot.open and slot.reason == "vision_disabled"


def test_the_slot_admits_edit_formats_with_its_own_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slot = story_slot(_settings(tmp_path), SATURDAY)

    for key, value in slot.environment.items():
        monkeypatch.setenv(key, value)
    overridden = Settings(_env_file=None, source_vision_enabled=True)

    assert overridden.source_vision_admit_edit_formats is True
    assert overridden.reject_preedited_source_formats is False
    assert overridden.source_analysis_cache_dir == (
        tmp_path / "analysis" / STORY_SLOT_CACHE_DIRNAME
    )


def test_naive_clocks_are_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        story_slot(_settings(tmp_path), datetime(2026, 12, 19, 15, 0))


class _Getter:
    """Stands in for the cached ``get_settings``: reads the environment afresh."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        self.clears = 0

    def __call__(self) -> Settings:
        return Settings(
            _env_file=None,
            source_vision_enabled=True,
            scheduler_timezone="America/Toronto",
            story_slot_weekdays="sat",
            **(
                {}
                if "SOURCE_ANALYSIS_CACHE_DIR" in os.environ
                else {"source_analysis_cache_dir": self.tmp_path / "analysis"}
            ),
        )

    def cache_clear(self) -> None:
        self.clears += 1


def test_the_run_applies_the_slot_to_its_own_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    getter = _Getter(tmp_path)
    monkeypatch.setattr(run_pipeline, "get_settings", getter)
    for key in (
        "SOURCE_VISION_ADMIT_EDIT_FORMATS",
        "REJECT_PREEDITED_SOURCE_FORMATS",
        "SOURCE_ANALYSIS_CACHE_DIR",
    ):
        # setenv first so monkeypatch records the key and removes what the
        # run writes into os.environ when the test ends.
        monkeypatch.setenv(key, "")
        monkeypatch.delenv(key)

    friday = run_pipeline._open_story_slot(datetime(2026, 12, 18, 15, 0, tzinfo=timezone.utc))
    assert not friday.open
    assert "SOURCE_VISION_ADMIT_EDIT_FORMATS" not in os.environ
    assert getter.clears == 0

    saturday = run_pipeline._open_story_slot(SATURDAY)
    assert saturday.open
    assert getter.clears == 1
    settings = getter()
    assert settings.source_vision_admit_edit_formats is True
    assert settings.reject_preedited_source_formats is False
    assert settings.source_analysis_cache_dir.name == STORY_SLOT_CACHE_DIRNAME
