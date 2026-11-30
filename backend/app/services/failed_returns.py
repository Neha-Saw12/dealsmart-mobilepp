"""Final return of an undeliverable home-delivery order (after a failed attempt, services.customer_delivery).

  failed attempt (order on hold, delivery_failed exception)
      --branch decides "redeliver"--> exception resolved, a new attempt is assigned as before
      --branch decides "return"-->    AWAITING_DRIVER --driver hands the goods back at the branch--> AT_BRANCH
                                      --branch inspects--> sellable units restocked once, damaged / missing recorded,
                                                           order cancelled ("undeliverable") through commerce._cancel
                                      --> REFUND_PENDING (a recorded payment exists) --refund--> REFUNDED
                                      --> CLOSED (nothing was paid, e.g. cash on delivery never collected)

Money follows the existing rules:
* Online: cancelling the order turns each captured payment into a refund request (payments.on_order_cancelled); the refund
  step sends it to the provider (payments.execute_refund) and it completes only when the provider confirms it.
* Cash: only cash that staff recorded as the order's payment (payment_status paid) can be refunded, by staff with a
  cash-book reference. Uncollected cash on delivery is never "refunded": the order's pending payment is cancelled.

Stock: the order's units left the ledger at dispatch. Inspection puts back exactly the sellable units (one ledger
movement per line, keyed by return + line, so a retry can never add them twice); damaged and missing units are recorded
on the return lines and never restocked.

Every step: organization + branch scope (staff) or the holding driver only, order row lock, return row lock, state check,
Idempotency-Key replay through the append-only delivery event history, audit record.
"""
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.permissions import Perm, Role, has_permission
from app.models import (
    CodStatus, CustomerDelivery, CustomerDeliveryStatus, FailedDeliveryReturn, FailedDeliveryReturnLine, FailedReturnStatus, Location,
    MovementType, Order, OrderException, OrderExceptionKind, OrderStatus, PaymentMethod, PaymentStatus, RefundRequest, RefundStatus, User,
)
from app.models.common import utcnow
from app.services import commerce
from app.services.customer_delivery import _event, _flush_event, _replay
from app.services.transfers import TransferError

R = FailedReturnStatus
UNDELIVERABLE = "Undeliverable: returned to the store after a failed delivery"


def _latest_attempt(db: Session, order_id: int) -> CustomerDelivery | None:
    return db.scalar(select(CustomerDelivery).where(CustomerDelivery.order_id == order_id).order_by(CustomerDelivery.id.desc()).limit(1))


def return_for_order(db: Session, order_id: int, lock: bool = False) -> FailedDeliveryReturn | None:
    stmt = select(FailedDeliveryReturn).where(FailedDeliveryReturn.order_id == order_id).order_by(FailedDeliveryReturn.id.desc()).limit(1)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    return db.scalar(stmt)


def open_return_exists(db: Session, order_id: int) -> bool:
    return db.scalar(select(FailedDeliveryReturn.id).where(FailedDeliveryReturn.order_id == order_id,
                                                           FailedDeliveryReturn.status.in_((R.AWAITING_DRIVER, R.AT_BRANCH)))) is not None


# --- branch decision ----------------------------------------------------------------------------------------------------

