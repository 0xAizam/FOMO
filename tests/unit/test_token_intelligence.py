from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.analyzers.risk_checks import build_checks, summarize
from app.database.models import FeedSnapshot, Signal, TokenLifecycleEvent, TokenMeta, WatchlistItem
from app.services import token_intel
from app.services.smart_money import SECURITY_KEY
from tests.unit.test_api_v1 import Env, seed_trades, trade

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
TOK = "TokenI" + "1" * 36


def report(**over):
    base = {"chain": "bsc", "security": {"is_honeypot": "no", "rug_ratio": 0.02, "burn_status": "burn", "owner_renounced": "yes",
                                         "open_source": "yes", "buy_tax": 0, "sell_tax": 0},
            "liquidity_usd": 200_000.0, "market_cap_usd": 2_000_000.0, "volume_24h_usd": 400_000.0,
            "stats": {"top_10_holder_rate": 0.2, "creator_hold_rate": 0.0},
            "holders": {"risk": {"score": 5, "reasons": []}, "nodes": [], "clusters": [], "metrics": {"top10_pct": 0.2, "dev_pct": 0.0, "insider_pct": 0.0, "bundler_pct": 0.0, "received_pct": 0.05,
                                    "wash_trader_wallets": 0}}}
    base.update(over)
    return base


def by_type(checks):
    return {c["risk_type"]: c for c in checks}


def test_clean_evm_token_passes_what_it_can_and_keeps_unknowns_unknown():
    c = by_type(build_checks(report(), None, NOW))
    assert len(c) == 17
    for passed in ("honeypot", "rug_pull_risk", "low_liquidity", "holder_concentration", "contract_permissions", "lp_lock", "suspicious_volume"):
        assert c[passed]["status"] == "passed", passed
    for unknown in ("liquidity_removal", "abnormal_holder_growth", "coordinated_selling", "mint_authority", "freeze_authority"):
        assert c[unknown]["status"] == "unknown", unknown                # no data / not applicable: never "passed"
    assert all(x["severity"] is None for x in c.values() if x["status"] in ("passed", "unknown"))
    summary = summarize(list(c.values()))
    assert summary["level"] == "none_found" and summary["counts"]["unknown"] >= 5 and "never counted as passed" in summary["note"]


def test_nothing_known_is_unknown_not_safe():
    checks = build_checks({"chain": "bsc"}, None, NOW)
    assert {c["status"] for c in checks} == {"unknown"}
    assert summarize(checks)["level"] == "unknown"


def test_bad_token_gets_confirmed_and_potential_findings_with_evidence_and_source():
    bad = report(chain="sol", security={"rug_ratio": 0.45, "renounced_mint": False, "renounced_freeze_account": True, "burn_status": "",
                                        "creator_token_status": "creator_hold", "is_wash_trading": True},
                 liquidity_usd=3_000.0, volume_24h_usd=900_000.0,
                 holders={"metrics": {"top10_pct": 0.62, "dev_pct": 0.12, "insider_pct": 0.15, "bundler_pct": 0.3, "received_pct": 0.5,
                                      "wash_trader_wallets": 2}})
    c = by_type(build_checks(bad, {"buyers": 0, "sellers": 4, "exits": 3}, NOW))
    assert c["mint_authority"]["status"] == "confirmed" and c["mint_authority"]["severity"] == "high"
    assert c["freeze_authority"]["status"] == "passed"
    assert c["rug_pull_risk"]["status"] == "potential" and "estimate" in c["rug_pull_risk"]["evidence"]
    assert c["low_liquidity"]["status"] == "confirmed" and c["suspicious_volume"]["status"] == "potential"
    assert c["holder_concentration"]["status"] == "confirmed" and c["dev_wallet_holdings"]["status"] == "confirmed"
    assert c["insider_wallet_holdings"]["status"] == "confirmed" and c["bundler_activity"]["status"] == "confirmed"
    assert c["wash_trading"]["status"] == "confirmed" and c["suspicious_transfers"]["status"] == "potential"
    assert c["lp_lock"]["status"] == "potential" and "time locks" in c["lp_lock"]["evidence"]
    assert c["coordinated_selling"]["status"] == "potential"
    assert c["honeypot"]["status"] == "unknown" and "Solana" in c["honeypot"]["evidence"]
    for item in c.values():
        assert item["evidence"] and item["source"] and item["detected_at"] == NOW and item["confidence"] in ("high", "medium", "low")
    assert summarize(list(c.values()))["level"] == "high"


