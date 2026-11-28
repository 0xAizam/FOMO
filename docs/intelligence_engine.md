# Intelligence Engine (Phase 2)

Computed only from stored real data (smart-money trades, wallet history/performance, early entries, token meta)
plus one optional live GMGN token inspection. All calculators are pure functions in `app/analyzers/`; `app/services/intelligence.py`
loads the data.

## Consensus (`/tokens/{address}/consensus`)
Counts **independent, credibility-weighted** net buyers in a window (1h/6h/24h/7d):
* wallets of one cluster are **one vote**;
* a wallet's weight (0.5-1.5) comes from its stored track record (computed assessment, reliability, early-entry score);
  wallets with no reliable record weigh a neutral 1.0 and are listed as `unrated_wallets`;
* score 0-100 is additive with a reason per line: weighted voters, buyer agreement, net pressure, freshness, spread over time,
  penalties for single-wallet dominance and full exits. Levels: none / weak / moderate / strong / very_strong
  (strong levels require >= 3-4 independent voters).
* `compute_consensus(..., now=)` only reads trades up to `now`, so it can be replayed in the past (backtesting, phase 3).

## Wallet clusters (`/clusters`, `/wallets/{address}/cluster`, `POST /clusters/refresh`)
Evidence-based groups, rebuilt every 2 hours by the worker (tables `wallet_clusters`, `wallet_cluster_members`, migration 0009):
`direct_transfer` and `shared_funder` (confidence **high**; funders of more than 12 wallets are treated as exchanges and ignored),
`co_buying` (same token within 5 minutes on >= 3 tokens; **medium** at >= 5 tokens, else **low**; tokens with > 40 buyers are skipped).
Clusters are hints, not proof of ownership.

## Token lifecycle (`/tokens/{address}/lifecycle`)
Stages: `newly_launched`, `early_discovery`, `accumulation`, `momentum`, `distribution`, `declining`, `inactive`, `high_risk` (plus the neutral extra `consolidation`, or `unknown`). Every stage change is stored (`token_lifecycle_events`).
Rules run in order and the evidence is returned. Without `live=true` the price/peak come from stored smart-money trade prices
(**not** the full chart) and liquidity/volume are missing; missing inputs lower confidence. `live=true` adds GMGN token info.

## Risk engine (`/tokens/{address}/risk-engine`, live)
Four groups scored 0-100: **contract**, **liquidity_market**, **holders**, **smart_money**. A group with no data is `unknown`
and is never counted as safe; with < 50 % coverage a "low" result becomes `unknown`. Overall = 0.65 x worst known group +
0.35 x mean of known groups; a hard-stop gate (honeypot, ...) forces `critical`. The best answer is "no red flags found".

## Per-risk checks (`/tokens/{address}/intelligence`, `/tokens/{address}/risk-engine`)
17 checks - honeypot, rug pull risk, low liquidity, liquidity removal, wash trading, suspicious volume, holder concentration, dev wallet holdings,
insider holdings, bundler activity, mint authority, freeze authority, contract permissions, LP lock, suspicious transfers, abnormal holder growth,
coordinated selling. Each has `status` (`confirmed` / `potential` / `passed` / `unknown`), `severity`, `confidence`, `evidence`, `detected_at` and
`source`. A missing input is **always `unknown`**, never `passed`. Liquidity removal and holder growth are `unknown` until the app has stored a history
of liquidity / holders (the providers do not return one). GMGN reports LP *burn*, not time locks, so an unburned LP is `potential`, not `confirmed`.

## Real vs fake trades
`app/analyzers/trade_quality.py` hides a trade when it was made by a wash-trader wallet (GMGN tag), is a same-wallet buy+sell of nearly the same size within 2 minutes (volume painting), has a price more than 10x away from the token's median price, is a duplicate transaction, has no usable value, or is below the minimum size. Hidden trades never reach the smart-money lists, consensus, signals, timeline or alerts; nothing is deleted and the API reports how many were hidden and why. Only trades by GMGN-tagged smart-money / KOL wallets are recorded, so this is not every trade of the token.

## Received, not bought
For the top 100 holders the holder analysis reports the share of supply held by wallets that **received** their tokens by transfer and never bought them (`received_pct`, `received_wallets`, `received_top` with the sender of each), shown in the Inspector, in `/check` and in the risk score.

## Token page, lifecycle history and comparison
`/tokens/{address}/intelligence` combines the checks with FDV, 24h buy / sell counts, consensus, lifecycle (stage + stored history), signals, early
entries, stored price points, a `data_quality` block (source, age, completeness, confidence) and an explicit `missing` list. `live=true` reads GMGN.
The worker stores every lifecycle stage change (`token_lifecycle_events`); `/lifecycle/changes` lists them. `/compare/tokens` compares up to six tokens.

## Wallet behaviour and ranking
`/wallets/{address}/behavior`: style (sniper / scalper / swing / holder, with evidence and confidence), accumulating / distributing tokens (7d),
behaviour change (30d vs the previous 30d), anomalies (activity burst, oversized buy, dormancy break measured against the wallet's own baseline).
`/wallets/ranking`: a 0-100 score from realized ROI, token win rate (shrunk toward 50 %), profit factor and early-entry score; wallets with too little data are
excluded and counted, partial data is penalised, trading volume is never used.

## Limits
* Cluster and consensus quality grow with stored history; early on most wallets are `unrated`.
* Holder analysis covers the top 100 holders (GMGN limit).
* The smart-money feed stores USD values, not token quantities.
