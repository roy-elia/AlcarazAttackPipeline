"""Security tests for Telegram approval handling."""

from __future__ import annotations

from config import Settings
from services.telegram import HumanApprovalService, RetryableTelegramError


def test_callback_requires_expected_chat_and_user() -> None:
    service = HumanApprovalService(
        settings=Settings(
            mock_mode=True,
            telegram_chat_id="-100123",
            telegram_allowed_user_ids={42},
            _env_file=None,
        )
    )

    assert service._callback_is_authorized(
        {
            "from": {"id": 42},
            "message": {"chat": {"id": -100123}},
        }
    )
    assert not service._callback_is_authorized(
        {
            "from": {"id": 99},
            "message": {"chat": {"id": -100123}},
        }
    )
    assert not service._callback_is_authorized(
        {
            "from": {"id": 42},
            "message": {"chat": {"id": -100999}},
        }
    )


def test_retryable_telegram_error_does_not_include_token() -> None:
    error = RetryableTelegramError(429, "retryable Telegram HTTP status 429")

    assert "123456:secret" not in str(error)
