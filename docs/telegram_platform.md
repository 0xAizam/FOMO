# Telegram platform (Phase 4): many bots, whitelist with levels and expiry, alert rules

The bot from `.env` (`TELEGRAM_BOT_TOKEN`) keeps working exactly as before. On top of it you can add **more bots**
(for yourself, a group of friends, customers), each with its own whitelist, levels, expiry and alert rules.

## Adding a bot
Dashboard -> **🤖 Bots**, or `POST /api/v1/bots` with a JSON body `{"name": "...", "token": "123456:ABC..."}`.

* the token is **only** accepted in the request body (never in a URL), verified with Telegram (`getMe`; `"verify": false` skips this),
  and stored **encrypted** (Fernet / AES + HMAC) in table `bots`; the list API shows name, @username and state, never the token;
* the encryption key is `BOT_ENCRYPTION_KEY` or, if unset, a local key file `.runtime/bot_secret.key` created on first use. It is never
  in the database or the repository (`.runtime/` and `.env` are git-ignored), so a copy of the database alone reveals no token.
  If the key is lost the stored tokens cannot be read: add the bots again (the bot's `last_error` says so);
* the same token cannot be added twice, and the main bot's token cannot be re-added;
* the worker starts polling within about 20 seconds; disabling or deleting a bot stops it.

## Whitelist: levels and expiry
Only users on a bot's whitelist can use it. **An empty whitelist means nobody**, never "open".

| Level | Can |
|---|---|
| `viewer` | read commands (`/hot /smart /wallets /feed /alerts /check /wallet /chart /signals /watchlist /status /rules`) |
| `trader` | + `/watch /unwatch /track /untrack` and create/delete their own alert rules |
| `admin` | + `/adduser /removeuser /users /setlevel` for that bot |

An optional expiry (`days`) ends access automatically: an expired user is treated as a stranger and is told their access expired.
Manage users in the dashboard, with `POST/PATCH/DELETE /api/v1/bots/{id}/users`, or in Telegram as a bot admin:
`/adduser @name`, `/setlevel @name trader 30`, `/removeuser @name`. A user must open the bot in a **private chat** and send `/start`
(groups are refused so alerts are never shown to non-members). Removing a user also removes their rules and delivery records.

## Alert rules
Create rules in the dashboard, with `POST /api/v1/bots/{id}/rules`, or in Telegram (consensus signals and early entries; the other kinds below via the dashboard / API): `/addrule signal strong sol`, `/addrule early 70`, `/rules`, `/delrule <id>`.

* a rule only delivers events **created after the rule** (no flood of history);
* expired, muted and not-yet-registered users are skipped; a rule can target everyone on the bot or one user;
* an event is recorded as delivered only after Telegram accepted it: failures are retried next pass, successes are never repeated.

## Token buttons
Every message about a token carries inline buttons: Check, Holders, Trades and the chart timeframes 5m / 15m / 1h (list messages get one row per token with a chart menu). They call the same code as `/check`, `/trades` and `/chart`, so a press costs the same GMGN requests as typing the command. The callback carries `t:<action>:<chain>:<address>` (always under Telegram's 64-byte limit), is validated (known chain, well-formed address, known action), refused for people who are not allowed, and ignored while the same request is still running. Alerts of extra bots get the buttons too.

## Admin buttons
Bot admins get three extra buttons under the chat: **👥 Users**, **➕ Add user** and **➖ Remove user**. *Users* lists everyone with a ❌ button per person (asks "Remove X?" first) and a ➕ button; *Add user* asks for the @username or numeric id and the next message adds it (`/cancel` stops). The same actions exist as `/adduser`, `/removeuser`, `/users`. Normal users never see the buttons, a forged button press is refused ("Admins only"), and admins cannot be removed from the buttons.

## People who are not on the list
Any message from someone who is not allowed - a command, a button, free text, an unknown command - gets: *"This bot is private and you are not on the access list. To get access, send a message to @contact on Telegram."* The contact is `TELEGRAM_ACCESS_CONTACT` (blank = the line is left out). Extra bots use the same setting; a user whose access expired is told that it expired. People who ARE allowed are never answered to free text.

## Per-bot settings, alert kinds, history and retries (round 2)
`PATCH /api/v1/bots/{id}/settings` (dashboard **Alert settings**): `networks`, `alert_types`, `min_score`, `min_liquidity_usd`, `min_volume_usd`, `max_risk_score`,
`alerts_paused`. They filter every alert of the bot; an event whose value is unknown never satisfies a threshold you set.

Rule kinds (9): `consensus_signal`, `early_entry`, `smart_money_buy`, `smart_money_sell`, `multi_smart_buys`, `whale_accumulation`, `whale_distribution`,
`wallet_cluster_activity` (says the linked buyers are not independent), `lifecycle_change`. Each rule has a `priority` (`high` goes first and is marked 🚨) and a
`cooldown_minutes` (no second alert about the same token for the same user inside it; suppressed events are recorded, not re-evaluated).

Every attempt is stored in `alert_deliveries` (the message history): `sent`, `failed` (retried after 1 min, 5 min, 30 min, 2 h, 12 h), `dead` (gave up after 6 attempts -
retry it manually) or `suppressed`. A delivered event is never sent twice. `GET /bots/{id}/messages` lists the history, `GET /bots/{id}/health` the 24h counts and top
errors. At most 120 sends per pass.

**Not implemented** (the providers give no history to detect them from; they need the app to snapshot the values over time first): new-token feed, liquidity
increase / removal, volume spike, holder growth, risk increase, consensus change. **Webhooks** are not used: bots poll (long polling), so there is no inbound endpoint to secure.

## Security notes
* secrets never appear in API responses, error messages (validation errors do not echo input) or logs; tests assert this;
* these endpoints use the same access control as the rest of `/api/v1`: the local owner, an owner key, or an account token; accounts only see and manage their own bots (others look like 404);
* the bots only read data; none can trade or holds wallet keys.

## Limits
* One worker process polls all bots (long polling); thousands of bots need a webhook deployment (not included).
* Legacy broadcast alerts (whale/watchlist) still go only to the main `.env` bot; extra bots receive rule-based alerts.
* The encryption key protects against database leaks, not against someone who has both the key file and the database.

## Settings
`BOT_ENCRYPTION_KEY` (optional; see `.env.example`).
