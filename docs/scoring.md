# Scoring

Scores are 0-100 and use only sufficiently supported metrics. Missing components are
excluded and the available weights are renormalized. Confidence is returned separately.

Weights:

- Consistency: 25%
- Win rate: 15%
- Risk-adjusted performance: 20%
- Early entry: 15%
- Trade quality: 15%
- Activity: 10%

Classification thresholds:

- `LOW SIGNAL`: 0-29
- `WATCHLIST`: 30-49
- `PROMISING`: 50-69
- `SMART WHALE`: 70-84
- `ELITE WHALE`: 85-100

Trade-derived metrics require at least five realized trades. Every score is persisted
as an immutable `TraderScore` snapshot with timestamp and component values.

## Token discovery (current focus)

The **heat score (0-100)** ranks tokens, not traders. Inputs: GMGN trending rank (5m up to 20
points, 1h up to 15), hot search (+10), near graduation (+8), GeckoTerminal trending (up to 10),
DexScreener boost (+4, flagged as paid), smart-money buyers (up to 30, +5 with a KOL), smart
wallets holding the token (up to 10), momentum (up to 5), and a bonus (up to 15) when several
independent signal groups agree. Deductions: rug ratio >= 30 % (-15) / >= 50 % (-30), wash
trading (-25), bundlers >= 50 % (-10), top-10 holders >= 50 % (-10), low liquidity (-20), smart
money exiting (-15). A honeypot caps the score at 10. See `app/services/discovery.py`.

Smart-money signal levels (`app/services/smart_money.py`): weak, medium, strong, very strong,
as described in the README.
