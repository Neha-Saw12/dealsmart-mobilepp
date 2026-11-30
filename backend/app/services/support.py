"""Customer support tickets.

Isolation: customers see only their own tickets (404 otherwise); staff see tickets of their organization within their
scope - tickets about an order follow that order's store (location scope), general tickets are handled by super and
regional admins. Every staff action is audited; the conversation is append-only (DB trigger); internal notes are never
returned to the customer. Customers are notified of staff replies and resolution.
"""
from sqlalchemy import Select, false, func, or_, select
from sqlalchemy.orm import Session

from app.core.deps import accessible_location_ids
from app.core.permissions import Perm, Role, has_permission
from app.models import Customer, Order, SupportMessage, SupportTicket, TicketCategory, TicketStatus, User
from app.models.common import utcnow
from app.services import audit, customer_notifications
from app.services.transfers import TransferError

T = TicketStatus
MAX_OPEN_PER_CUSTOMER = 10
STAFF_FLOW: dict[TicketStatus, set[TicketStatus]] = {
    T.OPEN: {T.IN_PROGRESS, T.AWAITING_CUSTOMER, T.RESOLVED, T.CLOSED},
    T.IN_PROGRESS: {T.AWAITING_CUSTOMER, T.RESOLVED, T.CLOSED, T.OPEN},
    T.AWAITING_CUSTOMER: {T.IN_PROGRESS, T.RESOLVED, T.CLOSED},
    T.RESOLVED: {T.CLOSED, T.IN_PROGRESS},
    T.CLOSED: set(),
}


def _message(db: Session, t: SupportTicket, body: str, *, customer: Customer | None = None, user: User | None = None,
             internal: bool = False) -> SupportMessage:
    m = SupportMessage(org_id=t.org_id, ticket_id=t.id, author_type="customer" if customer else "staff" if user else "system",
                       author_customer_id=customer.id if customer else None, author_user_id=user.id if user else None,
                       body=body.strip(), internal=internal)
    db.add(m)
    db.flush()
    return m


# --- customer -----------------------------------------------------------------------------------------------------------

def create(db: Session, c: Customer, category: TicketCategory, subject: str, body: str, order_id: int | None, key: str,
           pos_sale_id: int | None = None) -> tuple[SupportTicket, bool]:
    prior = db.scalar(select(SupportTicket).where(SupportTicket.customer_id == c.id, SupportTicket.idempotency_key == key))
    if prior is not None:
        return prior, True
    db.execute(select(Customer.id).where(Customer.id == c.id).with_for_update())      # serialize this customer's creations
    open_count = db.scalar(select(func.count(SupportTicket.id)).where(
        SupportTicket.customer_id == c.id, SupportTicket.status.notin_([T.RESOLVED, T.CLOSED])))
    if open_count >= MAX_OPEN_PER_CUSTOMER:
        raise TransferError(429, "You have many open requests; reply on an existing one or wait for an answer")
    location_id = None
    if order_id is not None:
        o = db.scalar(select(Order).where(Order.id == order_id, Order.customer_id == c.id, Order.org_id == c.org_id))
        if o is None:
            raise TransferError(404, "Order not found")
        location_id = o.location_id
    if pos_sale_id is not None:
        from app.models import PosSale
        sale = db.scalar(select(PosSale).where(PosSale.id == pos_sale_id, PosSale.customer_id == c.id, PosSale.org_id == c.org_id))
        if sale is None:
            raise TransferError(404, "Receipt not found")
        location_id = location_id or sale.location_id
    now = utcnow()
    t = SupportTicket(org_id=c.org_id, customer_id=c.id, reference="pending", category=category, subject=subject.strip(),
                      status=T.OPEN, order_id=order_id, pos_sale_id=pos_sale_id, location_id=location_id, idempotency_key=key, last_customer_message_at=now)
    db.add(t)
    db.flush()
    t.reference = f"SUP-{now:%Y%m%d}-{t.id:06d}"
    _message(db, t, body, customer=c)
    audit.record(db, None, c.org_id, "support.ticket_created", "support_ticket", t.id, location_id=location_id,
                 data={"reference": t.reference, "category": category.value, "customer_id": c.id, "order_id": order_id})
    return t, False


def customer_ticket(db: Session, c: Customer, ticket_id: int, lock: bool = False) -> SupportTicket:
    stmt = select(SupportTicket).where(SupportTicket.id == ticket_id, SupportTicket.customer_id == c.id, SupportTicket.org_id == c.org_id)
    t = db.scalar(stmt.with_for_update() if lock else stmt)
    if t is None:
        raise TransferError(404, "Support request not found")
    return t