def decide(db: Session, user: User, order_id: int, decision: str, note: str, key: str | None) -> CustomerDelivery:
    """After a failed attempt: 'redeliver' (resolve the hold; assign again) or 'return' (final return to the branch)."""
    action = "return_decided" if decision == "return" else "redelivery_decided"
    if (prior := _replay(db, user, key, action)) is not None:
        return prior
    if not has_permission(user.role, Perm.ORDERS_FULFILL):
        raise TransferError(403, "Insufficient permissions")
    o = commerce.get_order(db, user, order_id, lock=True)                # branch scope (404 outside it); serializes decisions
    d = _latest_attempt(db, o.id)
    if d is None or d.status != CustomerDeliveryStatus.FAILED or o.status != OrderStatus.EXCEPTION:
        raise TransferError(409, "A decision is taken after a failed delivery attempt, while the order is on hold")
    if db.scalar(select(FailedDeliveryReturn.id).where(FailedDeliveryReturn.delivery_id == d.id)) is not None:
        raise TransferError(409, "A final return was already chosen for this attempt")
    if decision == "redeliver":
        for e in db.scalars(select(OrderException).where(OrderException.order_id == o.id, OrderException.resolved_at.is_(None),
                                                         OrderException.kind == OrderExceptionKind.DELIVERY_FAILED)).all():
            commerce.resolve_exception(db, user, e.id, f"Redeliver: {note}"[:500])
        _event(db, d, action, user, key, note=note)
        _flush_event(db)
        return d
    ret = FailedDeliveryReturn(org_id=o.org_id, order_id=o.id, delivery_id=d.id, location_id=d.location_id, driver_user_id=d.driver_user_id,
                               status=R.AWAITING_DRIVER, decided_by=user.id, decision_note=note, version=0)
    db.add(ret)
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise TransferError(409, "A final return is already open for this order")
    for i in o.items:
        db.add(FailedDeliveryReturnLine(return_id=ret.id, order_item_id=i.id, sku_id=i.sku_id, sku_code=i.sku_code, product_name=i.product_name,
                                        expected_quantity=i.picked_quantity or i.quantity))
    _event(db, d, action, user, key, return_id=ret.id, note=note)
    _flush_event(db)
    from app.services import driver as driver_svc
    branch = db.get(Location, d.location_id)
    driver_svc.notify(db, d.driver_user_id, o.org_id, "delivery.return", "Bring an order back to the store",
                      f"Order {o.reference}: return the goods to {branch.name} and confirm the handover in the app.", f"fdret-decided:{ret.id}")
    return d


# --- driver handover -------------------------------------------------------------------------------------------------------

def driver_return(db: Session, driver: User, delivery_id: int, key: str) -> FailedDeliveryReturn:
    """The driver who holds the goods hands them back at the originating branch (once)."""
    if driver.role != Role.DRIVER:
        raise TransferError(403, "The driver app is for driver accounts only")
    if (prior := _replay(db, driver, key, "returned_to_branch", delivery_id)) is not None:
        return return_for_order(db, prior.order_id)
    ret = db.scalar(select(FailedDeliveryReturn).where(FailedDeliveryReturn.delivery_id == delivery_id, FailedDeliveryReturn.org_id == driver.org_id,
                                                       FailedDeliveryReturn.driver_user_id == driver.id))
    if ret is None:
        raise TransferError(404, "No return is expected from you for this delivery")
    db.scalar(select(Order).where(Order.id == ret.order_id).with_for_update())
    ret = return_for_order(db, ret.order_id, lock=True)
    if ret.status != R.AWAITING_DRIVER:
        raise TransferError(409, "The return to the store was already confirmed")
    ret.status, ret.driver_returned_at, ret.version = R.AT_BRANCH, utcnow(), ret.version + 1
    d = db.get(CustomerDelivery, delivery_id)
    _event(db, d, "returned_to_branch", driver, key, return_id=ret.id)
    _flush_event(db)
    return ret


# --- inspection --------------------------------------------------------------------------------------------------------------

