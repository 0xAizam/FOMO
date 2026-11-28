# Security overview (Phase 6 review)

What is protected, how, and what is *not* covered. Every statement below is backed by a test unless marked otherwise.

## Threat model
* **Default install** - one person, everything on `127.0.0.1`. Local requests are trusted (as before) unless they carry a reverse-proxy header.
* **Exposed deployment** - the app is reachable from the network (see `docs/deployment.md`). Then every request needs an owner key or an account token.
* Not in scope: a hostile process on the same machine (it can read `.env` and the key file), a compromised GMGN / Telegram, physical access.

## Access control
| Surface | Rule | Test |
|---|---|---|
| every `/api/v1` route except `POST /auth/login` | owner key, account token, or a local non-proxied request; all 51 routes are enumerated and checked as an anonymous remote caller | `test_security.py::test_every_v1_route_requires_authentication_from_a_remote_caller` |
| every un-versioned route (`/watchlist`, `/gmgn/*`, `/dashboard`, ...) | same rule; accounts may read, only administrators / the owner may change data; only `/`, `/ui`, `/health`, `/docs` stay open | `test_every_legacy_route_requires_...`, `test_user_accounts_can_read_legacy_data_but_not_change_it` |
| reverse proxy on the same machine | `X-Forwarded-For` / `Forwarded` / `X-Real-IP` disable the local trust | `test_reverse_proxy_headers_disable_the_local_trust` |
| tenant data (bots, whitelist, rules) | accounts see only their own; other tenants' ids answer 404 | `test_users_only_see_and_manage_their_own_bots` |
| admin API | administrators / owner only | `test_admin_endpoints_need_staff` |

## Secrets
* **Bot tokens**: only in a JSON body, verified with Telegram, stored encrypted (Fernet); never in responses, errors or logs; the key is outside the database and the repository.
* **Passwords**: scrypt + salt; policy of 10+ characters; lockout after 5 failures; identical answer for unknown user / wrong password; sessions end on password change or disable.
* **Session and API tokens**: 256-bit random, shown once, only SHA-256 stored, revocable, with expiry.
* **Logs**: a redaction filter masks bot tokens (including inside `/bot<token>/` URLs and exception text), `Bearer` values and this app's tokens on every handler.
* **Repository**: CI secret scan; `.env`, `.runtime/` and key files are git-ignored; a value-based check of every secret in the local `.env` against all commits found nothing (re-run before each push).

## Injection and input handling
* SQL: SQLAlchemy parameterised queries throughout (no string-built SQL with user input).
* Provider commands: arguments are passed as a list (no shell) and a guard refuses any value that could become a CLI option or contains control characters; wallet/token addresses are format-checked at the API and Telegram inputs.
* Telegram output: all dynamic text is HTML-escaped; bots refuse group chats so alerts are not shown to non-members.
* Validation errors do not echo submitted values (passwords, tokens).

## Data honesty (non-security guarantees that are tested)
No look-ahead in backtests / early entries, no mock data presented as real, missing data reported as unknown, never "safe" - see `docs/signals.md`, `docs/intelligence_engine.md`, `docs/wallet_intelligence.md`.

## Known limitations and open items
1. **Dependency advisories.** A `pip-audit` run on the development machine listed known advisories for `aiohttp`, `pillow`, `starlette`, `cryptography`, `anyio` and others in the *installed* versions (the project only sets lower bounds, so a fresh install gets current releases). Update with `pip install -U` and re-run the tests; CI now has a non-blocking `audit` job. Major upgrades (e.g. Starlette 1.x) were not applied here because they need their own testing.
2. **PostgreSQL** paths are tested only by the CI integration job, which has not run yet (no PostgreSQL on the development machine).
3. **Single operator key model for the owner**: the owner key is shared secret authentication, not per-person; use accounts for people.
4. **Rate limiting** exists for logins (lockout) and for GMGN calls; there is no general request rate limit - put one in the reverse proxy if the app is public.
5. **The Telegram main bot token** was pasted into a chat during development; revoke it with BotFather (`/revoke`) and put the new one only in `.env`.
6. Bot polling runs in one worker process; the encryption key protects against a database leak, not against someone holding both the key file and the database.
