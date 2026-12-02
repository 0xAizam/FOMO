# Token Radar

**Smart-money intelligence and token discovery for Solana, BNB Chain, Base, Robinhood Chain and Elysium** (Ethereum optional) — a desktop
app, a web dashboard, a REST API and Telegram bots.

It finds tokens that are starting to trend, follows the wallets that are actually profitable, tells you when several *independent* smart wallets
agree on a token, checks the token for red flags, stores every signal and measures how those signals performed afterwards.

> Read-only analytics. It **never trades, never connects a wallet, never signs anything and contains no secrets** — you bring your own free
> API keys. Data quality and provability come before feature count: every number is real provider data, missing data is shown as missing, and
> nothing is called "safe".

🇮🇷 [راهنمای کامل فارسی در پایین همین صفحه](#-راهنمای-کامل-فارسی)

---

## Contents

1. [What it does](#what-it-does)
2. [Screens of the dashboard](#dashboard-pages)
3. [Quick start](#quick-start)
4. [Your own keys](#your-own-keys-nothing-is-shipped)
5. [Telegram](#telegram)
6. [How the analysis works](#how-the-analysis-works)
7. [REST API](#rest-api)
8. [Accounts, multi-user and deployment](#accounts-multi-user-and-deployment)
9. [Security](#security)
10. [Honest limits](#honest-limits)
11. [Configuration reference](#configuration-reference)
12. [Documentation map](#documentation-map)
13. [Development](#development)
14. [License and disclaimer](#license)

---

## What it does

| Area | Capabilities |
|---|---|
| **Token discovery** | Hot Tokens ranked by a 0–100 *heat score* that merges GMGN trending, hot searches, launches, public feeds and smart-money buying, with the reasons and the risk flags that lower it. Advanced filters (age, market cap, liquidity, volume, holders, smart buyers, consensus level, net inflow, rug ratio, lifecycle …), presets, saved filters, favourites, side-by-side comparison. |
| **Smart money** | Which tokens GMGN-tagged smart wallets and KOLs buy and sell, rated weak → very strong; live trade feed; **permanent stored history**; per-token timeline of buyers, sellers, new entrants, exits and net inflow. |
| **Wallet intelligence** | Per wallet: provider PnL next to PnL **computed from stored trades** (FIFO lots, partial sells, fees; 24h/7d/30d/90d/all), win rate, drawdown, holding time, best/worst token, PnL curve, full trade history, trading style, accumulation/distribution, behaviour change, anomalies, and a ranking by *computed* performance (never by volume). Reliability label on every result. |
| **Early entries** | Wallets whose first buy of a young token came early, judged only with prices *after* the entry (no look-ahead): 15m / 1h / 6h / 24h prices, peak, worst drop, early-entry score per wallet, smart exits. |
| **Consensus & clusters** | A 0–100 explainable consensus score from *independent*, credibility-weighted wallets. Wallets linked by shared funder, direct transfers or repeated co-buying count as **one** vote. |
| **Token intelligence** | One page per token: price, market cap, FDV, liquidity, volume, holders, buy/sell counts, **17 risk checks** (each Confirmed / Potential / Passed / Unknown with evidence and source), holder bubble map, smart money, lifecycle stage and its stored history, signals, data quality. |
| **Lifecycle** | newly launched → early discovery → accumulation → momentum → distribution → declining → inactive / high risk; every stage change is stored. |
| **Signals & backtest** | Consensus signals are stored with the liquidity, market cap, risk score and wallets at that moment, then evaluated at 15m / 1h / 6h / 24h / 7d. Accuracy by level, score, chain; false-positive rate; a **no-look-ahead backtest** with baseline, survivorship accounting and costs. |
| **Telegram platform** | Many bots (tokens stored encrypted), per-bot whitelist with viewer / trader / admin levels and expiry, per-bot alert settings, 9 alert kinds with cooldown, priority, duplicate prevention, retries with backoff and a full delivery history. |
| **Multi-user** | Accounts, scrypt password hashing, sessions and API keys (hashed), roles, admin panel with audit log, per-account data isolation, plans (Free / Premium) with usage limits, optional open sign-up. |
| **AI layer** *(optional)* | Explains a token, a wallet or the last 24 hours — strictly from FOMO's own data; every number in an answer is checked against the data and unsupported numbers are flagged. Off until you add a key. |
| **Data infrastructure** | Provider health monitor, retry with exponential backoff, DexScreener → GeckoTerminal failover, one shared GMGN rate limiter, caches, permanent history, data-quality metadata. |

Tokenized stocks ("NVIDIA • Robinhood Token", "Anthropic - Backpack Securities", xStocks …) are identified by name and hidden from every list,
signal and alert; honeypots and scams are removed by a hard safety gate, not just flagged.

### Dashboard pages

🧭 Overview · 🔥 Hot Tokens · 🧠 Smart Money · 🔍 Inspector · 👛 Wallets · ⏱ Early Entries · 📡 Signals · 🕸 Clusters · 🔄 Lifecycle · ⚖ Compare ·
💬 AI · ⚙ Settings · 🤖 Bots · 🛡 Admin · 🔔 Alerts · ⭐ Watchlist — dark theme, sortable tables, loading / empty / error states.

---

## Quick start

### Windows (easiest)

1. Install **Python 3.12+** (tick *Add python.exe to PATH*) and **Node.js LTS** (needed for the GMGN data source).
2. Double-click **`run.bat`**. The first run creates a virtual environment, installs everything and creates `.env` from `.env.example`.
3. Open `.env` in Notepad and fill in your keys ([next section](#your-own-keys-nothing-is-shipped)).
4. `run.bat shortcut` once creates a **Token Radar** icon on the Desktop / Start Menu.

Closing the window stops the background services; set `KEEP_RUNNING_IN_BACKGROUND=true` to keep them (and Telegram alerts) running. Logs: `logs/`.

### Manual (any OS)

```text
git clone https://github.com/0xAizam/FOMO.git
cd FOMO
python -m venv .venv
.venv\Scripts\activate            # Linux/macOS: source .venv/bin/activate
pip install -e ".[dev]"
npm install -g gmgn-cli
cp .env.example .env               # Windows: copy .env.example .env
python scripts/run_worker.py       # terminal 1: collects data, evaluates signals, sends alerts, runs the bots
uvicorn app.api.main:app           # terminal 2: dashboard at http://127.0.0.1:8000/ui
```

The database schema is created and migrated automatically (Alembic) at start-up; a SQLite file is backed up first.

### Docker (with PostgreSQL)

```text
cp .env.example .env               # fill in your keys
export POSTGRES_PASSWORD=choose-a-long-password      # PowerShell: $env:POSTGRES_PASSWORD="..."
docker compose up --build          # dashboard on http://127.0.0.1:8000/ui
docker compose exec app python scripts/manage.py create-user alice --role admin
```

The image runs unprivileged with a health check; a shared `runtime` volume keeps the GMGN rate-limit state and the bot-token encryption key. The
compose files are provided and linted but **were not built on the development machine** — see [`docs/deployment.md`](docs/deployment.md).

---

## Your own keys (nothing is shipped)

Put them in your local **`.env`** (git-ignored). A missing key only disables its own feature.

| Variable | What it enables | Where to get it |
|---|---|---|
| `GMGN_API_KEY` | trending, hot searches, **smart money**, holders, security, candles — the core data | free: <https://gmgn.ai/ai> |
| `TELEGRAM_BOT_TOKEN` | the main Telegram bot | [@BotFather](https://t.me/BotFather) → `/newbot` |
| `TELEGRAM_ALLOWED_USERS` | who may use the main bot (your username, no `@`) — **always set it** | your own username |
| `TELEGRAM_ACCESS_CONTACT` | the Telegram username people who are not on the list are told to message (no `@`) | your own username |
| `TELEGRAM_WEBAPP_URL` | public https address of the dashboard: opens it inside Telegram (menu button, `/app`); see `docs/telegram_miniapp.md` | empty = off |
| `ELYSCAN_API_KEY` | personal key of the Elysium explorer (elyscan.live/apis): holders and supply of Elysium tokens; see `docs/elysium.md` | empty = no holders |
| `ANTHROPIC_API_KEY` | the optional AI layer | <https://console.anthropic.com> |
| `BOT_ENCRYPTION_KEY` | optional Fernet key for bot tokens added in the dashboard (otherwise `.runtime/bot_secret.key` is created) | `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` |
| `API_AUTH_KEYS` | owner API keys for remote access (plain or `sha256:<digest>`) | you choose them |
| `COINGECKO_API_KEY`, `ETHERSCAN_API_KEY`, `SOLSCAN_API_KEY`, `CRYPTOAPIS_API_KEY` | legacy features only | provider dashboards |

GeckoTerminal and DexScreener need **no** key.

---

## Telegram

**Main bot (from `.env`)** — create it with BotFather, set `TELEGRAM_BOT_TOKEN` and `TELEGRAM_ALLOWED_USERS`, start the app, send `/start`.

| Command | What it does |
|---|---|
| `/hot [chain]`, `/smart [chain]`, `/wallets`, `/feed`, `/alerts`, `/status` | the lists |
| `/check <contract>` | safety verdict, holders and how each holder got the token |
| `/chart <contract> [5m\|15m\|1h]` | candlestick charts plus a plain trend read |
| `/wallet <address> [chain]`, `/track`, `/untrack` | wallet PnL, win rate, early-entry score; follow a wallet |
| `/trades <contract>` | the real buys and sells of a token; fake trades (wash traders, same-wallet round trips, bad prices) are hidden and counted |
| `/watch <contract>`, `/unwatch`, `/watchlist`, `/signals` | watchlist and dump-then-pump signals |
| `/adduser @name`, `/removeuser @name`, `/users` *(admins)* | manage who may use the bot — admins also get **👥 Users / ➕ Add user / ➖ Remove user** buttons under the chat (no typing) |
| `/mute`, `/unmute` | pause pushes |

**More bots (dashboard → 🤖 Bots)** — add as many bots as you like. Tokens are verified with Telegram and stored **encrypted**; each bot has its own whitelist
(*viewer* reads, *trader* also edits watchlists / wallets / rules, *admin* manages users; access can expire), its own alert settings (networks, alert types,
minimum score / liquidity / volume, maximum risk, pause) and alert rules. Telegram commands for bot admins: `/setlevel @user trader 30`, `/rules`, `/addrule`, `/delrule`.

**Buttons under every token message** (alerts, `/hot`, `/smart`, `/check`, `/trades`): **🔍 Check** (safety verdict, runs on exactly that token), **👥 Holders** (top holders, how each got the token, received-not-bought share, linked clusters), **🧾 Trades** (real buys and sells) and **📈 5m / 📈 15m / 📈 1h** (the chart of the timeframe you tap, with a trend read). In lists each token has its own row and a 📈 button that opens the timeframe choice. Only people on the access list can use them; the buttons never repeat while a request is still running.

**Every Telegram alert is laid out the same way:** a plain title, *What happened*, *What this means*, *Check first* (with the contract and the `/check` and `/trades` commands) and a reminder that it is information, not advice. `/check` also shows **Received, not bought**: the share of supply held by wallets that got their tokens by transfer.

**Alert kinds:** consensus signal, early entry, smart-money buy, smart-money sell, multiple smart buys, whale accumulation, whale distribution, wallet-cluster
activity, lifecycle change. Each rule has a priority (🚨 high goes first) and a cooldown per token; every attempt is stored (`sent` / `failed` → retried after
1 min, 5 min, 30 min, 2 h, 12 h / `dead` / `suppressed`) and a delivered alert is never repeated. Bots only work in private chats. Details: [`docs/telegram_platform.md`](docs/telegram_platform.md).

---

## How the analysis works

```text
gmgn-cli (trending, smart money, KOL, holders, security, candles) ─┐
GeckoTerminal / DexScreener (public, keyless) ─────────────────────┼─► worker ─► SQLite / PostgreSQL ─► API ─► dashboard / desktop window
                                                                    │                                      └► Telegram bots
                                                                    └─► stock + safety filters ─► scoring ─► signals ─► alerts
```

* **Heat score** (0–100): trending rank, hot searches, near-graduation, public-feed trending, smart wallets bought (clusters count most), momentum; several
  agreeing signals earn a bonus; honeypot, rug ratio, wash trading, bundlers, top-10 concentration, thin liquidity, smart money exiting and paid promotion remove points.
* **Safety gate:** a token is dropped on honeypot / cannot-sell, blacklist function, buy or sell tax > 10 %, rug ratio > 30 %, wash trading, active SOL mint or
  freeze authority, top-10 > 50 %, bundlers > 50 %, more than 30 snipers or thin liquidity. Alerts are only sent for tokens whose security was actually checked.
* **Wallet PnL:** FIFO lots, partial sells and fees; a sell with no recorded purchase is *excluded and counted*, never turned into profit; every result says how complete
  the stored history is; a wallet is never called profitable from trading volume.
* **Consensus:** one vote per cluster, votes weighted by each wallet's stored track record (unknown = neutral, listed), score = voters + agreement + net pressure +
  freshness + spread, minus single-wallet dominance and exits — every point has a reason. `compute_consensus(now=…)` only reads data up to `now`.
* **Risk:** 17 checks with Confirmed / Potential / Passed / **Unknown** — missing data is never "passed". A four-group engine (contract, liquidity & market, holders,
  smart money) gives an overall level; a hard-stop forces *critical*; with too little coverage the answer is "not enough data".
* **Signals:** stored with their context, evaluated with candles that opened after the signal and have closed (a horizon only fills once matured), costs deducted.
  The **backtest** replays stored history using only data available at each moment, enters 5 minutes after the signal at a real observed price, counts signals
  without data as `nodata` (and reports the win rate if they had all lost), and compares with a baseline.
* **Inspector:** paste any contract — verdict (danger / caution / "no red flags found"), holder count, security checks, a bubble map of the top 100 holders
  (size = % of supply, colour = role, amber ring = received instead of bought, ◆ = linked cluster), a transparent holder-risk score, candlestick charts
  (5m / 15m / 1h) with a plain trend read, and the smart-money timeline.
* **Watchlist signals:** tokens on your watchlist are watched on 5m / 15m / 1h / 4h candles; a ≥ 10 % red candle followed by a ≥ 10 % green candle raises a `WATCH SIGNAL`
  with the chart (thresholds in `.env`). A pattern describes what just happened; it is not a prediction.

Full methodology and limits: [`docs/wallet_intelligence.md`](docs/wallet_intelligence.md), [`docs/intelligence_engine.md`](docs/intelligence_engine.md), [`docs/signals.md`](docs/signals.md).

---

## REST API

`/api/v1` — one response envelope (`{data, meta, error}`), pagination, stable error codes, validation that never echoes your input, interactive docs at `/docs`.
Examples:

```text
GET  /api/v1/tokens?preset=fresh_smart_money&min_liquidity_usd=20000
GET  /api/v1/tokens/{address}/intelligence?live=true
GET  /api/v1/wallets/ranking?window=30d        GET /api/v1/wallets/{address}/behavior
GET  /api/v1/tokens/{address}/consensus        GET /api/v1/clusters
GET  /api/v1/signals/accuracy                  GET /api/v1/signals/backtest?days=14
GET  /api/v1/providers/health                  POST /api/v1/ai/ask
```

Authentication: a request from this machine (no reverse-proxy header), an owner key (`API_AUTH_KEYS`) or an account token (`Authorization: Bearer …`).
Full reference: [`docs/api.md`](docs/api.md). The older un-versioned routes keep working and follow the same access rules.

---

## Accounts, multi-user and deployment

* Create the first admin: `python scripts/manage.py create-user alice --role admin` (the password is asked interactively). Accounts log in with `POST /api/v1/auth/login`
  or the dashboard (🛡 Admin) and can create API keys. Sign-up is closed unless `REGISTRATION_ENABLED=true`.
* Roles: local owner / `admin` (sees every tenant, manages accounts) / `user` (own bots, rules, saved filters and favourites only). Plans `free` / `premium` with limits
  (`MAX_BOTS_PER_USER`, `MAX_RULES_PER_BOT`, `MAX_SAVED_FILTERS_PER_USER`, `MAX_FAVORITES_PER_USER`, `AI_QUESTIONS_PER_DAY`; premium = `PREMIUM_LIMIT_MULTIPLIER` ×).
* **PostgreSQL** for servers: `DATABASE_URL=postgresql+asyncpg://…`; copy an existing SQLite database with `python scripts/copy_database.py` (verified, never overwrites).
  CI runs the migrations and core services against PostgreSQL 16.
* Exposing the app beyond your machine: HTTPS reverse proxy in front, `API_AUTH_KEYS` or accounts, database port not published — see [`docs/deployment.md`](docs/deployment.md).

---

## Security

* No secrets in the repository or its history; `.env`, `.runtime/` and key files are git-ignored; CI secret scan; value-based leak check before each push.
* Passwords: scrypt + salt, lockout after 5 failures, rate-limited login and sign-up. Sessions / API keys / bot tokens: random or encrypted, **shown once**, only hashes or ciphertext stored.
* Every API route (versioned and legacy) requires authentication from outside this machine — enforced by a test that enumerates all routes. Reverse-proxy headers disable the local trust.
* Bot tokens, `Bearer` values and app tokens are masked in logs; provider arguments cannot become CLI options; wallet and token inputs are format-checked; Telegram output is HTML-escaped.
* Tenants cannot see each other's bots, rules, filters or favourites.

Review, tests and open items: [`docs/security.md`](docs/security.md) · what to do if a token leaks: [`SECURITY.md`](SECURITY.md).

---

## Honest limits

The full, item-by-item status is in [`docs/audit.md`](docs/audit.md). The important ones:

* **No history from the providers** for liquidity, volume or holder count, and no pool-creation time — so liquidity-removal, volume-spike, holder-growth, risk-increase and
  new-token alerts are **not implemented**; the token page lists them as missing. They need the app to collect snapshots over time first.
* Wallet numbers are only as complete as the stored trade history (GMGN pages ~20 rows per request); results carry a `reliability` label.
* GMGN returns the top 100 holders only; Elysium has no GMGN data (public feeds only, no smart money, no wallet data).
* Cluster links are evidence-based hints, not proof of common ownership. A clean risk result means "no red flag found", never "safe".
* Backtests use observed trade prices (not candles) and only as much history as the app has collected.
* The AI layer was tested with a fake model; check the first real answers yourself. The Docker files were not built on the development machine.
* The watchlist is still global (bots, favourites and saved filters are per account); there is no job queue — the worker is a sequential stage loop.

---

## Configuration reference

Every setting is in [`.env.example`](.env.example) with comments. The important ones:

| Variable | Default | Meaning |
|---|---|---|
| `GMGN_CHAINS` | `sol,bsc,base,robinhood,elysium` | chains to scan |
| `EXCLUDE_STOCKS` | `true` | hide tokenized stocks / ETFs (identified by name) |
| `EXCLUDE_SYMBOLS` | *(empty)* | extra hides: `TICKER`, `chain:TICKER` or a contract address |
| `SMART_MONEY_CLUSTER_MIN_WALLETS` | `3` | wallets buying the same token = "strong" |
| `DISCOVERY_ALERT_SCORE` | `65` | heat that triggers an alert |
| `SIGNALS_ENABLED`, `SIGNAL_MIN_LEVEL`, `SIGNAL_MIN_INDEPENDENT`, `SIGNAL_COOLDOWN_HOURS` | `true`, `moderate`, `3`, `6` | stored consensus signals |
| `WALLET_INTEL_ENABLED`, `WALLET_SYNC_BUDGET`, `EARLY_ENTRY_WINDOW_HOURS` | `true`, `4`, `24` | wallet sync and early entries |
| `REGISTRATION_ENABLED` | `false` | open sign-up |
| `ANTHROPIC_API_KEY`, `AI_MODEL`, `AI_QUESTIONS_PER_DAY` | *(empty)*, `claude-sonnet-5-5`, `20` | AI layer |
| `API_AUTH_KEYS`, `BOT_ENCRYPTION_KEY` | *(empty)* | remote owner access, bot-token encryption key |
| `DATABASE_URL` | local SQLite file | use PostgreSQL for servers |
| `KEEP_RUNNING_IN_BACKGROUND` | `false` | desktop app keeps working after the window closes |

---

## Documentation map

| Topic | File |
|---|---|
| REST API | [`docs/api.md`](docs/api.md) |
| Database and migrations (0001 → 0016) | [`docs/database.md`](docs/database.md) |
| Data providers, health, failover and limits | [`docs/providers.md`](docs/providers.md) |
| Wallet intelligence | [`docs/wallet_intelligence.md`](docs/wallet_intelligence.md) |
| Consensus, clusters, lifecycle, risk checks | [`docs/intelligence_engine.md`](docs/intelligence_engine.md) |
| Signals and backtesting | [`docs/signals.md`](docs/signals.md) |
| Telegram platform and alert engine | [`docs/telegram_platform.md`](docs/telegram_platform.md) |
| Accounts, plans, Docker, PostgreSQL, going public | [`docs/deployment.md`](docs/deployment.md) |
| AI layer | [`docs/ai.md`](docs/ai.md) |
| Security review | [`docs/security.md`](docs/security.md) |
| Audit: what works, what does not | [`docs/audit.md`](docs/audit.md) |

*Legacy:* the original fomo.family leaderboard tracker still exists behind `FOMO_PIPELINE_ENABLED=true` (needs Playwright; not needed for token discovery).

## Development

```text
pip install -e ".[dev]"
ruff check .
pytest -q                          # 500 tests; PostgreSQL tests run when TEST_POSTGRES_URL is set (CI does)
python scripts/check_secrets.py
```

CI (GitHub Actions): lint + secret scan + tests, a PostgreSQL 16 job, and a non-blocking dependency audit.

## License

Copyright (C) 2026 0xAizam. Token Radar is free software: you can redistribute it and/or modify it under the terms of the **GNU General Public License v3.0**
(or, at your option, any later version). It is distributed in the hope that it will be useful, but **WITHOUT ANY WARRANTY**; see the [LICENSE](LICENSE) file.
Anyone who distributes a modified version must also publish its source under the same license. Third-party notices: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Disclaimer

For information only. Not financial advice. Memecoins are extremely risky and many are scams; flags, scores, signals and AI answers can be wrong.
You are responsible for your own decisions.

---

# 🇮🇷 راهنمای کامل فارسی

**Token Radar** هوش مصنوعیِ «اسمارت مانی» و کشف توکن است برای Solana، BNB Chain، Base، Robinhood Chain و Elysium: توکن‌هایی را که تازه ترند شده‌اند پیدا می‌کند،
کیف‌پول‌های واقعاً سودآور را دنبال می‌کند، وقتی چند کیف‌پول **مستقل** روی یک توکن هم‌نظرند خبر می‌دهد، توکن را از نظر پرچم‌های ریسک بررسی می‌کند، هر سیگنال را ذخیره می‌کند
و بعداً می‌سنجد سیگنال چقدر درست بوده. خروجی: **اپ دسکتاپ**، **داشبورد وب**، **REST API** و **ربات‌های تلگرام**.

برنامه فقط تحلیل می‌کند: **معامله نمی‌کند، به کیف‌پول وصل نمی‌شود، چیزی امضا نمی‌کند و هیچ کلید یا توکنی داخل پروژه نیست.** اصل پروژه: کیفیت داده و قابل‌اثبات بودن، مهم‌تر از تعداد قابلیت‌هاست؛
همهٔ اعداد داده واقعی‌اند، نبودِ داده به‌صورت «نامشخص» نشان داده می‌شود و هیچ‌چیز «امن» خوانده نمی‌شود.

## قابلیت‌ها

* **کشف توکن:** لیست Hot با امتیاز حرارت ۰ تا ۱۰۰ و دلیل هر امتیاز؛ فیلترهای پیشرفته (سن، مارکت‌کپ، نقدینگی، حجم، هولدر، تعداد خریدار هوشمند، سطح اجماع، ورود خالص، ریسک، چرخهٔ عمر)،
  Preset، فیلتر ذخیره‌شده، علاقه‌مندی‌ها و مقایسهٔ چند توکن.
* **اسمارت مانی:** خرید و فروش کیف‌پول‌های هوشمند و KOL، **تاریخچهٔ دائمی**، فید زنده و تایم‌لاین هر توکن (خریدار، فروشنده، ورود جدید، خروج، ورود خالص).
* **هوش کیف‌پول:** PnL گزارش‌شدهٔ GMGN کنار PnL **محاسبه‌شده از معاملات ذخیره‌شده** (FIFO، فروش جزئی، کارمزد)، Win Rate، افت سرمایه، زمان نگهداری، بهترین و بدترین توکن، نمودار و تاریخچهٔ کامل معاملات،
  سبک معاملاتی (sniper / scalper / swing / holder)، Accumulation و Distribution، تغییر رفتار، فعالیت غیرعادی و **رتبه‌بندی بر اساس عملکرد محاسبه‌شده** (هرگز بر اساس حجم). هر نتیجه برچسب اطمینان دارد.
* **ورود زودهنگام:** کیف‌پول‌هایی که قبل از رشد وارد شدند، فقط با قیمت‌های *بعد از* ورود سنجیده می‌شوند (بدون Look-ahead): قیمت ۱۵ دقیقه، ۱ ساعت، ۶ ساعت و ۲۴ ساعت، سقف و بدترین افت و امتیاز ورود زودهنگام.
* **اجماع و خوشه‌ها:** امتیاز اجماع ۰ تا ۱۰۰ قابل‌توضیح از کیف‌پول‌های مستقل و وزن‌دار. کیف‌پول‌های مرتبط (تأمین‌کنندهٔ مشترک، انتقال مستقیم، خرید هماهنگ تکراری) **یک رأی** حساب می‌شوند.
* **صفحهٔ توکن:** قیمت، مارکت‌کپ، FDV، نقدینگی، حجم، هولدرها، تعداد خرید و فروش، **۱۷ بررسی ریسک** (هرکدام Confirmed / Potential / Passed / Unknown با شواهد و منبع)، نقشهٔ حباب، اسمارت مانی،
  مرحلهٔ چرخهٔ عمر و تاریخچه‌اش، سیگنال‌ها و کیفیت داده.
* **چرخهٔ عمر:** تازه‌منتشرشده ← کشف زودهنگام ← انباشت ← مومنتوم ← توزیع ← نزولی ← غیرفعال / پرریسک؛ هر تغییر مرحله ذخیره می‌شود.
* **سیگنال و بک‌تست:** سیگنال با نقدینگی، مارکت‌کپ، امتیاز ریسک و کیف‌پول‌های همان لحظه ذخیره می‌شود و در ۱۵ دقیقه، ۱ ساعت، ۶ ساعت، ۲۴ ساعت و ۷ روز سنجیده می‌شود. دقت بر اساس سطح، امتیاز و شبکه، نرخ مثبت کاذب
  و **بک‌تست بدون Look-ahead** با baseline، حسابِ Survivorship Bias و هزینه‌ها.
* **پلتفرم تلگرام:** چند ربات (توکن رمزنگاری‌شده)، لیست مجاز هر ربات با سطح viewer / trader / admin و تاریخ انقضا، تنظیمات هشدار هر ربات، ۹ نوع هشدار با Cooldown، اولویت، جلوگیری از تکرار، Retry با backoff و تاریخچهٔ کامل ارسال.
* **چندکاربره:** حساب کاربری، هش رمز با scrypt، نشست و API Key، نقش‌ها، پنل ادمین با لاگ ممیزی، جداسازی داده‌ها، پلن Free و Premium با سقف مصرف و ثبت‌نام اختیاری.
* **لایهٔ AI (اختیاری):** توضیح یک توکن، یک کیف‌پول یا ۲۴ ساعت گذشته فقط از دادهٔ خود FOMO؛ هر عددی در پاسخ با داده چک می‌شود و اعداد بی‌پشتوانه هشدار می‌گیرند. بدون کلید خاموش است.
* **زیرساخت داده:** پایش سلامت Providerها، Retry با backoff نمایی، جایگزینی خودکار DexScreener با GeckoTerminal، سقف مشترک درخواست GMGN، کش و تاریخچهٔ دائمی.
* **حذف سهام و اسکم:** سهام توکنیزه (مثل «Anthropic - Backpack Securities» یا «NVIDIA • Robinhood Token») از نام شناسایی و از همهٔ لیست‌ها، سیگنال‌ها و هشدارها حذف می‌شود؛ هانی‌پات و اسکم با یک دروازهٔ امنیتی سخت حذف می‌شوند، نه فقط علامت بخورند.

> امتیازها فقط برای غربال‌گری‌اند، **توصیهٔ مالی یا سیگنال خرید نیستند.** «پرچم قرمزی پیدا نشد» یعنی همین، نه «امن».

## صفحه‌های داشبورد

🧭 Overview · 🔥 Hot Tokens · 🧠 Smart Money · 🔍 Inspector · 👛 Wallets · ⏱ Early Entries · 📡 Signals · 🕸 Clusters · 🔄 Lifecycle · ⚖ Compare · 💬 AI · ⚙ Settings · 🤖 Bots · 🛡 Admin · 🔔 Alerts · ⭐ Watchlist

## نصب روی ویندوز (ساده‌ترین راه)

1. **Python 3.12 یا جدیدتر** (تیک *Add python.exe to PATH*) و **Node.js LTS** را نصب کنید.
2. فایل **`run.bat`** را دابل‌کلیک کنید؛ بار اول محیط مجازی ساخته و `.env` از `.env.example` ایجاد می‌شود.
3. `.env` را با Notepad باز کنید و کلیدهایتان را بگذارید.
4. یک‌بار `run.bat shortcut` را بزنید تا آیکن **Token Radar** روی دسکتاپ ساخته شود.

با بستن پنجره سرویس‌های پس‌زمینه بسته می‌شوند؛ برای ادامهٔ هشدارهای تلگرام `KEEP_RUNNING_IN_BACKGROUND=true` بگذارید. لاگ‌ها در `logs/` هستند. نصب دستی و Docker در بخش انگلیسی بالا توضیح داده شده است
(Docker با PostgreSQL؛ `POSTGRES_PASSWORD` اجباری است؛ روی این سیستم Build نشده).

## کلیدهای خودتان (هیچ کلیدی داخل پروژه نیست)

| متغیر | کاربرد | از کجا |
|---|---|---|
| `GMGN_API_KEY` | ترند، اسمارت مانی، هولدرها، امنیت، کندل — داده اصلی | رایگان: <https://gmgn.ai/ai> |
| `TELEGRAM_ACCESS_CONTACT` | یوزرنیمی که به افراد خارج از لیست گفته می‌شود برای دسترسی به آن پیام بدهند (بدون `@`) | یوزرنیم خودتان |
| `TELEGRAM_BOT_TOKEN` | ربات اصلی تلگرام | [@BotFather](https://t.me/BotFather) ← `/newbot` |
| `TELEGRAM_ALLOWED_USERS` | چه کسانی از ربات اصلی استفاده کنند (**حتماً بگذارید**) | یوزرنیم خودتان بدون `@` |
| `ANTHROPIC_API_KEY` | لایهٔ AI (اختیاری) | <https://console.anthropic.com> |
| `BOT_ENCRYPTION_KEY` | کلید رمزنگاری توکن رباتهایی که از داشبورد اضافه می‌کنید (اختیاری؛ وگرنه `.runtime/bot_secret.key` ساخته می‌شود) | با Fernet |
| `API_AUTH_KEYS` | کلید مالک برای دسترسی از راه دور | خودتان انتخاب می‌کنید |

GeckoTerminal و DexScreener **کلید نمی‌خواهند**. نبودن هر کلید فقط همان قابلیت را غیرفعال می‌کند.

## ربات تلگرام

* **ربات اصلی:** با BotFather بسازید، `TELEGRAM_BOT_TOKEN` و `TELEGRAM_ALLOWED_USERS` را بگذارید، برنامه را اجرا و `/start` بزنید. دستورها: `/hot` `/smart` `/wallets` `/feed` `/alerts` `/status` `/check <قرارداد>`
  `/chart <قرارداد> [5m|15m|1h]` `/wallet <آدرس>` `/track` `/untrack` `/watch` `/unwatch` `/watchlist` `/signals` `/mute` `/unmute`؛ و برای ادمین‌ها `/adduser @نام` `/removeuser @نام` `/users`.
* **رباتهای بیشتر (داشبورد ← 🤖 Bots):** هر تعداد ربات اضافه کنید؛ توکن با تلگرام تأیید و **رمزنگاری‌شده** ذخیره می‌شود. هر ربات لیست مجاز خودش را دارد (viewer می‌خواند، trader واچ‌لیست و قانون هم می‌سازد،
  admin کاربران را مدیریت می‌کند؛ دسترسی می‌تواند منقضی شود)، تنظیمات هشدار مستقل (شبکه‌ها، نوع هشدار، حداقل امتیاز و نقدینگی و حجم، حداکثر ریسک، Pause) و قانون‌های هشدار.
* **هشدارها (۹ نوع):** سیگنال اجماع، ورود زودهنگام، خرید و فروش اسمارت مانی، خرید هم‌زمان چند کیف‌پول، Whale Accumulation و Distribution، فعالیت خوشهٔ کیف‌پول، تغییر چرخهٔ عمر. هر قانون اولویت و Cooldown دارد؛ هر تلاش ارسال
  ذخیره می‌شود (ارسال‌شده / ناموفق و Retry بعد از ۱ و ۵ و ۳۰ دقیقه و ۲ و ۱۲ ساعت / رها‌شده / سرکوب‌شده با Cooldown) و هشدار تحویل‌شده هرگز تکرار نمی‌شود. رباتها فقط در چت خصوصی کار می‌کنند.

## چندکاربره و استقرار

* اولین ادمین: `python scripts/manage.py create-user نام --role admin` (رمز تعاملی پرسیده می‌شود). ثبت‌نام عمومی تا وقتی `REGISTRATION_ENABLED=true` نباشد بسته است.
* نقش‌ها: مالک محلی / `admin` / `user` (فقط رباتها و فیلترهای خودش). پلن‌های `free` و `premium` با سقف‌های `MAX_BOTS_PER_USER` و `MAX_RULES_PER_BOT` و … .
* برای سرور از **PostgreSQL** استفاده کنید (`DATABASE_URL=postgresql+asyncpg://…`) و دیتابیس SQLite موجود را با `python scripts/copy_database.py` منتقل کنید (با راستی‌آزمایی؛ هرگز چیزی را بازنویسی نمی‌کند).
  CI مهاجرت‌ها و سرویس‌های اصلی را روی PostgreSQL 16 اجرا می‌کند. برای باز کردن برنامه به اینترنت: [`docs/deployment.md`](docs/deployment.md) (HTTPS لازم است).

## امنیت

* هیچ راز و کلیدی در مخزن یا تاریخچهٔ git نیست؛ `.env` و `.runtime/` در `.gitignore` هستند؛ اسکن راز در CI و بررسی نشت مقدار-محور قبل از هر push.
* رمزها با scrypt هش می‌شوند، بعد از ۵ تلاش اشتباه حساب قفل می‌شود، ورود و ثبت‌نام نرخ‌محدود است. توکن نشست، API Key و توکن ربات فقط یک‌بار نمایش داده می‌شوند و فقط هش یا متن رمزشده ذخیره می‌شود.
* هر مسیر API (جدید و قدیمی) از بیرون این سیستم احراز هویت می‌خواهد (تستی همهٔ مسیرها را می‌شمارد). توکن‌ها در لاگ‌ها پنهان‌اند. هر کاربر فقط داده‌های خودش را می‌بیند.
* اگر توکن ربات لو رفت: در BotFather دستور `/revoke` را بزنید و توکن جدید را در `.env` بگذارید. جزئیات: [`SECURITY.md`](SECURITY.md) و [`docs/security.md`](docs/security.md).

## محدودیت‌های صادقانه

وضعیت دقیق هر قابلیت در [`docs/audit.md`](docs/audit.md) است. مهم‌ترینِ آن‌ها:

* Providerها **تاریخچهٔ نقدینگی، حجم و تعداد هولدر** نمی‌دهند و زمان ساخت استخر هم نیست؛ بنابراین هشدارهای حذف نقدینگی، جهش حجم، رشد هولدر، افزایش ریسک و توکن جدید **پیاده نشده‌اند**
  (اپ باید مدتی خودش این مقادیر را ذخیره کند).
* اعداد هر کیف‌پول به اندازهٔ تاریخچهٔ معاملات ذخیره‌شده کامل‌اند؛ هر نتیجه برچسب `reliability` دارد. GMGN فقط ۱۰۰ هولدر اول را می‌دهد و Elysium در GMGN داده ندارد.
* ارتباط بین کیف‌پول‌ها «شواهد» است و مالکیت مشترک را اثبات نمی‌کند. بک‌تست از قیمت معاملاتِ مشاهده‌شده و فقط به اندازهٔ تاریخچه‌ای که اپ جمع کرده استفاده می‌کند.
* لایهٔ AI فقط با مدل جعلی تست شده؛ اولین پاسخ‌های واقعی را خودتان بررسی کنید. فایل‌های Docker روی سیستم توسعه Build نشده‌اند. واچ‌لیست قدیمی هنوز سراسری است و صف کار (Queue) وجود ندارد.

## تنظیمات مهم

| متغیر | پیش‌فرض | معنی |
|---|---|---|
| `GMGN_CHAINS` | `sol,bsc,base,robinhood,elysium` | شبکه‌های اسکن |
| `EXCLUDE_STOCKS` | `true` | پنهان کردن سهام توکنیزه (از روی نام) |
| `EXCLUDE_SYMBOLS` | خالی | مواردِ اضافه: `TICKER` یا `chain:TICKER` یا آدرس قرارداد |
| `SMART_MONEY_CLUSTER_MIN_WALLETS` | `3` | چند کیف‌پول روی یک توکن = قوی |
| `SIGNAL_MIN_LEVEL` / `SIGNAL_MIN_INDEPENDENT` | `moderate` / `3` | شرط ساخت سیگنال ذخیره‌شده |
| `REGISTRATION_ENABLED` | `false` | ثبت‌نام عمومی |
| `DATABASE_URL` | فایل SQLite محلی | برای سرور PostgreSQL |

فهرست کامل با توضیح در [`.env.example`](.env.example) است؛ نقشهٔ مستندات در بخش انگلیسی بالا.

## لایسنس و سلب مسئولیت

Copyright (C) 2026 0xAizam. نرم‌افزار آزاد تحت **GNU General Public License نسخهٔ ۳** (یا هر نسخهٔ بعدی) و **بدون هیچ ضمانتی**؛ متن کامل در [LICENSE](LICENSE). هر کس نسخهٔ تغییریافته را منتشر کند باید کد آن را هم
با همین لایسنس منتشر کند. فقط برای اطلاع‌رسانی است و توصیهٔ مالی نیست؛ میم‌کوین‌ها بسیار پرریسک‌اند و امتیازها، سیگنال‌ها و پاسخ‌های AI ممکن است اشتباه باشند. مسئولیت تصمیم‌ها با خودتان است.
