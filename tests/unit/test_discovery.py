from datetime import UTC, datetime, timedelta

import pytest

from app.database.models import FeedSnapshot, TokenLifecycleEvent
from app.services import discovery_filters as df
from tests.unit.test_api_v1 import Env

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)


def row(sym, chain="sol", **kw):
    base = {"chain": chain, "symbol": sym, "address": f"ADDR{sym}" + "x" * 30, "heat": 60.0, "liquidity_usd": 80_000.0,
            "market_cap_usd": 800_000.0, "volume_usd": 120_000.0, "holders": 900, "flags": [], "security_status": "ok",
            "rug_ratio": 0.05, "smart_money": {"smart_buyers": 3, "level": "strong", "net_usd": 9000.0},
            "open_timestamp": int((NOW - timedelta(hours=5)).timestamp())}
    base.update(kw)
    return base


def names(rows):
    return sorted(r["symbol"] for r in rows)


def test_numeric_filters_and_text_search():
    rows = [row("A"), row("B", liquidity_usd=5_000.0), row("C", market_cap_usd=50_000_000.0), row("D", chain="bsc", holders=10)]
    assert names(df.apply_filters(rows, {"min_liquidity_usd": 10_000}, now=NOW)[0]) == ["A", "C", "D"]
    assert names(df.apply_filters(rows, {"max_market_cap_usd": 1_000_000}, now=NOW)[0]) == ["A", "B", "D"]
    assert names(df.apply_filters(rows, {"min_holders": 500, "chain": "sol"}, now=NOW)[0]) == ["A", "B", "C"]
    assert names(df.apply_filters(rows, {"q": "addrc"}, now=NOW)[0]) == ["C"]
    assert names(df.apply_filters(rows, {"min_volume_usd": 200_000}, now=NOW)[0]) == []


def test_a_missing_value_never_passes_and_is_counted():
    rows = [row("A"), row("B", liquidity_usd=None), row("C", holders=None)]
    kept, dropped = df.apply_filters(rows, {"min_liquidity_usd": 1}, now=NOW)
    assert names(kept) == ["A", "C"] and dropped == 1
    kept, dropped = df.apply_filters(rows, {"min_liquidity_usd": 1, "min_holders": 1}, now=NOW)
    assert names(kept) == ["A"] and dropped == 2
    nothing_known = row("N", open_timestamp=None)
    assert df.apply_filters([nothing_known], {"max_age_hours": 24}, now=NOW) == ([], 1)


def test_age_accepts_seconds_milliseconds_and_iso():
    old = (NOW - timedelta(hours=30))
    rows = [row("S", open_timestamp=int(old.timestamp())), row("M", open_timestamp=int(old.timestamp() * 1000)),
            row("I", open_timestamp=None, created_at=old.isoformat()), row("Y")]
    kept, _ = df.apply_filters(rows, {"max_age_hours": 24}, now=NOW)
    assert names(kept) == ["Y"]
    assert df.age_hours(rows[1], NOW) == pytest.approx(30, abs=0.01) and df.age_hours(rows[2], NOW) == pytest.approx(30, abs=0.01)


def test_smart_money_risk_flag_and_lifecycle_filters():
    rows = [row("A"), row("B", smart_money={"smart_buyers": 1, "level": "weak", "net_usd": -500.0}), row("C", smart_money=None),
            row("D", flags=["HONEYPOT"]), row("E", security_status="unverified", rug_ratio=0.6)]
    assert names(df.apply_filters(rows, {"min_smart_buyers": 2}, now=NOW)[0]) == ["A", "D", "E"]
    assert names(df.apply_filters(rows, {"min_smart_level": "strong"}, now=NOW)[0]) == ["A", "D", "E"]
    assert names(df.apply_filters(rows, {"min_net_inflow_usd": 1}, now=NOW)[0]) == ["A", "D", "E"]
    assert names(df.apply_filters(rows, {"exclude_flagged": True}, now=NOW)[0]) == ["A", "B", "C", "E"]
    assert names(df.apply_filters(rows, {"verified_only": True}, now=NOW)[0]) == ["A", "B", "C", "D"]
    assert names(df.apply_filters(rows, {"max_rug_ratio": 0.1}, now=NOW)[0]) == ["A", "B", "C", "D"]
    stages = {("sol", rows[0]["address"].lower()): "accumulation", ("sol", rows[1]["address"].lower()): "declining"}
    assert names(df.apply_filters(rows, {"lifecycle": "accumulation,momentum"}, stages, NOW)[0]) == ["A"]
    assert df.apply_filters(rows, {"lifecycle": "accumulation"}, {}, NOW)[0] == []         # unknown lifecycle never matches


