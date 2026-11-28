# Accounts, multi-user deployment and PostgreSQL (Phase 5)

## Accounts and roles
* **Local owner** - the person on this machine (loopback) or anyone holding an `API_AUTH_KEYS` key. Not an account; sees every tenant.
* **admin** account - manages accounts and sees every tenant (`/api/v1/admin/*`, dashboard **🛡 Admin**).
* **user** account - sees and manages only their own bots (and those bots' whitelist and rules). At most `MAX_BOTS_PER_USER` (default 3).

There is **no open registration**: an administrator creates accounts. Create the first admin from the command line
(the password is asked interactively or read from `FOMO_NEW_PASSWORD`, never a command-line argument):

```text
python scripts/manage.py create-user alice --role admin
python scripts/manage.py list-users | reset-password alice | disable alice | enable alice
```

Login: `POST /api/v1/auth/login` -> a session token (7 days) sent as `Authorization: Bearer <token>`. Accounts can also create long-lived API
keys (`POST /api/v1/auth/tokens`); keys and sessions are random 256-bit secrets **shown once, stored only as SHA-256**. Passwords use scrypt
with a per-user salt and need 10+ characters. Five wrong passwords lock an account for 15 minutes; unknown users and wrong passwords get
the same answer. Changing or resetting a password, or disabling an account, ends its sessions. Logins, account changes and bot
additions/removals are recorded in the audit log (`/api/v1/admin/audit`) - never with secrets.

### Plans, limits and sign-up
`REGISTRATION_ENABLED=true` opens `POST /api/v1/auth/register` (always a free `user` account, 5 attempts per hour per address). Otherwise an administrator creates
accounts. `users.plan` is `free` or `premium` (an administrator sets it with `PATCH /api/v1/admin/users/{id}`); premium gets `PREMIUM_LIMIT_MULTIPLIER` times
`MAX_BOTS_PER_USER`, `MAX_RULES_PER_BOT`, `MAX_SAVED_FILTERS_PER_USER`, `MAX_FAVORITES_PER_USER` and `AI_QUESTIONS_PER_DAY`. Administrators and the local owner are never limited.
`GET /api/v1/auth/usage` shows the account's usage. Logins are limited to 30 attempts per 10 minutes per address on top of the per-account lockout. Adding a plan means adding
its name and multiplier in `app/services/plans.py`. The watchlist is still global (favourites, saved filters and bots are per account).

### Docker
`docker compose up --build` starts the API, the worker, PostgreSQL and Redis (`POSTGRES_PASSWORD` is required - there is no default). The `runtime` volume holds the
GMGN rate-limit state and the bot-token encryption key and is shared by the API and the worker; `pgdata` holds the database. The image runs as an unprivileged user,
has a health check and never contains `.env` (see `.dockerignore`). Create the first admin with
`docker compose exec app python scripts/manage.py create-user NAME --role admin`. The compose file has not been built on the development machine (no Docker there).

### Exposing the app beyond this machine
1. Put it behind HTTPS (a reverse proxy such as Caddy or nginx). Example Caddy:
   ```text
   radar.example.com {
       reverse_proxy 127.0.0.1:8000
   }
   ```
2. Requests that carry `X-Forwarded-For` / `Forwarded` / `X-Real-IP` are **never** treated as local, so a proxy on the same machine does not
   turn every visitor into the owner. They need a login token or an API key.
3. Keep `API_AUTH_KEYS` set if you want a shared owner key; otherwise only logged-in accounts are accepted from outside.
4. Do not publish the database port; back up regularly (see below).

## PostgreSQL
SQLite (a local file) is the default and is fine for one person. For many users or a server, use PostgreSQL:

```text
POSTGRES_PASSWORD=choose-a-long-password docker compose -f docker-compose.postgres.yml up -d
```
set `DATABASE_URL=postgresql+asyncpg://fomo:<password>@127.0.0.1:5432/fomo` in `.env`; the schema is created by Alembic on start.

Moving existing data (stop the app and the worker first; the destination must be empty, nothing is ever overwritten):
```text
set SOURCE_DATABASE_URL=sqlite+aiosqlite:///fomo.db
set TARGET_DATABASE_URL=postgresql+asyncpg://fomo:<password>@127.0.0.1:5432/fomo
python scripts/copy_database.py
```
Row counts of every table are verified, timestamps are stored as UTC and the id sequences are advanced. Keep the SQLite file until you are happy.

**Status of PostgreSQL support:** migrations, the core services and the copy tool are covered by `tests/integration/test_postgres.py`, which CI runs
against a PostgreSQL 16 service container. It could not be run on the development machine (no PostgreSQL there), so treat the first CI run as the
real verification and test your own deployment before relying on it.

Backups: SQLite is backed up automatically before migrations (`backups/`); on PostgreSQL use `pg_dump` (e.g. nightly).

## Security checklist
- [ ] HTTPS in front, database port not published
- [ ] first admin created, no default passwords exist
- [ ] `BOT_ENCRYPTION_KEY` (or `.runtime/bot_secret.key`) backed up separately from the database
- [ ] `.env` and `.runtime/` never committed (CI secret scan enforces this)
- [ ] `API_AUTH_KEYS` stored as `sha256:<digest>` if used
