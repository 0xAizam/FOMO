import pytest
from fastapi.testclient import TestClient

from app.config.settings import Settings
from app.providers.gmgn import GmgnClient, GmgnProviderError
from app.services import inspector
from app.services.inspector import address_kind, analyze_holders, inspect_token, overall_verdict
from app.services.watchlist_service import canonical_chain

SETTINGS = Settings(_env_file=None, database_url="sqlite+aiosqlite:///:memory:", gmgn_chains="sol,bsc,base")
SOL = "GXjSWDoMQkDEbhon9ALxz8chUUsVKg3x8V3NajjDpump"
EVM = "0xfa6D9B504848606Eb9aeC04CCc161D169B3f2159"


def holder(addr, pct, **kw):
    base = {"address": addr, "amount_percentage": pct, "addr_type": 0, "tags": [], "maker_token_tags": [],
            "transfer_in": False, "buy_volume_cur": 100.0, "native_transfer": None,
            "token_transfer_in": {"address": ""}}
    base.update(kw)
    return base


def test_address_kinds():
    assert address_kind(SOL) == "sol" and address_kind(EVM) == "evm"
    assert address_kind("hello") is None and address_kind("0x123") is None


def test_origin_roles_and_pools():
    rows = [
        holder("pool1", 0.10, addr_type=2, exchange="pump_amm"),
        holder("buyer", 0.02),
        holder("recv", 0.03, transfer_in=True, maker_token_tags=["transfer_in"],
               token_transfer_in={"address": "sender1"}, buy_volume_cur=0),
        holder("dev1", 0.01, maker_token_tags=["creator", "dev_team"]),
        holder("bundle", 0.04, maker_token_tags=["bundler"]),
        holder("smart", 0.01, tags=["smart_degen"]),
    ]
    out = analyze_holders(rows)
    nodes = {n["address"]: n for n in out["nodes"]}
    assert nodes["pool1"]["origin"] == "pool" and "pool" in nodes["pool1"]["roles"]
    assert nodes["buyer"]["origin"] == "bought"
    assert nodes["recv"]["origin"] == "received" and nodes["recv"]["received_from"] == "sender1"
    assert "dev" in nodes["dev1"]["roles"] and "bundler" in nodes["bundle"]["roles"]
    assert "smart_money" in nodes["smart"]["roles"]
    m = out["metrics"]
    assert m["pool_pct"] == pytest.approx(0.10) and m["received_pct"] == pytest.approx(0.03)
    assert m["bundler_pct"] == pytest.approx(0.04) and m["dev_pct"] == pytest.approx(0.01)
    assert m["top1_pct"] == pytest.approx(0.04)  # the pool is excluded from "people"


def test_wallets_with_the_same_funder_form_a_cluster_and_raise_risk():
    funder = {"from_address": "FunderX", "amount": "1"}
    rows = [holder(f"w{i}", 0.08, native_transfer=funder) for i in range(4)]  # 32% in one cluster
    rows += [holder(f"o{i}", 0.01) for i in range(5)]
    out = analyze_holders(rows)
    assert out["clusters"][0]["wallets"] == 4 and out["clusters"][0]["pct"] == pytest.approx(0.32)
    assert out["hubs"][0]["kind"] == "funder" and len(out["hubs"][0]["members"]) == 4
    assert out["risk"]["level"] == "danger" and any("linked cluster" in r for r in out["risk"]["reasons"])
    assert {n["cluster"] for n in out["nodes"] if n["address"].startswith("w")} == {1}


def test_token_sender_that_is_itself_a_holder_links_into_its_cluster():
    rows = [holder("whale", 0.05),
            holder("a", 0.02, transfer_in=True, token_transfer_in={"address": "whale"}, buy_volume_cur=0),
            holder("b", 0.02, transfer_in=True, token_transfer_in={"address": "whale"}, buy_volume_cur=0)]
    out = analyze_holders(rows)
    assert out["clusters"][0]["wallets"] == 3 and out["clusters"][0]["pct"] == pytest.approx(0.09)


def test_clean_distribution_is_low_risk():
    rows = [holder(f"w{i}", 0.01, native_transfer={"from_address": f"f{i}"}) for i in range(30)]
    out = analyze_holders(rows)
    assert out["risk"]["level"] == "low" and out["risk"]["score"] == 0 and out["clusters"] == []


def test_overall_verdict_combines_gate_and_holders():
    ok = {"status": "ok", "reasons": []}
    low = {"risk": {"level": "low", "score": 3, "reasons": []}}
    assert overall_verdict(ok, low)["level"] == "clear"
    assert overall_verdict({"status": "blocked", "reasons": ["honeypot"]}, low)["level"] == "danger"
    assert overall_verdict(ok, {"risk": {"level": "danger", "score": 70, "reasons": []}})["level"] == "danger"
    assert overall_verdict(ok, {"risk": {"level": "caution", "score": 30, "reasons": []}})["level"] == "caution"
    assert overall_verdict(ok, None)["level"] == "caution"  # no holder data
    assert overall_verdict({"status": "unverified", "reasons": []}, low)["level"] == "caution"


