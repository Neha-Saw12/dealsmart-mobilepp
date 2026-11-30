"""Customer notifications: inbox rows written inside the business transaction (exactly once per dedup key) and push
delivery through the outbox worker (FCM) after commit.

Producers are the existing event helpers (orders, payments, returns, memberships) plus complaint handling and support
replies, so every customer-visible state change that is recorded also notifies - and nothing else does. Titles and
bodies contain references and statuses only; `data` carries ids for deep links, never personal data.
"""
import logging

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.models import CustomerDevice, CustomerNotification
from app.models.common import utcnow
from app.services import outbox

log = logging.getLogger("dealsmart.customer_notifications")
TOPIC_PUSH = "customer.push"


def notify(db: Session, org_id: int, customer_id: int, kind: str, title: str, body: str, data: dict, dedup_key: str) -> int | None:
    nid = db.execute(pg_insert(CustomerNotification).values(
        org_id=org_id, customer_id=customer_id, kind=kind, title=title[:200], body=body[:1000], data=data, dedup_key=dedup_key[:200],
        push_status="pending", created_at=utcnow(),
    ).on_conflict_do_nothing(constraint="uq_customer_notifications_dedup").returning(CustomerNotification.id)).scalar()
    if nid is not None:
        outbox.enqueue_unique(db, org_id, TOPIC_PUSH, f"cpush:{nid}", {"notification_id": nid})
    return nid


# --- producers ----------------------------------------------------------------------------------------------------------

_ORDER_STATUS_TEXT = {
    "confirmed": ("Order confirmed", "The store has confirmed order {ref}."),
    "ready_for_dispatch": ("Order packed", "Order {ref} is packed."),
    "dispatched": ("Order dispatched", "Order {ref} has left the store."),
    "out_for_delivery": ("Out for delivery", "Order {ref} is out for delivery."),
    "delivered": ("Order delivered", "Order {ref} has been delivered."),
}


def on_order_event(db: Session, o, event: str, frm: str | None, to: str | None, details: dict) -> None:
    ref, data = o.reference, {"order_id": o.id}
    if event == "placed":
        notify(db, o.org_id, o.customer_id, "order.placed", "Order placed", f"We received order {ref}.", data, f"order:{o.id}:placed")
    elif event == "status" and to in _ORDER_STATUS_TEXT:
        title, body = _ORDER_STATUS_TEXT[to]
        if to == "ready_for_dispatch" and o.fulfillment_type.value == "pickup":
            title, body = "Ready for pickup", "Order {ref} is ready to collect at the store."
        notify(db, o.org_id, o.customer_id, "order.status", title, body.format(ref=ref), {**data, "status": to}, f"order:{o.id}:status:{to}")
    elif event in ("cancelled", "expired"):
        notify(db, o.org_id, o.customer_id, "order.cancelled", "Order cancelled",
               f"Order {ref} was cancelled." if event == "cancelled" else f"Order {ref} expired before it was confirmed.", data, f"order:{o.id}:cancelled")
    elif event == "payment_status":
        new = details.get("payment_to")
        if new == "paid":
            notify(db, o.org_id, o.customer_id, "payment.confirmed", "Payment confirmed", f"Payment for order {ref} is confirmed.", data,
                   f"order:{o.id}:paid")
        elif new in ("refunded", "partially_refunded"):
            notify(db, o.org_id, o.customer_id, "refund.confirmed", "Refund confirmed", f"A refund for order {ref} has been processed.", data,
                   f"order:{o.id}:{new}")


def on_payment_event(db: Session, o, event: str, details: dict, refund=None) -> None:
    if event == "refund_processed" and refund is not None:
        notify(db, o.org_id, o.customer_id, "refund.confirmed", "Refund confirmed",
               f"Your refund for order {o.reference} has been processed by the payment provider.", {"order_id": o.id},
               f"refund:{refund.id}:processed")


