"""/api/v1 bot platform endpoints: tokens stay secret, whitelist with level + expiry, rules."""

import logging
from datetime import UTC, datetime

import pytest

from app.database.models import Bot
from app.services import bot_crypto
from tests.unit.test_api_v1 import Env, make_settings

TOKEN = "123456789:AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"
TOKEN2 = "987654321:ZyXwVuTsRqPoNmLkJiHgFeDcBa9876543210"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(bot_crypto, "DEFAULT_KEY_FILE", tmp_path / "bot.key")
    monkeypatch.delenv("BOT_ENCRYPTION_KEY", raising=False)
    monkeypatch.setattr(bot_crypto, "_from_settings", lambda: None)
    environment = Env(tmp_path, monkeypatch)

    async def fake_verify(token):
        return {"username": "radar_bot", "telegram_id": int(token.split(":")[0])}

    monkeypatch.setattr("app.api.v1.bots.verify_token", fake_verify)
    environment.settings = make_settings()
    monkeypatch.setattr("app.api.v1.bots.get_settings", lambda: environment.settings)
    yield environment
    environment.close()


def add(client, token=TOKEN, name="Radar", **kw):
    return client.post("/api/v1/bots", json={"name": name, "token": token, **kw})


def test_token_is_never_returned_or_stored_in_clear(env, caplog):
    caplog.set_level(logging.DEBUG)
    client = env.client()
    created = add(client)
    assert created.status_code == 201
    body = created.json()["data"]
    assert body["username"] == "radar_bot" and body["telegram_id"] == 123456789 and body["enabled"] is True
    listing = client.get("/api/v1/bots")
    for text in (created.text, listing.text, caplog.text):
        assert TOKEN not in text and "AbCdEfGhIjKl" not in text

    async def stored(session):
        from sqlalchemy import select
        return (await session.scalars(select(Bot))).one()

    row = env.run(stored)
    assert TOKEN not in row.token_encrypted and bot_crypto.decrypt_token(row.token_encrypted) == TOKEN


def test_bad_duplicate_and_main_bot_tokens_are_refused_without_echoing_them(env):
    client = env.client()
    bad = add(client, token="not-a-token-at-all")
    assert bad.status_code == 422 and "not-a-token-at-all" not in bad.text
    assert add(client).status_code == 201
    dup = add(client, name="Again")
    assert dup.status_code == 422 and "already added" in dup.json()["error"]["message"] and TOKEN not in dup.text
    env.settings.telegram_bot_token = TOKEN2
    main = add(client, token=TOKEN2, name="Main")
    assert main.status_code == 422 and "main bot" in main.json()["error"]["message"]
    assert client.post("/api/v1/bots", json={"name": "x"}).status_code == 422          # token missing
    assert TOKEN not in client.post("/api/v1/bots", json={"name": "", "token": TOKEN}).text   # validation errors do not echo input


def test_failed_telegram_verification_and_skip(env, monkeypatch):
    async def reject(token):
        raise ValueError("Telegram rejected the token or could not be reached (Unauthorized)")

    monkeypatch.setattr("app.api.v1.bots.verify_token", reject)
    client = env.client()
    refused = add(client)
    assert refused.status_code == 422 and "Unauthorized" in refused.json()["error"]["message"] and TOKEN not in refused.text
    assert add(client, verify=False).status_code == 201     # explicit offline add


def test_enable_disable_and_delete(env):
    client = env.client()
    bot_id = add(client).json()["data"]["id"]
    assert client.patch(f"/api/v1/bots/{bot_id}", json={"enabled": False}).json()["data"]["enabled"] is False
    assert client.patch("/api/v1/bots/999", json={"enabled": True}).status_code == 404
    client.post(f"/api/v1/bots/{bot_id}/users", json={"username": "friend_one"})
    assert client.delete(f"/api/v1/bots/{bot_id}").json()["data"] == {"deleted": bot_id}
    assert client.get("/api/v1/bots").json()["data"] == []
    assert client.delete(f"/api/v1/bots/{bot_id}").status_code == 404


def test_whitelist_level_expiry_and_validation(env):
    client = env.client()
    bot_id = add(client).json()["data"]["id"]
    url = f"/api/v1/bots/{bot_id}/users"
    made = client.post(url, json={"username": "@Friend_One", "level": "trader", "days": 7})
    assert made.status_code == 201
    user = made.json()["data"]
    assert user["username"] == "friend_one" and user["level"] == "trader" and user["registered"] is False and user["expired"] is False
    assert datetime.fromisoformat(user["expires_at"]) > datetime.now(UTC)
    assert client.post(url, json={"username": "friend_one"}).status_code == 422                 # duplicate
    assert client.post(url, json={"username": "x"}).status_code == 422                          # too short
    assert client.post(url, json={"username": "valid_name", "level": "root"}).status_code == 422
    assert client.post(url, json={"username": "valid_name", "days": 0}).status_code == 422
    assert client.post("/api/v1/bots/999/users", json={"username": "valid_name"}).status_code == 404
    patched = client.patch(f"{url}/friend_one", json={"level": "admin", "clear_expiry": True}).json()["data"]
    assert patched["level"] == "admin" and patched["expires_at"] is None
    assert client.patch(f"{url}/friend_one", json={"muted": True}).json()["data"]["muted"] is True
    assert client.patch(f"{url}/ghost_user", json={"level": "viewer"}).status_code == 404
    assert [u["username"] for u in client.get(url).json()["data"]] == ["friend_one"]
    assert client.delete(f"{url}/friend_one").status_code == 200 and client.delete(f"{url}/friend_one").status_code == 404


def test_rules_crud_and_validation(env):
    client = env.client()
    bot_id = add(client).json()["data"]["id"]
    uid = client.post(f"/api/v1/bots/{bot_id}/users", json={"username": "friend_one"}).json()["data"]["id"]
    url = f"/api/v1/bots/{bot_id}/rules"
    rule = client.post(url, json={"name": "strong sol", "kind": "consensus_signal", "params": {"min_level": "strong", "chains": ["sol"]}})
    assert rule.status_code == 201 and rule.json()["data"]["params"] == {"min_level": "strong", "chains": ["sol"]}
    scoped = client.post(url, json={"name": "mine", "kind": "early_entry", "params": {"min_score": 75}, "bot_user_id": uid})
    assert scoped.json()["data"]["bot_user_id"] == uid
    for body in ({"name": "x", "kind": "nope"}, {"name": "x", "kind": "early_entry", "params": {"min_score": 900}},
                 {"name": "x", "kind": "early_entry", "bot_user_id": 9999}):
        assert client.post(url, json=body).status_code == 422
    listing = client.get(url).json()
    assert len(listing["data"]) == 2 and "consensus_signal" in listing["meta"]["kinds"]
    rid = rule.json()["data"]["id"]
    assert client.delete(f"{url}/{rid}").status_code == 200 and client.delete(f"{url}/{rid}").status_code == 404
    assert client.get("/api/v1/bots/999/rules").status_code == 404
