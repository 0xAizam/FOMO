from datetime import UTC, datetime, timedelta

from app.analyzers.clusters import build_clusters, co_buying_pairs
from app.analyzers.consensus import compute_consensus, wallet_weight
from app.analyzers.lifecycle import classify_lifecycle
from app.analyzers.risk_engine import assess

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)


def t(wallet, side="buy", usd=500.0, minutes_ago=30, exit_=0, token="TOK"):
    return {"wallet": wallet, "side": side, "amount_usd": usd, "traded_at": NOW - timedelta(minutes=minutes_ago),
            "is_open_or_close": exit_, "token": token}


# ---------------------------------------------------------------- consensus

def test_weights_use_track_record_and_unknown_is_none():
    assert wallet_weight(None, None, None) is None
    assert wallet_weight("insufficient_data", "insufficient", None) is None
    assert wallet_weight("profitable", "complete", 80) == 1.45
    assert wallet_weight("profitable", "partial", None) == 1.15
    assert wallet_weight("unprofitable", "complete", 20) == 0.5
    assert wallet_weight("mixed", "complete", 50) == 1.0


def test_independent_wallets_beat_a_cluster_of_the_same_size():
    trades = [t(w, minutes_ago=10 + i * 20) for i, w in enumerate("ABCD")]
    independent = compute_consensus(trades, NOW)
    same_owner = compute_consensus(trades, NOW, cluster_of={w: "c1" for w in "ABCD"})
    assert independent["independent_buyers"] == 4 and same_owner["independent_buyers"] == 1
    assert independent["score"] > same_owner["score"]
    assert independent["level"] in ("strong", "very_strong") and same_owner["level"] == "weak"
    assert sorted(same_owner["clustered_wallets"]) == list("ABCD")


def test_good_wallets_weigh_more_and_unrated_are_reported():
    trades = [t("A"), t("B", minutes_ago=50), t("C", minutes_ago=70)]
    plain = compute_consensus(trades, NOW)
    good = compute_consensus(trades, NOW, weights={"A": 1.5, "B": 1.5, "C": 1.5})
    bad = compute_consensus(trades, NOW, weights={"A": 0.5, "B": 0.5, "C": 0.5})
    assert bad["score"] < plain["score"] < good["score"]
    assert plain["unrated_wallets"] == ["A", "B", "C"] and good["unrated_wallets"] == []


def test_sellers_exits_and_dominance_lower_the_score():
    buys = [t("A"), t("B", minutes_ago=50), t("C", minutes_ago=70)]
    base = compute_consensus(buys, NOW)
    sold = compute_consensus(buys + [t("D", "sell", 400, 20), t("E", "sell", 400, 25, exit_=1)], NOW)
    assert sold["score"] < base["score"] and sold["exited_wallets"] == ["E"] and sold["agreement"] < 1
    whale = compute_consensus([t("A", usd=9000), t("B", usd=100, minutes_ago=50)], NOW)
    assert any("one wallet is" in r for r in whale["reasons"])


def test_no_look_ahead_and_window_and_min_size():
    future = t("Z", minutes_ago=-60)  # after `now`
    old = t("Y", minutes_ago=60 * 30)  # outside 24h
    tiny = t("X", usd=5)
    result = compute_consensus([t("A"), future, old, tiny], NOW)
    assert result["buyer_wallets"] == 1 and result["buy_usd"] == 500
    earlier = compute_consensus([t("A", minutes_ago=300), t("B", minutes_ago=10)], NOW - timedelta(minutes=100))
    assert earlier["buyer_wallets"] == 1  # B traded after the replay time
    empty = compute_consensus([], NOW)
    assert empty["level"] == "none" and empty["score"] == 0 and empty["caveats"]


def test_wallet_that_buys_and_sells_counts_by_net_flow():
    result = compute_consensus([t("A", usd=1000), t("A", "sell", 900, 10)], NOW)
    assert result["buyer_wallets"] == 1  # net +100 is still a (tiny) net buyer
    flipped = compute_consensus([t("A", usd=300), t("A", "sell", 900, 10)], NOW)
    assert flipped["buyer_wallets"] == 0 and flipped["level"] == "none"


# ---------------------------------------------------------------- clusters

def at(minutes):
    return NOW + timedelta(minutes=minutes)


def test_shared_funder_links_wallets_but_exchange_hubs_are_ignored():
    wallets = [{"address": a, "funded_by": "F1"} for a in ("A", "B", "C")] + [{"address": "D", "funded_by": None}]
    clusters = build_clusters(wallets, [])
    assert len(clusters) == 1 and clusters[0]["members"] == ["A", "B", "C"] and clusters[0]["confidence"] == "high"
    hub = [{"address": f"W{i}", "funded_by": "EXCHANGE"} for i in range(30)]
    assert build_clusters(hub, []) == []


def test_co_buying_needs_several_tokens_and_a_tight_window():
    buys = []
    for i in range(3):
        buys += [("A", f"T{i}", at(i * 100)), ("B", f"T{i}", at(i * 100 + 2))]
    clusters = build_clusters([{"address": "A"}, {"address": "B"}, {"address": "C"}], buys)
    assert [c["members"] for c in clusters] == [["A", "B"]] and clusters[0]["confidence"] == "low"
    two_tokens = [b for b in buys if b[1] != "T2"]
    assert build_clusters([{"address": "A"}, {"address": "B"}], two_tokens) == []
    slow = [("A", "T1", at(0)), ("B", "T1", at(30))] * 3
    assert co_buying_pairs(slow) == {}


