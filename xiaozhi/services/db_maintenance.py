"""Lightweight periodic PostgreSQL retention cleanup for high-volume event tables."""

import asyncio
import logging
import os

logger = logging.getLogger("xiaozhi.db_maintenance")

DEFAULT_MQTT_EVENTS_RETENTION_DAYS = 7
DEFAULT_PRUNE_BATCH_SIZE = 5000
DEFAULT_PRUNE_INTERVAL_SECONDS = 6 * 3600  # every 6 hours


def prune_old_mqtt_events(
    store,
    *,
    retention_days: int = DEFAULT_MQTT_EVENTS_RETENTION_DAYS,
    batch_size: int = DEFAULT_PRUNE_BATCH_SIZE,
    max_batches: int = 20,
) -> int:
    """Delete mqtt_gateway_events older than retention_days in small non-blocking batches."""
    if not hasattr(store, "_get_resource_conn"):
        return 0
    days = max(1, int(retention_days or DEFAULT_MQTT_EVENTS_RETENTION_DAYS))
    limit = max(500, min(int(batch_size or DEFAULT_PRUNE_BATCH_SIZE), 10000))
    total_deleted = 0

    for _ in range(max_batches):
        with store._get_resource_conn(role="admin") as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    WITH doomed AS (
                        SELECT id
                        FROM public.mqtt_gateway_events
                        WHERE created_at < NOW() - (%s::int * INTERVAL '1 day')
                        ORDER BY id ASC
                        LIMIT %s
                    )
                    DELETE FROM public.mqtt_gateway_events e
                    USING doomed d
                    WHERE e.id = d.id
                    """,
                    (days, limit),
                )
                deleted = int(cur.rowcount or 0)
            conn.commit()
        total_deleted += deleted
        if deleted < limit:
            break

    if total_deleted > 0:
        logger.info("Pruned %d old rows from mqtt_gateway_events (retention=%dd)", total_deleted, days)
    return total_deleted


async def run_db_maintenance_periodically(store) -> None:
    """Background retention loop that keeps PostgreSQL compact on small VPS hosts."""
    if not hasattr(store, "_get_resource_conn"):
        return
    try:
        retention_days = int(os.getenv("MQTT_EVENTS_RETENTION_DAYS", str(DEFAULT_MQTT_EVENTS_RETENTION_DAYS)))
    except ValueError:
        retention_days = DEFAULT_MQTT_EVENTS_RETENTION_DAYS

    # Small initial delay so server startup stays instantaneous
    await asyncio.sleep(30)
    while True:
        try:
            # Drain old backlog in bounded chunks without starving live queries
            for _ in range(10):
                deleted = await asyncio.to_thread(
                    prune_old_mqtt_events,
                    store,
                    retention_days=retention_days,
                    batch_size=DEFAULT_PRUNE_BATCH_SIZE,
                    max_batches=5,
                )
                if deleted < DEFAULT_PRUNE_BATCH_SIZE * 5:
                    break
                await asyncio.sleep(0.5)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("DB maintenance cycle warning: %s", exc)
        await asyncio.sleep(DEFAULT_PRUNE_INTERVAL_SECONDS)
