# Table definitions used to write rows. The tables are owned and migrated by
# atoloan-backend (scripts/run_migrations.py) — keep in sync with its copy.
from sqlalchemy import (
    BigInteger,
    Column,
    DateTime,
    Integer,
    Numeric,
    String,
    Table,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB

# Share the same metadata instance as user_table so create_tables() covers
# both tables in a single metadata.create_all() call.
from app.models.user_table import metadata

loan_applications_table = Table(
    "loan_applications",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    # Which dealer's soft-pull tab this application was submitted through —
    # null for applications submitted directly via atoloan-ui (no dealer).
    Column("dealer_id", String(20)),
    # Deterministic hash of the applicant's email — same value as
    # users.user_id for this email, so an applicant's applications can be
    # grouped/joined by a stable key instead of raw email matching.
    Column("user_id", BigInteger),
    # User identity
    Column("email", String(320)),
    Column("first_name", String(100), nullable=False),
    Column("last_name", String(100), nullable=False),
    Column("address", String(255)),
    Column("city", String(100)),
    Column("state", String(100)),
    Column("zipcode", String(20)),
    Column("phone_number", String(32)),
    # Loan inputs
    Column("down_payment", Numeric(12, 2)),
    Column("credit_score", Integer),
    # 700Credit prequal result
    Column("prequal_result_code", String(50)),
    Column("prequal_result_description", String(500)),
    Column("prequal_score", Integer),
    Column("prequal_tier", String(100)),
    Column("prequal_score_range", String(100)),
    Column("prequal_transid", String(100)),
    Column("prequal_bureau", String(8)),
    Column("prequal_raw", JSONB),
    # Best bank offer
    Column("bank_id", Integer),
    Column("bank_name", String(255)),
    Column("interest_rate", String(20)),
    Column("program_name", String(255)),
    Column("tier_name", String(100)),
    Column("term_in_months", Integer),
    Column("min_loan_amount", Integer),
    Column("max_loan_amount", Integer),
    # Every matched bank's own offer (not just the best one) — one row per
    # eligible bank, ranked cheapest first, from find_matching_banks().
    Column("matched_banks", JSONB),
    # What the applicant asked for (vehicle, amounts, income, employment) so their
    # account can show it back — see app/services/applied_for.py. No free text.
    Column("applied_for", JSONB),
    # "healthy" | "elevated" | "high" — never the ratio or the report's debt
    Column("dti_band", String(16)),
    # Legacy (pre-accounts): hash of the guest upload token. Unused now — documents
    # are uploaded through the customer session.
    Column("upload_token_hash", String(64)),
    # S3 keys of the documents uploaded with that token
    Column("drivers_license_key", String(1024)),
    Column("paycheck_key", String(1024)),
    # Verified account that ran this pull (set from the session, never the
    # payload). Null for guest and dealer pulls — those never show in an account.
    Column("customer_email", String(320), index=True),
    # Credit-pull audit trail: when the consumer consented and the request's
    # origin IP. Who ran it is `dealer_id` above (null = customer self-service).
    Column("consent_at", DateTime(timezone=True)),
    Column("client_ip", String(64)),
    Column(
        "created_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
)