def test_five_shared_tokens_is_medium_and_direct_transfer_is_high():
    buys = []
    for i in range(5):
        buys += [("A", f"T{i}", at(i * 100)), ("B", f"T{i}", at(i * 100 + 1))]
    assert build_clusters([{"address": "A"}, {"address": "B"}], buys)[0]["confidence"] == "medium"
    linked = build_clusters([{"address": "A"}, {"address": "B"}], [], transfers=[("A", "B"), ("A", "outsider")])
    assert linked[0]["confidence"] == "high" and linked[0]["evidence"][0]["kind"] == "direct_transfer"


def test_clusters_merge_transitively_and_have_stable_keys():
    wallets = [{"address": "A", "funded_by": "F"}, {"address": "B", "funded_by": "F"},
               {"address": "C", "funded_by": "G"}, {"address": "D", "funded_by": "G"}]
    separate = build_clusters(wallets, [])
    assert len(separate) == 2
    merged = build_clusters(wallets, [], transfers=[("B", "C")])
    assert len(merged) == 1 and merged[0]["size"] == 4
    assert build_clusters(wallets, [])[0]["key"] == separate[0]["key"]


def test_very_popular_tokens_are_not_evidence():
    crowd = [(f"W{i}", "HOT", at(0)) for i in range(60)] * 1
    assert co_buying_pairs(crowd) == {}


# ---------------------------------------------------------------- lifecycle

def test_lifecycle_stages():
    assert classify_lifecycle(age_hours=0.3)["stage"] == "newly_launched"
    early = classify_lifecycle(age_hours=5, price_now=1, peak_price=1.1, smart_buyers=3, smart_net_flow_usd=2000, liquidity_usd=50_000)
    assert early["stage"] == "early_discovery"
    dist = classify_lifecycle(age_hours=100, price_now=0.95, peak_price=1, smart_buyers=1, smart_sellers=3, smart_exits=2,
                              smart_net_flow_usd=-5000, liquidity_usd=90_000)
    assert dist["stage"] == "distribution"
    assert classify_lifecycle(age_hours=100, price_now=0.4, peak_price=1, liquidity_usd=50_000)["stage"] == "declining"
    assert classify_lifecycle(age_hours=100, price_now=0.05, peak_price=1)["stage"] == "inactive"
    assert classify_lifecycle(age_hours=100, price_now=1, peak_price=1, liquidity_usd=300)["stage"] == "inactive"
    boom = classify_lifecycle(age_hours=100, price_now=1, peak_price=1.05, change_24h_pct=60, smart_net_flow_usd=100, liquidity_usd=50_000)
    assert boom["stage"] == "momentum"
    flat = classify_lifecycle(age_hours=100, price_now=0.8, peak_price=1, change_24h_pct=2, liquidity_usd=50_000)
    assert flat["stage"] == "consolidation"


def test_lifecycle_never_guesses_from_nothing():
    result = classify_lifecycle(age_hours=None)
    assert result["stage"] == "unknown" and result["confidence"] == "low" and "peak_price" in result["missing_inputs"]


# ---------------------------------------------------------------- risk engine

def test_unknown_groups_are_never_counted_as_safe():
    nothing = assess()
    assert nothing["level"] == "unknown" and nothing["overall"] is None and nothing["coverage"] == 0
    one = assess(market={"liquidity_usd": 500_000, "market_cap_usd": 5_000_000, "volume_24h_usd": 100_000, "age_hours": 500})
    assert one["groups"]["liquidity_market"]["level"] == "low" and one["level"] == "unknown"  # coverage 25% -> no reassurance
    assert any("No data for" in n for n in one["notes"])


def test_hard_stop_forces_critical():
    result = assess(gate={"status": "blocked", "reasons": ["honeypot"]}, security={"sell_tax": 0.02})
    assert result["level"] == "critical" and result["overall"] >= 90
    assert result["groups"]["contract"]["level"] == "high"


def test_four_groups_combine_with_reasons():
    holders = {"risk": {"score": 60, "reasons": ["+40 one linked cluster holds 31%"]}}
    result = assess(
        gate={"status": "ok", "reasons": []}, security={"buy_tax": 0.01, "renounced_mint": False},
        market={"liquidity_usd": 4000, "market_cap_usd": 400_000, "age_hours": 0.5, "change_1h_pct": -50},
        holders=holders, smart={"buyers": 1, "sellers": 3, "exits": 2, "net_pressure": -0.5, "buyers_in_one_cluster": False},
    )
    assert result["coverage"] == 1 and result["level"] in ("high", "critical")
    assert result["groups"]["holders"]["score"] == 60
    assert result["groups"]["liquidity_market"]["level"] == "high"
    assert result["groups"]["smart_money"]["score"] >= 55
    assert all(g["reasons"] for g in result["groups"].values())


def test_clean_token_with_full_coverage_reads_low_but_not_safe():
    result = assess(
        gate={"status": "ok", "reasons": []}, security={"buy_tax": 0, "sell_tax": 0, "renounced_mint": True},
        market={"liquidity_usd": 400_000, "market_cap_usd": 4_000_000, "volume_24h_usd": 300_000, "age_hours": 900},
        holders={"risk": {"score": 5, "reasons": []}},
        smart={"buyers": 4, "sellers": 0, "exits": 0, "net_pressure": 1.0, "buyers_in_one_cluster": False},
    )
    assert result["level"] == "low" and "not a guarantee" in result["label"] and "safe" not in result["label"].lower().replace("not a guarantee", "")


def test_single_cluster_buyers_and_net_selling_raise_smart_group():
    result = assess(smart={"buyers": 3, "sellers": 0, "exits": 0, "net_pressure": 0.4, "buyers_in_one_cluster": True})
    assert result["groups"]["smart_money"]["score"] == 20
    assert assess(smart={"buyers": 0, "sellers": 0})["groups"]["smart_money"]["level"] == "unknown"