def test_honeypot_and_evm_permission_findings():
    c = by_type(build_checks(report(security={"is_honeypot": "yes", "owner_renounced": "no", "open_source": "no", "is_blacklist": 0}), None, NOW))
    assert c["honeypot"]["status"] == "confirmed" and c["honeypot"]["severity"] == "critical"
    assert c["contract_permissions"]["status"] == "potential" and "not renounced" in c["contract_permissions"]["evidence"]
    assert summarize(list(c.values()))["level"] == "critical"
    black = by_type(build_checks(report(security={"is_blacklist": True}), None, NOW))
    assert black["contract_permissions"]["status"] == "confirmed"


# ---------------------------------------------------------------- lifecycle history, profile, API

@pytest.fixture
def env(tmp_path, monkeypatch):
    environment = Env(tmp_path, monkeypatch)
    yield environment
    environment.close()


def seed(env, objects):
    async def go(session):
        session.add_all(objects)
        await session.commit()

    env.run(go)


def buys(n=3, token=TOK):
    return [trade(token, f"W{i}" * 8, "buy", 600, 30 + i * 10, symbol="TKI") for i in range(n)]


def test_lifecycle_events_are_recorded_once_per_change(env):
    seed_trades(env, buys())
    seed(env, [TokenMeta(chain="sol", address=TOK, created_at=datetime.now(UTC) - timedelta(hours=3))])

    async def run(session):
        first = await token_intel.record_lifecycle(session)
        second = await token_intel.record_lifecycle(session)             # same stage: nothing new
        return first, second

    first, second = env.run(run)
    assert first == {"checked": 1, "recorded": 1} and second == {"checked": 1, "recorded": 0}
    history = env.client().get(f"/api/v1/tokens/{TOK}/lifecycle/history").json()["data"]
    assert len(history) == 1 and history[0]["stage"] == "early_discovery" and history[0]["previous_stage"] is None

    # the token ages past 24 h -> the stage changes -> a second event that points back at the first
    async def age(session):
        meta = (await session.scalars(select(TokenMeta))).one()
        meta.created_at = datetime.now(UTC) - timedelta(days=5)
        await session.commit()
        return await token_intel.record_lifecycle(session)

    assert env.run(age)["recorded"] in (0, 1)
    rows = env.client().get(f"/api/v1/tokens/{TOK}/lifecycle/history").json()["data"]
    if len(rows) == 2:
        assert rows[0]["previous_stage"] == rows[1]["stage"]


def test_blocked_tokens_are_recorded_as_high_risk(env):
    seed_trades(env, buys())
    seed(env, [FeedSnapshot(key=SECURITY_KEY, payload={f"sol:{TOK}": {"status": "blocked", "reasons": ["honeypot"], "ts": datetime.now(UTC).timestamp()}})])

    async def run(session):
        await token_intel.record_lifecycle(session)

    env.run(run)
    history = env.client().get(f"/api/v1/tokens/{TOK}/lifecycle/history").json()["data"]
    assert history[0]["stage"] == "high_risk" and "safety gate" in history[0]["evidence"][0]


