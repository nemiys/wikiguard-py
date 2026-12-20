"""SQLAlchemy models — the DB-side shape of things (see ADR-0004: kept
separate from the Pydantic schemas the API exposes).

One table per rule type (not one shared table with nullable columns) — same
reasoning as ADR-0005: each rule type owns its own data, and adding a new
rule type later shouldn't touch existing tables at all.
"""

from datetime import UTC, datetime

from sqlalchemy import UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from wikiguard_py.persistence.database import FIRED_ALERT_UNIQUE_NAME, Base


def utc_now() -> datetime:
    """Naive UTC, set by the application. The timestamp columns have no timezone and every
    reader treats them as UTC; Postgres now() would store the server's local time instead."""
    return datetime.now(UTC).replace(tzinfo=None)


class ThresholdRuleModel(Base):
    __tablename__ = "threshold_rules"

    id: Mapped[int] = mapped_column(primary_key=True)
    byte_threshold: Mapped[int]
    is_active: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(default=utc_now, server_default=func.now())


class WindowCountRuleModel(Base):
    __tablename__ = "window_count_rules"

    id: Mapped[int] = mapped_column(primary_key=True)
    window_seconds: Mapped[int]
    edit_count_threshold: Mapped[int]
    is_active: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(default=utc_now, server_default=func.now())


class FiredAlertModel(Base):
    """One row per alert that actually fired — never one row per raw event.
    rule_type + rule_id point at a row in whichever rules table fired this,
    with no DB-enforced foreign key — a deliberate simplification (see
    ADR-0006).

    wiki/user/byte_change are remembered from the WikiEditEvent that
    triggered the alert — still not the full raw event, just enough context
    to make an alert record meaningful on its own.

    event_id is the deterministic id of the edit that fired the alert
    (ADR-0003). One rule fires at most once per edit, so (rule_type, rule_id,
    event_id) is unique: an edit read again after a consumer crash cannot
    record the same alert twice (see ADR-0008). Rows written before this
    column existed have no event_id; Postgres does not compare NULLs in a
    unique constraint, so they never conflict."""

    __tablename__ = "fired_alerts"
    __table_args__ = (
        UniqueConstraint("rule_type", "rule_id", "event_id", name=FIRED_ALERT_UNIQUE_NAME),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    rule_type: Mapped[str]
    rule_id: Mapped[int]
    event_id: Mapped[str | None]
    page_title: Mapped[str]
    wiki: Mapped[str]
    server_name: Mapped[str]
    user: Mapped[str]
    byte_change: Mapped[int]
    edit_count: Mapped[int | None]
    fired_at: Mapped[datetime] = mapped_column(default=utc_now, server_default=func.now())
