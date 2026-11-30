"""Operational checks and alert delivery (run by scripts/monitor.py every 5 minutes).

Checks: database + migrations, background jobs (failed last run / overdue), backups (last success age, restore drill),
payment webhooks (failed / stuck events, rejected signatures), outbox delivery (dead e-mail / push / webhook events,
stuck backlog), shared rate-limit store. Each yields ok | warning |
critical with a short, data-free detail.

Alerts: every non-ok check is logged as a structured ERROR / WARNING line (event=monitor.alert - log-based alerting
works without any provider) and, when ALERT_WEBHOOK_URL is set, POSTed as JSON ({"text": ..., "alerts": [...]}; the
`text` field renders in Slack / Teams / Mattermost incoming webhooks, the full list suits a relay to PagerDuty /
Opsgenie). A still-firing alert is re-sent at most every ALERT_REPEAT_MINUTES (shared limiter, so several monitor
hosts do not duplicate it). Delivery failures are logged and never raise.
"""
import json
import logging
import urllib.request
from datetime import timedelta

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.ratelimit import LimiterUnavailable, limiter
from app.models import JobRun, PaymentWebhookEvent
from app.models.common import utcnow
from app.models.payments import WebhookStatus

log = logging.getLogger("dealsmart.monitor")

WEBHOOK_REJECTED_METRIC = "metric:payment_webhook_rejected"
CRITICAL_JOBS = {"backup_db", "reconcile_payments", "expire_orders"}


def _check(name: str, status: str, detail: str, **data) -> dict:
    return {"check": name, "status": status, "detail": detail, **data}


def run_checks(db: Session) -> list[dict]:
    from app.services import ops
    out: list[dict] = []
    try:
        db.execute(text("SELECT 1"))
        out.append(_check("database", "ok", "reachable"))
    except Exception as e:  # noqa: BLE001
        db.rollback()
        return [_check("database", "critical", f"unreachable ({type(e).__name__})")]

    try:
        with db.begin_nested():
            current = db.scalar(text("SELECT version_num FROM alembic_version LIMIT 1"))
    except Exception:  # noqa: BLE001
        current = None
    head = ops._alembic_head()
    out.append(_check("migrations", "ok" if current == head else "critical", f"database at {current}, code expects {head}"))

    jobs = ops.job_status(db)
    failed = [j["job"] for j in jobs if j["last_status"] == "failed"]
    stale = [j["job"] for j in jobs if j["stale"] and j["job"] not in ("monitor", "verify_backup")]
    if failed:
        out.append(_check("jobs", "critical", f"last run failed: {', '.join(failed)}", failed=failed, stale=stale))
    elif stale:
        out.append(_check("jobs", "critical" if CRITICAL_JOBS & set(stale) else "warning", f"overdue: {', '.join(stale)}", stale=stale))
    else:
        out.append(_check("jobs", "ok", "all scheduled jobs ran on time"))

    now = utcnow()
    last_backup = db.scalar(select(JobRun).where(JobRun.job == "backup_db", JobRun.status == "succeeded").order_by(JobRun.id.desc()).limit(1))
    last_drill = db.scalar(select(JobRun).where(JobRun.job == "verify_backup").order_by(JobRun.id.desc()).limit(1))
    if last_backup is None:
        out.append(_check("backups", "critical", "no successful backup recorded"))
    else:
        age_h = round((now - last_backup.finished_at).total_seconds() / 3600, 1)
        status = "ok" if age_h <= 26 else "critical"
        detail = f"last backup {age_h} h ago"
        if last_drill is None or last_drill.status != "succeeded" or now - last_drill.started_at > timedelta(days=8):
            status = "warning" if status == "ok" else status
            detail += "; restore drill missing, failed or older than 8 days"
        offsite = (last_backup.result or {}).get("offsite")
        if settings.environment == "production" and offsite in (None, "not_configured"):
            status = "warning" if status == "ok" else status
            detail += "; no off-site copy (BACKUP_S3_BUCKET not set)"
        out.append(_check("backups", status, detail, last_backup_age_hours=age_h))

    hour_ago = now - timedelta(hours=1)
    failed_hooks = db.scalar(select(func.count()).select_from(PaymentWebhookEvent).where(
        PaymentWebhookEvent.status == WebhookStatus.FAILED, PaymentWebhookEvent.received_at >= hour_ago)) or 0
    stuck = db.scalar(select(func.count()).select_from(PaymentWebhookEvent).where(
        PaymentWebhookEvent.status == WebhookStatus.PENDING, PaymentWebhookEvent.received_at < now - timedelta(minutes=10))) or 0
    try:
        rejected = limiter.count(WEBHOOK_REJECTED_METRIC, 3600)
    except LimiterUnavailable:
        rejected = 0
    status = "ok"
    if failed_hooks + stuck >= settings.monitor_webhook_failure_threshold:
        status = "critical"
    elif rejected >= settings.monitor_invalid_signature_threshold or failed_hooks or stuck:
        status = "warning"
    out.append(_check("payment_webhooks", status, f"last hour: {failed_hooks} failed, {rejected} rejected; {stuck} pending > 10 min",
                      failed=failed_hooks, stuck=stuck, rejected=rejected))

    # outbox delivery: dead events (retries exhausted) and a stuck backlog - e-mail codes, push, webhooks, exports ...
    from app.models import OutboxEvent, OutboxStatus
    dead = dict(db.execute(select(OutboxEvent.topic, func.count()).where(
        OutboxEvent.status == OutboxStatus.DEAD, OutboxEvent.created_at >= now - timedelta(hours=24)).group_by(OutboxEvent.topic)).all())
    backlog = db.scalar(select(func.count()).select_from(OutboxEvent).where(
        OutboxEvent.status == OutboxStatus.PENDING, OutboxEvent.created_at < now - timedelta(minutes=15))) or 0
    from app.services import customer_account, payments, subscriptions
    critical_topics = {customer_account.TOPIC_EMAIL, payments.TOPIC_WEBHOOK, subscriptions.TOPIC_SUBSCRIPTION}
    if any(t in critical_topics for t in dead):
        status = "critical"
    elif dead or backlog >= 50:
        status = "warning"
    else:
        status = "ok"
    out.append(_check("outbox_delivery", status,
                      "dead in 24 h: " + (", ".join(f"{t}={n}" for t, n in sorted(dead.items())) or "none") + f"; {backlog} pending > 15 min",
                      dead=dead, backlog=backlog))

    rl = limiter.status()
    if rl == "degraded":
        out.append(_check("rate_limit_store", "critical", f"Redis unreachable (failure mode: {settings.rate_limit_failure_mode})"))
    elif rl == "local" and settings.environment == "production":
        out.append(_check("rate_limit_store", "critical", "no shared store: limits are per process"))
    else:
        out.append(_check("rate_limit_store", "ok", rl))
    return out


