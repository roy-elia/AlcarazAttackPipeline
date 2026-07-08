"""Asynchronous Telegram human approval wrapper."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential

from config import Settings, get_settings
from services.publisher import validate_local_video_source


RETRYABLE_HTTP_STATUS_CODES = {408, 409, 425, 429, 500, 502, 503, 504}
TELEGRAM_CAPTION_LIMIT = 1024


class RetryableTelegramError(RuntimeError):
    """Retryable Telegram request failure with redacted error text."""

    def __init__(self, status_code: int | None, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code


def _is_retryable_exception(exc: BaseException) -> bool:
    """Return True when an outbound request should be retried."""

    if isinstance(exc, RetryableTelegramError):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in RETRYABLE_HTTP_STATUS_CODES
    return isinstance(exc, (httpx.TimeoutException, httpx.TransportError))


def _raise_for_retryable_status(response: httpx.Response) -> None:
    """Raise only for status codes that tenacity should retry."""

    if response.status_code in RETRYABLE_HTTP_STATUS_CODES:
        raise RetryableTelegramError(
            response.status_code,
            f"retryable Telegram HTTP status {response.status_code}",
        )


def _raise_for_telegram_status(response: httpx.Response) -> None:
    """Raise a redacted error for non-successful Telegram responses."""

    if response.status_code >= 400:
        raise RuntimeError(f"Telegram API request failed with status {response.status_code}")


class HumanApprovalService:
    """Send rendered videos to Telegram and wait for approval callbacks."""

    def __init__(
        self,
        settings: Settings | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._client = client or httpx.AsyncClient(timeout=self.settings.request_timeout_seconds)
        self._owns_client = client is None

    async def __aenter__(self) -> "HumanApprovalService":
        return self

    async def __aexit__(self, *_exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close the owned HTTP client."""

        if self._owns_client:
            await self._client.aclose()

    async def send_for_approval(self, video_path: str, brief_summary: str) -> bool:
        """Send a Telegram approval request and wait for an inline-button decision."""

        if self.settings.use_mock_telegram:
            await asyncio.sleep(1)
            return True

        approval_id = uuid4().hex
        await self._send_approval_video(
            video_path=video_path,
            brief_summary=brief_summary,
            approval_id=approval_id,
        )
        return await self._wait_for_callback_decision(approval_id)

    @retry(
        retry=retry_if_exception(_is_retryable_exception),
        wait=wait_exponential(multiplier=1, min=1, max=30),
        stop=stop_after_attempt(3),
        reraise=True,
    )
    async def _send_approval_video(
        self,
        video_path: str,
        brief_summary: str,
        approval_id: str,
    ) -> dict[str, Any]:
        """Upload the rendered video for review with inline approval controls."""

        resolved = validate_local_video_source(video_path, self.settings)
        if resolved.stat().st_size > self.settings.telegram_max_video_bytes:
            return await self._send_approval_text_fallback(
                resolved, brief_summary, approval_id
            )

        chat_id = self._require_chat_id()
        caption = self._build_approval_caption(brief_summary)
        with resolved.open("rb") as handle:
            response = await self._post_telegram(
                self._telegram_method_url("sendVideo"),
                data={
                    "chat_id": chat_id,
                    "caption": caption,
                    "supports_streaming": "true",
                    "reply_markup": json.dumps(self._reply_markup(approval_id)),
                },
                files={"video": (resolved.name, handle, "video/mp4")},
            )
        _raise_for_retryable_status(response)
        _raise_for_telegram_status(response)
        return self._telegram_result(response.json())

    @retry(
        retry=retry_if_exception(_is_retryable_exception),
        wait=wait_exponential(multiplier=1, min=1, max=30),
        stop=stop_after_attempt(3),
        reraise=True,
    )
    async def _send_approval_text_fallback(
        self,
        video_path: Path,
        brief_summary: str,
        approval_id: str,
    ) -> dict[str, Any]:
        """Fall back to a text approval when the render is too large to upload."""

        chat_id = self._require_chat_id()
        text = self._build_approval_text(brief_summary, video_path.name)
        response = await self._post_telegram(
            self._telegram_method_url("sendMessage"),
            json={
                "chat_id": chat_id,
                "text": text,
                "reply_markup": self._reply_markup(approval_id),
            },
        )
        _raise_for_retryable_status(response)
        _raise_for_telegram_status(response)
        return self._telegram_result(response.json())

    @staticmethod
    def _reply_markup(approval_id: str) -> dict[str, Any]:
        """Inline Approve/Reject keyboard keyed by the approval id."""

        return {
            "inline_keyboard": [
                [
                    {"text": "Approve", "callback_data": f"approve:{approval_id}"},
                    {"text": "Reject", "callback_data": f"reject:{approval_id}"},
                ]
            ]
        }

    async def _wait_for_callback_decision(self, approval_id: str) -> bool:
        """Long-poll Telegram updates until the matching callback query arrives."""

        deadline = time.monotonic() + self.settings.telegram_approval_timeout_seconds
        offset: int | None = None

        while time.monotonic() < deadline:
            remaining = max(1, int(deadline - time.monotonic()))
            timeout = min(self.settings.telegram_poll_timeout_seconds, remaining)
            updates = await self._get_updates(offset=offset, timeout=timeout)

            for update in updates:
                update_id = update.get("update_id")
                if isinstance(update_id, int):
                    offset = max(offset or 0, update_id + 1)

                callback_query = update.get("callback_query")
                if not isinstance(callback_query, dict):
                    continue

                data = str(callback_query.get("data") or "")
                if data not in {f"approve:{approval_id}", f"reject:{approval_id}"}:
                    continue
                if not self._callback_is_authorized(callback_query):
                    callback_query_id = callback_query.get("id")
                    if callback_query_id:
                        await self._answer_callback_query(
                            callback_query_id=str(callback_query_id),
                            text="Unauthorized",
                        )
                    continue

                approved = data.startswith("approve:")
                callback_query_id = callback_query.get("id")
                if callback_query_id:
                    await self._answer_callback_query(
                        callback_query_id=str(callback_query_id),
                        text="Approved" if approved else "Rejected",
                    )

                message = callback_query.get("message")
                if isinstance(message, dict):
                    await self._clear_inline_keyboard(message)

                return approved

        raise TimeoutError("timed out waiting for Telegram approval callback")

    @retry(
        retry=retry_if_exception(_is_retryable_exception),
        wait=wait_exponential(multiplier=1, min=1, max=30),
        stop=stop_after_attempt(3),
        reraise=True,
    )
    async def _get_updates(self, offset: int | None, timeout: int) -> list[dict[str, Any]]:
        """Poll Telegram for callback-query updates."""

        payload: dict[str, Any] = {
            "timeout": timeout,
            "allowed_updates": ["callback_query"],
        }
        if offset is not None:
            payload["offset"] = offset

        response = await self._post_telegram(
            self._telegram_method_url("getUpdates"),
            json=payload,
            timeout=timeout + 5,
        )
        _raise_for_retryable_status(response)
        _raise_for_telegram_status(response)
        result = self._telegram_result(response.json())
        if not isinstance(result, list):
            raise ValueError("Telegram getUpdates result must be a list")
        return result

    @retry(
        retry=retry_if_exception(_is_retryable_exception),
        wait=wait_exponential(multiplier=1, min=1, max=30),
        stop=stop_after_attempt(3),
        reraise=True,
    )
    async def _answer_callback_query(self, callback_query_id: str, text: str) -> None:
        """Acknowledge a Telegram inline-button callback."""

        response = await self._post_telegram(
            self._telegram_method_url("answerCallbackQuery"),
            json={
                "callback_query_id": callback_query_id,
                "text": text,
            },
        )
        _raise_for_retryable_status(response)
        _raise_for_telegram_status(response)
        self._telegram_result(response.json())

    @retry(
        retry=retry_if_exception(_is_retryable_exception),
        wait=wait_exponential(multiplier=1, min=1, max=30),
        stop=stop_after_attempt(3),
        reraise=True,
    )
    async def _clear_inline_keyboard(self, message: dict[str, Any]) -> None:
        """Remove inline buttons after a reviewer makes a decision."""

        chat = message.get("chat") if isinstance(message.get("chat"), dict) else {}
        chat_id = chat.get("id")
        message_id = message.get("message_id")
        if chat_id is None or message_id is None:
            return

        response = await self._post_telegram(
            self._telegram_method_url("editMessageReplyMarkup"),
            json={
                "chat_id": chat_id,
                "message_id": message_id,
                "reply_markup": {"inline_keyboard": []},
            },
        )
        _raise_for_retryable_status(response)
        _raise_for_telegram_status(response)
        self._telegram_result(response.json())

    async def _post_telegram(self, url: str, **kwargs: Any) -> httpx.Response:
        """POST to Telegram while redacting token-bearing transport errors."""

        try:
            return await self._client.post(url, **kwargs)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise RetryableTelegramError(
                None,
                f"Telegram transport error: {exc.__class__.__name__}",
            ) from None

    def _telegram_method_url(self, method_name: str) -> str:
        token = self._require_bot_token()
        base_url = str(self.settings.telegram_api_base_url).rstrip("/")
        return f"{base_url}/bot{token}/{method_name}"

    def _require_bot_token(self) -> str:
        if not self.settings.telegram_bot_token:
            raise ValueError("TELEGRAM_BOT_TOKEN is required for approval requests")
        return self.settings.telegram_bot_token

    def _require_chat_id(self) -> str:
        if not self.settings.telegram_chat_id:
            raise ValueError("TELEGRAM_CHAT_ID is required for approval requests")
        return self.settings.telegram_chat_id

    def _callback_is_authorized(self, callback_query: dict[str, Any]) -> bool:
        """Ensure the approval came from the configured chat and reviewer."""

        message = callback_query.get("message")
        chat = message.get("chat") if isinstance(message, dict) else {}
        chat_id = chat.get("id") if isinstance(chat, dict) else None
        if str(chat_id) != self._require_chat_id():
            return False

        user = callback_query.get("from")
        user_id = user.get("id") if isinstance(user, dict) else None
        try:
            parsed_user_id = int(user_id)
        except (TypeError, ValueError):
            return False

        return parsed_user_id in self.settings.telegram_allowed_user_ids

    @staticmethod
    def _build_approval_caption(brief_summary: str) -> str:
        trimmed_summary = brief_summary[: TELEGRAM_CAPTION_LIMIT - 40]
        return f"Review this rendered short-form edit.\n\n{trimmed_summary}"

    @staticmethod
    def _build_approval_text(brief_summary: str, video_name: str) -> str:
        trimmed_summary = brief_summary[:3300]
        return (
            "Review this rendered short-form edit (too large to preview here).\n\n"
            f"{trimmed_summary}\n\n"
            f"Rendered file: {video_name}"
        )

    @staticmethod
    def _telegram_result(payload: dict[str, Any]) -> Any:
        if not payload.get("ok"):
            description = payload.get("description", "Telegram API request failed")
            raise ValueError(str(description))
        return payload.get("result")
