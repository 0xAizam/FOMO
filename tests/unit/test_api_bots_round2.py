"""Bots API round 2: settings, rule priority/cooldown/pause, delivery history, retry and health."""

from datetime import UTC, datetime, timedelta

import pytest

from app.database.models import AlertDelivery
from app.services import bot_crypto
from tests.unit.test_api_v1 import Env, make_settings

TOKEN1 = "123456789:AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"
NOW = datetime.now(UTC)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(bot_crypto, "DEFAULT_KEY_FILE", tmp_path / "bot.key")
    monkeypatch.setattr(bot_crypto, "_from_settings", lambda: None)
    monkeypatch.delenv("BOT_ENCRYPTION_KEY", raising=False)
    environment = Env(tmp_path, monkeypatch)
    environment.settings = make_settings()
    monkeypatch.setattr("app.api.v1.bots.get_settings", lambda: environment.settings)

    async def fake_verify(token):
        return {"username": "radar_bot", "telegram_id": 1}

    monkeypatch.setattr("app.api.v1.bots.verify_token", fake_verify)
    yield environment
    environment.close()


def make_bot(client):
    bot_id = client.post("/api/v1/bots", json={"name": "B", "token": TOKEN1}).json()["data"]["id"]
    client.post(f"/api/v1/bots/{bot_id}/users", json={"username": "friend_one"})
    return bot_id


def test_settings_endpoint_validates_and_persists(env):
    client = env.client()
    bot_id = make_bot(client)
    ok = client.patch(f"/api/v1/bots/{bot_id}/settings", json={"settings": {"networks": ["sol"], "min_score": 65, "alerts_paused": True}})
    assert ok.status_code == 200 and ok.json()["data"]["settings"] == {"networks": ["sol"], "min_score": 65.0, "alerts_paused": True}
    assert client.get("/api/v1/bots").json()["data"][0]["settings"]["min_score"] == 65.0
    assert client.get(f"/api/v1/bots/{bot_id}/health").json()["data"]["alerts_paused"] is True
    for bad in ({"min_score": 500}, {"bogus": 1}, {"alert_types": ["nope"]}):
        assert client.patch(f"/api/v1/bots/{bot_id}/settings", json={"settings": bad}).status_code == 422
    assert client.patch(f"/api/v1/bots/{bot_id}/settings", json={"settings": {}}).json()["data"]["settings"] == {}     # clearing resumes
    assert client.patch("/api/v1/bots/999/settings", json={"settings": {}}).status_code == 404


def test_rules_with_priority_cooldown_and_pause(env):
    client = env.client()
    bot_id = make_bot(client)
    url = f"/api/v1/bots/{bot_id}/rules"
    made = client.post(url, json={"name": "buys", "kind": "smart_money_buy", "params": {"min_usd": 2500}, "priority": "high", "cooldown_minutes": 30})
    assert made.status_code == 201
    rule = made.json()["data"]
    assert rule["priority"] == "high" and rule["cooldown_minutes"] == 30 and rule["params"] == {"min_usd": 2500.0} and rule["enabled"] is True
    assert client.post(url, json={"name": "x", "kind": "smart_money_buy", "priority": "urgent"}).status_code == 422
    assert client.post(url, json={"name": "x", "kind": "smart_money_buy", "cooldown_minutes": -1}).status_code == 422
    assert client.post(url, json={"name": "x", "kind": "multi_smart_buys", "params": {"min_wallets": 1}}).status_code == 422
    assert client.patch(f"{url}/{rule['id']}", json={"enabled": False}).json()["data"]["enabled"] is False
    assert client.patch(f"{url}/999", json={"enabled": True}).status_code == 404
    kinds = client.get(url).json()["meta"]["kinds"]
    assert "whale_accumulation" in kinds and "lifecycle_change" in kinds


def test_history_retry_and_health(env):
    client = env.client()
    bot_id = make_bot(client)
    rule_id = client.post(f"/api/v1/bots/{bot_id}/rules", json={"name": "r", "kind": "consensus_signal"}).json()["data"]["id"]
    user_id = client.get(f"/api/v1/bots/{bot_id}/users").json()["data"][0]["id"]

    async def seed(session):
        for i, (status, err) in enumerate((("sent", None), ("failed", "TimeoutError while sending"), ("dead", "TimeoutError while sending"),
                                           ("suppressed", None))):
            session.add(AlertDelivery(rule_id=rule_id, bot_user_id=user_id, dedupe_key=f"k{i}", sent_at=NOW - timedelta(minutes=i), status=status,
                                      attempts=1, last_error=err, kind="consensus_signal", priority="normal", subject="sol:TOK", text=f"msg {i}"))
        await session.commit()

    env.run(seed)
    body = client.get(f"/api/v1/bots/{bot_id}/messages").json()
    assert body["meta"]["pagination"]["total"] == 4 and body["data"][0]["user"] == "friend_one" and body["data"][0]["rule"] == "r"
    assert [m["status"] for m in client.get(f"/api/v1/bots/{bot_id}/messages?status=failed").json()["data"]] == ["failed"]
    assert client.get(f"/api/v1/bots/{bot_id}/messages?status=weird").status_code == 422
    health = client.get(f"/api/v1/bots/{bot_id}/health").json()["data"]
    assert health["last_24h"] == {"sent": 1, "failed": 1, "dead": 1, "suppressed": 1}
    assert health["top_errors"] == [["TimeoutError while sending", 2]] and "token" in health["bot"]
    dead_id = next(m["id"] for m in body["data"] if m["status"] == "dead")
    sent_id = next(m["id"] for m in body["data"] if m["status"] == "sent")
    assert client.post(f"/api/v1/bots/{bot_id}/messages/{sent_id}/retry").status_code == 422
    assert client.post(f"/api/v1/bots/{bot_id}/messages/{dead_id}/retry").json()["data"]["status"] == "failed"
    assert client.post(f"/api/v1/bots/{bot_id}/messages/99999/retry").status_code == 404


def test_message_history_is_tenant_isolated(env):
    from app.services import accounts

    async def mk(session):
        for n in ("alice", "bobby_b"):
            await accounts.create_user(session, n, "correct horse battery")

    env.run(mk)
    client = env.client()
    headers = {n: {"Authorization": "Bearer " + client.post("/api/v1/auth/login", json={"username": n, "password": "correct horse battery"}).json()["data"]["token"]}
               for n in ("alice", "bobby_b")}
    bot_id = client.post("/api/v1/bots", json={"name": "A", "token": TOKEN1}, headers=headers["alice"]).json()["data"]["id"]
    for method, url, kw in (("get", f"/api/v1/bots/{bot_id}/messages", {}), ("get", f"/api/v1/bots/{bot_id}/health", {}),
                            ("patch", f"/api/v1/bots/{bot_id}/settings", {"json": {"settings": {}}}),
                            ("post", f"/api/v1/bots/{bot_id}/messages/1/retry", {})):
        assert getattr(client, method)(url, headers=headers["bobby_b"], **kw).status_code == 404
    assert client.get(f"/api/v1/bots/{bot_id}/messages", headers=headers["alice"]).status_code == 200
