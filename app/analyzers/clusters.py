"""Wallet clusters: groups of wallets that probably share an owner or act together (pure functions).

Evidence kinds, strongest first - every cluster lists the evidence that linked it:

* ``direct_transfer`` - one wallet sent tokens/funds to another registered wallet;
* ``shared_funder``   - the same wallet funded several of them (funders linked to MANY wallets are
                         treated as exchanges/hubs and ignored);
* ``co_buying``       - they bought the same tokens within minutes of each other on several different tokens.

Co-buying alone is weak (popular tokens attract everyone) so it needs ``CO_MIN_TOKENS`` distinct tokens and
tokens with very many buyers are skipped. Confidence: ``high`` = transfer or funder evidence,
``medium`` = co-buying on >= 5 tokens, ``low`` = co-buying on 3-4 tokens. Nothing here proves ownership.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from datetime import datetime
from typing import Any

CO_WINDOW_SECONDS = 300
CO_MIN_TOKENS = 3
MAX_BUYERS_PER_TOKEN = 40  # beyond this a token says nothing about who coordinates
MAX_FUNDER_GROUP = 12  # a funder of more wallets than this is an exchange / hub, not an owner


class _UnionFind:
    def __init__(self) -> None:
        self.parent: dict[str, str] = {}

    def find(self, item: str) -> str:
        self.parent.setdefault(item, item)
        while self.parent[item] != item:
            self.parent[item] = self.parent[self.parent[item]]
            item = self.parent[item]
        return item

    def union(self, a: str, b: str) -> None:
        self.parent[self.find(a)] = self.find(b)


def co_buying_pairs(buys: list[tuple[str, str, datetime]], window_seconds: int = CO_WINDOW_SECONDS) -> dict[tuple[str, str], set[str]]:
    """``buys`` = (wallet, token, time). Returns {wallet pair: tokens both bought within the window}."""
    by_token: dict[str, list[tuple[datetime, str]]] = defaultdict(list)
    for wallet, token, at in buys:
        by_token[token].append((at, wallet))
    pairs: dict[tuple[str, str], set[str]] = defaultdict(set)
    for token, rows in by_token.items():
        rows.sort()
        if len({w for _, w in rows}) > MAX_BUYERS_PER_TOKEN:
            continue
        for i, (at, wallet) in enumerate(rows):
            for later_at, other in rows[i + 1:]:
                if (later_at - at).total_seconds() > window_seconds:
                    break
                if other != wallet:
                    pairs[tuple(sorted((wallet, other)))].add(token)
    return pairs


def build_clusters(
    wallets: list[dict[str, Any]],
    buys: list[tuple[str, str, datetime]],
    transfers: list[tuple[str, str]] | None = None,
    min_size: int = 2,
) -> list[dict[str, Any]]:
    """``wallets``: dicts with ``address`` and optional ``funded_by``. ``transfers``: (wallet, counterparty) pairs
    from the activity feed. All inputs belong to ONE chain."""
    known = {w["address"] for w in wallets}
    edges: list[tuple[str, str, str, str]] = []  # (a, b, kind, detail)

    funded: dict[str, list[str]] = defaultdict(list)
    for w in wallets:
        if w.get("funded_by"):
            funded[w["funded_by"]].append(w["address"])
    for funder, members in funded.items():
        members = sorted(set(members))
        if len(members) < 2 or len(members) > MAX_FUNDER_GROUP:
            continue
        for other in members[1:]:
            edges.append((members[0], other, "shared_funder", funder))
        if funder in known:
            edges.append((members[0], funder, "direct_transfer", funder))

    for wallet, other in transfers or []:
        if wallet in known and other in known and wallet != other:
            edges.append((wallet, other, "direct_transfer", f"{wallet}->{other}"))

    for (a, b), tokens in co_buying_pairs([b for b in buys if b[0] in known]).items():
        if len(tokens) >= CO_MIN_TOKENS:
            edges.append((a, b, "co_buying", ",".join(sorted(tokens)[:20])))

    union = _UnionFind()
    for a, b, _, _ in edges:
        union.union(a, b)
    members: dict[str, set[str]] = defaultdict(set)
    for a, b, _, _ in edges:
        members[union.find(a)].update((a, b))
    clusters = []
    for group in members.values():
        if len(group) < min_size:
            continue
        evidence: dict[str, dict[str, Any]] = {}
        co_tokens: set[str] = set()
        for a, _b, kind, detail in edges:
            if a in group:
                item = evidence.setdefault(kind, {"kind": kind, "links": 0, "detail": set()})
                item["links"] += 1
                item["detail"].add(detail)
                if kind == "co_buying":
                    co_tokens.update(detail.split(","))
        strong = "shared_funder" in evidence or "direct_transfer" in evidence
        confidence = "high" if strong else "medium" if len(co_tokens) >= 5 else "low"
        ordered = sorted(group)
        clusters.append({
            "key": hashlib.sha1("|".join(ordered).encode()).hexdigest()[:12],
            "members": ordered, "size": len(ordered), "confidence": confidence,
            "evidence": [{"kind": e["kind"], "links": e["links"], "detail": sorted(e["detail"])[:10]} for e in evidence.values()],
        })
    clusters.sort(key=lambda c: (-c["size"], c["key"]))
    return clusters