def inspect(db: Session, user: User, order_id: int, results: list[dict], note: str | None, key: str) -> FailedDeliveryReturn:
    """Branch staff count what came back. Every line: sellable + damaged + missing = units that left with the driver."""
    if (prior := _replay(db, user, key, "return_inspected")) is not None:
        return return_for_order(db, prior.order_id)
    if not has_permission(user.role, Perm.RETURNS_MANAGE):
        raise TransferError(403, "Inspecting returns needs returns:manage")
    o = commerce.get_order(db, user, order_id, lock=True)
    ret = return_for_order(db, o.id, lock=True)
    if ret is None:
        raise TransferError(404, "No final return for this order")
    if ret.status == R.AWAITING_DRIVER:
        raise TransferError(409, "The driver has not handed the goods back at the store yet")
    if ret.status != R.AT_BRANCH:
        raise TransferError(409, "This return was already inspected")
    lines = {ln.order_item_id: ln for ln in db.scalars(select(FailedDeliveryReturnLine).where(FailedDeliveryReturnLine.return_id == ret.id))}
    got = {r["order_item_id"]: r for r in results}
    if set(got) != set(lines):
        raise TransferError(422, "Count every line of the order")
    for oid, ln in lines.items():
        r = got[oid]
        s, dmg, miss = r["sellable_quantity"], r["damaged_quantity"], r["missing_quantity"]
        if min(s, dmg, miss) < 0 or s + dmg + miss != ln.expected_quantity:
            raise TransferError(422, f"{ln.sku_code}: sellable + damaged + missing must equal the {ln.expected_quantity} units that left the store")
        ln.sellable_quantity, ln.damaged_quantity, ln.missing_quantity = s, dmg, miss
    # sellable units back to the branch's stock, exactly once (ledger idempotency key per return line)
    from app.services.inventory import MovementRequest, apply_movement, lock_balances
    restock = sorted((ln for ln in lines.values() if ln.sellable_quantity), key=lambda x: x.sku_id)
    if restock:
        lock_balances(db, o.org_id, {(ret.location_id, ln.sku_id) for ln in restock})
        for ln in restock:
            apply_movement(db, user, MovementRequest(location_id=ret.location_id, sku_id=ln.sku_id, type=MovementType.RETURN_RESTOCK,
                                                     on_hand_delta=ln.sellable_quantity, reference_type="failed_delivery_return",
                                                     reference_id=str(ret.id), reason=f"Undelivered order {o.reference}"),
                           f"fdreturn:{ret.id}:line:{ln.id}")
            ln.restocked_quantity = ln.sellable_quantity
    ret.inspected_by, ret.inspected_at, ret.inspection_note = user.id, utcnow(), note
    # the order ends: cancelled as undeliverable (existing cancellation: payment outcome, events, customer notification)
    d = db.get(CustomerDelivery, ret.delivery_id)
    if d.cod_status == CodStatus.DUE:
        d.cod_status, d.cod_amount, d.version = CodStatus.NOT_APPLICABLE, None, d.version + 1      # nothing will be collected
    commerce.cancel_undeliverable(db, user, o, UNDELIVERABLE)
    _settle_outcome(db, o, ret)
    _event(db, d, "return_inspected", user, key, return_id=ret.id, refund_status=ret.status.value,
           lines={ln.sku_code: {"sellable": ln.sellable_quantity, "damaged": ln.damaged_quantity, "missing": ln.missing_quantity} for ln in lines.values()})
    _flush_event(db)
    return ret


def _settle_outcome(db: Session, o: Order, ret: FailedDeliveryReturn) -> None:
    """What is owed back: online captures (refund requests created by the cancellation) or recorded cash; else nothing."""
    ret.version += 1
    if o.payment_method == PaymentMethod.ONLINE:
        reqs = db.scalars(select(RefundRequest).where(RefundRequest.order_id == o.id, RefundRequest.status.in_(
            (RefundStatus.REQUESTED, RefundStatus.FAILED, RefundStatus.PENDING))).order_by(RefundRequest.id)).all()
        if reqs:
            ret.status, ret.refund_method = R.REFUND_PENDING, "online_provider"
            ret.refund_request_id, ret.refund_amount_minor = reqs[0].id, sum(r.amount_minor for r in reqs)
            return
    elif o.payment_status == PaymentStatus.PAID:                       # cash staff recorded (e.g. paid at the store)
        ret.status, ret.refund_method = R.REFUND_PENDING, "cash_offline"
        ret.refund_amount_minor = int(o.grand_total * 100)
        return
    ret.status = R.CLOSED                                              # nothing was collected: nothing to refund


# --- refund -------------------------------------------------------------------------------------------------------------------

