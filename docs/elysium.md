# Elysium

GMGN has no Elysium data, so Elysium gets its own pipeline. Every number says where it came from, and nothing is invented.

| What | Source | How often |
|---|---|---|
| Token list: price, liquidity, volume, 24h buys/sells | GeckoTerminal pools (top 200 by liquidity + newest 60, one row per token: its deepest pool) | 10 min |
| Wallet trades (wallet, buy/sell, USD) | GeckoTerminal per-pool trade feed, trades of **$100+** on the deepest pool of the 40 most traded tokens | 10 min |
| Name, decimals, total supply, **holders** | Elyscan API (`ELYSCAN_API_KEY`, sent as `X-API-Key`), recorded over time | 30 min |
| Chain head / liveness | Elysium JSON-RPC (`rpc.elyscan.live`, chain id 99901) | 30 min |

Market cap is GeckoTerminal's figure. Only when it has none is it total supply on Elysium (Elyscan) x price, labelled as such: for bridged tokens (KNTQ) the Elysium supply is a small part of the real supply, so it would understate the cap.

## Traders

Every wallet is valued on the trades we saw over the last 7 days (default):

* pnl per token = sold + value still held at today's price - bought;
* a wallet that sold more than we saw it buy (it bought before collection started, or below $100) has the sale scaled down to the part we saw it buy, and the position is marked **partial**;
* only-sell positions are skipped (no entry to judge);
* a wallet **qualifies** as a good Elysium trader with at least 5 closed positions, a win rate of 55%+, positive profit and $500+ bought.

The token list shows how many qualifying wallets bought each token in the last 24h ("good buyers").

## Limits, said plainly

* Trades below $100, and trades on a token's other pools, are not seen. The wallet flow is a large-trade flow, not every trade.
* History starts when collection starts. Trader stats mean something after several days.
* Elysium tokens are **not** part of the Picks. Picks rely on GMGN smart-money tags; Elysium's "good traders" first need weeks of data and a measured win rate before they may drive buy calls.
* Elyscan's API has token and address summaries only (no holder list, no transfer list), so the top holders of a token are not known.
* Most Elysium pools are Uniswap-V4 style (Montra). Their swap events are not decoded into wallet trades (the token order and sign would be guesswork); the labelled GeckoTerminal feed is used instead.

## API

* `GET /api/v1/chains/elysium/tokens?limit=&min_liquidity=&q=`
* `GET /api/v1/chains/elysium/tokens/{address}` - top net buyers/sellers 24h, hourly flow, holder history, recent trades
* `GET /api/v1/chains/elysium/traders?days=7`
* `GET /api/v1/chains/elysium/status`

The dashboard tab is **⛓ Elysium** (tokens and traders, Persian and English).
