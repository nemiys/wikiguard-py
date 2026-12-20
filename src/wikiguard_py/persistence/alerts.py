"""Writes the permanent record of an alert that actually fired."""

from sqlalchemy.dialects.postgresql import insert

from wikiguard_py.persistence.database import async_session_factory
from wikiguard_py.persistence.models import FiredAlertModel


async def record_alert(
    rule_type: str,
    rule_id: int,
    event_id: str,
    page_title: str,
    wiki: str,
    server_name: str,
    user: str,
    byte_change: int,
    edit_count: int | None = None,
) -> bool:
    """Records the alert once per rule and edit. Kafka delivers at least once: after a
    consumer crash, edits since the last committed offset are read again, and the rule fires
    again on them. ON CONFLICT DO NOTHING makes the second write a no-op (ADR-0008).
    Returns True if a new row was written, False if this alert was already recorded."""
    statement = (
        insert(FiredAlertModel)
        .values(
            rule_type=rule_type,
            rule_id=rule_id,
            event_id=event_id,
            page_title=page_title,
            wiki=wiki,
            server_name=server_name,
            user=user,
            byte_change=byte_change,
            edit_count=edit_count,
        )
        .on_conflict_do_nothing(index_elements=["rule_type", "rule_id", "event_id"])
        .returning(FiredAlertModel.id)
    )
    async with async_session_factory() as session:
        result = await session.execute(statement)
        await session.commit()
        return result.scalar_one_or_none() is not None
