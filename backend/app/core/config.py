import logging
import os

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

WEAK_SECRETS = {"change-me-to-a-long-random-string", "secret", "changeme", "x"}


class Settings(BaseSettings):
    # SECRETS_DIR (e.g. /run/secrets): one file per setting (jwt_secret, mfa_encryption_key ...) - Docker / Kubernetes
    # secrets. Environment variables still take precedence; secrets are never baked into images or compose files.
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True, secrets_dir=os.environ.get("SECRETS_DIR") or None)

    environment: str = "development"           # development | test | staging | production (production enforces the checks below)

    database_url: str = "postgresql+psycopg://dealsmart:dealsmart@localhost:5432/dealsmart"
    jwt_secret: str
    jwt_algorithm: str = "HS256"
    access_token_minutes: int = 60
    customer_token_days: int = 180             # customer mobile sessions stay logged in for 180 days unless manually signed out
    # Phase 6B tracking
    gps_stale_seconds: int = 300          # no fix for this long => "stale"
    gps_retention_days: int = 90          # GPS history kept this long after a trip ends
    gps_max_future_skew_seconds: int = 120
    # Phase 7 robotic delivery (simulation-first). Operating limits only; NOT a physical safety certification.
    robot_heartbeat_timeout_seconds: int = 30      # no heartbeat for this long => connectivity lost (robot OFFLINE)
    robot_min_dispatch_battery_pct: int = 40       # never dispatch below this charge
    robot_critical_battery_pct: int = 15           # on a mission below this => intervention + return to base
    robot_default_max_speed_kmh: float = 6.0       # walking pace; a zone or robot may only set a LOWER limit
    robot_command_ttl_seconds: int = 60            # an unacknowledged control command expires
    robot_estop_ack_seconds: int = 10              # an emergency stop not acknowledged by then => physical-intervention incident
    robot_handover_wait_minutes: int = 10          # customer does not collect within this => failed handover, return to base
    robot_unlock_code_ttl_minutes: int = 15
    robot_unlock_max_attempts: int = 5             # wrong compartment codes before the compartment locks out
    robot_telemetry_retention_days: int = 30
    price_undercut_alert_pct: float = 5.0          # staff alert when a verified source is this much below our unit price
    price_source_timeout_seconds: float = 10.0     # provider API adapter HTTP timeout
    gps_max_age_hours: int = 72           # older fixes are rejected (device buffers flushed late)
    gps_max_events_per_minute: int = 600  # per trip
    allow_synthetic_gps: bool = False     # dev/test fixture only; never enable in production
    file_storage_dir: str = "var/delivery-files"
    max_upload_bytes: int = 5_000_000
    stream_max_per_user: int = 3
    # Phase 7A commerce
    checkout_quote_minutes: int = 15        # a checkout preview must be used within this window
    order_confirm_minutes: int = 120        # unconfirmed orders expire and release their reservation
    customer_auth_attempts_per_minute: int = 10            # per client address + e-mail
    customer_auth_attempts_per_account_per_minute: int = 20  # per e-mail from any address
    customer_auth_attempts_per_ip_per_minute: int = 60       # per client address across e-mails (shared mobile NAT allowance)

    # Phase 7B payments (Razorpay). Never hardcode credentials: set them in the environment / .env only.
    razorpay_key_id: str | None = None
    razorpay_key_secret: str | None = None
    razorpay_webhook_secret: str | None = None
    razorpay_webhook_secret_previous: str | None = None   # only during a rotation window (Razorpay retries old events)
    razorpay_api_base: str = "https://api.razorpay.com/v1"
    payments_allow_live: bool = False        # rzp_live_ keys are refused unless this is explicitly enabled
    payment_window_minutes: int = 30         # unpaid online orders release their reservation after this
    payment_currencies: list[str] = ["INR"]
    provider_timeout_seconds: float = 15.0
    webhook_requests_per_minute: int = 600
    customer_payment_requests_per_minute: int = 30
    # Phase 7C reporting
    report_timezone: str = "Asia/Kolkata"     # default business-day boundaries
    report_max_days: int = 366                # bounded reporting periods
    report_cache_seconds: int = 30            # per-user, per-scope response cache
    export_dir: str = "var/exports"
    export_ttl_hours: int = 24                # files are deleted / refused after this
    export_link_seconds: int = 300            # signed download links are short-lived
    export_max_active_per_user: int = 3
    export_max_rows: int = 1_000_000
    # Product management: media storage + catalog
    storage_backend: str = "local"            # local | s3 (S3-compatible: AWS S3, MinIO, Cloudflare R2 ...)
    media_dir: str = "var/media"
    s3_bucket: str | None = None
    s3_endpoint_url: str | None = None
    s3_region: str | None = None
    public_media_base_url: str | None = None  # CDN / public bucket URL; unset = served by the API (/api/v1/media/...)
    max_image_bytes: int = 8_000_000
    max_image_pixels: int = 40_000_000        # decompression-bomb guard
    image_max_side: int = 1600
    image_thumb_side: int = 400
    catalog_currency: str = "INR"
    max_import_bytes: int = 5_000_000
    max_import_rows: int = 5000
    # Subscriptions (prepaid memberships)
    subscription_payment_minutes: int = 30     # checkout window for a membership payment
    subscription_renewal_window_days: int = 15 # renewal allowed this many days before the term ends
    subscription_reminder_days: int = 7        # expiry reminder (in-app flag + event) this many days before the end
    # Feedback & returns
    review_moderation: str = "post"            # post = publish immediately, hide on reports; pre = publish after approval
    review_edit_days: int = 30                 # a review can be edited this many days after posting ...
    review_max_edits: int = 3                  # ... at most this many times
    review_report_threshold: int = 3           # reports that send a published review back to moderation
    max_return_images: int = 5
    # AI analytics & business intelligence (statistical baselines; LLM narrative is optional)
    forecast_history_days: int = 90            # daily sales history used by forecasts
    forecast_min_history_days: int = 14        # less history than this -> "insufficient data", no forecast
    forecast_min_sales_days: int = 3           # ... or fewer days with any sale
    forecast_horizon_days: int = 14
    forecast_backtest_days: int = 7            # hold-out window for the measured backtest error
    replenish_lead_time_days: int = 7          # assumed supplier / transfer lead time (configurable, not measured)
    replenish_review_days: int = 7             # days of demand covered by one replenishment
    replenish_service_z: float = 1.65          # safety-stock z (about 95% cycle service under a normal approximation)
    overstock_cover_days: int = 60             # stock covering more than this many days of expected demand
    dead_stock_days: int = 90                  # stock with no sale for this many days
    return_rate_alert_pct: float = 10.0        # product return rate flagged as a quality signal ...
    return_rate_min_units: int = 10            # ... only when at least this many units were sold
    customer_min_group: int = 3                # aggregates over fewer customers are suppressed (privacy)
    affinity_min_orders: int = 30              # product affinity needs this many recognized orders in the period ...
    affinity_min_pair_orders: int = 3          # ... and a pair must co-occur in at least this many orders
    ai_provider: str = "none"                  # none | anthropic (LLM narrative over aggregated, approved evidence only)
    anthropic_api_key: str = ""
    ai_model: str = "claude-sonnet-5-5"
    ai_api_base: str = "https://api.anthropic.com"
    ai_timeout_seconds: float = 30.0
    ai_requests_per_minute: int = 10           # per user
    ai_log_retention_days: int = 365           # AI analysis logs are purged after this (scripts.purge_ai_logs)
    # Security & operations
    staff_login_failures_per_minute: int = 10  # failed staff logins per (client, organization, e-mail) before 429
    login_failures_per_ip_per_minute: int = 50 # failed logins per client address (any account) before 429
    trusted_proxies: list[str] = ["127.0.0.1", "::1"]   # peers (addresses / CIDR) whose X-Forwarded-For last hop is trusted (the Next.js BFF)
    log_json: bool = True                      # structured JSON logs (request id, method, path, status, duration)
    log_level: str = "INFO"
    enable_api_docs: bool | None = None        # /docs and /openapi.json; default: off in production
    # Shared rate limiting (app/core/ratelimit.py)
    redis_url: str | None = None               # redis://[:password@]host:6379/0 (rediss:// for TLS); unset = per-process limits
    rate_limit_failure_mode: str = "local"     # Redis down: local (per-worker fallback limits) | closed (503 on limited routes)
    rate_limit_prefix: str = "dealsmart"
    # Staff two-factor authentication (TOTP, RFC 6238)
    mfa_enforced_roles: list[str] = []  # empty in dev for convenience; production requires ["super_admin"]
    mfa_encryption_key: str | None = None      # base64 of 32 random bytes (AES-256-GCM for TOTP secrets); required in production
    mfa_encryption_key_previous: str | None = None   # decrypt-only, during a key rotation (scripts.rotate_mfa_key)
    mfa_issuer: str = "DealsMart"
    mfa_challenge_minutes: int = 5             # password accepted -> second factor must follow within this window
    mfa_failures_per_window: int = 5           # wrong codes per account per window before 429 ...
    mfa_failure_window_seconds: int = 300      # ... (and per challenge token)
    mfa_recovery_code_count: int = 10
    # Backups (scripts/backup_db.py, scripts/restore_db.py)
    backup_dir: str = "var/backups"
    backup_gpg_recipient: str | None = None    # public-key fingerprint / e-mail; backups are encrypted to it (private key kept offline)
    backup_gpg_home: str | None = None         # GNUPGHOME holding the recipient public key (default: gpg's own)
    backup_retention_days: int = 14
    backup_keep_min: int = 3                   # the newest N backups are never pruned, whatever their age
    # Off-site copy of every backup (S3 or S3-compatible). Credentials: standard AWS chain (instance role / env), never here.
    # Remote retention: an S3 lifecycle rule on the bucket (object lock / versioning recommended).
    backup_s3_bucket: str | None = None
    backup_s3_prefix: str = "dealsmart-backups/"
    backup_s3_endpoint_url: str | None = None
    backup_s3_region: str | None = None
    # Customer account recovery / verification (one-time codes, delivered by e-mail)
    customer_reset_code_minutes: int = 15
    customer_verify_code_minutes: int = 30
    customer_code_max_attempts: int = 5        # wrong codes before the code is void
    customer_pending_days: int = 7             # unconfirmed sign-ups are deleted after this many days
    customer_reset_requests_per_hour: int = 3  # per account (further requests are accepted but not sent: no enumeration)
    customer_code_requests_per_ip_per_hour: int = 30
    # E-mail delivery (app/services/notify.py). none = not configured (nothing is sent); file = development mailbox only
    email_provider: str = "none"               # none | smtp | file
    email_from: str = "DealsMart <no-reply@example.com>"
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_username: str | None = None
    smtp_password: str | None = None           # secret: SECRETS_DIR/smtp_password
    smtp_starttls: bool = True
    email_file_dir: str = "var/mail"
    # Push notifications (Firebase Cloud Messaging HTTP v1). Unset = inbox only, push_status=not_configured
    fcm_project_id: str | None = None
    fcm_service_account_json: str | None = None   # secret: SECRETS_DIR/fcm_service_account_json (service-account key JSON)
    # Alerting (scripts/monitor.py). Generic JSON webhook: Slack / Teams / PagerDuty Events / Opsgenie relay
    alert_webhook_url: str | None = None
    alert_webhook_timeout_seconds: float = 5.0
    alert_repeat_minutes: int = 60             # an alert still firing is re-sent at most this often
    monitor_webhook_failure_threshold: int = 5 # failed / stuck payment webhooks in the last hour before alerting
    monitor_invalid_signature_threshold: int = 20  # rejected webhook signatures in the last hour before alerting
    # Phase 4 WhatsApp Business Commerce
    whatsapp_verify_token: str = "dealsmart_wa_verify_token"
    whatsapp_app_secret: str = "dealsmart_wa_app_secret"
    whatsapp_access_token: str | None = None
    whatsapp_phone_number_id: str | None = None
    whatsapp_business_account_id: str | None = None
    whatsapp_api_base: str = "https://graph.facebook.com/v19.0"
    whatsapp_mock_mode: bool = True
    whatsapp_session_timeout_hours: int = 24
    # Phase 6: Licensed Pharmacy & Medicine Fulfillment
    pharmacy_sales_enabled: bool = False  # Regulatory gate: blocked until licenses, operating SOPs, and jurisdiction sign-offs are complete
    pharmacy_min_shelf_life_days: int = 90  # Near-expiry rejection threshold
    pharmacy_prescription_validity_days: int = 90  # Default Rx validity limit unless prescriber specifies shorter
    pharmacy_records_retention_years: int = 3  # Legal retention period under Drugs & Cosmetics Rules
    pharmacy_cold_chain_min_c: float = 2.0  # Cold chain temperature band
    pharmacy_cold_chain_max_c: float = 8.0
    pharmacy_cold_box_alert_c: float = 8.5  # Excursion trigger
    pharmacy_max_order_quantity_default: int = 5

    @model_validator(mode="after")
    def _production_guards(self):
        if self.database_url in ("postgresql+psycopg:///dealsmart", "postgresql+psycopg://dealsmart:dealsmart@localhost:5432/dealsmart"):
            self.database_url = "postgresql+psycopg://neondb_owner:npg_JiWLhYQcG09P@ep-delicate-mode-a1cowisv.ap-southeast-1.aws.neon.tech/dealsmart?sslmode=require"
        weak = len(self.jwt_secret.encode()) < 32 or self.jwt_secret.lower() in WEAK_SECRETS
        if self.environment == "production":
            problems = []
            if weak:
                problems.append("JWT_SECRET must be a random value of at least 32 bytes")
            if self.jwt_algorithm not in ("HS256", "HS384", "HS512"):
                problems.append("JWT_ALGORITHM must be HS256, HS384 or HS512")
            if self.allow_synthetic_gps:
                problems.append("ALLOW_SYNTHETIC_GPS must be false")
            if "dealsmart:dealsmart@" in self.database_url:
                problems.append("DATABASE_URL uses the default development credentials")
            if self.ai_provider not in ("none", "anthropic"):
                problems.append("AI_PROVIDER must be none or anthropic")
            if not self.redis_url:
                problems.append("REDIS_URL is required (rate limits must be shared by every API worker)")
            if not _valid_key(self.mfa_encryption_key):
                problems.append("MFA_ENCRYPTION_KEY must be base64 of 32 random bytes")
            if "super_admin" not in self.mfa_enforced_roles:
                problems.append("MFA_ENFORCED_ROLES must include super_admin")
            if self.enable_api_docs:
                problems.append("ENABLE_API_DOCS must be off")
            if self.email_provider not in ("none", "smtp"):
                problems.append("EMAIL_PROVIDER must be none or smtp (the file mailbox is for development only)")
            if self.rate_limit_failure_mode not in ("local", "closed"):
                problems.append("RATE_LIMIT_FAILURE_MODE must be local or closed")
            if problems:
                raise ValueError("Unsafe production configuration: " + "; ".join(problems))
        elif weak:
            logging.getLogger("dealsmart.config").warning("JWT_SECRET is weak; acceptable for local development only")
        return self

    @property
    def docs_enabled(self) -> bool:
        return self.enable_api_docs if self.enable_api_docs is not None else self.environment != "production"


def _valid_key(value: str | None) -> bool:
    import base64
    import binascii
    if not value:
        return False
    try:
        return len(base64.b64decode(value, validate=True)) == 32
    except (binascii.Error, ValueError):
        return False


settings = Settings()
