"""AI analytics & BI: logged AI analyses (append-only evidence trail) and advisory recommendations.

Recommendations are advice only: acknowledging or dismissing one changes its status, nothing else. No code path
turns a recommendation into a price, inventory, refund or financial change.
"""
from datetime import datetime
from enum import StrEnum

from sqlalchemy import JSON, Boolean, DateTime, Enum, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.common import utcnow


class RecStatus(StrEnum):
    OPEN = "open"
    ACKNOWLEDGED = "acknowledged"
    DISMISSED = "dismissed"


class AiRecommendation(Base):
    __tablename__ = "ai_recommendations"
    __table_args__ = (
        Index("uq_ai_rec_open_fingerprint", "org_id", "fingerprint", unique=True, postgresql_where=text("status = 'OPEN'")),
        Index("ix_ai_rec_org_status", "org_id", "status"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"))
    kind: Mapped[str] = mapped_column(String(40))            # stockout_risk | overstock | redistribution | quality | declining | ...
    severity: Mapped[str] = mapped_column(String(10))        # high | medium | low
    title: Mapped[str] = mapped_column(String(200))
    detail: Mapped[str] = mapped_column(Text)
    suggested_action: Mapped[str] = mapped_column(String(40))
    evidence: Mapped[dict] = mapped_column(JSON)             # the aggregated figures and method behind the recommendation
    location_id: Mapped[int | None] = mapped_column(ForeignKey("locations.id"))
    related_location_id: Mapped[int | None] = mapped_column(ForeignKey("locations.id"))
    scope_location_ids: Mapped[list | None] = mapped_column(JSON)   # generator's location scope; None = organization-wide
    fingerprint: Mapped[str] = mapped_column(String(120))
    source: Mapped[str] = mapped_column(String(20), default="statistical_rule")
    status: Mapped[RecStatus] = mapped_column(Enum(RecStatus, native_enum=False, length=20), default=RecStatus.OPEN)
    generated_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    decided_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decision_note: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class AiAnalysisLog(Base):
    """Append-only (DB trigger): every assistant request with the exact evidence sent, the model output and the outcome."""
    __tablename__ = "ai_analysis_logs"
    id: Mapped[int] = mapped_column(primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    focus: Mapped[str] = mapped_column(String(30))
    question: Mapped[str | None] = mapped_column(String(500))
    filters: Mapped[dict] = mapped_column(JSON)
    evidence: Mapped[dict] = mapped_column(JSON)
    prompt_version: Mapped[str] = mapped_column(String(20))
    provider: Mapped[str] = mapped_column(String(20))
    model: Mapped[str | None] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(20))          # ok | unconfigured | refused | provider_error | invalid_output
    injection_flagged: Mapped[bool] = mapped_column(Boolean, default=False)
    response: Mapped[dict | None] = mapped_column(JSON)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