def customer_reply(db: Session, c: Customer, ticket_id: int, body: str) -> SupportTicket:
    t = customer_ticket(db, c, ticket_id, lock=True)
    if t.status == T.CLOSED:
        raise TransferError(409, "This request is closed; open a new one")
    _message(db, t, body, customer=c)
    t.last_customer_message_at = utcnow()
    if t.status in (T.AWAITING_CUSTOMER, T.RESOLVED):
        t.status, t.resolved_at = T.IN_PROGRESS if t.assigned_user_id else T.OPEN, None
    audit.record(db, None, t.org_id, "support.customer_reply", "support_ticket", t.id, location_id=t.location_id, data={"customer_id": c.id})
    return t


def customer_close(db: Session, c: Customer, ticket_id: int) -> SupportTicket:
    t = customer_ticket(db, c, ticket_id, lock=True)
    if t.status != T.CLOSED:
        t.status, t.closed_at = T.CLOSED, utcnow()
        audit.record(db, None, t.org_id, "support.closed_by_customer", "support_ticket", t.id, location_id=t.location_id, data={"customer_id": c.id})
    return t


def messages(db: Session, t: SupportTicket, include_internal: bool) -> list[SupportMessage]:
    stmt = select(SupportMessage).where(SupportMessage.ticket_id == t.id).order_by(SupportMessage.id)
    if not include_internal:
        stmt = stmt.where(SupportMessage.internal.is_(False))
    return list(db.scalars(stmt))


# --- staff --------------------------------------------------------------------------------------------------------------

def visible_stmt(db: Session, user: User) -> Select:
    stmt = select(SupportTicket).where(SupportTicket.org_id == user.org_id)
    allowed = accessible_location_ids(db, user)
    if allowed is None:
        return stmt
    general = SupportTicket.location_id.is_(None) if user.role == Role.REGIONAL_ADMIN else false()
    return stmt.where(or_(SupportTicket.location_id.in_(allowed or [-1]), general))


def staff_ticket(db: Session, user: User, ticket_id: int, lock: bool = False) -> SupportTicket:
    stmt = visible_stmt(db, user).where(SupportTicket.id == ticket_id)
    t = db.scalar(stmt.with_for_update() if lock else stmt)
    if t is None:
        raise TransferError(404, "Support request not found")
    return t


def staff_reply(db: Session, user: User, ticket_id: int, body: str, internal: bool) -> SupportTicket:
    t = staff_ticket(db, user, ticket_id, lock=True)
    if t.status == T.CLOSED:
        raise TransferError(409, "This request is closed")
    m = _message(db, t, body, user=user, internal=internal)
    if not internal:
        t.last_staff_message_at = utcnow()
        if t.status in (T.OPEN, T.IN_PROGRESS):
            t.status = T.AWAITING_CUSTOMER
        customer_notifications.on_support_update(db, t, "reply", m.id)
    audit.record(db, user, t.org_id, "support.internal_note" if internal else "support.staff_reply", "support_ticket", t.id,
                 location_id=t.location_id, data={"reference": t.reference, "message_id": m.id})
    return t


def staff_update(db: Session, user: User, ticket_id: int, status: TicketStatus | None, assign: bool, assigned_user_id: int | None) -> SupportTicket:
    t = staff_ticket(db, user, ticket_id, lock=True)
    before = {"status": t.status.value, "assigned_user_id": t.assigned_user_id}
    if assign and assigned_user_id != t.assigned_user_id:
        if assigned_user_id is not None:
            a = db.get(User, assigned_user_id)
            if a is None or a.org_id != t.org_id or not a.is_active or not has_permission(a.role, Perm.SUPPORT_MANAGE):
                raise TransferError(422, "Assign the request to an active support colleague in your organization")
            if db.scalar(visible_stmt(db, a).where(SupportTicket.id == t.id).with_only_columns(SupportTicket.id)) is None:
                raise TransferError(422, "That colleague cannot see this request (outside their stores)")
        t.assigned_user_id = assigned_user_id
        if assigned_user_id is not None and t.status == T.OPEN:
            t.status = T.IN_PROGRESS
    if status is not None and status != t.status:
        if status not in STAFF_FLOW[t.status]:
            raise TransferError(409, f"Invalid status change {t.status.value} -> {status.value}")
        t.status = status
        now = utcnow()
        if status == T.RESOLVED:
            t.resolved_at = now
            customer_notifications.on_support_update(db, t, "resolved")
        elif status == T.CLOSED:
            t.closed_at = now
            customer_notifications.on_support_update(db, t, "closed")
    audit.record(db, user, t.org_id, "support.updated", "support_ticket", t.id, location_id=t.location_id,
                 data={"reference": t.reference, "before": before, "after": {"status": t.status.value, "assigned_user_id": t.assigned_user_id}})
    return t