def on_return_event(db: Session, rma, event: str, to: str | None) -> None:
    data = {"return_id": rma.id, "order_id": rma.order_id}
    text = {
        "approved": ("Return approved", f"Your return {rma.reference} was approved."),
        "rejected": ("Return not approved", f"Your return {rma.reference} was not approved. See the store's note in the app."),
        "pickup_scheduled": ("Return pickup scheduled", f"Pickup for return {rma.reference} is scheduled."),
        "refunded": ("Refund confirmed", f"The refund for return {rma.reference} is complete."),
    }.get(event)
    if text:
        notify(db, rma.org_id, rma.customer_id, f"return.{event}", text[0], text[1], data, f"return:{rma.id}:{event}")


def on_subscription_event(db: Session, sub, event: str, details: dict) -> None:
    data = {"subscription_id": sub.id}
    period = details.get("period_end")
    text = {
        "activated": ("Membership active", f"Your {sub.plan_name} membership is active."),
        "renewed": ("Membership renewed", f"Your {sub.plan_name} membership has been renewed."),
        "expiry_reminder": ("Membership ending soon", f"Your {sub.plan_name} membership ends soon. Renew to keep your benefits."),
        "past_due": ("Membership renewal due", f"Your {sub.plan_name} membership term has ended. Renew to restore your benefits."),
        "expired": ("Membership expired", f"Your {sub.plan_name} membership has expired."),
    }.get(event)
    if text:
        notify(db, sub.org_id, sub.customer_id, f"membership.{event}", text[0], text[1], data,
               f"sub:{sub.id}:{event}:{period or details.get('period') or sub.current_period_end}")


def on_complaint_update(db: Session, f, status_changed: bool, responded: bool) -> None:
    if f.kind.value != "complaint" or not (status_changed or responded):
        return
    what = "replied to" if responded and not status_changed else f"marked {f.status.value.replace('_', ' ')}"
    notify(db, f.org_id, f.customer_id, "complaint.updated", "Complaint updated", f"The store {what} your complaint.",
           {"order_id": f.order_id, "feedback_id": f.id}, f"complaint:{f.id}:{f.status.value}:{f.responded_at}")


def on_support_update(db: Session, t, what: str, message_id: int | None = None) -> None:
    notify(db, t.org_id, t.customer_id, "support.updated", f"Support {t.reference}",
           {"reply": "You have a new reply from DealsMart support.", "resolved": "Your support request was marked resolved.",
            "closed": "Your support request was closed."}.get(what, "Your support request was updated."),
           {"ticket_id": t.id}, f"support:{t.id}:{what}:{message_id or t.status.value}")


# --- push delivery (outbox worker) ---------------------------------------------------------------------------------------

def handle_push(db: Session, org_id: int, payload: dict) -> None:
    from app.services import fcm
    n = db.get(CustomerNotification, payload["notification_id"])
    if n is None or n.push_status not in ("pending", "failed"):
        return
    client = fcm.client()
    if client is None:
        n.push_status = "not_configured"          # inbox only; nothing is claimed as delivered
        return
    devices = db.scalars(select(CustomerDevice).where(CustomerDevice.customer_id == n.customer_id, CustomerDevice.active)).all()
    if not devices:
        n.push_status = "no_devices"
        return
    sent = transient = 0
    for d in devices:
        try:
            result = client.send(d.token, n.title, n.body, {"notification_id": n.id, "kind": n.kind, **n.data})
        except fcm.FcmError:
            transient += 1
            continue
        if result == "sent":
            sent += 1
        elif result == "unregistered":
            d.active = False                       # app uninstalled / token rotated
    if not sent and transient:
        raise fcm.FcmError("no device reached; retrying")   # worker retries with backoff (nothing was delivered yet)
    n.push_status = "sent" if sent else "failed"
    log.info("customer push", extra={"event": "customer.push", "notification_id": n.id, "devices": len(devices), "sent": sent})
