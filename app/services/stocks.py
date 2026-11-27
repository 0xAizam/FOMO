"""Detect tokenized stocks / ETFs so they can be kept out of the memecoin lists.

GMGN has no "is stock" flag, but tokenized equities are named in a recognisable
way ("NVIDIA • Robinhood Token", "SpaceX - Backpack Securities", "... xStock").
Rows that carry no name (smart-money trades only give a ticker) are matched
against addresses already identified by name, plus a list of well-known US
tickers on Robinhood Chain, where every listed equity token lives.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

STOCK_NAME_RE = re.compile(
    r"robinhood token|backpack securities|\bxstocks?\b|tokenized|ondo global|\bsecurities\b"
    r"|\bstock token\b|\(stock\)|\betf\b",
    re.IGNORECASE,
)

# Popular US tickers. Only trusted on chains where equity tokens exist AND when no
# name is available - a named row is decided by its name alone.
KNOWN_TICKERS = frozenset("""
AAPL MSFT NVDA GOOGL GOOG AMZN META TSLA NFLX AMD INTC AVGO ORCL CRM ADBE QCOM CSCO IBM UBER ABNB
COIN HOOD MSTR PLTR SHOP SQ PYPL SOFI RBLX SNAP PINS DKNG RIVN LCID NIO F GM BA DIS NKE SBUX MCD KO PEP
WMT COST TGT HD LOW JPM BAC WFC GS MS V MA BRK.B JNJ PFE MRNA UNH LLY ABBV XOM CVX
GME AMC BB BBBY CRCL CRWV SPCX SPY QQQ IWM VOO VTI DIA ARKK TQQQ SQQQ GLD SLV TLT USO
SMCI ARM TSM ASML MU RDDT DJT NNE OKLO RKLB IONQ ASTS HIMS APP CVNA
""".split())
EQUITY_CHAINS = {"robinhood"}


def name_is_stock(name: str | None) -> bool:
    return bool(name) and STOCK_NAME_RE.search(name) is not None


def _norm(address: str | None) -> str:
    return (address or "").lower()


def is_tokenized_stock(
    chain: str | None, symbol: str | None, name: str | None, address: str | None,
    known_addresses: Iterable[str] = (), extra_symbols: Iterable[str] = (),
) -> bool:
    """True when the token looks like a tokenized equity rather than a memecoin."""
    if _norm(address) in {_norm(a) for a in known_addresses}:
        return True
    if name_is_stock(name):
        return True
    ticker = (symbol or "").upper()
    if ticker in {s.upper() for s in extra_symbols}:
        return True
    if not name and chain in EQUITY_CHAINS and ticker in KNOWN_TICKERS:
        return True
    return False


def learn_stock_addresses(rows: Iterable[dict[str, Any]]) -> set[str]:
    """Addresses of rows whose *name* identifies them as stocks."""
    return {_norm(r.get("address")) for r in rows if r.get("address") and name_is_stock(r.get("name"))}


def parse_symbols(raw: str) -> set[str]:
    return {s.strip().upper() for s in raw.split(",") if s.strip()}
