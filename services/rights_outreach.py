"""Track licensing outreach without promoting correspondence into permission."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Literal
from uuid import uuid4

from pydantic import Field, field_validator

from models import StrictSchema
from services.checkpoint_security import (
    dedicated_storage_path,
    ensure_dedicated_storage_directory,
    migrate_legacy_sqlite,
    secure_private_file,
)


OutreachStatus = Literal["drafted", "sent", "replied", "closed"]


class RightsOutreach(StrictSchema):
    outreach_id: str = Field(default_factory=lambda: uuid4().hex, min_length=16)
    source_account: str = Field(min_length=1, max_length=200)
    organization: str = Field(min_length=1, max_length=300)
    contact_email: str = Field(min_length=3, max_length=320)
    status: OutreachStatus = "drafted"
    restrictions: str | None = Field(default=None, max_length=2_000)
    evidence_reference: str | None = Field(default=None, max_length=1_000)
    follow_up_at: datetime | None = None
    permission_expires_at: datetime | None = None

    @field_validator("source_account")
    @classmethod
    def normalize_account(cls, value: str) -> str:
        return value.strip().casefold().lstrip("@")

    @field_validator("contact_email")
    @classmethod
    def validate_email_shape(cls, value: str) -> str:
        normalized = value.strip().casefold()
        if normalized.count("@") != 1 or normalized.startswith("@") or normalized.endswith("@"):
            raise ValueError("contact email is invalid")
        return normalized

    @field_validator("follow_up_at", "permission_expires_at")
    @classmethod
    def require_timezone(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is None:
            raise ValueError("outreach timestamps must include a timezone")
        return value


class RightsOutreachLedger:
    """Mutable workflow tracker kept separate from immutable rights grants."""

    def __init__(self, path: Path) -> None:
        self.requested_path = path.expanduser()
        self.path = dedicated_storage_path(self.requested_path, "ledgers")
        self._prepare_database()

    def add(self, outreach: RightsOutreach) -> RightsOutreach:
        now = datetime.now(timezone.utc).isoformat()
        with self._connection() as connection:
            connection.execute(
                """
                INSERT INTO rights_outreach (
                    outreach_id, source_account, organization, contact_email,
                    status, restrictions, evidence_reference, follow_up_at,
                    permission_expires_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    outreach.outreach_id,
                    outreach.source_account,
                    outreach.organization,
                    str(outreach.contact_email),
                    outreach.status,
                    outreach.restrictions,
                    outreach.evidence_reference,
                    self._iso(outreach.follow_up_at),
                    self._iso(outreach.permission_expires_at),
                    now,
                    now,
                ),
            )
        return outreach

    def update(
        self,
        outreach_id: str,
        *,
        status: OutreachStatus,
        restrictions: str | None = None,
        evidence_reference: str | None = None,
        follow_up_at: datetime | None = None,
        permission_expires_at: datetime | None = None,
    ) -> RightsOutreach:
        current = self.get(outreach_id)
        changes: dict[str, object] = {"status": status}
        optional_changes = {
            "restrictions": restrictions,
            "evidence_reference": evidence_reference,
            "follow_up_at": follow_up_at,
            "permission_expires_at": permission_expires_at,
        }
        changes.update(
            {key: value for key, value in optional_changes.items() if value is not None}
        )
        updated = current.model_copy(update=changes)
        updated = RightsOutreach.model_validate(updated.model_dump())
        with self._connection() as connection:
            connection.execute(
                """
                UPDATE rights_outreach SET status = ?, restrictions = ?,
                    evidence_reference = ?, follow_up_at = ?,
                    permission_expires_at = ?, updated_at = ?
                WHERE outreach_id = ?
                """,
                (
                    updated.status,
                    updated.restrictions,
                    updated.evidence_reference,
                    self._iso(updated.follow_up_at),
                    self._iso(updated.permission_expires_at),
                    datetime.now(timezone.utc).isoformat(),
                    outreach_id,
                ),
            )
        return updated

    def get(self, outreach_id: str) -> RightsOutreach:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM rights_outreach WHERE outreach_id = ?",
                (outreach_id,),
            ).fetchone()
        if row is None:
            raise KeyError("outreach record was not found")
        return self._from_row(row)

    def list(self) -> list[RightsOutreach]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM rights_outreach ORDER BY updated_at DESC"
            ).fetchall()
        return [self._from_row(row) for row in rows]

    def summary(self, *, now: datetime | None = None) -> dict[str, object]:
        instant = now or datetime.now(timezone.utc)
        if instant.tzinfo is None:
            raise ValueError("summary timestamp must include a timezone")
        records = self.list()
        counts = {status: 0 for status in ("drafted", "sent", "replied", "closed")}
        due = 0
        expiring = 0
        for record in records:
            counts[record.status] += 1
            due += bool(
                record.follow_up_at
                and record.follow_up_at <= instant
                and record.status not in {"replied", "closed"}
            )
            expiring += bool(
                record.permission_expires_at
                and instant <= record.permission_expires_at
                and (record.permission_expires_at - instant).days <= 30
            )
        return {"total": len(records), "counts": counts, "follow_ups_due": due, "expiring_30d": expiring}

    def _prepare_database(self) -> None:
        ensure_dedicated_storage_directory(self.requested_path.parent, "ledgers")
        migrate_legacy_sqlite(self.requested_path, self.path, category="ledgers")
        with self._connection() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS rights_outreach (
                    outreach_id TEXT PRIMARY KEY,
                    source_account TEXT NOT NULL,
                    organization TEXT NOT NULL,
                    contact_email TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('drafted','sent','replied','closed')),
                    restrictions TEXT,
                    evidence_reference TEXT,
                    follow_up_at TEXT,
                    permission_expires_at TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
        secure_private_file(self.path, category="ledgers")

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        try:
            yield connection
            connection.commit()
        finally:
            connection.close()

    @staticmethod
    def _iso(value: datetime | None) -> str | None:
        return value.astimezone(timezone.utc).isoformat() if value else None

    @staticmethod
    def _from_row(row: sqlite3.Row) -> RightsOutreach:
        return RightsOutreach(
            outreach_id=row["outreach_id"],
            source_account=row["source_account"],
            organization=row["organization"],
            contact_email=row["contact_email"],
            status=row["status"],
            restrictions=row["restrictions"],
            evidence_reference=row["evidence_reference"],
            follow_up_at=(datetime.fromisoformat(row["follow_up_at"]) if row["follow_up_at"] else None),
            permission_expires_at=(datetime.fromisoformat(row["permission_expires_at"]) if row["permission_expires_at"] else None),
        )
