"""Shared fixtures that isolate tests from the ambient process environment."""

from __future__ import annotations

import pytest

from config import Settings, _DOCUMENTED_PASSTHROUGH_ENV_KEYS

_AMBIENT_ENV_KEYS = tuple(
    sorted(
        {name.upper() for name in Settings.model_fields}
        | set(_DOCUMENTED_PASSTHROUGH_ENV_KEYS)
    )
)


@pytest.fixture(autouse=True)
def isolate_ambient_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Drop settings-shaped variables so tests never read an operator's shell.

    ``Settings(..., _env_file=None)`` suppresses the dotenv file but pydantic
    still reads ``os.environ``, so any exported field name would otherwise
    silently override a default the test did not pass explicitly.
    """

    for key in _AMBIENT_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
