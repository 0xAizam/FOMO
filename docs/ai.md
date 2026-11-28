# AI intelligence layer

The AI layer explains FOMO's own data in plain language. It is **off** until `ANTHROPIC_API_KEY` is set in `.env`
(`AI_MODEL` defaults to `claude-sonnet-5-5`); without a key every AI endpoint answers `503 ai_not_configured` - nothing is simulated.

## What it can do
* `POST /api/v1/ai/ask` - answer a question about a token (`token_address`, `live` optional), a wallet (`wallet_address`) or the market (default).
* `GET /api/v1/ai/token/{address}/summary`, `GET /api/v1/ai/wallet/{address}/summary`, `GET /api/v1/ai/daily-summary` - ready-made explanations of
  token risk / smart money / lifecycle, wallet behaviour and track record, and the last 24 hours.
* `POST /api/v1/ai/suggest-filters` - turn a goal into discovery filters. The model's JSON is **validated against the real filter catalog**; unknown or
  invalid filters are dropped and reported.
* Dashboard page **💬 AI**. Answers can be requested in English or Persian (`language=fa`).

## How it is kept honest
1. The model receives only a JSON of **facts** read from the database (and from GMGN when `live=true`) and a system prompt that forbids outside
   knowledge, invented or rounded numbers, treating unknown as safe, promises of profit, and financial advice. If the facts do not contain the answer it
   must say the data is insufficient (the facts carry `missing` / `limitations`).
2. After the answer, **every number in the text is checked against the facts** (exact, rounded, percent, thousand / million renderings). Numbers that are
   not in the facts are returned in `unsupported_numbers`, `grounded` becomes `false` and the dashboard shows a warning.
3. Long fact lists are shortened before they are sent and the response says which (`truncated`).
4. Provider errors never echo the response body or the key; the key is masked in logs.
5. Each account has a daily allowance (`AI_QUESTIONS_PER_DAY`, times `PREMIUM_LIMIT_MULTIPLIER` for premium); questions are counted in the audit log.
   Administrators and the local owner are not limited.

## Limits
* A check on numbers cannot judge words: the model can still misstate what a number means. `grounded: true` means "no invented numbers", not "correct".
* It sees what FOMO stored; for tokens without stored smart-money trades most of the facts are empty and the answer will say so.
* Tests use a fake model (`tests/unit/test_ai_assistant.py`); the real API was not called during development, so the first real answers deserve a manual look.
