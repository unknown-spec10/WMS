# Warehouse Management System — API

Django REST API for the Warehouse Management System. The React/TypeScript UI is
in a separate repository; there is no UI in this repository.

## Links

- Public API repository: https://github.com/unknown-spec10/WMS
- Public UI repository: https://github.com/unknown-spec10/WMS-UI
- Hosted API: https://wms-api-7fbc.onrender.com
- Hosted UI/login: https://wms-ui-mu.vercel.app/login

## Tested runtime

- **Python 3.12** (tested with 3.12.4; other versions are not supported)
- Django 5.2.19, Django REST Framework 3.16.1, SimpleJWT 5.5.1,
  django-cors-headers 4.8.0, dj-database-url 2.3.0, psycopg[binary] 3.2.13,
  gunicorn 22.0.0

## Setup

All commands assume the repository root as the working directory.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1          # Linux/macOS: source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

Copy `.env.example` to `.env` and fill in your own values (never commit `.env`).
The application does **not** load `.env` automatically; export the variables in
your shell / hosting dashboard before running management commands.

## Environment variables

| Variable | Meaning |
| --- | --- |
| `SQLITE_PATH` | Priority 1. Path to a local SQLite file; parent folders are created automatically. |
| `DATABASE_URL` | Priority 2. PostgreSQL connection URL (Supabase). Used only when `SQLITE_PATH` is empty. |
| `DB_SSL_REQUIRE` | `true` by default for PostgreSQL; set `false` only for a deliberately non-TLS database. |
| `DJANGO_SECRET_KEY` | Required (at least 32 chars) when `DJANGO_DEBUG=false`; a dev-only fallback is used when `DJANGO_DEBUG=true`. |
| `DJANGO_DEBUG` | Defaults to `false` (fail-closed). Set `DJANGO_DEBUG=true` locally and in the evaluation harness (already set in `evaluation.json`). |
| `DJANGO_ALLOWED_HOSTS` | Comma-separated hosts; defaults to `127.0.0.1,localhost`. |
| `CORS_ALLOWED_ORIGINS` | Comma-separated origins. Whitespace and trailing `/` are stripped; malformed entries are ignored. |
| `EVAL_ADMIN_USERNAME` / `EVAL_ADMIN_PASSWORD` | Required by `seed_demo`. |
| `EVAL_AUDITOR_USERNAME` / `EVAL_AUDITOR_PASSWORD` | Required by `seed_demo`. |
| `EVAL_TECHNICIAN_USERNAME` / `EVAL_TECHNICIAN_PASSWORD` | Required by `seed_demo`. |

### SQLite vs. Supabase PostgreSQL

- **SQLite (local / evaluation):** set `DJANGO_DEBUG=true` and
  `SQLITE_PATH=./tmp_eval/eval.sqlite3` (or `./db.sqlite3`). SQLite uses
  `OPTIONS={"timeout": 20, "transaction_mode": "IMMEDIATE"}` plus per-connection
  `WAL`, `synchronous=NORMAL` and `busy_timeout=20000` pragmas, so writers take
  the lock up front. Transactions plus database constraints enforce one active
  pallet per cell; `select_for_update()` is a no-op on SQLite, so the code also
  catches `IntegrityError` (409) and retries lock errors, returning 503 if the
  warehouse stays busy.
- **Supabase PostgreSQL (hosted):** leave `SQLITE_PATH` unset and set
  `DATABASE_URL=postgresql://USER:PASSWORD@HOST:6543/postgres`. The URL is parsed
  with `dj_database_url`, `sslmode=require` is enforced, connection pooling is
  disabled (`CONN_MAX_AGE=0`), and server-side cursors are disabled so the
  Transaction Pooler on port 6543 works reliably. Direct connections on port
  5432 also work.

## Common commands

```powershell
python manage.py migrate --noinput
python manage.py seed_demo
python manage.py runserver 127.0.0.1:8000 --noreload
python manage.py test -v 2
```

`seed_demo` is idempotent: it re-applies the six demo credentials, ensures all
25 cells and the shuttle exist, and only seeds sample pallets on a fresh
warehouse (`StockMovement.objects.count() == 0`). Re-running it never deletes
non-demo users or overwrites live pallet data. It fails immediately if any of
the six `EVAL_*` variables is missing.

