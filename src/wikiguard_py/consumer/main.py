"""Consumer entrypoint: reads WikiEditEvents from Kafka, runs every active rule.

Rules are loaded from Postgres (not hardcoded) and reloaded periodically, so
a rule change takes effect without restarting the consumer.
"""

import asyncio
import logging
import time

from aiokafka import AIOKafkaConsumer
from pydantic import ValidationError

from wikiguard_py.consumer.rule_loader import load_evaluators
from wikiguard_py.consumer.stats import record_event_stats
from wikiguard_py.domain.evaluators import WindowCountEvaluator
from wikiguard_py.domain.models import WikiEditEvent
from wikiguard_py.persistence.alerts import record_alert
from wikiguard_py.persistence.database import create_tables
from wikiguard_py.producer.kafka_publisher import TOPIC
from wikiguard_py.redis_client import redis_client
from wikiguard_py.settings import settings

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

CONSUMER_GROUP = "wikiguard-consumers"

RULE_REFRESH_INTERVAL_SECONDS = 10


def parse_message(value: bytes) -> WikiEditEvent | None:
    """One message off the topic, or None if it is not a valid event. A bad message is
    logged and skipped: raising here would stop the consumer, and on restart it would read
    the same message again, a crash loop on one message."""
    try:
        return WikiEditEvent.model_validate_json(value)
    except ValidationError:
        logger.warning("Skipping a message that is not a valid WikiEditEvent: %r", value[:200])
        return None


async def process_message(event: WikiEditEvent, evaluators, redis) -> None:
    """Runs every active rule against one event and records any alert that
    fires. Pulled out of run()'s Kafka loop so it can be tested directly,
    with real evaluators/Redis/Postgres, without running a Kafka consumer."""
    await record_event_stats(redis, event)

    # Bot edits are routine/automated, not suspicious by nature — they
    # still count toward stream stats above, just never toward rules.
    if event.is_bot:
        return

    for evaluator in evaluators:
        if await evaluator.evaluate(event):
            rule_type = type(evaluator).__name__
            logger.info(
                "ALERT [%s]: %s changed %d bytes on %s",
                rule_type,
                event.user,
                event.byte_change,
                event.page_title,
            )
            is_window_count = isinstance(evaluator, WindowCountEvaluator)
            edit_count = evaluator.last_count if is_window_count else None
            recorded = await record_alert(
                rule_type=rule_type,
                rule_id=evaluator.rule_id,
                event_id=event.event_id,
                page_title=event.page_title,
                wiki=event.wiki,
                server_name=event.server_name,
                user=event.user,
                byte_change=event.byte_change,
                edit_count=edit_count,
            )
            if not recorded:
                # The same edit was read again (at-least-once delivery after a restart).
                logger.info(
                    "Alert [%s] for %s already recorded, skipped", rule_type, event.event_id
                )


async def run() -> None:
    await create_tables()

    consumer = AIOKafkaConsumer(
        TOPIC,
        bootstrap_servers=settings.kafka_bootstrap_servers,
        group_id=CONSUMER_GROUP,
    )
    redis = redis_client

    evaluators = await load_evaluators(redis)
    last_refresh = time.monotonic()

    await consumer.start()
    try:
        async for message in consumer:
            if time.monotonic() - last_refresh >= RULE_REFRESH_INTERVAL_SECONDS:
                evaluators = await load_evaluators(redis)
                last_refresh = time.monotonic()

            event = parse_message(message.value)
            if event is not None:
                await process_message(event, evaluators, redis)
    finally:
        await consumer.stop()
        await redis.aclose()


if __name__ == "__main__":
    asyncio.run(run())
