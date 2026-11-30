"""Transactional outbox + worker.

Producers call `enqueue_*` inside the business transaction, so an event exists if and only if the change
committed. The worker claims events with a short lease (`FOR UPDATE SKIP LOCKED`, committed as PROCESSING),
handles each in its own transaction and marks it DONE; failures are retried with exponential backoff and
end as DEAD after `MAX_ATTEMPTS`. A crashed worker's lease expires and the event is claimed again, so
handlers must be idempotent (capacity evaluation is; notification delivery deduplicates per user).

Capacity evaluations are coalesced: many stock movements in one transaction add one event per godown, and a
worker pass evaluates each godown once however many events are waiting for it.
"""
from collections.abc import Callable
from datetime import timedelta

from sqlalchemy import event, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, sessionmaker

from app.models import OutboxEvent, OutboxStatus
from app.models.common import utcnow

TOPIC_CAPACITY = "capacity.evaluate"
TOPIC_NOTIFY = "notification.alert"
MAX_ATTEMPTS = 5
LEASE = timedelta(seconds=60)
_PENDING_KEY = "phase4_outbox_capacity"


def enqueue_capacity(db: Session, org_id: int, location_id: int, trigger: dict) -> None:
    """Queues a capacity re-evaluation of `location_id` (once per godown per transaction)."""
    seen: set = db.info.setdefault(_PENDING_KEY, set())
    if (org_id, location_id) in seen:
        return
    seen.add((org_id, location_id))
    db.add(OutboxEvent(org_id=org_id, topic=TOPIC_CAPACITY,
                       payload={"location_id": location_id, "trigger": trigger}))


def enqueue_unique(db: Session, org_id: int, topic: str, dedup_key: str, payload: dict) -> None:
    """Inserts an event unless one with the same dedup key already exists (retry-safe producers)."""
    db.execute(pg_insert(OutboxEvent).values(
        org_id=org_id, topic=topic, dedup_key=dedup_key, payload=payload, status=OutboxStatus.PENDING,
        attempts=0, available_at=utcnow(), created_at=utcnow(),
    ).on_conflict_do_nothing(index_elements=["org_id", "dedup_key"],
                             index_where=OutboxEvent.dedup_key.is_not(None)))


@event.listens_for(Session, "after_transaction_end")
def _reset(session: Session, transaction) -> None:
    # per-transaction memo only; savepoints (nested transactions) keep it
    if transaction.parent is None:
        session.info.pop(_PENDING_KEY, None)


def _claim(Session_: sessionmaker, limit: int) -> list[OutboxEvent]:
    now = utcnow()
    with Session_() as db:
        rows = db.scalars(
            select(OutboxEvent)
            .where(or_(
                (OutboxEvent.status == OutboxStatus.PENDING) & (OutboxEvent.available_at <= now),
                (OutboxEvent.status == OutboxStatus.PROCESSING) & (OutboxEvent.locked_until < now),
            ))
            .order_by(OutboxEvent.id).limit(limit).with_for_update(skip_locked=True)
        ).all()
        for e in rows:
            e.status, e.locked_until = OutboxStatus.PROCESSING, now + LEASE
            e.attempts += 1
        db.commit()
        return rows


def _finish(Session_: sessionmaker, ids: list[int], error: str | None) -> None:
    with Session_() as db:
        for e in db.scalars(select(OutboxEvent).where(OutboxEvent.id.in_(ids)).with_for_update()):
            if error is None:
                e.status, e.processed_at, e.last_error, e.locked_until = OutboxStatus.DONE, utcnow(), None, None
            elif e.attempts >= MAX_ATTEMPTS:
                e.status, e.last_error, e.locked_until = OutboxStatus.DEAD, error[:2000], None
            else:
                e.status, e.last_error, e.locked_until = OutboxStatus.PENDING, error[:2000], None
                e.available_at = utcnow() + timedelta(seconds=2 ** e.attempts)
        db.commit()


Handler = Callable[[Session, int, dict], None]


def handlers() -> dict[str, Handler]:
    from app.services import (  # local import: they import this module
        alerts, customer_account, customer_notifications, exports, payments, product_import, subscriptions,
    )

    return {TOPIC_CAPACITY: alerts.handle_capacity_event, TOPIC_NOTIFY: alerts.handle_notification_event,
            payments.TOPIC_WEBHOOK: payments.handle_webhook_event, exports.TOPIC_EXPORT: exports.handle_export_event,
            product_import.TOPIC_IMPORT: product_import.handle_import_event,
            subscriptions.TOPIC_SUBSCRIPTION: subscriptions.handle_webhook,
            customer_account.TOPIC_EMAIL: customer_account.handle_email, customer_notifications.TOPIC_PUSH: customer_notifications.handle_push}


def run_once(Session_: sessionmaker, limit: int = 100) -> dict[str, int]:
    """Processes one batch. Returns counts of processed / failed event rows."""
    events = _claim(Session_, limit)
    groups: dict[tuple, list[OutboxEvent]] = {}
    for e in events:
        # coalesce capacity evaluations per godown; every other event is handled on its own
        key = (e.topic, e.org_id, e.payload.get("location_id")) if e.topic == TOPIC_CAPACITY else (e.id,)
        groups.setdefault(key, []).append(e)
    done = failed = 0
    table = handlers()
    for group in groups.values():
        latest = group[-1]
        ids = [e.id for e in group]
        try:
            handler = table[latest.topic]
            with Session_() as db:
                handler(db, latest.org_id, latest.payload)
                db.commit()
        except Exception as exc:  # noqa: BLE001 - any failure is retried, then dead-lettered
            _finish(Session_, ids, f"{type(exc).__name__}: {exc}")
            failed += len(ids)
            continue
        _finish(Session_, ids, None)
        done += len(ids)
    return {"processed": done, "failed": failed}


def run_until_idle(Session_: sessionmaker, max_batches: int = 50) -> dict[str, int]:
    """Drains ready events (used by tests and the one-shot CLI); events in backoff are left for later."""
    total = {"processed": 0, "failed": 0}
    for _ in range(max_batches):
        r = run_once(Session_)
        total = {k: total[k] + r[k] for k in total}
        if not r["processed"] and not r["failed"]:
            break
    return total
