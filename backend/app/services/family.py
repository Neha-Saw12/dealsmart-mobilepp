"""Phase 2: Family Accounts and Household Shopping Service."""
import secrets
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.catalog import Sku
from app.models.commerce import Customer, Order
from app.models.common import utcnow
from app.models.family import (
    CartItemApprovalStatus, Household, HouseholdCartItem, HouseholdInvitation, HouseholdMember,
    HouseholdMemberRole, HouseholdMemberStatus, HouseholdShoppingList, HouseholdShoppingListItem,
    InvitationStatus,
)


class HouseholdError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _member_role(household: Household, customer_id: int) -> HouseholdMember | None:
    for m in household.members:
        if m.customer_id == customer_id and m.status == HouseholdMemberStatus.ACTIVE:
            return m
    return None


def create_household(db: Session, customer: Customer, name: str, max_members: int = 10,
                     monthly_spending_limit: Decimal | None = None,
                     require_approval_for_members: bool = False) -> Household:
    existing = db.scalar(select(Household).where(Household.owner_id == customer.id, Household.is_active.is_(True)))
    if existing:
        raise HouseholdError("You already own an active household", 409)

    hh = Household(
        org_id=customer.org_id,
        name=name,
        owner_id=customer.id,
        max_members=max_members,
        monthly_spending_limit=monthly_spending_limit,
        require_approval_for_members=require_approval_for_members,
        is_active=True,
    )
    db.add(hh)
    db.flush()

    owner_member = HouseholdMember(
        household_id=hh.id,
        customer_id=customer.id,
        role=HouseholdMemberRole.OWNER,
        nickname=customer.full_name,
        spending_limit=None,
        can_checkout=True,
        can_manage_members=True,
        can_view_all_orders=True,
        status=HouseholdMemberStatus.ACTIVE,
    )
    db.add(owner_member)

    # Create default shared shopping list
    default_list = HouseholdShoppingList(
        household_id=hh.id,
        name="Family Groceries",
        created_by_id=customer.id,
        is_default=True,
    )
    db.add(default_list)
    db.commit()
    db.refresh(hh)
    return hh


def get_customer_household(db: Session, customer: Customer) -> tuple[Household | None, HouseholdMember | None]:
    member = db.scalar(
        select(HouseholdMember)
        .join(Household, Household.id == HouseholdMember.household_id)
        .where(
            HouseholdMember.customer_id == customer.id,
            HouseholdMember.status == HouseholdMemberStatus.ACTIVE,
            Household.is_active.is_(True),
            Household.org_id == customer.org_id,
        )
    )
    if not member:
        return None, None
    return member.household, member


def update_household(db: Session, household_id: int, customer: Customer, name: str | None = None,
                     max_members: int | None = None, monthly_spending_limit: Decimal | None = None,
                     require_approval_for_members: bool | None = None) -> Household:
    hh = db.get(Household, household_id)
    if not hh or hh.org_id != customer.org_id or not hh.is_active:
        raise HouseholdError("Household not found", 404)
    member = _member_role(hh, customer.id)
    if not member or (member.role != HouseholdMemberRole.OWNER and not member.can_manage_members):
        raise HouseholdError("Only the owner or managers can edit household settings", 403)

    if name is not None:
        hh.name = name
    if max_members is not None:
        current_count = db.scalar(
            select(func.count(HouseholdMember.id)).where(
                HouseholdMember.household_id == hh.id, HouseholdMember.status == HouseholdMemberStatus.ACTIVE
            )
        ) or 0
        if max_members < current_count:
            raise HouseholdError(f"Cannot lower limit to {max_members}; household already has {current_count} members", 400)
        hh.max_members = max_members
    if monthly_spending_limit is not None:
        hh.monthly_spending_limit = monthly_spending_limit
    if require_approval_for_members is not None:
        hh.require_approval_for_members = require_approval_for_members

    db.commit()
    db.refresh(hh)
    return hh


