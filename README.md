# atoloans-bank-finder

`POST /findback` for ATOLoan: runs the 700Credit soft-pull pre-qualification, matches
the applicant to lenders, saves the loan application, and emails the applicant a summary.
Moved out of `atoloan-backend` unchanged — same request, same response.

```
customer browser (access token) ──┐
dealer-hub-backend (X-Service-Token) ┴─► POST /findback
                                           ├─ auth, consent, per-applicant/account/dealer daily caps, pull lock
                                           ├─ 700Credit soft pull
                                           ├─ bank matching (bank_finder.py; dealer's network from dealer-hub)
                                           ├─ save users + loan_applications
                                           └─ summary email (SES, background)
```

## Callers

| Caller | Auth | Gets |
|---|---|---|
| dealer-hub-backend `/soft-pull` | `X-Service-Token` (dealer-hub's own token, `TOKEN_FROM_DEALER_HUB`), `dealer_id` in the body | credit summary (`prequal`), all offers with tiers, `credit_report` (signed 700Credit report link) |
| customer browser (atoloan-ui), through the gateway | access token (`X-Auth-Request-Access-Token`, or `Authorization: Bearer`) | offers without score or tier |

Customers sign in at `auth.<domain>` (atoloans-auth + Hydra). The gateway (oauth2-proxy)
on the API host keeps their session and passes their access token to `/findback`, which
is served on that host (`api.<domain>/findback`, atoloan-infra's
`gateway-bank-finder-aws-<env>.yaml`). This service checks the token with
atoloans-auth-client (`AUTH_ISSUER`, `AUTH_AUDIENCE`) and reads the account from the shared
`users` table on every request, so a disabled or closed account is refused at once.
Locally, send `Authorization: Bearer <access token>` from a local atoloans-auth + Hydra.

### Credit report iFrame

700Credit returns its dealer-facing report as an iFrame URL that only opens once signed
(`/.auth/token` + `/.auth/sign`, needs `SEVENCREDIT_CLIENT_ID`/`_SECRET`), and a signed link
lasts at most 30 minutes (we ask for 10). Neither URL is stored: `/findback` hands dealer-hub
a signed link with the result, and later `/applications/{id}/credit-report` fetches the report
again by its stored Transid (`PASS=109`, `REF={transid}-{account}`, no new bureau inquiry)
and signs a fresh one. Customers never get it — it shows the full file, score and tier.

### Customer pulls: one person per account

A verified email proves who owns an inbox, not whose name was typed. So a customer
account can only pull the person its **first** pull was for (first and last name,
ignoring case and spacing); any other name gets 403 before 700Credit is called. The
check reads the account's saved pulls, not the editable profile, so editing the
profile or closing and reopening the account doesn't reset it. The summary email
never carries the score, tier or band (for dealer pulls either), and customers never
see them in the response or on their account page. Proper identity verification
(SSN last 4 / date of birth against the bureau file) is still to come.

Browser `POST`s from an `Origin` not in `CORS_ORIGINS` get 403 (CSRF guard); server-to-server
calls send no `Origin` and are unaffected. Responses are `Cache-Control: no-store`.

## Endpoints

| Method | Path | Notes |
|---|---|---|
| `POST` | `/findback` | see above; 400 bad input / no consent, 401 not signed in, 403 customer pull for a different person than the account's first pull, 429 caps or a pull already running, 502 700Credit failure, 503 limit check unavailable |
| `GET` | `/applications/{id}/credit-report?dealer_id=` | dealer-hub only (`X-Service-Token`); `{url, expires_at}`, a fresh signed link to 700Credit's report iFrame. 404 unless that dealer ran the pull |
| `GET` | `/health` | no auth |
| `GET` | `/health/db` | no auth; 503 if Postgres is unreachable |

## Database

Shared atoloan PostgreSQL. Reads `bank_info`, `loan_program_items`, `rate_policy_items`,
`zipcode`; reads and writes `users`, writes `loan_applications`. The schema is owned
and migrated by **atoloan-backend** (`scripts/run_migrations.py`) — run its migrations first,
and keep `app/models/*_table.py` in step with its copies.

## Local development

```bash
python3.12 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env        # PG*, SEVENCREDIT_*, TOKEN_* (or SERVICE_TOKEN), ...
.venv/bin/uvicorn app.main:app --reload --port 8003
```

Ports: dealer-hub-backend 8000, atoloan-backend 8001, atoloans-rate-sheets 8002, this service 8003.

## Tests

```bash
.venv/bin/python -m pytest -q --ignore=tests/integration   # unit: 700Credit, DB and SES mocked (what CI runs)
.venv/bin/python -m pytest -q                              # + integration: real Postgres with atoloan-backend's schema
```

`tests/test_findback.py::test_findback_integration` calls 700Credit's **test** environment
when `SEVENCREDIT_*` is set in `.env` (skipped otherwise). Integration tests create uniquely
named rows and delete them afterwards.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `PGHOST` / `PGPORT` / `PGUSER` / `PGPASSWORD` / `PGDATABASE` | localhost / 5432 / OS user / — / atoloan | shared atoloan database |
| `DATABASE_URL` | — | overrides the `PG*` variables |
| `SEVENCREDIT_ENV` / `_ACCOUNT` / `_PASSWORD` / `_CLIENT_ID` / `_CLIENT_SECRET` | test / — | 700Credit |
| `TOKEN_FROM_DEALER_HUB` | — | dealer-hub's own `X-Service-Token` here (each call logs `service call from dealer-hub`) |
| `TOKEN_TO_DEALER_HUB` | — | sent to dealer-hub for bank networks |
| `SERVICE_TOKEN` / `ACCEPT_SHARED_SERVICE_TOKEN` | — / true | old shared token: used where a pair's token is unset, accepted with a warning until switched off |
| `DEALER_HUB_BASE_URL` | http://localhost:8000 | dealer bank networks |
| `CORS_ORIGINS` | http://localhost:5173,http://localhost:5174 | browser origins allowed to call `/findback` (credentials: the gateway's cookie) |
| `AWS_REGION` / `SES_SENDER_EMAIL` | us-east-2 / no-reply@atoloan.com | summary email |
| `ENABLE_DOCS` | false | expose `/docs` |
| `AUTH_ISSUER` / `AUTH_AUDIENCE` | — / atoloans-api | customers' access tokens, checked with atoloans-auth-client (private git dependency); without `AUTH_ISSUER`, signed-in customers get 503 |
