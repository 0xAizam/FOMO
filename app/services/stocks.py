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
SMCI ARM TSM ASML MU RDDT DJT NNE OKLO RKLB IONQ ASTS HIMS APP CVNA ANT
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
    for entry in extra_symbols:
        if ":" in entry:                                   # "robinhood:ANT" - one symbol on one chain only
            entry_chain, _, entry_symbol = entry.partition(":")
            if chain == entry_chain.lower() and ticker == entry_symbol.upper():
                return True
        elif _is_address_like(entry):                      # a contract address
            if _norm(address) == _norm(entry):
                return True
        elif ticker == entry.upper():
            return True
    if not name and chain in EQUITY_CHAINS and ticker in KNOWN_TICKERS:
        return True
    return False


def learn_stock_addresses(rows: Iterable[dict[str, Any]]) -> set[str]:
    """Addresses of rows whose *name* identifies them as stocks."""
    return {_norm(r.get("address")) for r in rows if r.get("address") and name_is_stock(r.get("name"))}


def _is_address_like(value: str) -> bool:
    return value.lower().startswith("0x") or len(value) >= 32


def parse_symbols(raw: str) -> set[str]:
    """EXCLUDE_SYMBOLS entries: ``TICKER`` (any chain), ``chain:TICKER`` (one chain) or a contract address."""
    out = set()
    for item in (s.strip() for s in raw.split(",")):
        if not item:
            continue
        if ":" in item:
            chain, _, symbol = item.partition(":")
            out.add(f"{chain.strip().lower()}:{symbol.strip().upper()}")
        elif _is_address_like(item):
            out.add(item)                                  # addresses keep their case (Solana addresses are case-sensitive)
        else:
            out.add(item.upper())
    return out


def split_excludes(extra: Iterable[str]) -> tuple[set[str], set[tuple[str, str]], set[str]]:
    """(plain symbols, (chain, symbol) pairs, lower-cased addresses) for SQL filters."""
    symbols: set[str] = set()
    pairs: set[tuple[str, str]] = set()
    addresses: set[str] = set()
    for entry in extra:
        if ":" in entry:
            chain, _, symbol = entry.partition(":")
            pairs.add((chain.lower(), symbol.upper()))
        elif _is_address_like(entry):
            addresses.add(entry.lower())
        else:
            symbols.add(entry.upper())
    return symbols, pairs, addresses