def invite_member(db: Session, household_id: int, customer: Customer, email: str, role: str = "member") -> HouseholdInvitation:
    hh = db.get(Household, household_id)
    if not hh or hh.org_id != customer.org_id or not hh.is_active:
        raise HouseholdError("Household not found", 404)
    member = _member_role(hh, customer.id)
    if not member or (member.role != HouseholdMemberRole.OWNER and not member.can_manage_members):
        raise HouseholdError("Only household owners and managers can invite members", 403)

    active_members_count = db.scalar(
        select(func.count(HouseholdMember.id)).where(
            HouseholdMember.household_id == hh.id, HouseholdMember.status == HouseholdMemberStatus.ACTIVE
        )
    ) or 0
    if active_members_count >= hh.max_members:
        raise HouseholdError(f"Household membership limit reached ({hh.max_members} members)", 400)

    clean_email = email.strip().lower()
    # Check if user is already a member
    existing_member = db.scalar(
        select(HouseholdMember)
        .join(Customer, Customer.id == HouseholdMember.customer_id)
        .where(HouseholdMember.household_id == hh.id, func.lower(Customer.email) == clean_email, HouseholdMember.status == HouseholdMemberStatus.ACTIVE)
    )
    if existing_member:
        raise HouseholdError("This person is already a member of this household", 409)

    # Check pending invite
    existing_inv = db.scalar(
        select(HouseholdInvitation).where(
            HouseholdInvitation.household_id == hh.id,
            func.lower(HouseholdInvitation.email) == clean_email,
            HouseholdInvitation.status == InvitationStatus.PENDING,
            HouseholdInvitation.expires_at > utcnow(),
        )
    )
    if existing_inv:
        return existing_inv

    code = secrets.token_urlsafe(16)
    inv = HouseholdInvitation(
        household_id=hh.id,
        email=clean_email,
        role=HouseholdMemberRole(role),
        invite_code=code,
        invited_by_id=customer.id,
        status=InvitationStatus.PENDING,
        expires_at=utcnow() + timedelta(days=7),
    )
    db.add(inv)
    db.commit()
    db.refresh(inv)
    return inv


def accept_invitation(db: Session, customer: Customer, invite_code: str) -> HouseholdMember:
    inv = db.scalar(select(HouseholdInvitation).where(HouseholdInvitation.invite_code == invite_code))
    if not inv or inv.status != InvitationStatus.PENDING:
        raise HouseholdError("Invalid or expired invitation", 400)
    if inv.expires_at < utcnow():
        inv.status = InvitationStatus.EXPIRED
        db.commit()
        raise HouseholdError("Invitation has expired", 400)

    hh = db.get(Household, inv.household_id)
    if not hh or not hh.is_active or hh.org_id != customer.org_id:
        raise HouseholdError("Household is no longer active", 400)

    # Check email match
    if inv.email.lower() != customer.email.lower():
        raise HouseholdError("This invitation was sent to a different email address", 403)

    active_members_count = db.scalar(
        select(func.count(HouseholdMember.id)).where(
            HouseholdMember.household_id == hh.id, HouseholdMember.status == HouseholdMemberStatus.ACTIVE
        )
    ) or 0
    if active_members_count >= hh.max_members:
        raise HouseholdError(f"Household is full ({hh.max_members} members limit)", 400)

    # Check if already member
    existing = db.scalar(select(HouseholdMember).where(HouseholdMember.household_id == hh.id, HouseholdMember.customer_id == customer.id))
    if existing:
        existing.status = HouseholdMemberStatus.ACTIVE
        existing.role = inv.role
        inv.status = InvitationStatus.ACCEPTED
        db.commit()
        db.refresh(existing)
        return existing

    member = HouseholdMember(
        household_id=hh.id,
        customer_id=customer.id,
        role=inv.role,
        nickname=customer.full_name,
        can_checkout=inv.role in (HouseholdMemberRole.OWNER, HouseholdMemberRole.ADULT),
        can_manage_members=inv.role == HouseholdMemberRole.OWNER,
        can_view_all_orders=True,
        status=HouseholdMemberStatus.ACTIVE,
    )
    inv.status = InvitationStatus.ACCEPTED
    db.add(member)
    db.commit()
    db.refresh(member)
    return member