def refund(db: Session, user: User, order_id: int, offline_reference: str | None) -> FailedDeliveryReturn:
    if not has_permission(user.role, Perm.REFUNDS_INITIATE):
        raise TransferError(403, "Refunds need refunds:initiate")
    o = commerce.get_order(db, user, order_id, lock=True)
    ret = return_for_order(db, o.id, lock=True)
    if ret is None:
        raise TransferError(404, "No final return for this order")
    if ret.status == R.REFUNDED:
        return ret                                                     # retried click
    if ret.status == R.CLOSED:
        raise TransferError(409, "Nothing to refund: no payment was collected for this order")
    if ret.status != R.REFUND_PENDING:
        raise TransferError(409, "Refunds are issued after the returned goods are inspected")
    d = db.get(CustomerDelivery, ret.delivery_id)
    if ret.refund_method == "online_provider":
        from app.services import payments
        r = payments.execute_refund(db, user, ret.refund_request_id)   # provider-confirmed; idempotent for sent refunds
        if r.status == RefundStatus.PROCESSED:
            _mark_refunded(db, ret, user, request_id=r.id)
        elif r.status == RefundStatus.FAILED:
            raise TransferError(409, {"message": f"The provider declined the refund: {r.failure_reason}", "refund_request_id": r.id})
        else:
            _event(db, d, "return_refund_sent", user, return_id=ret.id, refund_request_id=r.id)
        return ret
    if o.payment_status != PaymentStatus.PAID:
        raise TransferError(409, "No recorded cash payment to refund")
    ref = (offline_reference or "").strip()
    if len(ref) < 3:
        raise TransferError(422, "Cash payments are refunded in cash; enter the cash-book reference")
    ret.offline_refund_reference = ref
    o.refund_required = False
    commerce._event(db, o, "refund_recorded", user=user, method="cash_offline", reference=ref, amount_minor=ret.refund_amount_minor)
    _mark_refunded(db, ret, user, reference=ref)
    return ret


def _mark_refunded(db: Session, ret: FailedDeliveryReturn, user: User | None, **details) -> None:
    ret.status, ret.refunded_at, ret.version = R.REFUNDED, utcnow(), ret.version + 1
    _event(db, db.get(CustomerDelivery, ret.delivery_id), "return_refunded", user, return_id=ret.id, **details)


def on_refund_processed(db: Session, refund_request: RefundRequest) -> None:
    """Payments hook: the provider confirmed a refund that settles an undeliverable order's return."""
    ret = db.scalar(select(FailedDeliveryReturn).where(FailedDeliveryReturn.refund_request_id == refund_request.id).with_for_update())
    if ret is not None and ret.status == R.REFUND_PENDING:
        _mark_refunded(db, ret, None, request_id=refund_request.id, source="provider")


# --- views ---------------------------------------------------------------------------------------------------------------------

def staff_view(db: Session, ret: FailedDeliveryReturn) -> dict:
    lines = db.scalars(select(FailedDeliveryReturnLine).where(FailedDeliveryReturnLine.return_id == ret.id).order_by(FailedDeliveryReturnLine.id)).all()
    o = db.get(Order, ret.order_id)
    drv = db.get(User, ret.driver_user_id)
    return {"id": ret.id, "order_id": ret.order_id, "order_reference": o.reference, "delivery_id": ret.delivery_id, "location_id": ret.location_id,
            "driver_user_id": ret.driver_user_id, "driver_name": drv.full_name, "status": ret.status.value, "decision_note": ret.decision_note,
            "decided_at": ret.created_at, "driver_returned_at": ret.driver_returned_at, "inspected_at": ret.inspected_at,
            "inspection_note": ret.inspection_note, "refund_method": ret.refund_method, "refund_amount_minor": ret.refund_amount_minor,
            "refund_request_id": ret.refund_request_id, "offline_refund_reference": ret.offline_refund_reference, "refunded_at": ret.refunded_at,
            "currency": o.currency, "payment_method": o.payment_method.value,
            "lines": [{"order_item_id": ln.order_item_id, "sku_code": ln.sku_code, "product_name": ln.product_name,
                       "expected_quantity": ln.expected_quantity, "sellable_quantity": ln.sellable_quantity, "damaged_quantity": ln.damaged_quantity,
                       "missing_quantity": ln.missing_quantity, "restocked_quantity": ln.restocked_quantity} for ln in lines]}


def counts_for(db: Session, org_id: int, allowed: set[int] | None) -> dict:
    stmt = select(FailedDeliveryReturn.status, func.count()).where(FailedDeliveryReturn.org_id == org_id).group_by(FailedDeliveryReturn.status)
    if allowed is not None:
        stmt = stmt.where(FailedDeliveryReturn.location_id.in_(allowed))
    return {s.value: n for s, n in db.execute(stmt)}
