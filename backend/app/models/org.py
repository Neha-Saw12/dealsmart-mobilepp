from datetime import datetime

from sqlalchemy import BigInteger, Boolean, Column, DateTime, Enum, ForeignKey, Integer, String, Table, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base
from app.core.permissions import Role
from app.models.common import TimestampMixin, utcnow

user_regions = Table(
    "user_regions", Base.metadata,
    Column("user_id", ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("region_id", ForeignKey("regions.id", ondelete="CASCADE"), primary_key=True),
)
user_locations = Table(
    "user_locations", Base.metadata,
    Column("user_id", ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("location_id", ForeignKey("locations.id", ondelete="CASCADE"), primary_key=True),
)


class Organization(TimestampMixin, Base):
    __tablename__ = "organizations"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    code: Mapped[str] = mapped_column(String(50), unique=True)


class User(TimestampMixin, Base):
    __tablename__ = "users"
    __table_args__ = (UniqueConstraint("org_id", "email"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    email: Mapped[str] = mapped_column(String(255))
    full_name: Mapped[str] = mapped_column(String(200))
    phone: Mapped[str | None] = mapped_column(String(30))
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[Role] = mapped_column(Enum(Role, native_enum=False, length=40))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # bumped on deactivation, role / scope change or explicit revocation: every older access token stops working
    token_version: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # two-factor authentication (app/core/mfa.py): secrets are AES-GCM encrypted, never returned after enrollment
    mfa_secret_enc: Mapped[str | None] = mapped_column(Text)
    mfa_enabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    mfa_last_step: Mapped[int | None] = mapped_column(BigInteger)      # last accepted TOTP step (replay protection)
    mfa_pending_secret_enc: Mapped[str | None] = mapped_column(Text)   # enrollment started, not yet confirmed
    mfa_pending_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    regions: Mapped[list["Region"]] = relationship(secondary=user_regions)  # noqa: F821
    locations: Mapped[list["Location"]] = relationship(secondary=user_locations)  # noqa: F821


class UserRecoveryCode(Base):
    """One-time MFA recovery codes, stored as salted hashes only. used_at is set exactly once (compare-and-set)."""
    __tablename__ = "user_recovery_codes"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    code_hash: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
