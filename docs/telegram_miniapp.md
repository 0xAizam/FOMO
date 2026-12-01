# The dashboard inside Telegram (Mini App)

The same dashboard (Hot tokens, Smart money, Picks, Good traders, Wallets, Signals, Clusters, Lifecycle, Inspector, Compare, AI, Alerts, Watchlist ...)
opens inside the Telegram app from the bot's **Dashboard** menu button or the `/app` command.

## What you need
Telegram only opens **https** pages that are reachable from the internet. The app runs on your computer, so it needs a public address:

1. Install a tunnel, for example **Cloudflare Tunnel** (`cloudflared`). A quick test: `cloudflared tunnel --url http://127.0.0.1:8000` prints an
   `https://<random>.trycloudflare.com` address (it changes every run). For a permanent address create a named tunnel with your own domain.
2. Put that address in your local `.env` (never on GitHub): `TELEGRAM_WEBAPP_URL=https://<your-address>`
3. Restart the app. The bot sets its menu button to "Dashboard"; `/app` sends an "Open dashboard" button.

## How it stays safe
* The page itself carries no data. Every data request needs a token, and requests that come through a tunnel are never treated as "local".
* The Mini App signs in with the data Telegram signs for the page (`initData`). The server checks the signature with the bot token, rejects data older
  than 24 hours, and then checks that the person is on the access list (the owner chat, `TELEGRAM_ALLOWED_USERS`, users added with the admin buttons).
  Anyone else is refused with "you are not on the access list". An empty access list refuses everyone.
* A signed-in person gets a plain **user** account (`tg<their id>`), a random password nobody knows and a 1-day session. Telegram sign-in never gives
  administrator rights: Admin and Monitoring stay on your computer.
* Only the main bot offers it. Bots created in the Bots tab do not.
* The bot token, API keys and the encryption key never leave your computer and are not sent to the page.

## Limits
* The tunnel and your computer must be running for the dashboard to open. If your computer sleeps, the dashboard in Telegram is unavailable too.
* Anyone who learns the tunnel address can load the (empty) page, but cannot read data without being on the access list.
* Charts and tables are wide: swipe sideways inside a table on a phone.
