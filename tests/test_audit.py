"""Redaction tests for strings written to the audit trail."""

from __future__ import annotations

from services.audit import AuditService


def test_embedded_url_loses_query_fragment_and_credentials() -> None:
    redacted = AuditService._redact_string(
        "RenderError: Client error for url "
        "'https://upload.example.com/v1/part?sig=secret#frag'"
    )

    assert redacted == (
        "RenderError: Client error for url 'https://upload.example.com/v1/part'"
    )


def test_every_url_in_one_message_is_redacted() -> None:
    redacted = AuditService._redact_string(
        "retry https://a.example.com/x?token=one then "
        "https://user:pass@b.example.com:8443/y?token=two"
    )

    assert redacted == (
        "retry https://a.example.com/x then https://b.example.com:8443/y"
    )


def test_standalone_url_redaction_is_unchanged() -> None:
    assert AuditService._redact_string(
        "https://cdn.example.com/video.mp4?signature=secret#fragment"
    ) == "https://cdn.example.com/video.mp4"


def test_non_url_text_is_left_intact() -> None:
    assert AuditService._redact_string(
        "Filtered 3 candidates below 50,000 views."
    ) == "Filtered 3 candidates below 50,000 views."
