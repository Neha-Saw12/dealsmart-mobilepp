"""Phase 2: Family Accounts and Household Shopping API Router."""
from decimal import Decimal
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.api.v1.commerce import current_customer
from app.core.db import get_db
from app.models.catalog import Product, Sku
from app.models.commerce import Customer
from app.models.family import Household, HouseholdMember, HouseholdMemberRole
from app.schemas.family import (
    AcceptInviteIn, HouseholdCreateIn, HouseholdDetailOut, HouseholdInvitationOut, HouseholdInviteIn,
    HouseholdMemberOut, HouseholdOut, HouseholdUpdateIn, MemberUpdateIn, SharedCartApprovalIn,
    SharedCartItemIn, SharedCartItemOut, ShoppingListItemCreateIn, ShoppingListItemOut, ShoppingListOut,
)
from app.services import family as svc

router = APIRouter(prefix="/customer/households", tags=["Customer Households"])


def _sku_product_name(db: Session, sku: Sku | None) -> str:
    if not sku:
        return ""
    prod = db.get(Product, sku.product_id)
    return prod.name if prod else sku.code


def _hh_out(hh: Household, member: HouseholdMember) -> HouseholdOut:
    active_members = [m for m in hh.members if m.status == "active"]
    owner_name = next((m.customer.full_name for m in active_members if m.role == HouseholdMemberRole.OWNER), "Unknown")
    return HouseholdOut(
        id=hh.id,
        name=hh.name,
        owner_id=hh.owner_id,
        owner_name=owner_name,
        max_members=hh.max_members,
        member_count=len(active_members),
        monthly_spending_limit=hh.monthly_spending_limit,
        current_month_spent=Decimal("0.00"),
        require_approval_for_members=hh.require_approval_for_members,
        is_active=hh.is_active,
        user_role=member.role.value,
        created_at=hh.created_at,
        updated_at=hh.updated_at,
    )


def _member_out(m: HouseholdMember) -> HouseholdMemberOut:
    return HouseholdMemberOut(
        id=m.id,
        customer_id=m.customer_id,
        full_name=m.customer.full_name,
        email=m.customer.email,
        phone=m.customer.phone,
        role=m.role.value,
        nickname=m.nickname,
        spending_limit=m.spending_limit,
        can_checkout=m.can_checkout,
        can_manage_members=m.can_manage_members,
        can_view_all_orders=m.can_view_all_orders,
        status=m.status.value,
        joined_at=m.joined_at,
    )


