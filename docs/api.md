# REST API v1 (`/api/v1`)

Interactive reference: `http://127.0.0.1:8000/docs` (OpenAPI). The older un-versioned routes
(`/gmgn/*`, `/discovery/*`, `/smart-money/*`, `/watchlist`, `/token/*`, `/dashboard`, …) keep working
unchanged; new features are added under `/api/v1` and old routes are never removed without a migration plan.

## Conventions

Every v1 response has the same envelope:

```json
{ "data": [], "meta": { "generated_at": "2026-11-28T02:34:21Z", "pagination": {} }, "error": null }
```

Errors use the same envelope with `data: null` and a stable machine-readable code:

```json
{ "data": null, "meta": { "generated_at": "..." },
  "error": { "code": "validation_error", "message": "Invalid request parameters.",
             "details": [ { "field": "limit", "message": "Input should be greater than or equal to 1" } ] } }
```

| HTTP | `error.code` | Meaning |
|---|---|---|
| 401 | `unauthorized` | API keys are configured and the request has none / a wrong one |
| 403 | `api_key_required` | no keys configured and the caller is not on this machine (or came through a proxy) |
| 403 | `forbidden` | the account's role is not allowed to do this |
| 404 | `not_found` | unknown token / not on the watchlist |
| 422 | `validation_error` | bad parameter (`details` lists every field) |
| 429 | `rate_limited` | the data provider (GMGN) asked us to slow down |
| 503 | `provider_unavailable` | the required provider is disabled or down |
| 500 | `internal_error` | unexpected; details are in the server log only, never in the response |

**Pagination** – list endpoints take `limit` (1-200, default 50) and `offset`, and return
`meta.pagination = { limit, offset, total, returned, has_more }`.

**Authentication** - three ways in (see `docs/deployment.md`): a request from this machine (only when no `API_AUTH_KEYS` is set and no reverse-proxy header
is present) is the local owner; `API_AUTH_KEYS=key1,key2` (or `sha256:<hex digest>` entries) are owner keys; accounts log in with
`POST /api/v1/auth/login` and send the session token or an API key they created. Send `Authorization: Bearer <token>` or `X-API-Key: <token>`. Secrets
are compared in constant time. Roles: owner / `admin` (see every tenant, manage accounts) / `user` (own bots only).

**Data honesty** – responses carry `meta.source` / `as_of` / `age_seconds` where it applies. Missing
values are `null`, never invented, and endpoints list their known limitations.

## Endpoints

| Method & path | Purpose |
|---|---|
| `GET /api/v1/health` | service status, schema revision vs head, per-source data freshness, provider notes |
| `GET /api/v1/tokens` | ranked hot tokens. Filters: `chain`, `min_heat`, `min_liquidity_usd`, `min_market_cap_usd`, `verified_only`, `q`; `sort` (`heat`, `market_cap_usd`, `liquidity_usd`, `volume_usd`, `change_1h`, `change_5m`) and `order` |
| `GET /api/v1/tokens/{address}/risk` | safety verdict + holder-distribution risk for one contract (`chain=auto` detects the network). Never claims "safe" |
| `GET /api/v1/smart-money` | tokens smart-money/KOL wallets are buying. `window`: `1h`, `6h`, `24h`, `7d`, `30d`; `chain`; `min_level` |
| `GET /api/v1/smart-money/events` | the stored trade history (kept permanently). Filters: `chain`, `token`, `wallet`, `side`, `since`, `until`, `min_usd`, `include_hidden` |
| `GET /api/v1/alerts` | alert history. Filters: `type`, `since` |
| `GET /api/v1/watchlists` | the default watchlist |
| `POST /api/v1/watchlists/items` | add a token (`address`, `chain=auto|sol|bsc|…`, `symbol`, `note`) |
| `DELETE /api/v1/watchlists/items/{chain}/{address}` | remove a token |

### Wallet Intelligence (phase 1) - see `docs/wallet_intelligence.md`

