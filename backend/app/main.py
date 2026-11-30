from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DataError

from app.api.v1 import api_router
from app.core.config import settings
from app.core.db import SessionLocal
from app.core.http import SecurityHeadersMiddleware, configure_logging
from app.core.ratelimit import LimiterUnavailable
from app.services.pharmacy import PharmacyError
from app.services.transfers import TransferError

configure_logging()
docs = settings.docs_enabled
app = FastAPI(title="DealsMart API", version="0.1.0", docs_url="/docs" if docs else None, redoc_url="/redoc" if docs else None,
              openapi_url="/openapi.json" if docs else None)
app.add_middleware(SecurityHeadersMiddleware)
app.include_router(api_router)


@app.exception_handler(TransferError)
def domain_error(request: Request, exc: TransferError):
    """Safety net for domain errors raised outside a route's `_tx` block (e.g. scope checks in read endpoints):
    the intended 4xx is returned instead of a 500. The DB session is closed (rolled back) by get_db."""
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


@app.exception_handler(PharmacyError)
def pharmacy_error(request: Request, exc: PharmacyError):
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

@app.exception_handler(LimiterUnavailable)
def limiter_down(request: Request, exc: LimiterUnavailable):
    """RATE_LIMIT_FAILURE_MODE=closed and the shared store is unreachable: limited routes refuse instead of running unlimited."""
    return JSONResponse(status_code=503, content={"detail": "Temporarily unavailable; try again shortly"}, headers={"Retry-After": "5"})


@app.exception_handler(DataError)
def invalid_data(request: Request, exc: DataError):
    """Input PostgreSQL cannot store or compare (NUL bytes, out-of-range numbers, malformed values) is a client error,
    not a 500. The database message is not echoed back."""
    import logging
    logging.getLogger("dealsmart.http").warning("rejected input the database cannot represent", extra={"path": request.url.path,
                                                                                                    "error": type(exc.orig).__name__})
    return JSONResponse(status_code=422, content={"detail": "Invalid characters or values in the request"})


@app.get("/health")
def health():
    """Liveness: the process is serving requests (no dependencies checked)."""
    return {"status": "ok"}


@app.get("/health/ready")
def ready():
    """Readiness: database reachable and migrated to the code's Alembic head; background jobs reported (not gating).
    Returns 503 when the instance should not receive traffic. No secrets or business data are included."""
    from app.services import ops
    report = ops.readiness(SessionLocal)
    return JSONResponse(status_code=200 if report["status"] == "ready" else 503, content=report)
