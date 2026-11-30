"""Customer account recovery / verification, notifications and devices, support tickets (customer + staff), order
history and return-photo evidence.

/customer/auth/password-reset/*   public; same answer whatever the e-mail; rate limited per client and per account
/customer/account/*               signed-in customer: e-mail verification, password change, sign out everywhere
/customer/notifications, /devices signed-in customer: inbox and push-token registration
/customer/support/*               signed-in customer: own tickets only (404 otherwise)
/support/*                        staff with support:manage, within their organization and store scope; audited
"""
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.api.v1.auth import client_ip
from app.api.v1.commerce import _tx, current_customer
from app.core.config import settings
from app.core.db import get_db
from app.core.deps import require_permission
from app.core.permissions import Perm, has_permission
from app.core.ratelimit import limiter
from app.core.security import create_customer_token
from app.models import (
    Customer, CustomerDevice, CustomerNotification, Order, OrderStatusEvent, PosSale, ReturnImage, ReturnRequest, SupportTicket, TicketCategory,
    TicketStatus, User,
)
from app.models.common import utcnow
from app.schemas import CustomerOut, TokenOut
from app.schemas.customer_care import (
    AcceptedOut, AssigneeOut, ChangePasswordIn, CodeIn, CustomerDeviceIn, CustomerDeviceTokenIn, DeleteAccountIn,
    MessageIn, MessageOut, CustomerNotificationOut, CustomerNotificationPage,
    OrderHistoryOut, ResetConfirmIn, ResetRequestIn, StaffMessageIn, TicketDetailOut, TicketIn, TicketOut, TicketUpdateIn,
)
from app.services import commerce, customer_account, media
from app.services import support as svc

customer_care = APIRouter(prefix="/customer", tags=["customer account & care"])
staff_support = APIRouter(prefix="/support", tags=["support"])
SUPPORT = Depends(require_permission(Perm.SUPPORT_MANAGE))
RESET_ACCEPTED = "If an account exists for this e-mail, we have sent a reset code. It expires in {m} minutes."


def _limit(key: str, n: int, window: int, what: str = "requests") -> None:
    if not limiter.hit(key, n, window):
        raise HTTPException(429, f"Too many {what}; try again later")


# --- password reset (public) ---------------------------------------------------------------------------------------------

@customer_care.post("/auth/password-reset/request", response_model=AcceptedOut, status_code=202)
def password_reset_request(body: ResetRequestIn, request: Request, db: Session = Depends(get_db)):
    _limit(f"creset:ip:{client_ip(request)}", settings.customer_code_requests_per_ip_per_hour, 3600)
    with _tx(db):
        customer_account.request_password_reset(db, body.org_code, body.email)
    return AcceptedOut(message=RESET_ACCEPTED.format(m=settings.customer_reset_code_minutes))


@customer_care.post("/auth/password-reset/confirm", status_code=204)
def password_reset_confirm(body: ResetConfirmIn, request: Request, db: Session = Depends(get_db)):
    _limit(f"creset:confirm:{client_ip(request)}|{body.org_code.lower()}|{body.email.lower()}", 10, 900, "attempts")
    ok = customer_account.confirm_password_reset(db, body.org_code, body.email, body.code, body.new_password)
    db.commit()                                  # also persists a failed attempt (attempt counter / voided code)
    if not ok:
        raise HTTPException(400, customer_account.GENERIC)


# --- signed-in account security ------------------------------------------------------------------------------------------