| Method & path | Purpose |
|---|---|
| `GET /api/v1/wallets` | known wallets with provider-reported PnL. Filters: `chain`, `tracked`, `q`, `min_total_profit_usd`; sort: `total_profit`, `realized_30d`, `roi_30d`, `last_trade`, `first_seen` |
| `POST /api/v1/wallets/tracked?address=&chain=` | track a wallet (synced in depth by the worker) |
| `DELETE /api/v1/wallets/tracked/{chain}/{address}` | stop tracking (history is kept) |
| `GET /api/v1/wallets/{address}` | profile: provider snapshots, computed windows (24h/7d/30d/90d/all), unrealized, positions, early-entry summary, limitations |
| `GET /api/v1/wallets/{address}/performance?window=` | one window's metrics + `reliability`/`warnings`; `window=all` adds the PnL curve, per-token table and open positions |
| `GET /api/v1/wallets/{address}/history?kind=provider|computed&period=` | stored snapshots over time |
| `GET /api/v1/wallets/{address}/trades` | stored trades (`token`, `side`, `since`, `until`) |
| `GET /api/v1/wallets/{address}/early-entries` | the wallet's entries/exits and Early Entry Score |
| `GET /api/v1/early-entries` | all early entries (`kind=entry|exit`, `chain`, `wallet`, `token`, `status`, `min_score`) |
| `GET /api/v1/tokens/{address}/smart-money-timeline?window=` | buyers/sellers/flows/new entrants/exits per time bucket |

### Intelligence Engine (phase 2) - see `docs/intelligence_engine.md`

| Method & path | Purpose |
|---|---|
| `GET /api/v1/tokens/{address}/consensus?window=` | independent, credibility-weighted smart-money consensus with score, reasons, caveats |
| `GET /api/v1/tokens/{address}/lifecycle?live=` | lifecycle stage + evidence + missing inputs |
| `GET /api/v1/tokens/{address}/risk-engine` | four-group risk assessment (live GMGN + stored smart-money data) |
| `GET /api/v1/clusters` | wallet clusters (`chain`, `confidence`, `min_size`) with evidence |
| `GET /api/v1/wallets/{address}/cluster` | the cluster a wallet belongs to |
| `POST /api/v1/clusters/refresh` | rebuild clusters now |

### Signal Intelligence (phase 3) - see `docs/signals.md`

| Method & path | Purpose |
|---|---|
| `GET /api/v1/signals` | stored consensus signals with outcomes (`chain`, `token`, `level`, `status`, `since`, `cost_pct`) |
| `GET /api/v1/signals/accuracy?days=` | hit rates of live signals incl. no-data and worst-case bound |
| `GET /api/v1/signals/backtest` | no-look-ahead replay of the stored history with baseline and lift |

### Telegram platform (phase 4) - see `docs/telegram_platform.md`

| Method & path | Purpose |
|---|---|
| `GET /api/v1/bots` | bots (the token is never returned) |
| `POST /api/v1/bots` | add a bot: JSON body `{name, token, verify}`; verified with Telegram, stored encrypted |
| `PATCH /api/v1/bots/{id}` / `DELETE` | enable or disable / delete (with users and rules) |
| `GET/POST /api/v1/bots/{id}/users` | whitelist: `{username, level: viewer, trader or admin, days}` |
| `PATCH/DELETE /api/v1/bots/{id}/users/{username}` | change level / expiry / mute, revoke |
| `GET/POST /api/v1/bots/{id}/rules`, `DELETE .../rules/{rule_id}` | alert rules (`consensus_signal`, `early_entry`) |

### Accounts and admin (phase 5) - see `docs/deployment.md`

| Method & path | Purpose |
|---|---|
| `POST /api/v1/auth/login` | public; `{username, password}` -> session token (shown once) |
| `GET /api/v1/auth/me` / `POST .../logout` / `POST .../password` | who am I / revoke this token / change password (ends my sessions) |
| `GET/POST /api/v1/auth/tokens`, `DELETE .../tokens/{id}` | my API keys (secret shown once) |
| `GET/POST /api/v1/admin/users`, `PATCH/DELETE .../users/{id}` | accounts: create, role, disable, reset password, delete (admin only) |
| `GET /api/v1/admin/stats`, `GET /api/v1/admin/audit` | counts and schema state / audit log (admin only) |

`chain` is optional for wallets known on exactly one chain; an address known on several returns `422 ambiguous_chain`.


## Examples

```text
curl "http://127.0.0.1:8000/api/v1/tokens?chain=sol&min_heat=60&verified_only=true&limit=10"
curl "http://127.0.0.1:8000/api/v1/smart-money?window=7d&min_level=strong"
curl "http://127.0.0.1:8000/api/v1/smart-money/events?wallet=<address>&since=2026-11-27T00:00:00Z&limit=100"
curl -H "Authorization: Bearer <key>" "https://your-host/api/v1/alerts?type=GMGN_SMART_MONEY"
```
