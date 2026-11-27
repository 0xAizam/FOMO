# Security

## This repository contains no secrets

Every key, token and password is read from **your own local `.env` file**, which is
git-ignored. `.env.example` lists every setting with an empty value. Nothing in the code
or the git history contains a credential, and `scripts/check_secrets.py` (run in CI and
recommended before every push) fails if one slips in.

## What you must keep private

| Secret | Where it lives | If it leaks |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | your `.env` | in Telegram, open @BotFather and send `/revoke`, then put the new token in `.env` |
| `GMGN_API_KEY` | your `.env` (or `~/.config/gmgn/.env`) | regenerate it at https://gmgn.ai/ai |
| `ETHERSCAN_API_KEY`, `SOLSCAN_API_KEY`, `COINGECKO_API_KEY`, `CRYPTOAPIS_API_KEY` | your `.env` | regenerate on the provider's dashboard |
| `FOMO_SITE_GOOGLE_PASSWORD` (legacy feature, off by default) | your `.env` | change your Google password; prefer leaving this feature off |

Never paste a token into an issue, a pull request, a screenshot or a chat.

## What the app does and does not do

* It is **read-only analytics**: no trading, no wallet connection, no private keys, no
  transaction signing.
* The web dashboard and API listen on `127.0.0.1` only. Do not expose port 8000 to the
  internet; the API has no login.
* The Telegram bot answers **only** the usernames in `TELEGRAM_ALLOWED_USERS` (or the
  `TELEGRAM_CHAT_ID` owner). Without either setting, anyone who finds the bot could
  register and read your feed, so always set one.
* Tokens flagged by the scanner are screening hints, not safe or recommended buys.

## Before you push your own fork

```text
python scripts/check_secrets.py
```

Also make sure `git status` does not show `.env`, `*.db`, `logs/` or `profile_final.json`.

## Reporting a vulnerability

Open a private security advisory on GitHub (Security → Advisories → Report a vulnerability)
instead of a public issue.
