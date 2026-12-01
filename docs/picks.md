# Radar picks (self-checking recommendations)

The worker proposes tokens with an entry, two targets and a stop, then checks every pick against real candles and learns from the result.
It is a statistical filter, **not a prediction and not financial advice**.

## How a pick is made (every 10 minutes)
1. Candidates come from the fresh hot-token snapshot (older than 20 minutes: no picks) where at least 2 smart-money wallets bought.
2. **Hard gates** (any one blocks): honeypot / wash-trading flag, safety-gate block, risk engine `critical`, confirmed or potential liquidity removal in our own snapshots,
   liquidity unknown or < $20k, smart money net selling, already > +150 % in 1 h, fewer than 2 independent buyers, tokenized stocks.
3. **Score 0-100** from eight kinds of evidence, each with a visible contribution: consensus, good-trader database wallets among the buyers, net buying, liquidity,
   risk (live risk engine for the shortlist), holder structure, own snapshot history, momentum. Unknown evidence adds nothing and discounts the score; it is listed as `missing`.
4. Score >= the learned `min_score` (starts at 60) -> a pick with `target1` (+25 %), `target2` (+60 %), `stop` (-18 %, tighter for risky tokens), valid 48 h. Max 12 open, 3 new per pass, one per token per 24 h.

## How it checks itself (every 5 minutes)
Candles that opened after the entry decide: the first level touched wins; a candle touching both target and stop counts as the **stop**. After 48 h without either, the pick
is a win only if above entry by more than the 3 % cost. No candles: `nodata`, counted neither way. Realised return assumes exit exactly at the level, minus 3 % cost.

## How it learns (after every closed pick)
* each evidence factor's weight moves 0.5-1.5 according to how picks with strong vs weak readings of it did (needs >= 10 of each, smoothed);
* target 1 / stop follow the distribution of what picks actually did (needs >= 15 judged picks);
* `min_score` rises by 5 if picks scoring 60-70 win under a third of the time, falls if they win over 55 % (needs >= 10);
* every loss stores a rule-based lesson from stored numbers (run-up before entry, fast stop, thin liquidity, no good traders, ...) and the most frequent ones are shown.
With fewer than 10 judged picks the defaults stay in force. The learned model is stored under feed key `pick_model` and shown by `/api/v1/picks/track-record`.

## Where
`GET /api/v1/picks`, `/picks/track-record`, `/picks/{id}`; Telegram `/picks`; alert rule kinds `new_pick` (optional `min_score`) and `pick_result`; table `picks` (migration 0018).

## Limits
Small samples say little (the track record says so under 30 judged picks). Candle data has gaps; thin tokens slip far beyond the assumed cost; the learning only sees
what the stored features capture. The score never guarantees an outcome.