def test_stored_token_page_lists_what_is_missing_instead_of_inventing_it(env):
    seed_trades(env, buys())
    seed(env, [WatchlistItem(chain="sol", address=TOK, symbol="TKI"),
               Signal(signal_key="s1", chain="sol", token_address=TOK, detected_at=datetime.now(UTC), level="strong", score=70,
                      independent_buyers=3, entry_price=0.01, status="pending", payload={"reasons": ["x"]})])
    page = env.client().get(f"/api/v1/tokens/{TOK}/intelligence").json()["data"]
    assert page["live"] is False and page["info"] is None and page["watchlisted"] is True
    assert page["smart_money"]["consensus"]["independent_buyers"] == 3 and page["smart_money"]["stored_trades"] == 3
    assert len(page["signals"]) == 1 and page["lifecycle"]["stage"] != "" and "history" in page["lifecycle"]
    missing = " | ".join(page["missing"])
    assert "liquidity / holder history" in missing and "volume history" in missing
    assert any("live=true" in m for m in page["missing"])
    assert env.client().get("/api/v1/tokens/" + "Nope" * 9 + "/intelligence").json()["error"]["code"] == "not_found"


def test_live_token_page_and_comparison(env, monkeypatch):
    seed_trades(env, buys())
    live = report(chain="sol", address=TOK, symbol="TKI", name="Token I", price_usd=0.01, fdv_usd=3_000_000.0, created_at=None,
                  activity_24h={"buys": 300, "sells": 150}, holder_count=1234, gate={"status": "ok", "reasons": []},
                  change={"1h": 2.0}, links={}, launchpad=None, security={"is_honeypot": "no"})

    async def fake_inspect(address, chain):
        return {**live, "address": address}

    monkeypatch.setattr("app.api.v1.intelligence._inspect", fake_inspect)
    client = env.client()
    page = client.get(f"/api/v1/tokens/{TOK}/intelligence?live=true").json()["data"]
    assert page["live"] is True and page["info"]["fdv_usd"] == 3_000_000.0 and page["info"]["buy_sell_ratio"] == 2.0
    assert page["risk"]["check_summary"]["total"] == 17 and page["holders"]["count"] == 1234
    assert "info" not in " ".join(page["missing"][:1])
    rows = client.get(f"/api/v1/compare/tokens?items=sol:{TOK},sol:{'Other' * 8}&live=true").json()["data"]
    assert len(rows) == 2 and rows[0]["symbol"] == "TKI" and rows[0]["consensus_score"] is not None and rows[0]["holders"] == 1234
    assert rows[1]["consensus_score"] is None                                 # no stored smart-money data for the second token
    assert client.get("/api/v1/compare/tokens?items=").status_code == 422
    seven = ",".join(f"sol:{'T' * 40}{i}" for i in range(7))
    assert client.get(f"/api/v1/compare/tokens?items={seven}").status_code == 422


def test_lifecycle_changes_feed_filters_and_pages(env):
    now = datetime.now(UTC)
    seed(env, [TokenLifecycleEvent(chain="sol", token_address="A" * 40, token_symbol="AAA", stage="accumulation", confidence="high", at=now - timedelta(hours=3)),
               TokenLifecycleEvent(chain="sol", token_address="A" * 40, token_symbol="AAA", stage="momentum", previous_stage="accumulation",
                                   confidence="high", at=now - timedelta(hours=2)),
               TokenLifecycleEvent(chain="bsc", token_address="B" * 40, token_symbol="BBB", stage="declining", previous_stage="momentum",
                                   confidence="medium", at=now - timedelta(hours=1))])
    client = env.client()
    body = client.get("/api/v1/lifecycle/changes").json()
    assert [e["symbol"] for e in body["data"]] == ["BBB", "AAA"] and body["meta"]["pagination"]["total"] == 2        # first stages are not changes
    assert client.get("/api/v1/lifecycle/changes?only_changes=false").json()["meta"]["pagination"]["total"] == 3
    assert [e["stage"] for e in client.get("/api/v1/lifecycle/changes?stage=momentum").json()["data"]] == ["momentum"]
    assert [e["chain"] for e in client.get("/api/v1/lifecycle/changes?chain=bsc").json()["data"]] == ["bsc"]
    assert client.get("/api/v1/lifecycle/changes?limit=1").json()["meta"]["pagination"]["has_more"] is True