def test_normalize_validates_and_every_preset_is_valid():
    assert df.normalize({"min_heat": "55", "exclude_flagged": True, "q": ""}) == {"min_heat": 55.0, "exclude_flagged": True}
    for bad in ({"nope": 1}, {"min_heat": "abc"}, {"min_smart_level": "huge"}, {"max_rug_ratio": 3}):
        with pytest.raises(ValueError):
            df.normalize(bad)
    for name, preset in df.PRESETS.items():
        assert df.normalize(preset["params"]), name


# ---------------------------------------------------------------- API

@pytest.fixture
def env(tmp_path, monkeypatch):
    environment = Env(tmp_path, monkeypatch)
    yield environment
    environment.close()


def seed(env, objs):
    async def go(session):
        session.add_all(objs)
        await session.commit()

    env.run(go)


def hot_snapshot():
    now = datetime.now(UTC)
    return FeedSnapshot(key="hot_tokens", payload=[
        row("AAA", open_timestamp=int((now - timedelta(hours=3)).timestamp())),
        row("BBB", liquidity_usd=3_000.0, open_timestamp=int((now - timedelta(hours=3)).timestamp())),
        row("CCC", open_timestamp=int((now - timedelta(days=9)).timestamp()), flags=["rug risk 40%"]),
        row("DDD", chain="bsc", smart_money=None)])


def test_tokens_endpoint_filters_presets_and_reports_what_was_applied(env):
    seed(env, [hot_snapshot()])
    client = env.client()
    body = client.get("/api/v1/tokens?min_liquidity_usd=10000&max_age_hours=24&min_smart_buyers=2").json()
    assert [t["symbol"] for t in body["data"]] == ["AAA"] and body["meta"]["filters_applied"]["max_age_hours"] == 24
    preset = client.get("/api/v1/tokens?preset=fresh_smart_money").json()
    assert [t["symbol"] for t in preset["data"]] == ["AAA"]
    override = client.get("/api/v1/tokens?preset=fresh_smart_money&min_liquidity_usd=1").json()   # explicit parameters win
    assert sorted(t["symbol"] for t in override["data"]) == ["AAA", "BBB"]
    assert client.get("/api/v1/tokens?preset=nope").status_code == 422
    assert client.get("/api/v1/tokens?min_smart_level=huge").status_code == 422
    assert len(client.get("/api/v1/tokens").json()["data"]) == 4                       # no filter: nothing dropped
    assert client.get("/api/v1/tokens?exclude_flagged=true").json()["meta"]["pagination"]["total"] == 3


def test_lifecycle_filter_uses_the_latest_stored_stage(env):
    seed(env, [hot_snapshot()])
    addr = row("AAA")["address"]
    seed(env, [TokenLifecycleEvent(chain="sol", token_address=addr, stage="momentum", confidence="high", at=datetime.now(UTC) - timedelta(hours=5)),
               TokenLifecycleEvent(chain="sol", token_address=addr, stage="accumulation", previous_stage="momentum", confidence="high",
                                   at=datetime.now(UTC) - timedelta(hours=1))])
    client = env.client()
    assert [t["symbol"] for t in client.get("/api/v1/tokens?lifecycle=accumulation").json()["data"]] == ["AAA"]
    assert client.get("/api/v1/tokens?lifecycle=momentum").json()["data"] == []