Production (e.g. Render):

```powershell
gunicorn wms_backend.wsgi:application --bind 0.0.0.0:$PORT --worker-class gthread --workers 1 --threads 8 --timeout 120
```

`render.yaml` provides a free Render web service configured for Supabase
PostgreSQL. The build command installs dependencies, applies migrations and runs
the idempotent demo seeder. Render prompts for `DATABASE_URL`, `DJANGO_ALLOWED_HOSTS`,
the three demo passwords and the UI CORS origin when the Blueprint is first created. The free
service may cold start after 15 minutes; Supabase free projects can pause after
prolonged inactivity, so the hosted demo should be exercised before submission.

## REST API contract

All `/api/...` routes except login and refresh require
`Authorization: Bearer <access_token>`.

| Method & path | Access | Result |
| --- | --- | --- |
| `GET /health/` | public | `{"status": "ok", "database": "ok"}` (503 if DB check fails) |
| `POST /api/auth/login/` | public | access/refresh tokens + user |
| `POST /api/auth/refresh/` | public | new access token |
| `GET /api/auth/me/` | any auth | current DB user |
| `GET /api/warehouse/` | any auth | summary + 25 cells with `status` and nested `pallet` (null unless occupied) |
| `POST /api/pallets/load/` | technician/admin | load pallet into a free storage cell |
| `POST /api/pallets/unload/` | technician/admin | unload a cell |
| `GET /api/shuttle/` | any auth | shuttle status |
| `GET /api/dashboard/` | auditor/admin | KPIs + 7-day history + active pallets + movements |
| `GET|POST /api/users/` | admin | list / create users |
| `PATCH|DELETE /api/users/{id}/` | admin | update role/password/active, or soft-revoke |

Roles are read from the database user on every request, so deactivating a user
immediately invalidates their existing token. Tokens also carry a `token_version`
claim that is bumped on password reset, deactivation and reactivation (including
demo-seed password/role resets), invalidating older access and refresh tokens.
Admins cannot deactivate, demote, or delete their own account. Usernames are
case-sensitive and preserve their exact spelling on login, creation and demo
seeding.

All JSON inputs go through strict DRF serializers: non-string values for text
fields, non-integer/unicode-digit quantities, over-length strings and blank
values all return 400 rather than 500. Excessively nested JSON (including 10,000
levels) is converted to a DRF `ParseError` and also returns 400.

## Project layout

```text
wms_backend/  settings, root URLs, WSGI/ASGI
accounts/     custom User, JWT auth, RBAC, user CRUD
warehouse/    Location, Pallet, StockMovement, Shuttle, snapshots, load/unload, seed_demo
```

## Recorded verification

- `python manage.py test --noinput -v 1` — **67 passed**.
- `manage.py check`, migration drift check and `pip check` passed.
- Hosted verification: `/health/` returned 200 with `database: ok`; real login and load/unload succeeded against Supabase; the Vercel-hosted UI passed the final 39-test Playwright suite without skips. An earlier pre-final run had one Render cold-start timeout, disclosed in the UI `AI_USAGE.md`.
- Hosted concurrency stress after the threaded Gunicorn fix: 64 duplicate loads produced 1×201 and 63×409; 24 distinct-cell loads all returned 201; 32 duplicate unloads produced 1×200 and 31×409; 500 mixed churn operations and 144 malformed inputs produced zero 500s; 112 concurrent map/dashboard reads produced zero inconsistencies and no worker timeout recurred.
- Extreme local stress: zero HTTP 500s across 144 malformed-input cases; zero inconsistent map/dashboard responses across 664 concurrent read samples; 500 mixed load/unload operations completed without a 500.

## Known risks / notes

- Superuser creation via `createsuperuser` is unaffected by the demo seeder.
- The dashboard's six historical days fall back to a deterministic value when a
  snapshot is missing; today's bar is always computed from live active pallets.
- Dashboard reads use `REPEATABLE READ` on PostgreSQL and a single transaction on
  SQLite, so KPI, history, pallet and movement queries share one snapshot.