def update_member_permissions(db: Session, household_id: int, target_member_id: int, customer: Customer,
                              role: str | None = None, nickname: str | None = None,
                              spending_limit: Decimal | None = None, can_checkout: bool | None = None,
                              can_manage_members: bool | None = None, can_view_all_orders: bool | None = None) -> HouseholdMember:
    hh = db.get(Household, household_id)
    if not hh or hh.org_id != customer.org_id or not hh.is_active:
        raise HouseholdError("Household not found", 404)
    actor = _member_role(hh, customer.id)
    if not actor or (actor.role != HouseholdMemberRole.OWNER and not actor.can_manage_members):
        raise HouseholdError("Permission denied", 403)

    target = db.get(HouseholdMember, target_member_id)
    if not target or target.household_id != hh.id:
        raise HouseholdError("Member not found in household", 404)
    if target.role == HouseholdMemberRole.OWNER and actor.role != HouseholdMemberRole.OWNER:
        raise HouseholdError("Cannot modify household owner", 403)

    if role is not None:
        target.role = HouseholdMemberRole(role)
    if nickname is not None:
        target.nickname = nickname
    if spending_limit is not None:
        target.spending_limit = spending_limit
    if can_checkout is not None:
        target.can_checkout = can_checkout
    if can_manage_members is not None:
        target.can_manage_members = can_manage_members
    if can_view_all_orders is not None:
        target.can_view_all_orders = can_view_all_orders

    db.commit()
    db.refresh(target)
    return target


def remove_member(db: Session, household_id: int, target_member_id: int, customer: Customer) -> None:
    hh = db.get(Household, household_id)
    if not hh or hh.org_id != customer.org_id or not hh.is_active:
        raise HouseholdError("Household not found", 404)
    actor = _member_role(hh, customer.id)
    target = db.get(HouseholdMember, target_member_id)
    if not target or target.household_id != hh.id:
        raise HouseholdError("Member not found", 404)

    # Either self-removal or owner/manager removal
    is_self = target.customer_id == customer.id
    is_manager = actor and (actor.role == HouseholdMemberRole.OWNER or actor.can_manage_members)
    if not is_self and not is_manager:
        raise HouseholdError("Permission denied", 403)
    if target.role == HouseholdMemberRole.OWNER:
        raise HouseholdError("Owner cannot be removed; transfer ownership or deactivate household", 400)

    target.status = HouseholdMemberStatus.SUSPENDED
    db.commit()


# --- Shared Cart ---

def get_shared_cart(db: Session, household_id: int, customer: Customer) -> list[HouseholdCartItem]:
    hh = db.get(Household, household_id)
    if not hh or hh.org_id != customer.org_id or not hh.is_active:
        raise HouseholdError("Household not found", 404)
    if not _member_role(hh, customer.id):
        raise HouseholdError("Not a member of this household", 403)

    return list(db.scalars(
        select(HouseholdCartItem)
        .where(HouseholdCartItem.household_id == hh.id)
        .order_by(HouseholdCartItem.created_at.desc())
    ))