def test_presets_endpoint_and_saved_filters_lifecycle(env):
    seed(env, [hot_snapshot()])
    client = env.client()
    catalog = client.get("/api/v1/discovery/presets").json()["data"]
    assert {p["name"] for p in catalog["presets"]} >= {"fresh_smart_money", "safe_momentum"} and len(catalog["filters"]) >= 15
    saved = client.post("/api/v1/discovery/filters", json={"name": "liquid", "params": {"min_liquidity_usd": 10000}})
    assert saved.status_code == 201
    fid = saved.json()["data"]["id"]
    assert client.post("/api/v1/discovery/filters", json={"name": "liquid", "params": {"min_heat": 1}}).status_code == 422     # duplicate name
    assert client.post("/api/v1/discovery/filters", json={"name": "bad", "params": {"nope": 1}}).status_code == 422
    assert client.post("/api/v1/discovery/filters", json={"name": "empty", "params": {}}).status_code == 422
    assert [f["name"] for f in client.get("/api/v1/discovery/filters").json()["data"]] == ["liquid"]
    assert sorted(t["symbol"] for t in client.get(f"/api/v1/tokens?saved={fid}").json()["data"]) == ["AAA", "CCC", "DDD"]
    assert client.get("/api/v1/tokens?saved=999").status_code == 404
    assert client.delete(f"/api/v1/discovery/filters/{fid}").status_code == 200 and client.delete(f"/api/v1/discovery/filters/{fid}").status_code == 404


def test_saved_filters_and_favorites_are_per_account_with_limits(env):
    from app.services import accounts

    async def mk(session):
        for name in ("alice", "bobby_b"):
            await accounts.create_user(session, name, "correct horse battery")

    env.run(mk)
    client = env.client()
    tok = {n: {"Authorization": "Bearer " + client.post("/api/v1/auth/login", json={"username": n, "password": "correct horse battery"}).json()["data"]["token"]}
           for n in ("alice", "bobby_b")}
    fid = client.post("/api/v1/discovery/filters", json={"name": "mine", "params": {"min_heat": 10}}, headers=tok["alice"]).json()["data"]["id"]
    assert client.get("/api/v1/discovery/filters", headers=tok["bobby_b"]).json()["data"] == []
    assert client.delete(f"/api/v1/discovery/filters/{fid}", headers=tok["bobby_b"]).status_code == 404
    assert client.get(f"/api/v1/tokens?saved={fid}", headers=tok["bobby_b"]).status_code == 404
    fav = {"chain": "sol", "address": "F" * 40, "symbol": "FAV"}
    assert client.post("/api/v1/favorites", json=fav, headers=tok["alice"]).status_code == 201
    assert client.post("/api/v1/favorites", json=fav, headers=tok["alice"]).status_code == 422
    assert client.get("/api/v1/favorites", headers=tok["bobby_b"]).json()["data"] == []
    assert client.post("/api/v1/favorites", json={**fav, "address": "../etc/passwd" + "a" * 10}, headers=tok["alice"]).status_code == 422
    assert client.delete(f"/api/v1/favorites/sol/{'F' * 40}", headers=tok["bobby_b"]).status_code == 404
    assert client.delete(f"/api/v1/favorites/sol/{'F' * 40}", headers=tok["alice"]).status_code == 200
    env.settings_limit = None


def test_limits_apply_to_accounts_but_not_to_the_owner(env, monkeypatch):
    from app.config.settings import get_settings
    from app.services import accounts

    async def mk(session):
        await accounts.create_user(session, "alice", "correct horse battery")

    env.run(mk)
    limited = get_settings().model_copy(update={"max_saved_filters_per_user": 1, "max_favorites_per_user": 1})
    monkeypatch.setattr("app.api.v1.discovery.get_settings", lambda: limited)
    client = env.client()
    headers = {"Authorization": "Bearer " + client.post("/api/v1/auth/login", json={"username": "alice", "password": "correct horse battery"}).json()["data"]["token"]}
    assert client.post("/api/v1/discovery/filters", json={"name": "a", "params": {"min_heat": 1}}, headers=headers).status_code == 201
    refused = client.post("/api/v1/discovery/filters", json={"name": "b", "params": {"min_heat": 2}}, headers=headers)
    assert refused.status_code == 422 and "limit" in refused.json()["error"]["message"]
    for i in range(3):                                                                   # the local owner is not limited
        assert client.post("/api/v1/discovery/filters", json={"name": f"o{i}", "params": {"min_heat": 1}}).status_code == 201
