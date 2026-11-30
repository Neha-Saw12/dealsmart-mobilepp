"""Phase 2: Family Accounts & Household Shopping.

Supports household coordination:
- Multi-member households (10+ members configurable)
- Owner & member roles (owner, adult, member, teen)
- Spending limits & restricted purchase approval
- Shared shopping lists with assignments and checkoffs
- Shared cart contribution with member attribution
- Consolidated checkout with shared delivery addresses
- Privacy controls between members
"""
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean, CheckConstraint, DateTime, Enum, ForeignKey, Index, Integer, Numeric, String, UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base
from app.models.common import TimestampMixin, utcnow

if TYPE_CHECKING:  # the relationship below resolves "Customer" through the mapper registry at runtime
    from app.models.commerce import Customer


class HouseholdMemberRole(StrEnum):
    OWNER = "owner"
    ADULT = "adult"
    MEMBER = "member"
    TEEN = "teen"


class HouseholdMemberStatus(StrEnum):
    ACTIVE = "active"
    SUSPENDED = "suspended"


class InvitationStatus(StrEnum):
    PENDING = "pending"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    REVOKED = "revoked"
    EXPIRED = "expired"


class CartItemApprovalStatus(StrEnum):
    APPROVED = "approved"
    PENDING_APPROVAL = "pending_approval"
    REJECTED = "rejected"


def _enum(e, length=30):
    return Enum(e, native_enum=False, length=length)


class Household(TimestampMixin, Base):
    """Household entity grouping family/household members under an owner."""
    __tablename__ = "households"
    __table_args__ = (
        CheckConstraint("max_members >= 2 AND max_members <= 100", name="ck_household_max_members"),
        CheckConstraint("monthly_spending_limit IS NULL OR monthly_spending_limit >= 0", name="ck_hh_spending_limit_nonneg"),
        Index("ix_households_org_owner", "org_id", "owner_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    owner_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), index=True)
    max_members: Mapped[int] = mapped_column(Integer, default=10, server_default="10")
    monthly_spending_limit: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    require_approval_for_members: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")

    members: Mapped[list["HouseholdMember"]] = relationship(
        "HouseholdMember", back_populates="household", cascade="all, delete-orphan", order_by="HouseholdMember.id"
    )
    invitations: Mapped[list["HouseholdInvitation"]] = relationship(
        "HouseholdInvitation", back_populates="household", cascade="all, delete-orphan"
    )
    shared_cart_items: Mapped[list["HouseholdCartItem"]] = relationship(
        "HouseholdCartItem", back_populates="household", cascade="all, delete-orphan"
    )
    shopping_lists: Mapped[list["HouseholdShoppingList"]] = relationship(
        "HouseholdShoppingList", back_populates="household", cascade="all, delete-orphan"
    )


class HouseholdMember(TimestampMixin, Base):
    """Membership of a customer within a household."""
    __tablename__ = "household_members"
    __table_args__ = (
        UniqueConstraint("household_id", "customer_id", name="uq_household_member_customer"),
        CheckConstraint("spending_limit IS NULL OR spending_limit >= 0", name="ck_member_spending_limit_nonneg"),
        Index("ix_hh_members_customer", "customer_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    household_id: Mapped[int] = mapped_column(ForeignKey("households.id", ondelete="CASCADE"), index=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"))
    role: Mapped[HouseholdMemberRole] = mapped_column(_enum(HouseholdMemberRole, 20), default=HouseholdMemberRole.MEMBER)
    nickname: Mapped[str | None] = mapped_column(String(60))
    spending_limit: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    can_checkout: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    can_manage_members: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    can_view_all_orders: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    status: Mapped[HouseholdMemberStatus] = mapped_column(_enum(HouseholdMemberStatus, 20), default=HouseholdMemberStatus.ACTIVE)
    joined_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    household: Mapped["Household"] = relationship("Household", back_populates="members")
    customer: Mapped["Customer"] = relationship("Customer")


class HouseholdInvitation(TimestampMixin, Base):
    """Secure invitation to join a household."""
    __tablename__ = "household_invitations"
    __table_args__ = (
        UniqueConstraint("invite_code", name="uq_hh_invitation_code"),
        Index("ix_hh_invitations_email", "email"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    household_id: Mapped[int] = mapped_column(ForeignKey("households.id", ondelete="CASCADE"), index=True)
    email: Mapped[str] = mapped_column(String(255))
    role: Mapped[HouseholdMemberRole] = mapped_column(_enum(HouseholdMemberRole, 20), default=HouseholdMemberRole.MEMBER)
    invite_code: Mapped[str] = mapped_column(String(64))
    invited_by_id: Mapped[int] = mapped_column(ForeignKey("customers.id"))
    status: Mapped[InvitationStatus] = mapped_column(_enum(InvitationStatus, 20), default=InvitationStatus.PENDING)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    household: Mapped["Household"] = relationship("Household", back_populates="invitations")


class HouseholdCartItem(TimestampMixin, Base):
    """Shared cart contributions attributed to household members."""
    __tablename__ = "household_cart_items"
    __table_args__ = (
        UniqueConstraint("household_id", "sku_id", "added_by_customer_id", name="uq_hh_cart_item_member_sku"),
        CheckConstraint("quantity > 0 AND quantity <= 1000", name="ck_hh_cart_item_qty"),
        Index("ix_hh_cart_items_hh_status", "household_id", "status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    household_id: Mapped[int] = mapped_column(ForeignKey("households.id", ondelete="CASCADE"), index=True)
    sku_id: Mapped[int] = mapped_column(ForeignKey("skus.id"))
    added_by_customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), index=True)
    quantity: Mapped[int] = mapped_column(Integer)
    item_notes: Mapped[str | None] = mapped_column(String(200))
    status: Mapped[CartItemApprovalStatus] = mapped_column(_enum(CartItemApprovalStatus, 25), default=CartItemApprovalStatus.APPROVED)
    approved_by_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id"))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    household: Mapped["Household"] = relationship("Household", back_populates="shared_cart_items")


class HouseholdShoppingList(TimestampMixin, Base):
    """Shared grocery and household shopping list."""
    __tablename__ = "household_shopping_lists"

    id: Mapped[int] = mapped_column(primary_key=True)
    household_id: Mapped[int] = mapped_column(ForeignKey("households.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(100), default="Family List")
    created_by_id: Mapped[int] = mapped_column(ForeignKey("customers.id"))
    is_default: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")

    household: Mapped["Household"] = relationship("Household", back_populates="shopping_lists")
    items: Mapped[list["HouseholdShoppingListItem"]] = relationship(
        "HouseholdShoppingListItem", back_populates="shopping_list", cascade="all, delete-orphan", order_by="HouseholdShoppingListItem.id"
    )


class HouseholdShoppingListItem(TimestampMixin, Base):
    """Item within a shared household shopping list."""
    __tablename__ = "household_shopping_list_items"
    __table_args__ = (
        CheckConstraint("quantity > 0 AND quantity <= 1000", name="ck_hh_list_item_qty"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    list_id: Mapped[int] = mapped_column(ForeignKey("household_shopping_lists.id", ondelete="CASCADE"), index=True)
    sku_id: Mapped[int | None] = mapped_column(ForeignKey("skus.id"))
    item_name: Mapped[str] = mapped_column(String(200))
    quantity: Mapped[int] = mapped_column(Integer, default=1)
    added_by_id: Mapped[int] = mapped_column(ForeignKey("customers.id"))
    assigned_to_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id"))
    is_checked: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    checked_by_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id"))
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    shopping_list: Mapped["HouseholdShoppingList"] = relationship("HouseholdShoppingList", back_populates="items")