@customer_care.post("/account/verify-email/request", response_model=AcceptedOut, status_code=202)
def verify_email_request(c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    _limit(f"cverify:req:{c.id}", 3, 3600)
    with _tx(db):
        customer_account.request_email_verification(db, c)
    return AcceptedOut(message=f"We sent a verification code to {c.email}. It expires in {settings.customer_verify_code_minutes} minutes.")


@customer_care.post("/account/verify-email/confirm", response_model=CustomerOut)
def verify_email_confirm(body: CodeIn, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    _limit(f"cverify:confirm:{c.id}", 10, 900, "attempts")
    ok = customer_account.confirm_email_verification(db, c, body.code)
    db.commit()
    if not ok:
        raise HTTPException(400, customer_account.GENERIC)
    db.refresh(c)
    return c


@customer_care.post("/account/password", response_model=TokenOut)
def change_password(body: ChangePasswordIn, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    """Every other session ends; the response carries a fresh token for this device."""
    _limit(f"cpassword:{c.id}", 5, 900, "attempts")
    with _tx(db):
        customer_account.change_password(db, c, body.current_password, body.new_password)
    return TokenOut(access_token=create_customer_token(c.id, c.org_id, c.token_version))


@customer_care.post("/account/sessions/revoke", status_code=204)
def sign_out_everywhere(c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    with _tx(db):
        customer_account.sign_out_everywhere(db, c)


@customer_care.delete("/account", status_code=204)
def delete_account(body: DeleteAccountIn, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    """Permanently deletes customer account, complying with App Store & privacy requirements."""
    with _tx(db):
        customer_account.delete_account(db, c, body.password)


# --- notifications and devices -------------------------------------------------------------------------------------------

@customer_care.get("/notifications", response_model=CustomerNotificationPage)
def my_notifications(limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0), unread: bool = False,
                     c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    stmt = select(CustomerNotification).where(CustomerNotification.customer_id == c.id)
    if unread:
        stmt = stmt.where(CustomerNotification.read_at.is_(None))
    rows = db.scalars(stmt.order_by(CustomerNotification.id.desc()).limit(limit).offset(offset)).all()
    count = db.scalar(select(func.count(CustomerNotification.id)).where(CustomerNotification.customer_id == c.id,
                                                                         CustomerNotification.read_at.is_(None)))
    return CustomerNotificationPage(items=[CustomerNotificationOut.model_validate(r) for r in rows], unread=count or 0)


@customer_care.post("/notifications/{notification_id}/read", status_code=204)
def read_notification(notification_id: int, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    n = db.scalar(select(CustomerNotification).where(CustomerNotification.id == notification_id, CustomerNotification.customer_id == c.id))
    if n is None:
        raise HTTPException(404, "Notification not found")
    if n.read_at is None:
        n.read_at = utcnow()
    db.commit()


@customer_care.post("/notifications/read-all", status_code=204)
def read_all(c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    db.execute(update(CustomerNotification).where(CustomerNotification.customer_id == c.id, CustomerNotification.read_at.is_(None))
               .values(read_at=utcnow()))
    db.commit()


@customer_care.post("/devices", status_code=204)
def register_device(body: CustomerDeviceIn, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    """Registers (or moves) an FCM token to this customer. A token used by another account is re-assigned: one device,
    one signed-in customer."""
    _limit(f"cdevice:{c.id}", 20, 3600)
    d = db.scalar(select(CustomerDevice).where(CustomerDevice.token == body.token).with_for_update())
    if d is None:
        db.add(CustomerDevice(org_id=c.org_id, customer_id=c.id, platform=body.platform, token=body.token, active=True, last_seen_at=utcnow()))
    else:
        d.org_id, d.customer_id, d.platform, d.active, d.last_seen_at = c.org_id, c.id, body.platform, True, utcnow()
    db.commit()


@customer_care.post("/devices/unregister", status_code=204)
def unregister_device(body: CustomerDeviceTokenIn, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    db.execute(update(CustomerDevice).where(CustomerDevice.token == body.token, CustomerDevice.customer_id == c.id).values(active=False))
    db.commit()


# --- order history and return evidence -----------------------------------------------------------------------------------

CUSTOMER_EVENTS = ("placed", "status", "cancelled", "expired", "exception", "exception_resolved")


@customer_care.get("/orders/{order_id}/history", response_model=list[OrderHistoryOut])
def order_history(order_id: int, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    """Recorded status changes only (time + status). Staff identities, notes and exception details are not exposed."""
    with _tx(db):
        o = commerce.customer_order(db, c, order_id)
    rows = db.scalars(select(OrderStatusEvent).where(OrderStatusEvent.order_id == o.id, OrderStatusEvent.event.in_(CUSTOMER_EVENTS),
                                                     OrderStatusEvent.to_status.is_not(None)).order_by(OrderStatusEvent.id)).all()
    return [OrderHistoryOut(status=r.to_status, event="on_hold" if r.event == "exception" else r.event, at=r.created_at) for r in rows]


@customer_care.get("/returns/{return_id}/images/{image_id}")
def my_return_image(return_id: int, image_id: int, thumb: bool = False, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    """Evidence photos of the customer's own return, served through the API (no public URL exists for them)."""
    img = db.scalar(select(ReturnImage).join(ReturnRequest, ReturnRequest.id == ReturnImage.return_id).where(
        ReturnImage.id == image_id, ReturnImage.return_id == return_id, ReturnRequest.customer_id == c.id, ReturnRequest.org_id == c.org_id))
    if img is None:
        raise HTTPException(404, "Image not found")
    try:
        data = media.media_storage().get(img.thumb_key if thumb else img.storage_key)
    except media.MediaError:
        raise HTTPException(404, "Image not found")
    return Response(data, media_type="image/webp", headers={"Cache-Control": "private, max-age=300", "X-Content-Type-Options": "nosniff"})


# --- support: customer ---------------------------------------------------------------------------------------------------

def _names(db: Session, ids: set[int], model) -> dict[int, str]:
    return dict(db.execute(select(model.id, model.full_name).where(model.id.in_(ids))).all()) if ids else {}


def ticket_out(db: Session, t: SupportTicket, *, staff: bool, detail: bool = False) -> TicketOut | TicketDetailOut:
    order_ref = db.scalar(select(Order.reference).where(Order.id == t.order_id)) if t.order_id else None
    receipt = db.scalar(select(PosSale.number).where(PosSale.id == t.pos_sale_id)) if t.pos_sale_id else None
    base = dict(id=t.id, reference=t.reference, category=t.category, subject=t.subject, status=t.status, order_id=t.order_id,
                order_reference=order_ref, pos_sale_id=t.pos_sale_id, receipt_number=receipt, location_id=t.location_id, created_at=t.created_at, updated_at=t.updated_at,
                last_customer_message_at=t.last_customer_message_at, last_staff_message_at=t.last_staff_message_at,
                resolved_at=t.resolved_at, closed_at=t.closed_at)
    if staff:
        users = _names(db, {t.assigned_user_id} - {None}, User)
        base.update(assigned_user_id=t.assigned_user_id, assigned_name=users.get(t.assigned_user_id),
                    customer_name=db.scalar(select(Customer.full_name).where(Customer.id == t.customer_id)))
    if not detail:
        return TicketOut(**base)
    msgs = svc.messages(db, t, include_internal=staff)
    users = _names(db, {m.author_user_id for m in msgs} - {None}, User) if staff else {}
    out = [MessageOut(id=m.id, author_type=m.author_type, body=m.body, internal=m.internal, created_at=m.created_at,
                      # customers see "DealsMart support", never staff names
                      author_name=(users.get(m.author_user_id) if staff else "DealsMart support") if m.author_type == "staff" else
                      ("You" if not staff else base.get("customer_name"))) for m in msgs]
    return TicketDetailOut(**base, messages=out)


@customer_care.post("/support/tickets", response_model=TicketDetailOut, status_code=201)
def create_ticket(body: TicketIn, response: Response, key: str = Header(..., alias="Idempotency-Key", min_length=8, max_length=100),
                  c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    _limit(f"cticket:{c.id}", 10, 3600)
    with _tx(db):
        t, replay = svc.create(db, c, body.category, body.subject, body.message, body.order_id, key, pos_sale_id=body.pos_sale_id)
    if replay:
        response.status_code = 200
    return ticket_out(db, t, staff=False, detail=True)


@customer_care.get("/support/tickets", response_model=list[TicketOut])
def my_tickets(c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    rows = db.scalars(select(SupportTicket).where(SupportTicket.customer_id == c.id).order_by(SupportTicket.updated_at.desc()).limit(100))
    return [ticket_out(db, t, staff=False) for t in rows]


@customer_care.get("/support/tickets/{ticket_id}", response_model=TicketDetailOut)
def my_ticket(ticket_id: int, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    with _tx(db):
        t = svc.customer_ticket(db, c, ticket_id)
    return ticket_out(db, t, staff=False, detail=True)


@customer_care.post("/support/tickets/{ticket_id}/messages", response_model=TicketDetailOut)
def my_reply(ticket_id: int, body: MessageIn, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    _limit(f"cticket:msg:{c.id}", 30, 3600)
    with _tx(db):
        t = svc.customer_reply(db, c, ticket_id, body.body)
    return ticket_out(db, t, staff=False, detail=True)


@customer_care.post("/support/tickets/{ticket_id}/close", response_model=TicketDetailOut)
def my_close(ticket_id: int, c: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    with _tx(db):
        t = svc.customer_close(db, c, ticket_id)
    return ticket_out(db, t, staff=False, detail=True)


# --- support: staff ------------------------------------------------------------------------------------------------------

@staff_support.get("/tickets", response_model=list[TicketOut])
def staff_tickets(status: TicketStatus | None = None, category: TicketCategory | None = None,
                  assigned: str | None = Query(None, pattern="^(me|unassigned)$"), q: str | None = Query(None, max_length=50),
                  limit: int = Query(50, le=200), offset: int = 0, db: Session = Depends(get_db), user: User = SUPPORT):
    stmt = svc.visible_stmt(db, user)
    if status is not None:
        stmt = stmt.where(SupportTicket.status == status)
    if category is not None:
        stmt = stmt.where(SupportTicket.category == category)
    if assigned == "me":
        stmt = stmt.where(SupportTicket.assigned_user_id == user.id)
    elif assigned == "unassigned":
        stmt = stmt.where(SupportTicket.assigned_user_id.is_(None))
    if q:
        stmt = stmt.where(SupportTicket.reference.ilike(f"%{q.strip()}%") | SupportTicket.subject.ilike(f"%{q.strip()}%"))
    rows = db.scalars(stmt.order_by(SupportTicket.updated_at.desc()).limit(limit).offset(offset))
    return [ticket_out(db, t, staff=True) for t in rows]


@staff_support.get("/tickets/{ticket_id}", response_model=TicketDetailOut)
def staff_ticket(ticket_id: int, db: Session = Depends(get_db), user: User = SUPPORT):
    with _tx(db):
        t = svc.staff_ticket(db, user, ticket_id)
    return ticket_out(db, t, staff=True, detail=True)


@staff_support.post("/tickets/{ticket_id}/messages", response_model=TicketDetailOut)
def staff_reply(ticket_id: int, body: StaffMessageIn, db: Session = Depends(get_db), user: User = SUPPORT):
    with _tx(db):
        t = svc.staff_reply(db, user, ticket_id, body.body, body.internal)
    return ticket_out(db, t, staff=True, detail=True)


@staff_support.patch("/tickets/{ticket_id}", response_model=TicketDetailOut)
def staff_update(ticket_id: int, body: TicketUpdateIn, db: Session = Depends(get_db), user: User = SUPPORT):
    with _tx(db):
        t = svc.staff_update(db, user, ticket_id, body.status, body.assign, body.assigned_user_id)
    return ticket_out(db, t, staff=True, detail=True)


@staff_support.get("/assignees", response_model=list[AssigneeOut])
def assignees(db: Session = Depends(get_db), user: User = SUPPORT):
    rows = db.scalars(select(User).where(User.org_id == user.org_id, User.is_active).order_by(User.full_name))
    return [AssigneeOut(id=u.id, full_name=u.full_name, role=u.role.value) for u in rows if has_permission(u.role, Perm.SUPPORT_MANAGE)]