def _post(payload: dict) -> bool:
    req = urllib.request.Request(settings.alert_webhook_url, data=json.dumps(payload, default=str).encode(),
                                 headers={"content-type": "application/json", "user-agent": "dealsmart-monitor"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=settings.alert_webhook_timeout_seconds) as r:  # noqa: S310 - operator-configured URL
            return 200 <= r.status < 300
    except Exception as e:  # noqa: BLE001 - alert delivery must never break the monitor
        log.error("alert delivery failed", extra={"event": "monitor.delivery_failed", "error": type(e).__name__})
        return False


def alert(results: list[dict]) -> dict:
    firing = [r for r in results if r["status"] != "ok"]
    for r in firing:
        (log.error if r["status"] == "critical" else log.warning)(
            f"{r['check']}: {r['detail']}", extra={"event": "monitor.alert", "check": r["check"], "severity": r["status"]})
    due = []
    for r in firing:
        try:
            if limiter.hit(f"alert:{settings.environment}:{r['check']}:{r['status']}", 1, settings.alert_repeat_minutes * 60):
                due.append(r)
        except LimiterUnavailable:
            due.append(r)
    sent = False
    if due and settings.alert_webhook_url:
        lines = [f"[{r['status'].upper()}] {r['check']}: {r['detail']}" for r in due]
        sent = _post({"text": f"DealsMart ({settings.environment}) needs attention:\n" + "\n".join(lines),
                      "source": "dealsmart", "environment": settings.environment, "alerts": due})
    return {"checks": len(results), "firing": [r["check"] for r in firing], "notified": [r["check"] for r in due] if sent else [],
            "webhook_configured": bool(settings.alert_webhook_url)}
