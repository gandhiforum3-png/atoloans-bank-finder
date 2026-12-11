"""
Settings for the bank finder service.

Loaded from environment variables (Kubernetes ConfigMap / secrets in deployed
environments) and, for local development only, a .env file in the repo root.
"""
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


class Settings(BaseSettings):
    # PostgreSQL — the same database atoloan-backend uses. DATABASE_URL wins when set.
    database_url: str = ""
    pghost: str = "localhost"
    pgport: int = 5432
    pguser: str = ""
    pgpassword: str = ""
    pgdatabase: str = "atoloan"

    # 700Credit (the paid soft pull)
    sevencredit_env: str = "test"
    sevencredit_account: str = ""
    sevencredit_password: str = ""
    sevencredit_client_id: str = ""
    sevencredit_client_secret: str = ""
    # Local testing only: skip the daily per-applicant/account/dealer pull caps.
    # Ignored unless SEVENCREDIT_ENV=test. Never set this in a deployed environment.
    skip_pull_limits: bool = False

    # AWS SES (applicant summary email)
    aws_region: str = "us-east-2"
    ses_sender_email: str = "no-reply@atoloan.com"

    # Service-to-service tokens, one per caller-to-target pair (app/core/security.py).
    # TOKEN_FROM_DEALER_HUB: what dealer-hub-backend sends here
    # (atoloan/<env>/dealer-hub-to-bank-finder). TOKEN_TO_DEALER_HUB: what this
    # service sends to dealer-hub (atoloan/<env>/bank-finder-to-dealer-hub).
    # With neither set nor SERVICE_TOKEN, no caller is a service caller.
    token_from_dealer_hub: str = ""
    token_to_dealer_hub: str = ""
    # Old shared secret, from before per-caller tokens: sent where a target's own
    # token is unset, and accepted (with a warning) while ACCEPT_SHARED_SERVICE_TOKEN
    # is true. Turn that off, then delete SERVICE_TOKEN, once the warnings stop.
    service_token: str = ""
    accept_shared_service_token: bool = True

    # dealer-hub-backend, called (with token_for_dealer_hub) for a dealer's bank
    # network so a dealer's pull only matches banks they work with.
    dealer_hub_base_url: str = "http://localhost:8000"

    # Browser origins allowed to call /findback with the customer session cookie
    # (comma-separated). Cross-origin writes from any other Origin get 403.
    cors_origins: str = "http://localhost:5173,http://localhost:5174"

    # Swagger UI / OpenAPI schema — on for local dev only
    enable_docs: bool = False

    # Customer sign-in via the gateway (auth plan step 3), as in atoloan-backend.
    # AUTH_MODE: cookie (default: atoloan-backend's session cookie) | both (the
    # gateway's access token when present, else the cookie) | token (token only).
    # AUTH_ISSUER is Hydra's issuer; the token's audience must include AUTH_AUDIENCE.
    auth_mode: str = "cookie"
    auth_issuer: str = ""
    auth_audience: str = "atoloans-api"

    model_config = SettingsConfigDict(
        env_file=str(_ENV_FILE) if _ENV_FILE.exists() else None,
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    @property
    def inbound_service_tokens(self) -> dict[str, str]:
        """Caller name -> the token it sends here."""
        return {"dealer-hub": self.token_from_dealer_hub}

    @property
    def token_for_dealer_hub(self) -> str:
        return self.token_to_dealer_hub or self.service_token

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
