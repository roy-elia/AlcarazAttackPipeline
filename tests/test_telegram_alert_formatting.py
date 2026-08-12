"""Tests that formatted alerts reach Telegram and survive a formatting fault."""

from __future__ import annotations

import json

import httpx
import pytest

from config import Settings
from services.telegram import send_event_alert, send_operational_alert
from services.telegram_format import NotificationEvent, Severity, event_from_kind


def _settings(**overrides: object) -> Settings:
    params: dict[str, object] = {
        "mock_mode": False,
        "mock_telegram": False,
        "mock_publisher": True,
        "telegram_bot_token": "123:secret",
        "telegram_chat_id": "-100999",
        "telegram_allowed_user_ids": {42},
        "_env_file": None,
    }
    params.update(overrides)
    return Settings(**params)


def _event() -> NotificationEvent:
    return NotificationEvent(
        title="Publish failed",
        severity=Severity.FAILURE,
        reason="YouTube quota exceeded",
        video_id="a1b2c3",
    )


def test_error_kind_maps_to_a_failure_the_operator_can_spot() -> None:
    event = event_from_kind("error", "the queue ledger retained the result")

    assert event.severity is Severity.FAILURE
    assert event.reason == "the queue ledger retained the result"


def test_a_routine_skip_is_not_dressed_up_as_a_failure() -> None:
    """Every cycle outside the posting window would otherwise cry wolf."""

    assert event_from_kind("posting_window_closed", "outside window").severity is (
        Severity.INFO
    )


def test_an_unrecognized_kind_still_produces_a_readable_title() -> None:
    """New producers must not have to register here before they can alert."""

    event = event_from_kind("weird_new_thing", "something happened")

    assert event.severity is Severity.INFO
    assert event.title == "Weird new thing"
    assert event.reason == "something happened"


@pytest.mark.asyncio
async def test_an_event_alert_is_sent_as_html() -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["payload"] = json.loads(request.content)
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 7}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        await send_event_alert(_event(), settings=_settings(), client=client)
    finally:
        await client.aclose()

    payload = captured["payload"]
    assert payload["parse_mode"] == "HTML"
    assert "<b>Publish failed</b>" in payload["text"]
    assert "YouTube quota exceeded" in payload["text"]


@pytest.mark.asyncio
async def test_a_rejected_entity_resends_the_alert_as_plain_text() -> None:
    """A formatting bug must never be able to swallow an operational alert.

    Telegram answers a malformed entity with 400 'can't parse entities'. The
    alert is the operator's only signal that the pipeline broke, so it goes out
    again stripped of markup rather than being dropped.
    """

    attempts: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        attempts.append(payload)
        if payload.get("parse_mode") == "HTML":
            return httpx.Response(
                400,
                json={
                    "ok": False,
                    "description": "Bad Request: can't parse entities: oops",
                },
            )
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 7}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        await send_event_alert(_event(), settings=_settings(), client=client)
    finally:
        await client.aclose()

    assert len(attempts) == 2
    assert "parse_mode" not in attempts[1]
    assert "<b>" not in str(attempts[1]["text"])
    assert "Publish failed" in str(attempts[1]["text"])
    assert "YouTube quota exceeded" in str(attempts[1]["text"])


@pytest.mark.asyncio
async def test_a_400_that_is_not_a_parse_error_is_not_retried_blindly() -> None:
    """Only a formatting fault is recoverable by resending; the rest must surface."""

    attempts: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(json.loads(request.content))
        return httpx.Response(
            400, json={"ok": False, "description": "Bad Request: chat not found"}
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        with pytest.raises((RuntimeError, ValueError)):
            await send_event_alert(_event(), settings=_settings(), client=client)
    finally:
        await client.aclose()

    assert len(attempts) == 1


@pytest.mark.asyncio
async def test_a_plain_string_alert_is_escaped_rather_than_trusted() -> None:
    """Legacy callers pass raw prose; an angle bracket in it must not break HTML."""

    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["payload"] = json.loads(request.content)
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 7}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        await send_operational_alert(
            "exit code <1> & rising", settings=_settings(), client=client
        )
    finally:
        await client.aclose()

    assert "&lt;1&gt;" in str(captured["payload"]["text"])
    assert "&amp;" in str(captured["payload"]["text"])


@pytest.mark.asyncio
async def test_event_alerts_stay_off_the_network_in_mock_mode() -> None:
    await send_event_alert(_event(), settings=Settings(mock_mode=True, _env_file=None))
