"""Tests for record_alert — writes directly to the real database through
its own session (see persistence/alerts.py), so it can't use the
tests/api rollback fixture. Each test cleans up the row it inserted by
hand, scoped by a unique page_title marker.
"""

from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select, text

from wikiguard_py.persistence.alerts import record_alert
from wikiguard_py.persistence.database import _UPGRADE_STATEMENTS, async_session_factory, engine
from wikiguard_py.persistence.models import FiredAlertModel


async def fetch_by_page_title(page_title):
    async with async_session_factory() as session:
        result = await session.execute(
            select(FiredAlertModel).where(FiredAlertModel.page_title == page_title)
        )
        return result.scalars().one()


async def cleanup_by_page_title(page_title):
    async with async_session_factory() as session:
        await session.execute(
            delete(FiredAlertModel).where(FiredAlertModel.page_title == page_title)
        )
        await session.commit()


async def test_fired_at_is_utc_even_when_the_database_is_not():
    """fired_at has no timezone, and every reader (the API filters, the dashboard) treats it
    as UTC. A hosted Postgres may run in another timezone: the value must not follow it."""
    page_title = "zz_fired_at_timezone"
    try:
        async with async_session_factory() as session:
            await session.execute(text("SET TIME ZONE 'Asia/Jerusalem'"))
            session.add(
                FiredAlertModel(
                    rule_type="threshold",
                    rule_id=1,
                    page_title=page_title,
                    wiki="enwiki",
                    server_name="en.wikipedia.org",
                    user="SomeUser",
                    byte_change=1,
                )
            )
            await session.commit()
        alert = await fetch_by_page_title(page_title)
        utc_now = datetime.now(UTC).replace(tzinfo=None)
        assert abs(alert.fired_at - utc_now) < timedelta(minutes=1)
    finally:
        await cleanup_by_page_title(page_title)


async def test_record_alert_without_edit_count():
    page_title = "zz_record_alert_no_edit_count"
    try:
        await record_alert(
            rule_type="threshold",
            rule_id=1,
            event_id="enwiki:1001",
            page_title=page_title,
            wiki="enwiki",
            server_name="en.wikipedia.org",
            user="SomeUser",
            byte_change=9000,
        )
        alert = await fetch_by_page_title(page_title)
        assert alert.byte_change == 9000
        assert alert.edit_count is None
    finally:
        await cleanup_by_page_title(page_title)


async def test_record_alert_with_edit_count():
    page_title = "zz_record_alert_with_edit_count"
    try:
        await record_alert(
            rule_type="window_count",
            rule_id=2,
            event_id="enwiki:1002",
            page_title=page_title,
            wiki="enwiki",
            server_name="en.wikipedia.org",
            user="SomeUser",
            byte_change=100,
            edit_count=7,
        )
        alert = await fetch_by_page_title(page_title)
        assert alert.edit_count == 7
    finally:
        await cleanup_by_page_title(page_title)


async def fetch_all_by_page_title(page_title):
    async with async_session_factory() as session:
        result = await session.execute(
            select(FiredAlertModel).where(FiredAlertModel.page_title == page_title)
        )
        return list(result.scalars())


def alert_args(page_title, **overrides):
    args = {
        "rule_type": "ThresholdEvaluator",
        "rule_id": 1,
        "event_id": "enwiki:2001",
        "page_title": page_title,
        "wiki": "enwiki",
        "server_name": "en.wikipedia.org",
        "user": "SomeUser",
        "byte_change": 9000,
    }
    args.update(overrides)
    return args


async def test_same_alert_for_the_same_edit_is_recorded_once():
    """Kafka delivers at least once: after a consumer crash the same edit is read again and
    the rule fires again. The second write must not add a second row (ADR-0008)."""
    page_title = "zz_record_alert_duplicate"
    try:
        assert await record_alert(**alert_args(page_title)) is True
        assert await record_alert(**alert_args(page_title)) is False
        alerts = await fetch_all_by_page_title(page_title)
        assert len(alerts) == 1
        assert alerts[0].event_id == "enwiki:2001"
    finally:
        await cleanup_by_page_title(page_title)


async def test_one_edit_can_fire_different_rules():
    """The unique key is rule + edit, not the edit alone: one large edit can trip two
    threshold rules, or a threshold rule and a window-count rule, and each is its own alert."""
    page_title = "zz_record_alert_two_rules"
    try:
        assert await record_alert(**alert_args(page_title, rule_id=1)) is True
        assert await record_alert(**alert_args(page_title, rule_id=2)) is True
        assert (
            await record_alert(
                **alert_args(page_title, rule_type="WindowCountEvaluator", rule_id=1)
            )
            is True
        )
        assert len(await fetch_all_by_page_title(page_title)) == 3
    finally:
        await cleanup_by_page_title(page_title)


async def test_different_edits_on_the_same_rule_are_separate_alerts():
    page_title = "zz_record_alert_two_edits"
    try:
        assert await record_alert(**alert_args(page_title, event_id="enwiki:3001")) is True
        assert await record_alert(**alert_args(page_title, event_id="enwiki:3002")) is True
        assert len(await fetch_all_by_page_title(page_title)) == 2
    finally:
        await cleanup_by_page_title(page_title)


async def test_upgrade_adds_event_id_and_unique_index_to_an_old_table():
    """A database created before ADR-0008 has fired_alerts without event_id, and create_all
    never changes an existing table. Rebuild that old shape inside a transaction, run the
    upgrade statements, check the result, then roll back so the real table is untouched."""
    async with engine.connect() as conn:
        transaction = await conn.begin()
        try:
            # Dropping the column also drops the unique constraint that uses it.
            await conn.execute(text("ALTER TABLE fired_alerts DROP COLUMN event_id"))
            for statement in _UPGRADE_STATEMENTS:
                await conn.execute(text(statement))
            columns = await conn.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name = 'fired_alerts' AND column_name = 'event_id'"
                )
            )
            assert columns.scalar_one() == "event_id"
            index = await conn.execute(
                text(
                    "SELECT indexdef FROM pg_indexes "
                    "WHERE tablename = 'fired_alerts' "
                    "AND indexname = 'uq_fired_alerts_rule_event'"
                )
            )
            indexdef = index.scalar_one()
            assert "UNIQUE" in indexdef
            assert "(rule_type, rule_id, event_id)" in indexdef
        finally:
            await transaction.rollback()
