#!/usr/bin/env bash
# Isolated backend for the Flutter API integration tests: fresh database, migrations from empty, Razorpay replaced by the
# local stub (backend/tests/fake_razorpay.py, test keys only - no real payments), synthetic seed, then the tests.
#   tool/integration_stack.sh            # run test_integration/ (API-level) against it, then tear everything down
#   tool/integration_stack.sh --device   # run integration_test/ (the app UI) on the running Android emulator instead
set -euo pipefail
APP="$(cd "$(dirname "$0")/.." && pwd)"
BACKEND="$APP/../backend"
DB="${IT_DB:-dealsmart_flutter_it}"
[[ "$DB" == *flutter_it* ]] || { echo "refusing non-integration db $DB"; exit 1; }
API_PORT="${IT_API_PORT:-8299}"; STUB_PORT="${IT_STUB_PORT:-8298}"
export DATABASE_URL="postgresql+psycopg:///$DB"
export JWT_SECRET="flutter-it-only-$(openssl rand -hex 16)"
export RAZORPAY_API_BASE="http://127.0.0.1:$STUB_PORT/v1"
export RAZORPAY_KEY_ID="rzp_test_stub0000000001" RAZORPAY_KEY_SECRET="stub-key-secret-not-real" RAZORPAY_WEBHOOK_SECRET="stub-webhook-secret-not-real"
export LOG_LEVEL=WARNING IT_API="http://127.0.0.1:$API_PORT"
# e-mail goes through the real SMTP channel to a local SMTP sink (backend/tests/smtp_sink.py) that stores each message
# in MAILDIR; the tests read the codes from there. No external mail is sent.
MAILDIR="$APP/build/it-mail"; rm -rf "$MAILDIR"; mkdir -p "$MAILDIR"
SMTP_PORT_IT="${IT_SMTP_PORT:-8297}"; MAIL_HTTP_PORT="${IT_MAIL_HTTP_PORT:-8296}"   # sink lookup for the on-device test
export EMAIL_PROVIDER=smtp SMTP_HOST=127.0.0.1 SMTP_PORT="$SMTP_PORT_IT" SMTP_STARTTLS=false EMAIL_FROM="DealsMart IT <no-reply@dealsmart.test>"
cd "$BACKEND"
dropdb --if-exists "$DB"; createdb "$DB"
.venv/bin/alembic upgrade head >/dev/null
.venv/bin/python -m tests.fake_razorpay --port "$STUB_PORT" >/dev/null 2>&1 & STUB=$!
.venv/bin/python -m tests.smtp_sink --port "$SMTP_PORT_IT" --dir "$MAILDIR" --http-port "$MAIL_HTTP_PORT" >/dev/null 2>&1 & SINK=$!
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port "$API_PORT" --log-level warning >/dev/null 2>&1 & API=$!
.venv/bin/python -m scripts.outbox_worker --interval 0.3 >/dev/null 2>&1 & WORKER=$!
cleanup() { kill $API $STUB $WORKER $SINK 2>/dev/null || true; wait 2>/dev/null || true; dropdb --if-exists "$DB"; rm -rf "$MAILDIR"; }
trap cleanup EXIT
for _ in $(seq 60); do curl -sf "$IT_API/health" >/dev/null && break; sleep 0.5; done
PYTHONPATH=. .venv/bin/python "$APP/tool/seed_integration.py"
cd "$APP"
if [[ "${1:-}" == "--device" ]]; then
  shift
  DEVICE="$(flutter devices --machine | python3 -c 'import json,sys; print(next(d["id"] for d in json.load(sys.stdin) if d["targetPlatform"].startswith("android")))')"
  # the emulator reaches the host loopback as 10.0.2.2 (debug builds allow cleartext only to it)
  flutter test integration_test -d "$DEVICE" --dart-define=DM_IT_API="http://10.0.2.2:$API_PORT" --dart-define=DM_IT_STUB="http://10.0.2.2:$STUB_PORT" \
    --dart-define=DM_IT_MAIL="http://10.0.2.2:$MAIL_HTTP_PORT" "$@"
else
  flutter test test_integration --dart-define=DM_IT_API="$IT_API" --dart-define=DM_IT_STUB="http://127.0.0.1:$STUB_PORT" \
    --dart-define=DM_IT_MAILDIR="$MAILDIR" "$@"
fi
