# Token Radar

**Find tokens that are starting to trend and see what smart money is buying** — across
Solana, BNB Chain, Base, Robinhood Chain and Elysium (Ethereum optional), in a desktop
app, a web dashboard and a Telegram bot.

Read-only analytics. It **never trades, never connects a wallet, never signs anything and
contains no secrets** — you bring your own free API keys (see [Setup](#setup)).

🇮🇷 [راهنمای کامل فارسی در پایین همین صفحه](#-راهنمای-کامل-فارسی)

---

## What you get

* **Hot Tokens** – one ranked list that merges every trending signal into a **heat score
  0–100** with the reasons behind it ("trending 5m #1", "4 smart + 1 KOL wallets bought
  $3.2k") and risk flags that lower it.
* **Smart Money** – which tokens GMGN-tagged smart wallets and KOLs are buying right now,
  rated *weak / medium / strong / very strong*, plus the live trade feed and the most active
  wallets.
* **Telegram bot** – pushes new smart-money clusters and hot tokens to you and answers
  `/hot`, `/smart`, `/wallets`, `/feed`, `/alerts`, `/watchlist`, `/status`.
* **Desktop app** – one double-click starts everything and opens the dashboard in its own window.
* **Tokenized stocks hidden** – "NVIDIA • Robinhood Token", "SpaceX - Backpack Securities",
  xStocks etc. are filtered out of every list and alert.

### Token inspector (search any contract, Bubblemap-style holder map)

Paste **any contract address** (dashboard tab **🔍 Inspector**, the search box + Enter, or
`/check <contract>` in Telegram) – it does not have to be in the lists. You get:

* a plain verdict: **DANGER / CAUTION / "no red flags found"** (never "safe"), with the reasons,
* the **holder count** and market data,
* the hard-stop security checks (honeypot, taxes, mint/freeze authority, rug ratio, …),
* a **bubble map** of the top 100 holders: bubble size = % of supply, colour = role (dev, bundler,
  sniper, insider, smart money, KOL, pool/LP) with an amber ring for wallets that **received** their
  tokens instead of buying them,
* for every holder **how it got the token**: *bought on the market* or *received from wallet X*,
  plus which wallet funded it with gas. Wallets sharing a funder or a token sender are linked into
  **clusters** (◆ markers) – a big linked cluster is the classic "one person, many wallets" scam sign,
* a transparent **holder-risk score 0–100**: every point is listed with its reason (linked cluster
  ≥ 10/20/30 % of supply, bundlers ≥ 10/20/40 %, received-by-transfer ≥ 20/40 %, top 10 ≥ 35/50 %,
  creator/dev ≥ 5/10 %, insiders, snipers, fresh wallets). ≥ 55 = danger, ≥ 15 = caution.

Add the token to your **watchlist** from the same page (or paste a contract in the Watchlist tab,
or `/watch <contract>` / `/unwatch <contract>` in Telegram). Limits: GMGN returns the top 100
holders only, so the map covers the biggest wallets; some tokens return no holder list at all and
are then marked "holder data unavailable". All GMGN requests share one rate limit across the app,
the bot and the worker (pausing automatically if GMGN asks for it).

### Charts (5m / 15m / 1h candles) and a plain trend read

* **Dashboard:** the Inspector shows a candlestick chart with volume and **5m / 15m / 1h** buttons
  (hover a candle for open/high/low/close).
* **Telegram:** `/chart <contract>` sends three chart images (5m, 15m, 1h) plus a summary of how the
  timeframes agree; `/chart <contract> 15m` sends one. The API serves `/token/chart` (JSON) and
  `/token/chart.png`.
* **Trend read:** direction of the recent candles, move since the window start, distance from the
  high, volume rising/fading, breakouts/breakdowns, candle streaks and rejection wicks. It only
  **describes the candles** – it is not a prediction or advice. New tokens have few candles, so their
  charts are short.

### Watchlist signals (dump-then-pump)

Every token on your watchlist is watched on the **5m, 15m, 1h and 4h** candles. When a candle falls
by at least **10 %** (open → close) and the **very next candle rises by at least 10 %**, you get a
`WATCH SIGNAL` alert on the dashboard and in Telegram, with the chart image of that timeframe. Each
pump candle alerts once (it says whether the candle is still forming or already closed). Thresholds and
timeframes are in `.env` (`WATCH_SIGNAL_DUMP_PCT`, `WATCH_SIGNAL_PUMP_PCT`, `WATCH_SIGNAL_TIMEFRAMES`);
`/signals` in Telegram shows the rule and the latest signals, the Watchlist tab shows them too.
GMGN limits requests, so big watchlists are checked round-robin (`WATCH_SIGNAL_BUDGET`; 5m is checked
about every minute, 4h about every 30 minutes). Tokens on networks GMGN has no candles for (Elysium) are skipped.
A pattern is a description of what just happened, not a prediction.

### Signals used

| Signal | Source | Key |
|---|---|---|
| Trending 5m / 1h, hot searches, new launches, near-graduation | GMGN (`gmgn-cli`) | `GMGN_API_KEY` |
| Smart-money and KOL buys/sells | GMGN `track smartmoney` / `track kol` | `GMGN_API_KEY` |
| Trending pools | GeckoTerminal (public) | none |
| Boosted tokens (paid promotion – weak signal, flagged) | DexScreener (public) | none |

Elysium is not on GMGN, so it is covered by the keyless public feeds only (no smart-money
data there, so its heat scores are naturally lower).

### Heat score and risk flags

Points come from trending rank, hot searches, near-graduation, public-feed trending, smart
wallets bought (clusters count most), and momentum. Several independent signals agreeing earns a
bonus. Points are removed for: honeypot (caps the score), high rug ratio, wash trading,
bundlers ≥ 50 %, top-10 holders ≥ 50 %, liquidity below `DISCOVERY_MIN_LIQUIDITY_USD`,
smart money exiting, and paid promotion.

Smart-money strength ladder: **weak** (one KOL / single wallet) → **medium** (2–3 smart wallets,
or one full position open) → **strong** (≥ `SMART_MONEY_CLUSTER_MIN_WALLETS` smart wallets) →
**very strong** (a cluster plus a KOL plus a full open and no exits).

### Safety filter (honeypots and scams are removed, not just flagged)

Before anything is shown or alerted, every token passes a hard gate based on GMGN's own scoring
card. A token is **dropped** if it has any of: honeypot / cannot-sell, blacklist function, buy or
sell tax > 10 %, rug ratio > 30 %, wash trading, SOL mint or freeze authority still active,
top-10 holders > 50 %, bundlers > 50 %, more than 30 snipers, or liquidity below
`DISCOVERY_MIN_LIQUIDITY_USD`. Tokens that only came from public feeds or smart-money trades are
checked with `gmgn-cli token security` (cached) and stay hidden until verified. **Alerts and Telegram
messages are only sent for tokens whose security was actually checked.** Blocked tokens are also
removed from the smart-money lists. Tune it with the `SAFETY_*` variables in `.env`.

Elysium tokens GMGN does not return security data for are shown with an `unverified security` flag
and never trigger alerts.

> The score is a **screening aid, not financial advice or a buy signal.** Always check the
> contract, liquidity and holders yourself. A filter reduces scams, it cannot catch every rug.

---

## Setup

### Windows (easiest)

1. Install **Python 3.12+** from <https://www.python.org/downloads/> (tick *Add python.exe to PATH*).
2. Install **Node.js LTS** from <https://nodejs.org> (needed for the GMGN data source).
3. Double-click **`run.bat`**. The first run creates a virtual environment, installs everything
   and creates `.env` from `.env.example`. No browser download is needed.
4. Open `.env` in Notepad and fill in your keys (next section).
5. Run `run.bat shortcut` once to get a **Token Radar** icon on the Desktop / Start Menu.
   From then on, just open that icon.

Closing the window stops the background services. Set `KEEP_RUNNING_IN_BACKGROUND=true` to
keep them (and Telegram alerts) running. Logs are written to `logs/`.

### Manual (any OS)

```text
git clone https://github.com/0xAizam/FOMO.git
cd FOMO
python -m venv .venv
.venv\Scripts\activate            # Linux/macOS: source .venv/bin/activate
pip install -e ".[dev]"
npm install -g gmgn-cli
cp .env.example .env               # Windows: copy .env.example .env
python scripts/run_worker.py       # terminal 1: collects data, sends alerts
uvicorn app.api.main:app           # terminal 2: dashboard at http://127.0.0.1:8000/ui
```

### Docker

```text
cp .env.example .env     # fill in your keys
docker compose up --build
```

The dashboard is published on `127.0.0.1:8000` only. (Docker files are provided but are not
part of the tested Windows flow.)

---

## Your own keys (nothing is shipped)

Put them in your local **`.env`** (git-ignored). Missing keys only disable their own feature.

| Variable | What it enables | Where to get it |
|---|---|---|
| `GMGN_API_KEY` | trending, hot searches, **smart money** — the core data | free: <https://gmgn.ai/ai> |
| `TELEGRAM_BOT_TOKEN` | the Telegram bot | message [@BotFather](https://t.me/BotFather), send `/newbot` |
| `TELEGRAM_ALLOWED_USERS` | who may use the bot (your Telegram username, no `@`) | your own username |
| `TELEGRAM_CHAT_ID` | optional alternative to the line above | message [@userinfobot](https://t.me/userinfobot) |
| `COINGECKO_API_KEY` | token prices in the legacy rankings | free demo plan: <https://www.coingecko.com/en/api> |
| `ETHERSCAN_API_KEY`, `SOLSCAN_API_KEY`, `CRYPTOAPIS_API_KEY` | legacy on-chain wallet scans only | provider dashboards |

GeckoTerminal and DexScreener need **no** key.

### Telegram bot in 4 steps

1. Create the bot with @BotFather and copy the token into `TELEGRAM_BOT_TOKEN=`.
2. Set `TELEGRAM_ALLOWED_USERS=yourusername` (**always set this** — otherwise anyone who finds
   the bot could register and read your feed).
3. Start the app (or the worker).
4. Open your bot in Telegram and send `/start`. You are registered and alerts start arriving.

**Managing access from Telegram.** The usernames in `TELEGRAM_ALLOWED_USERS` are *admins*. Admins
can let other people in without touching `.env`:

| Command (admins only) | What it does |
|---|---|
| `/adduser @username` | allow that person (a numeric Telegram id also works); they then send `/start` to the bot |
| `/removeuser @username` | revoke access immediately and stop their alerts |
| `/users` | list admins and added users, and who has already pressed `/start` |

Added users are stored in the local database (survive restarts). They can read data and receive
alerts, but cannot manage users. Registration only works in **private chats**, never in groups.

---

## Configuration reference

All settings live in [`.env.example`](.env.example) with comments. The important ones:

| Variable | Default | Meaning |
|---|---|---|
| `GMGN_CHAINS` | `sol,bsc,base,robinhood,elysium` | chains to scan (`eth`, `arc`, `stable` also possible) |
| `EXCLUDE_STOCKS` | `true` | hide tokenized stocks / ETFs |
| `EXCLUDE_SYMBOLS` | *(empty)* | extra tickers to hide, e.g. `TSLA,AAPL` |
| `SMART_MONEY_CLUSTER_MIN_WALLETS` | `3` | wallets buying the same token = "strong" cluster |
| `SMART_MONEY_MIN_TRADE_USD` | `50` | ignore smaller trades |
| `DISCOVERY_ALERT_SCORE` | `65` | heat that triggers an alert |
| `DISCOVERY_MIN_LIQUIDITY_USD` | `5000` | below this a token is penalised |
| `PUBLIC_FEEDS_ENABLED` | `true` | GeckoTerminal + DexScreener cross-check |
| `KEEP_RUNNING_IN_BACKGROUND` | `false` | desktop app keeps working after the window closes |
| `FOMO_PIPELINE_ENABLED` | `false` | legacy FOMO leaderboard tracker (see below) |

## Dashboard and API

* **REST API v1** (`/api/v1`): one response envelope, pagination, validation, API-key authentication and stable
  error codes. Reference: [`docs/api.md`](docs/api.md) and `/docs`. The older routes keep working unchanged.
* **Database:** Alembic migrations run automatically at startup (with an automatic backup of a SQLite file first);
  smart-money history is now kept forever. See [`docs/database.md`](docs/database.md).
* **Data sources and their limits:** [`docs/providers.md`](docs/providers.md).
* **Security:** without `API_AUTH_KEYS` the v1 API answers only requests from this machine.


Open `http://127.0.0.1:8000/ui`. Sortable columns, chain filter, search, "hide risky", a
detail drawer with reasons and flags, ★ watchlist, auto-refresh every 15 s.

Main endpoints: `/discovery/hot`, `/discovery/status`, `/smart-money/tokens`,
`/smart-money/feed`, `/smart-money/wallets`, `/alerts`, `/watchlist`, `/telegram/status`,
`/health`. Interactive docs at `/docs`.

## How it works

```text
gmgn-cli (trending, hot, trenches, smart money, KOL) ─┐
GeckoTerminal trending pools ─────────────────────────┼─► worker ─► SQLite/PostgreSQL ─► API ─► web UI
DexScreener boosts ───────────────────────────────────┘     │                                  └► desktop window
                                                             └─► scoring + stock filter ─► alerts ─► Telegram
```

`scripts/run_worker.py` collects, scores, stores and alerts (a lock allows only one worker).
`app/api/main.py` serves the dashboard. `scripts/app.py` starts both and opens the window.

## Round 2 (extended specification)

Wallet behaviour and ranking, token page with 17 risk checks, lifecycle history, richer signals, discovery presets and saved filters, per-bot settings, a 9-kind alert engine
with cooldown / priority / retries, plans and usage limits, provider health with failover, a grounded AI layer (needs `ANTHROPIC_API_KEY`) and six new dashboard pages. The honest
status of every item - including what is still missing because no provider gives the data - is in [`docs/audit.md`](docs/audit.md).

## Accounts, tenants, admin and PostgreSQL (phase 5)

Accounts with roles and hashed sessions / API keys, per-account bot isolation, an admin panel with audit log, a SQLite -> PostgreSQL copy tool and a PostgreSQL CI job - see `docs/deployment.md`.

## Telegram platform (phase 4)

Add more bots from the dashboard (tokens stored encrypted, never in the repo), per-bot whitelist with viewer/trader/admin levels and expiry, and alert rules - see `docs/telegram_platform.md`.

## Signal Intelligence (phase 3)

Stored consensus signals, outcome tracking, live accuracy and a no-look-ahead backtest with baseline and survivorship accounting - see `docs/signals.md`.

## Intelligence Engine (phase 2)

Consensus, wallet clusters, token lifecycle and a four-group risk engine - see `docs/intelligence_engine.md`.

## Wallet Intelligence (phase 1)

A **👛 Wallets** tab, an **⏱ Early Entries** tab, a smart-money timeline in the Inspector and `/wallet <address> [chain]`,
`/track`, `/untrack` in Telegram. Per wallet: provider-reported PnL (1d/7d/30d/all, win rate, holding time) next to PnL
**computed from stored trades** (FIFO lots, partial sells, fees) for 24h / 7d / 30d / 90d / all: realized and unrealized PnL,
gross profit/loss, win rate, max drawdown, average hold, best/worst token, per-token entry/exit prices, a PnL curve and the
full trade history. Every result carries a `reliability` (complete / partial / insufficient) and plain-language warnings:
sells without a recorded purchase are excluded, history gaps are shown, and **no wallet is called profitable from trading
volume**. Early Entry detection judges a wallet's first buy of a young token only with prices after the entry
(no look-ahead). Methodology and limits: [`docs/wallet_intelligence.md`](docs/wallet_intelligence.md).

## Roadmap

All planned phases (1a, 1-6) are done. Ideas for later: webhook deployment for very many bots, request rate limiting in the app,
per-account wallet/watchlist ownership (today only bots are tenant-owned), dependency upgrades per `docs/security.md`.
Each phase shipped with tests and docs; nothing healthy was removed.

### Documentation map

| Topic | File |
|---|---|
| REST API | [`docs/api.md`](docs/api.md) |
| Database and migrations | [`docs/database.md`](docs/database.md) |
| Data providers and their limits | [`docs/providers.md`](docs/providers.md) |
| Wallet intelligence | [`docs/wallet_intelligence.md`](docs/wallet_intelligence.md) |
| Consensus, clusters, lifecycle, risk engine | [`docs/intelligence_engine.md`](docs/intelligence_engine.md) |
| Signals and backtesting | [`docs/signals.md`](docs/signals.md) |
| Telegram platform | [`docs/telegram_platform.md`](docs/telegram_platform.md) |
| Accounts, deployment, PostgreSQL | [`docs/deployment.md`](docs/deployment.md) |
| Security review | [`docs/security.md`](docs/security.md) |
| AI layer | [`docs/ai.md`](docs/ai.md) |
| Audit of what works and what does not | [`docs/audit.md`](docs/audit.md) |

## Legacy: FOMO whale tracker (off by default)

The original leaderboard/whale-score pipeline for fomo.family still exists behind
`FOMO_PIPELINE_ENABLED=true` and the optional `fomo-site` profile reader. They need Playwright:
`pip install -e ".[legacy]" && playwright install chromium`. See `docs/` for details.
They are not needed for token discovery.

## Security

* No secrets in the repo or its history; `.env` is git-ignored; `.env.example` has every value empty.
* `python scripts/check_secrets.py` blocks accidental commits of tokens/keys (also runs in CI).
* The API listens on `127.0.0.1`. Every `/api/v1` and legacy route needs a local request, an owner key or an account login; requests that
  came through a reverse proxy always need a login. Exposing it: follow [`docs/deployment.md`](docs/deployment.md) (HTTPS in front).
* Bot tokens added in the dashboard are stored encrypted; secrets are masked in logs.
* The bot answers only allow-listed users (levels and expiry per bot).
* Full review, tests and open items: [`docs/security.md`](docs/security.md).

Details and what to do if a token leaks: [`SECURITY.md`](SECURITY.md).

## Development

```text
pip install -e ".[dev]"
ruff check .
pytest -q
python scripts/check_secrets.py
```

## License

Copyright (C) 2026 0xAizam. Token Radar is free software: you can redistribute it and/or modify it
under the terms of the **GNU General Public License v3.0** (or, at your option, any later version).
It is distributed in the hope that it will be useful, but **WITHOUT ANY WARRANTY**; see the
[LICENSE](LICENSE) file. Anyone who distributes a modified version must also publish its source
under the same license. Third-party notices: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Disclaimer

For information only. Not financial advice. Memecoins are extremely risky and many are scams;
flags and scores can be wrong. You are responsible for your own decisions.

---

# 🇮🇷 راهنمای کامل فارسی

**Token Radar** توکن‌هایی را که تازه شروع به ترند شدن کرده‌اند پیدا می‌کند و نشان می‌دهد
«اسمارت مانی» (کیف‌پول‌های هوشمند و KOL ها) چه توکن‌هایی می‌خرند؛ روی Solana، BNB Chain، Base،
Robinhood Chain و Elysium. خروجی در یک **اپ دسکتاپ**، یک **داشبورد وب** و یک **ربات تلگرام** است.

برنامه فقط تحلیل می‌کند: **معامله نمی‌کند، به کیف‌پول وصل نمی‌شود، چیزی امضا نمی‌کند و هیچ
کلید یا توکنی داخل پروژه نیست.** هر کاربر کلیدهای رایگان خودش را در فایل `.env` خودش می‌گذارد.

## قابلیت‌ها

* **Hot Tokens**: یک لیست رتبه‌بندی‌شده با امتیاز «حرارت» از ۰ تا ۱۰۰ که چند سیگنال مستقل را
  ترکیب می‌کند، همراه با دلیل امتیاز و پرچم‌های ریسک (honeypot، rug، wash trading، bundler، نقدینگی کم…).
* **Smart Money**: توکن‌هایی که کیف‌پول‌های هوشمند الان می‌خرند، با سطح سیگنال (ضعیف تا خیلی قوی)،
  فید زندهٔ معاملات و فعال‌ترین کیف‌پول‌ها.
* **ربات تلگرام**: خوشه‌های جدید خرید اسمارت مانی و توکن‌های داغ را برایتان می‌فرستد و به
  دستورهای `/hot` و `/smart` و `/wallets` و `/feed` و `/alerts` و `/watchlist` و `/status` جواب می‌دهد.
* **اپ دسکتاپ**: با یک دابل‌کلیک همه‌چیز اجرا می‌شود و داشبورد در پنجرهٔ خودش باز می‌شود.
* **حذف سهام**: توکن‌های سهام (مثل «NVIDIA • Robinhood Token») از همهٔ لیست‌ها حذف می‌شوند.

> امتیاز فقط برای غربال‌گری است، **توصیهٔ مالی یا سیگنال خرید نیست.** قبل از هر کاری خودتان
> قرارداد، نقدینگی و هولدرها را بررسی کنید.

## جستجوی قرارداد (Inspector) و نقشهٔ حباب هولدرها

هر **آدرس قرارداد** را (تب **🔍 Inspector**، یا کادر جستجو + Enter، یا `/check <قرارداد>` در تلگرام) بچسبانید؛
لازم نیست توکن در لیست‌ها باشد. نتیجه:

* حکم ساده: **خطر / احتیاط / «پرچم قرمزی پیدا نشد»** (هرگز «امن» نمی‌گوید) همراه با دلیل‌ها،
* **تعداد هولدرها** و دادهٔ بازار،
* بررسی‌های امنیتی سخت (هانی‌پات، مالیات، mint/freeze، rug و …)،
* **نقشهٔ حباب** ۱۰۰ هولدر اول: اندازهٔ حباب = درصد از عرضه، رنگ = نقش (دولوپر، bundler، اسنایپر، اینسایدر،
  smart money، KOL، استخر) و حلقهٔ نارنجی برای کیف‌پول‌هایی که توکن را **دریافت کرده‌اند** و نخریده‌اند،
* برای هر هولدر مشخص است **چطور توکن را به دست آورده**: *خرید از بازار* یا *دریافت از ولت X* و اینکه چه
  ولتی به او کارمزد (gas) داده. ولت‌هایی که فرستندهٔ توکن یا تأمین‌کنندهٔ یکسان دارند در یک **خوشه** به هم وصل
  می‌شوند (نشانگر ◆) — خوشهٔ بزرگ یعنی «یک نفر با چند ولت» که نشانهٔ کلاسیک اسکم است،
* **امتیاز ریسک هولدرها از ۰ تا ۱۰۰** با دلیل هر امتیاز. ۵۵ به بالا = خطر، ۱۵ به بالا = احتیاط.

از همان صفحه می‌توانید توکن را به **واچ‌لیست** اضافه کنید (یا در تب Watchlist قرارداد را بچسبانید، یا در تلگرام
`/watch <قرارداد>` و `/unwatch <قرارداد>`). محدودیت: GMGN فقط ۱۰۰ هولدر اول را می‌دهد و بعضی توکن‌ها اصلاً لیست
هولدر ندارند (پیام «holder data unavailable»). همهٔ درخواست‌های GMGN بین اپ، ربات و worker یک سقف مشترک دارند
و اگر GMGN بخواهد، خودکار مکث می‌کنند.

## چارت کندلی (۵ دقیقه، ۱۵ دقیقه، ۱ ساعت) و تحلیل روند

* **داشبورد:** در Inspector چارت کندلی با حجم و دکمه‌های **5m / 15m / 1h** هست (روی هر کندل نگه دارید تا
  قیمت باز/بالا/پایین/بسته را ببینید).
* **تلگرام:** `/chart <قرارداد>` سه تصویر چارت (۵م، ۱۵م، ۱ساعته) و خلاصهٔ هم‌سویی بازه‌ها را می‌فرستد؛
  `/chart <قرارداد> 15m` فقط یک بازه.
* **تحلیل روند:** جهت کندل‌های اخیر، تغییر از ابتدای بازه، فاصله تا سقف، افزایش/کاهش حجم، شکست سقف یا کف،
  رشتهٔ کندل‌های هم‌رنگ و سایهٔ بلند بالایی. فقط **آنچه روی کندل‌ها دیده می‌شود را توصیف می‌کند**؛ پیش‌بینی یا
  توصیهٔ مالی نیست. توکن‌های تازه کندل کمی دارند و چارتشان کوتاه است.

## سیگنال واچ‌لیست (دامپ و سپس پامپ)

هر توکنِ واچ‌لیست روی کندل‌های **۵ دقیقه، ۱۵ دقیقه، ۱ ساعت و ۴ ساعت** بررسی می‌شود. وقتی یک کندل
حداقل **۱۰٪** نزول کند (باز → بسته) و **کندل بعدی بلافاصله حداقل ۱۰٪ پامپ کند**، یک هشدار `WATCH SIGNAL`
در داشبورد و تلگرام می‌آید، همراه با تصویر چارت همان بازه. برای هر کندل پامپ فقط یک‌بار هشدار می‌دهد
(و می‌گوید کندل هنوز در حال تشکیل است یا بسته شده). آستانه‌ها و بازه‌ها در `.env` هستند
(`WATCH_SIGNAL_DUMP_PCT` و `WATCH_SIGNAL_PUMP_PCT` و `WATCH_SIGNAL_TIMEFRAMES`). دستور `/signals` در تلگرام
قانون و آخرین سیگنال‌ها را نشان می‌دهد و تب Watchlist هم آن‌ها را نمایش می‌دهد. چون GMGN سقف درخواست دارد،
واچ‌لیست‌های بزرگ نوبتی بررسی می‌شوند. توکن‌های شبکه‌هایی که GMGN کندل ندارد (Elysium) رد می‌شوند.
این الگو فقط توصیف چیزی است که همین الان رخ داده و پیش‌بینی نیست.

## نصب روی ویندوز (ساده‌ترین راه)

1. **Python 3.12 یا جدیدتر** را از <https://www.python.org/downloads/> نصب کنید (تیک *Add python.exe to PATH* را بزنید).
2. **Node.js نسخهٔ LTS** را از <https://nodejs.org> نصب کنید (برای منبع داده‌ی GMGN لازم است).
3. فایل **`run.bat`** را دابل‌کلیک کنید. بار اول محیط مجازی ساخته می‌شود، پیش‌نیازها نصب می‌شوند و
   فایل `.env` از روی `.env.example` ساخته می‌شود. دانلود مرورگر لازم نیست.
4. فایل `.env` را با Notepad باز کنید و کلیدهایتان را بگذارید (بخش بعد).
5. یک‌بار دستور `run.bat shortcut` را بزنید تا آیکن **Token Radar** روی دسکتاپ و Start Menu ساخته شود.
   از این به بعد فقط همان آیکن را باز کنید.

با بستن پنجره، سرویس‌های پس‌زمینه هم بسته می‌شوند. اگر می‌خواهید alert های تلگرام بعد از بستن
پنجره هم ادامه داشته باشند، `KEEP_RUNNING_IN_BACKGROUND=true` بگذارید. لاگ‌ها در پوشهٔ `logs/` هستند.

## کلیدهای خودتان (هیچ کلیدی داخل پروژه نیست)

| متغیر | کاربرد | از کجا بگیرم |
|---|---|---|
| `GMGN_API_KEY` | ترند، جستجوهای داغ و **اسمارت مانی** (داده اصلی) | رایگان: <https://gmgn.ai/ai> |
| `TELEGRAM_BOT_TOKEN` | ربات تلگرام | به [@BotFather](https://t.me/BotFather) پیام بدهید و `/newbot` بزنید |
| `TELEGRAM_ALLOWED_USERS` | چه کسانی اجازهٔ استفاده از ربات را دارند (یوزرنیم خودتان بدون `@`) | یوزرنیم تلگرام شما |
| `TELEGRAM_CHAT_ID` | جایگزین اختیاری خط بالا | به [@userinfobot](https://t.me/userinfobot) پیام بدهید |
| `COINGECKO_API_KEY` | قیمت توکن‌ها در بخش قدیمی | رایگان: <https://www.coingecko.com/en/api> |
| `ETHERSCAN_API_KEY` و `SOLSCAN_API_KEY` و `CRYPTOAPIS_API_KEY` | فقط اسکن on-chain قدیمی | داشبورد هر سرویس |

GeckoTerminal و DexScreener **کلید نمی‌خواهند**. نبودن هر کلید فقط همان قابلیت را غیرفعال می‌کند.

## ربات تلگرام در ۴ قدم

1. با @BotFather ربات بسازید و توکن را در `TELEGRAM_BOT_TOKEN=` بگذارید.
2. حتماً `TELEGRAM_ALLOWED_USERS=یوزرنیم_شما` را بگذارید (وگرنه هر کسی ربات را پیدا کند می‌تواند ثبت‌نام کند و فید شما را ببیند).
3. برنامه را اجرا کنید.
4. در تلگرام به رباتتان `/start` بفرستید؛ ثبت می‌شوید و alert ها می‌رسند.

**مدیریت دسترسی از داخل تلگرام:** یوزرنیم‌هایی که در `TELEGRAM_ALLOWED_USERS` هستند «ادمین» هستند و
می‌توانند بدون دست زدن به `.env` افراد دیگر را اضافه یا حذف کنند:

| دستور (فقط ادمین) | کار |
|---|---|
| `/adduser @username` | آن فرد را مجاز می‌کند (آیدی عددی تلگرام هم قبول است)؛ بعد او باید به ربات `/start` بفرستد |
| `/removeuser @username` | دسترسی را فوراً قطع می‌کند و دیگر alert نمی‌گیرد |
| `/users` | فهرست ادمین‌ها و کاربران اضافه‌شده و اینکه چه کسانی `/start` زده‌اند |

کاربران اضافه‌شده در دیتابیس محلی ذخیره می‌شوند (بعد از ری‌استارت هم می‌مانند). آن‌ها فقط داده را می‌بینند و
alert می‌گیرند و نمی‌توانند کاربر اضافه یا حذف کنند. ثبت‌نام فقط در **چت خصوصی** ممکن است، نه در گروه.

## تنظیمات مهم

| متغیر | پیش‌فرض | معنی |
|---|---|---|
| `GMGN_CHAINS` | `sol,bsc,base,robinhood,elysium` | شبکه‌هایی که اسکن می‌شوند |
| `EXCLUDE_STOCKS` | `true` | پنهان کردن توکن‌های سهام |
| `EXCLUDE_SYMBOLS` | خالی | نمادهای اضافه برای پنهان کردن، مثل `TSLA,AAPL` |
| `SMART_MONEY_CLUSTER_MIN_WALLETS` | `3` | چند کیف‌پول روی یک توکن = سیگنال قوی |
| `DISCOVERY_ALERT_SCORE` | `65` | حرارتی که alert می‌سازد |

فهرست کامل با توضیح در فایل [`.env.example`](.env.example) است.

## امنیت

* هیچ راز و کلیدی در مخزن یا تاریخچهٔ git نیست؛ `.env` در `.gitignore` است.
* دستور `python scripts/check_secrets.py` قبل از push جلوی ثبت تصادفی توکن‌ها را می‌گیرد (در CI هم اجرا می‌شود).
* API فقط روی `127.0.0.1` گوش می‌دهد. هر درخواست از بیرون (یا از پشت reverse proxy) به ورود (login) یا کلید نیاز دارد؛ برای باز کردن آن به اینترنت حتماً [`docs/deployment.md`](docs/deployment.md) را بخوانید (HTTPS لازم است).
* توکن رباتهایی که از داشبورد اضافه می‌کنید رمزنگاری‌شده ذخیره می‌شود و در لاگ‌ها پنهان است. بررسی کامل امنیت: [`docs/security.md`](docs/security.md)
* اگر توکن ربات لو رفت: در BotFather دستور `/revoke` را بزنید و توکن جدید را در `.env` بگذارید.

جزئیات بیشتر: [`SECURITY.md`](SECURITY.md)

## API نسخه‌بندی‌شده، دیتابیس و Migration

* **API نسخهٔ ۱** (`/api/v1`): ساختار پاسخ یکسان، صفحه‌بندی، اعتبارسنجی، احراز هویت با کلید و کدهای خطای ثابت.
  مرجع: [`docs/api.md`](docs/api.md). مسیرهای قدیمی بدون تغییر کار می‌کنند. بدون `API_AUTH_KEYS` فقط همین سیستم
  می‌تواند API نسخهٔ ۱ را صدا بزند.
* **دیتابیس:** Migration های Alembic هنگام شروع خودکار اجرا می‌شوند (قبلش از فایل SQLite خودکار نسخهٔ پشتیبان در
  پوشهٔ `backups/` گرفته می‌شود) و تاریخچهٔ smart money حالا **برای همیشه** ذخیره می‌شود. جزئیات: [`docs/database.md`](docs/database.md).
* **محدودیت‌های منابع داده:** [`docs/providers.md`](docs/providers.md).

## لایسنس

Copyright (C) 2026 0xAizam. Token Radar نرم‌افزار آزاد است: می‌توانید آن را تحت شرایط **GNU General Public License
نسخهٔ ۳** (یا به انتخاب خودتان هر نسخهٔ بعدی) بازتوزیع یا تغییر دهید. این برنامه به امید مفید بودن و **بدون هیچ
ضمانتی** منتشر شده است؛ متن کامل در فایل [LICENSE](LICENSE) است. هر کس نسخهٔ تغییریافته را منتشر کند باید
کد آن را هم با همین لایسنس منتشر کند. اطلاعیه‌های اشخاص ثالث: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## سلب مسئولیت

فقط برای اطلاع‌رسانی است و توصیهٔ مالی نیست. میم‌کوین‌ها بسیار پرریسک هستند و بسیاری از آن‌ها
کلاهبرداری‌اند؛ امتیازها و پرچم‌ها ممکن است اشتباه باشند. مسئولیت تصمیم‌ها با خودتان است.
