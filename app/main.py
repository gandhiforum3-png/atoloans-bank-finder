"""
ATOLoan bank finder: POST /findback runs the 700Credit soft pull, matches the
applicant to lenders, and saves the loan application.

Called by signed-in customers from the browser, through the gateway (their access
token from atoloans-auth), and by dealer-hub-backend for a dealer (its service token
from Hydra plus the dealer's own token; app/core/service_auth.py).
"""
import logging

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

# Re-exported for test monkeypatching compatibility
from app.integrations.seven_hundred import SevenHundredCreditClient  # noqa: F401
from app.api.credit_report import router as credit_report_router
from app.api.findback import router as findback_router
from app.api.health import router as health_router
from app.core.config import get_settings

logging.basicConfig(level=logging.INFO)

settings = get_settings()

_docs = settings.enable_docs
app = FastAPI(
    title="ATOLoan Bank Finder",
    docs_url="/docs" if _docs else None,
    redoc_url="/redoc" if _docs else None,
    openapi_url="/openapi.json" if _docs else None,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,  # the gateway's session cookie; origins stay an explicit list
    allow_methods=["POST"],
    allow_headers=["Content-Type"],
)

_UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


@app.middleware("http")
async def customer_guards(request: Request, call_next):
    """CSRF guard, defence in depth behind the gateway's SameSite=Strict cookie: browsers always send Origin on
    cross-origin writes, including form posts that skip the CORS preflight.
    Server-to-server callers (dealer-hub) send no Origin and are unaffected.
    Responses carry applicant data, so they are never cached."""
    origin = request.headers.get("origin")
    if request.method in _UNSAFE_METHODS and origin is not None and origin not in settings.cors_origins_list:
        return JSONResponse({"detail": "cross-origin request blocked"}, status_code=403)
    response = await call_next(request)
    if request.url.path == "/findback" or request.url.path.startswith("/applications/"):
        response.headers["Cache-Control"] = "no-store"
    return response


app.include_router(health_router)
app.include_router(findback_router)
app.include_router(credit_report_router)