@router.post("", response_model=HouseholdOut, status_code=status.HTTP_201_CREATED)
def create_household(body: HouseholdCreateIn, customer: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    try:
        hh = svc.create_household(
            db, customer, body.name, body.max_members, body.monthly_spending_limit, body.require_approval_for_members
        )
        member = next(m for m in hh.members if m.customer_id == customer.id)
        return _hh_out(hh, member)
    except svc.HouseholdError as e:
        raise HTTPException(e.status_code, e.message)


@router.get("/current", response_model=HouseholdDetailOut | None)
def get_current_household(customer: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    hh, member = svc.get_customer_household(db, customer)
    if not hh or not member:
        return None

    active_members = [_member_out(m) for m in hh.members if m.status == "active"]
    pending_invites = [
        HouseholdInvitationOut(
            id=i.id,
            household_id=i.household_id,
            email=i.email,
            role=i.role.value,
            invite_code=i.invite_code,
            status=i.status.value,
            expires_at=i.expires_at,
            created_at=i.created_at,
        )
        for i in hh.invitations if i.status == "pending"
    ]
    base = _hh_out(hh, member)
    return HouseholdDetailOut(
        **base.model_dump(),
        members=active_members,
        pending_invitations=pending_invites,
    )


@router.patch("/{id}", response_model=HouseholdOut)
def update_household(id: int, body: HouseholdUpdateIn, customer: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    try:
        hh = svc.update_household(
            db, id, customer, body.name, body.max_members, body.monthly_spending_limit, body.require_approval_for_members
        )
        member = next(m for m in hh.members if m.customer_id == customer.id)
        return _hh_out(hh, member)
    except svc.HouseholdError as e:
        raise HTTPException(e.status_code, e.message)


@router.post("/{id}/invitations", response_model=HouseholdInvitationOut, status_code=status.HTTP_201_CREATED)
def invite_member(id: int, body: HouseholdInviteIn, customer: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    try:
        inv = svc.invite_member(db, id, customer, body.email, body.role)
        return HouseholdInvitationOut(
            id=inv.id,
            household_id=inv.household_id,
            email=inv.email,
            role=inv.role.value,
            invite_code=inv.invite_code,
            status=inv.status.value,
            expires_at=inv.expires_at,
            created_at=inv.created_at,
        )
    except svc.HouseholdError as e:
        raise HTTPException(e.status_code, e.message)


@router.post("/invitations/accept", response_model=HouseholdMemberOut)
def accept_invitation(body: AcceptInviteIn, customer: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    try:
        member = svc.accept_invitation(db, customer, body.invite_code)
        return _member_out(member)
    except svc.HouseholdError as e:
        raise HTTPException(e.status_code, e.message)


@router.patch("/{id}/members/{member_id}", response_model=HouseholdMemberOut)
def update_member(id: int, member_id: int, body: MemberUpdateIn, customer: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    try:
        member = svc.update_member_permissions(
            db, id, member_id, customer, body.role, body.nickname, body.spending_limit,
            body.can_checkout, body.can_manage_members, body.can_view_all_orders
        )
        return _member_out(member)
    except svc.HouseholdError as e:
        raise HTTPException(e.status_code, e.message)


@router.delete("/{id}/members/{member_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_member(id: int, member_id: int, customer: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    try:
        svc.remove_member(db, id, member_id, customer)
    except svc.HouseholdError as e:
        raise HTTPException(e.status_code, e.message)


# --- Shared Cart ---

@router.get("/{id}/cart", response_model=list[SharedCartItemOut])
def get_shared_cart(id: int, customer: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    try:
        items = svc.get_shared_cart(db, id, customer)
        out = []
        for i in items:
            sku = db.get(Sku, i.sku_id)
            c = db.get(Customer, i.added_by_customer_id)
            appr = db.get(Customer, i.approved_by_id) if i.approved_by_id else None
            out.append(SharedCartItemOut(
                id=i.id,
                sku_id=i.sku_id,
                sku_code=sku.code if sku else "",
                product_name=_sku_product_name(db, sku),
                quantity=i.quantity,
                unit_price=sku.price if sku else Decimal("0.00"),
                line_total=(sku.price * i.quantity) if sku else Decimal("0.00"),
                added_by_id=i.added_by_customer_id,
                added_by_name=c.full_name if c else "Member",
                item_notes=i.item_notes,
                status=i.status.value,
                approved_by_id=i.approved_by_id,
                approved_by_name=appr.full_name if appr else None,
                approved_at=i.approved_at,
                created_at=i.created_at,
            ))
        return out
    except svc.HouseholdError as e:
        raise HTTPException(e.status_code, e.message)


@router.post("/{id}/cart", response_model=SharedCartItemOut, status_code=status.HTTP_201_CREATED)
def add_to_shared_cart(id: int, body: SharedCartItemIn, customer: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    try:
        item = svc.add_to_shared_cart(db, id, customer, body.sku_id, body.quantity, body.item_notes)
        sku = db.get(Sku, item.sku_id)
        return SharedCartItemOut(
            id=item.id,
            sku_id=item.sku_id,
            sku_code=sku.code if sku else "",
            product_name=_sku_product_name(db, sku),
            quantity=item.quantity,
            unit_price=sku.price if sku else Decimal("0.00"),
            line_total=(sku.price * item.quantity) if sku else Decimal("0.00"),
            added_by_id=item.added_by_customer_id,
            added_by_name=customer.full_name,
            item_notes=item.item_notes,
            status=item.status.value,
            approved_by_id=item.approved_by_id,
            approved_by_name=None,
            approved_at=item.approved_at,
            created_at=item.created_at,
        )
    except svc.HouseholdError as e:
        raise HTTPException(e.status_code, e.message)


@router.patch("/{id}/cart/{item_id}/approve", response_model=SharedCartItemOut)
def approve_shared_cart_item(id: int, item_id: int, body: SharedCartApprovalIn, customer: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    try:
        item = svc.approve_shared_cart_item(db, id, item_id, customer, body.status == "approved")
        sku = db.get(Sku, item.sku_id)
        appr = db.get(Customer, item.approved_by_id) if item.approved_by_id else None
        c = db.get(Customer, item.added_by_customer_id)
        return SharedCartItemOut(
            id=item.id,
            sku_id=item.sku_id,
            sku_code=sku.code if sku else "",
            product_name=_sku_product_name(db, sku),
            quantity=item.quantity,
            unit_price=sku.price if sku else Decimal("0.00"),
            line_total=(sku.price * item.quantity) if sku else Decimal("0.00"),
            added_by_id=item.added_by_customer_id,
            added_by_name=c.full_name if c else "Member",
            item_notes=item.item_notes,
            status=item.status.value,
            approved_by_id=item.approved_by_id,
            approved_by_name=appr.full_name if appr else None,
            approved_at=item.approved_at,
            created_at=item.created_at,
        )
    except svc.HouseholdError as e:
        raise HTTPException(e.status_code, e.message)


@router.delete("/{id}/cart/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_from_shared_cart(id: int, item_id: int, customer: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    try:
        svc.remove_shared_cart_item(db, id, item_id, customer)
    except svc.HouseholdError as e:
        raise HTTPException(e.status_code, e.message)


# --- Shared Shopping Lists ---

@router.get("/{id}/shopping-lists", response_model=list[ShoppingListOut])
def get_shopping_lists(id: int, customer: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    try:
        lists = svc.get_shopping_lists(db, id, customer)
        out = []
        for shopping_list in lists:
            items_out = []
            for item in shopping_list.items:
                added = db.get(Customer, item.added_by_id)
                assigned = db.get(Customer, item.assigned_to_id) if item.assigned_to_id else None
                items_out.append(ShoppingListItemOut(
                    id=item.id,
                    list_id=item.list_id,
                    item_name=item.item_name,
                    quantity=item.quantity,
                    sku_id=item.sku_id,
                    added_by_id=item.added_by_id,
                    added_by_name=added.full_name if added else "Member",
                    assigned_to_id=item.assigned_to_id,
                    assigned_to_name=assigned.full_name if assigned else None,
                    is_checked=item.is_checked,
                    checked_by_id=item.checked_by_id,
                    checked_at=item.checked_at,
                    created_at=item.created_at,
                ))
            out.append(ShoppingListOut(
                id=shopping_list.id,
                household_id=shopping_list.household_id,
                name=shopping_list.name,
                is_default=shopping_list.is_default,
                created_by_id=shopping_list.created_by_id,
                items=items_out,
                created_at=shopping_list.created_at,
            ))
        return out
    except svc.HouseholdError as e:
        raise HTTPException(e.status_code, e.message)


@router.post("/{id}/shopping-lists/{list_id}/items", response_model=ShoppingListItemOut, status_code=status.HTTP_201_CREATED)
def add_shopping_list_item(id: int, list_id: int, body: ShoppingListItemCreateIn, customer: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    try:
        item = svc.add_shopping_list_item(db, id, list_id, customer, body.item_name, body.quantity, body.sku_id, body.assigned_to_id)
        assigned = db.get(Customer, item.assigned_to_id) if item.assigned_to_id else None
        return ShoppingListItemOut(
            id=item.id,
            list_id=item.list_id,
            item_name=item.item_name,
            quantity=item.quantity,
            sku_id=item.sku_id,
            added_by_id=item.added_by_id,
            added_by_name=customer.full_name,
            assigned_to_id=item.assigned_to_id,
            assigned_to_name=assigned.full_name if assigned else None,
            is_checked=item.is_checked,
            checked_by_id=item.checked_by_id,
            checked_at=item.checked_at,
            created_at=item.created_at,
        )
    except svc.HouseholdError as e:
        raise HTTPException(e.status_code, e.message)


@router.patch("/{id}/shopping-lists/items/{item_id}/toggle", response_model=ShoppingListItemOut)
def toggle_shopping_list_item(id: int, item_id: int, customer: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    try:
        item = svc.toggle_shopping_list_item(db, id, item_id, customer)
        added = db.get(Customer, item.added_by_id)
        assigned = db.get(Customer, item.assigned_to_id) if item.assigned_to_id else None
        return ShoppingListItemOut(
            id=item.id,
            list_id=item.list_id,
            item_name=item.item_name,
            quantity=item.quantity,
            sku_id=item.sku_id,
            added_by_id=item.added_by_id,
            added_by_name=added.full_name if added else "Member",
            assigned_to_id=item.assigned_to_id,
            assigned_to_name=assigned.full_name if assigned else None,
            is_checked=item.is_checked,
            checked_by_id=item.checked_by_id,
            checked_at=item.checked_at,
            created_at=item.created_at,
        )
    except svc.HouseholdError as e:
        raise HTTPException(e.status_code, e.message)


# --- Household Orders ---

@router.get("/{id}/orders", response_model=list[dict])
def get_household_orders(id: int, customer: Customer = Depends(current_customer), db: Session = Depends(get_db)):
    try:
        orders = svc.get_household_orders(db, id, customer)
        out = []
        for o in orders:
            placed_by = db.get(Customer, o.customer_id)
            out.append({
                "id": o.id,
                "reference": o.reference,
                "placed_by_id": o.customer_id,
                "placed_by_name": placed_by.full_name if placed_by else "Member",
                "created_at": o.created_at,
                "status": o.status.value,
                "grand_total": str(o.grand_total),
                "items_count": len(o.items),
                "items": [
                    {
                        "id": item.id,
                        "sku_code": item.sku_code,
                        "product_name": item.product_name,
                        "quantity": item.quantity,
                        "unit_price": str(item.unit_price),
                        "line_total": str(item.line_total),
                        "attributed_customer_id": item.attributed_customer_id,
                        "item_notes": item.item_notes,
                    }
                    for item in o.items
                ],
            })
        return out
    except svc.HouseholdError as e:
        raise HTTPException(e.status_code, e.message)