def add_to_shared_cart(db: Session, household_id: int, customer: Customer, sku_id: int, quantity: int, item_notes: str | None = None) -> HouseholdCartItem:
    hh = db.get(Household, household_id)
    if not hh or hh.org_id != customer.org_id or not hh.is_active:
        raise HouseholdError("Household not found", 404)
    member = _member_role(hh, customer.id)
    if not member:
        raise HouseholdError("Not a member of this household", 403)

    sku = db.get(Sku, sku_id)
    if not sku:
        raise HouseholdError("Product SKU not found", 404)

    # Determine approval status based on household settings & member role
    needs_approval = False
    if hh.require_approval_for_members and member.role in (HouseholdMemberRole.MEMBER, HouseholdMemberRole.TEEN):
        needs_approval = True
    elif member.spending_limit is not None and (sku.price * quantity) > member.spending_limit:
        needs_approval = True

    status = CartItemApprovalStatus.PENDING_APPROVAL if needs_approval else CartItemApprovalStatus.APPROVED

    existing = db.scalar(
        select(HouseholdCartItem).where(
            HouseholdCartItem.household_id == hh.id,
            HouseholdCartItem.sku_id == sku_id,
            HouseholdCartItem.added_by_customer_id == customer.id,
        )
    )
    if existing:
        existing.quantity += quantity
        existing.item_notes = item_notes or existing.item_notes
        if needs_approval:
            existing.status = CartItemApprovalStatus.PENDING_APPROVAL
        db.commit()
        db.refresh(existing)
        return existing

    item = HouseholdCartItem(
        household_id=hh.id,
        sku_id=sku_id,
        added_by_customer_id=customer.id,
        quantity=quantity,
        item_notes=item_notes,
        status=status,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


def approve_shared_cart_item(db: Session, household_id: int, item_id: int, customer: Customer, approve: bool) -> HouseholdCartItem:
    hh = db.get(Household, household_id)
    if not hh or hh.org_id != customer.org_id or not hh.is_active:
        raise HouseholdError("Household not found", 404)
    actor = _member_role(hh, customer.id)
    if not actor or (actor.role not in (HouseholdMemberRole.OWNER, HouseholdMemberRole.ADULT) and not actor.can_manage_members):
        raise HouseholdError("Only owners and adult members can approve shared cart items", 403)

    item = db.get(HouseholdCartItem, item_id)
    if not item or item.household_id != hh.id:
        raise HouseholdError("Cart item not found", 404)

    item.status = CartItemApprovalStatus.APPROVED if approve else CartItemApprovalStatus.REJECTED
    item.approved_by_id = customer.id
    item.approved_at = utcnow()
    db.commit()
    db.refresh(item)
    return item


def remove_shared_cart_item(db: Session, household_id: int, item_id: int, customer: Customer) -> None:
    hh = db.get(Household, household_id)
    if not hh or hh.org_id != customer.org_id or not hh.is_active:
        raise HouseholdError("Household not found", 404)
    actor = _member_role(hh, customer.id)
    if not actor:
        raise HouseholdError("Not a member", 403)

    item = db.get(HouseholdCartItem, item_id)
    if not item or item.household_id != hh.id:
        raise HouseholdError("Item not found", 404)

    # Actor must be item creator or owner/manager
    if item.added_by_customer_id != customer.id and actor.role != HouseholdMemberRole.OWNER and not actor.can_manage_members:
        raise HouseholdError("Cannot delete items added by other members", 403)

    db.delete(item)
    db.commit()


# --- Shared Shopping Lists ---

def get_shopping_lists(db: Session, household_id: int, customer: Customer) -> list[HouseholdShoppingList]:
    hh = db.get(Household, household_id)
    if not hh or hh.org_id != customer.org_id or not hh.is_active:
        raise HouseholdError("Household not found", 404)
    if not _member_role(hh, customer.id):
        raise HouseholdError("Not a member", 403)

    return list(db.scalars(
        select(HouseholdShoppingList).where(HouseholdShoppingList.household_id == hh.id).order_by(HouseholdShoppingList.is_default.desc(), HouseholdShoppingList.id)
    ))


def add_shopping_list_item(db: Session, household_id: int, list_id: int, customer: Customer, item_name: str,
                           quantity: int = 1, sku_id: int | None = None, assigned_to_id: int | None = None) -> HouseholdShoppingListItem:
    hh = db.get(Household, household_id)
    if not hh or hh.org_id != customer.org_id or not hh.is_active:
        raise HouseholdError("Household not found", 404)
    if not _member_role(hh, customer.id):
        raise HouseholdError("Not a member", 403)

    slist = db.get(HouseholdShoppingList, list_id)
    if not slist or slist.household_id != hh.id:
        raise HouseholdError("Shopping list not found", 404)

    item = HouseholdShoppingListItem(
        list_id=slist.id,
        item_name=item_name.strip(),
        quantity=quantity,
        sku_id=sku_id,
        added_by_id=customer.id,
        assigned_to_id=assigned_to_id,
        is_checked=False,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


def toggle_shopping_list_item(db: Session, household_id: int, item_id: int, customer: Customer) -> HouseholdShoppingListItem:
    hh = db.get(Household, household_id)
    if not hh or hh.org_id != customer.org_id or not hh.is_active:
        raise HouseholdError("Household not found", 404)
    if not _member_role(hh, customer.id):
        raise HouseholdError("Not a member", 403)

    item = db.get(HouseholdShoppingListItem, item_id)
    if not item or item.shopping_list.household_id != hh.id:
        raise HouseholdError("Item not found", 404)

    item.is_checked = not item.is_checked
    if item.is_checked:
        item.checked_by_id = customer.id
        item.checked_at = utcnow()
    else:
        item.checked_by_id = None
        item.checked_at = None

    db.commit()
    db.refresh(item)
    return item


# --- Household Orders ---

def get_household_orders(db: Session, household_id: int, customer: Customer) -> list[Order]:
    hh = db.get(Household, household_id)
    if not hh or hh.org_id != customer.org_id or not hh.is_active:
        raise HouseholdError("Household not found", 404)
    member = _member_role(hh, customer.id)
    if not member:
        raise HouseholdError("Not a member", 403)

    query = select(Order).where(Order.household_id == hh.id, Order.org_id == customer.org_id)
    if not member.can_view_all_orders and member.role not in (HouseholdMemberRole.OWNER, HouseholdMemberRole.ADULT):
        query = query.where(Order.customer_id == customer.id)

    return list(db.scalars(query.order_by(Order.created_at.desc())))
