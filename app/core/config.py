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

    # dealer-hub-backend, called (with this service's own service token) for a dealer's
    # bank network so a dealer's pull only matches banks they work with.
    dealer_hub_base_url: str = "http://localhost:8000"

    # Browser origins allowed to call /findback (the customer site; the gateway's cookie)
    # (comma-separated). Cross-origin writes from any other Origin get 403.
    cors_origins: str = "http://localhost:5173,http://localhost:5174"

    # Swagger UI / OpenAPI schema — on for local dev only
    enable_docs: bool = False

    # Customers sign in at auth.<domain> (atoloans-auth + Hydra); their access token
    # arrives as X-Auth-Request-Access-Token (the gateway) or Authorization: Bearer,
    # checked with atoloans-auth-client: issued by AUTH_ISSUER, audience including
    # AUTH_AUDIENCE. Without AUTH_ISSUER, signed-in customers get 503.
    auth_issuer: str = ""
    auth_audience: str = "atoloans-api"
    # Service tokens (auth plan step 4, app/core/service_auth.py): this service is the
    # Hydra client AUTH_CLIENT_ID with AUTH_CLIENT_SECRET (unset = no bank-network
    # lookups). AUTH_TOKEN_URL / AUTH_JWKS_URL only where the issuer URL isn't reachable.
    auth_client_id: str = "bank-finder"
    auth_client_secret: str = ""
    auth_token_url: str = ""
    auth_jwks_url: str = ""

    model_config = SettingsConfigDict(
        env_file=str(_ENV_FILE) if _ENV_FILE.exists() else None,
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )


    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
