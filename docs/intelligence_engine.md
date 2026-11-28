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

## Limits
* Cluster and consensus quality grow with stored history; early on most wallets are `unrated`.
* Holder analysis covers the top 100 holders (GMGN limit).
* The smart-money feed stores USD values, not token quantities.