class FakeClient(GmgnClient):
    def __init__(self, known_chain="sol", holders=None, security=None):
        super().__init__(auto_install=False)
        self.known_chain, self._holders = known_chain, holders if holders is not None else []
        self._security = security if security is not None else {
            "honeypot": 0, "buy_tax": "0", "sell_tax": "0", "renounced_mint": True,
            "renounced_freeze_account": True, "top_10_holder_rate": "0.1"}
        self.info_calls: list[str] = []

    async def token_info(self, chain, address):
        self.info_calls.append(chain)
        if chain != self.known_chain:
            raise GmgnProviderError("not found")
        return {"address": address, "symbol": "TKN", "name": "Token", "holder_count": 1234, "liquidity": "50000",
                "circulating_supply": "1000000", "price": {"price": "0.01", "price_5m": "0.0099", "price_1h": "0.005"},
                "stat": {"top_10_holder_rate": "0.12"}}

    async def token_security(self, chain, address):
        return self._security

    async def token_holders(self, chain, address, limit=100, tag=None):
        return self._holders


async def test_inspect_detects_evm_chain_and_reports_holder_count():
    inspector._cache.clear()
    client = FakeClient(known_chain="base", holders=[holder("w1", 0.02), holder("w2", 0.02)])
    report = await inspect_token(client, SETTINGS, EVM)
    assert report["chain"] == "base" and client.info_calls == ["bsc", "base"]
    assert report["holder_count"] == 1234 and report["market_cap_usd"] == pytest.approx(10000)
    assert report["change"]["1h"] == pytest.approx(100.0)
    assert report["verdict"]["level"] == "clear" and report["holders"]["metrics"]["listed_holders"] == 2


async def test_inspect_flags_honeypot_and_survives_missing_holders():
    inspector._cache.clear()
    client = FakeClient(security={"honeypot": 1, "buy_tax": "0", "sell_tax": "0.4"}, holders=[])
    report = await inspect_token(client, SETTINGS, SOL)
    assert report["verdict"]["level"] == "danger" and "honeypot" in report["gate"]["reasons"]
    assert report["holders"] is None


async def test_inspect_rejects_garbage_and_unknown_tokens():
    inspector._cache.clear()
    with pytest.raises(ValueError):
        await inspect_token(FakeClient(), SETTINGS, "not-an-address")
    with pytest.raises(GmgnProviderError):
        await inspect_token(FakeClient(known_chain="bsc"), SETTINGS, EVM.replace("fa6D", "aaaa"), "eth")


def test_canonical_chain_keeps_new_networks():
    assert canonical_chain("robinhood") == "robinhood" and canonical_chain("Elysium") == "elysium"
    assert canonical_chain("solana") == "sol" and canonical_chain("ethereum") == "eth" and canonical_chain(None) == "sol"


def test_api_endpoint(monkeypatch):
    import app.api.main as api
    from app.api.main import app

    settings = Settings(_env_file=None, database_url="sqlite+aiosqlite:///:memory:", gmgn_enabled=True)
    monkeypatch.setattr(api, "get_settings", lambda: settings)

    async def fake_inspect(client, s, address, chain=None, **kw):
        if address.startswith("bad"):
            raise GmgnProviderError("nope")
        return {"chain": chain or "sol", "address": address, "verdict": {"level": "clear"}}

    monkeypatch.setattr(inspector, "inspect_token", fake_inspect)
    with TestClient(app) as client:
        ok = client.get("/token/inspect", params={"address": SOL})
        assert ok.status_code == 200 and ok.json()["verdict"]["level"] == "clear"
        assert client.get("/token/inspect", params={"address": "bad" + "x" * 30}).status_code == 404
        assert client.get("/token/inspect", params={"address": SOL, "chain": "mars"}).status_code == 422
        assert client.get("/token/inspect", params={"address": "short"}).status_code == 422


def test_shared_limiter_spaces_requests_and_honours_bans(real_limiter):
    _gmgn, reserve, ban = real_limiter
    first, second = reserve(1.0), reserve(1.0)
    assert first < 0.1 and 0.8 < second <= 1.0  # second request is queued ~1s behind the first
    ban(30)
    with pytest.raises(GmgnProviderError, match="rate limit active"):
        reserve(1.0)


def test_shared_limiter_refuses_a_huge_queue(real_limiter):
    _gmgn, reserve, _ = real_limiter
    reserve(20.0)
    assert reserve(20.0) > 15  # second one waits ~20s: still allowed
    with pytest.raises(GmgnProviderError, match="queue is full"):
        reserve(20.0)


async def test_inspect_reports_the_developer_and_trapped_trader_facts(monkeypatch):
    inspector._cache.clear()

    class Rich(FakeClient):
        async def token_info(self, chain, address):
            info = await super().token_info(chain, address)
            info.update({"image_dup_count": 23, "dev": {"creator_open_count": 3, "creator_token_status": "creator_close", "cto_flag": 1}})
            info["stat"].update({"creator_created_count": 41, "top_entrapment_trader_percentage": "0.47", "top70_sniper_hold_rate": "0.02"})
            return info

    report = await inspect_token(Rich(), SETTINGS, SOL)
    assert report["dev"] == {"created_count": 41, "open_count": 3, "status": "creator_close", "cto": True, "image_dup_count": 23}
    assert report["stats"]["entrapment_rate"] == pytest.approx(0.47) and report["stats"]["sniper70_hold_rate"] == pytest.approx(0.02)
    inspector._cache.clear()
    plain = await inspect_token(FakeClient(), SETTINGS, SOL)
    assert plain["dev"]["image_dup_count"] is None and plain["stats"]["entrapment_rate"] is None
