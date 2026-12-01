"""Telegram Mini App sign-in: signature, expiry, access list, plain user role, and that remote callers still need the token."""

import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

import pytest
from starlette.testclient import TestClient

from app.api.main import app
from app.config.settings import get_settings
from app.database.models import FeedSnapshot
from app.services import telegram_webapp as tw
from tests.unit.test_api_v1 import Env

BOT = "123456789:AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"


def sign(user, token=BOT, auth_date=None, **extra):
    fields = {"auth_date": str(auth_date or int(time.time())), "query_id": "AAH", "user": json.dumps(user), **extra}
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    return urlencode({**fields, "hash": hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()})


def test_signature_expiry_and_tampering():
    user = {"id": 42, "username": "Alice"}
    assert tw.verify_init_data(sign(user), BOT)["id"] == 42
    for bad in (sign(user, token="999:other"), sign(user).replace("Alice", "Mallory"), "", "hash=abc", sign(user, auth_date=int(time.time()) - 90_000)):
        with pytest.raises(tw.WebAppError):
            tw.verify_init_data(bad, BOT)
    with pytest.raises(tw.WebAppError):                                                         # a date in the future is also refused
        tw.verify_init_data(sign(user, auth_date=int(time.time()) + 3600), BOT)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", BOT)
    monkeypatch.setenv("TELEGRAM_ALLOWED_USERS", "owner_admin")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "")
    get_settings.cache_clear()
    environment = Env(tmp_path, monkeypatch)
    yield environment
    environment.close()
    get_settings.cache_clear()


def post(client, init):
    return client.post("/api/v1/auth/telegram", json={"init_data": init})


def test_only_people_on_the_access_list_get_a_plain_user_session(env):
    async def add(session):
        session.add(FeedSnapshot(key="telegram_chats", payload={"users": ["friend_one"], "chats": []}))
        await session.commit()

    env.run(add)
    client = env.client()
    stranger = post(client, sign({"id": 7, "username": "stranger"}))
    assert stranger.status_code == 401 and "access list" in stranger.json()["error"]["message"]
    assert post(client, sign({"id": 1, "username": "x"}, token="1:wrong" + "a" * 30)).status_code == 401

    ok = post(client, sign({"id": 8, "username": "Friend_One"}))                                # added with the admin buttons
    assert ok.status_code == 200
    token = ok.json()["data"]["token"]
    headers = {"Authorization": f"Bearer {token}"}
    me = client.get("/api/v1/auth/me", headers=headers).json()["data"]
    assert me["role"] == "user" and me["account"]["username"] == "tg8"
    assert client.get("/api/v1/monitoring", headers=headers).status_code == 403               # never staff
    assert client.get("/api/v1/picks", headers=headers).status_code == 200

    admin = post(client, sign({"id": 9, "username": "owner_admin"}))                            # an admin of the bot is still only a user here
    assert admin.status_code == 200
    assert client.get("/api/v1/auth/me", headers={"Authorization": "Bearer " + admin.json()["data"]["token"]}).json()["data"]["role"] == "user"


def test_a_remote_visitor_without_a_token_is_still_refused(env):
    remote = TestClient(app, client=("203.0.113.9", 1))
    assert remote.get("/api/v1/picks").status_code in (401, 403)
    assert remote.get("/watchlist").status_code in (401, 403)
    assert remote.get("/ui").status_code == 200                                                 # the page itself carries no data


def test_an_empty_access_list_never_opens_a_public_page(env, monkeypatch):
    monkeypatch.setenv("TELEGRAM_ALLOWED_USERS", "")
    get_settings.cache_clear()
    assert post(env.client(), sign({"id": 5, "username": "anyone"})).status_code == 401


def test_app_command_text_and_hub_flag():
    from app.telegram.bot import HELP, TelegramHub
    from app.telegram.platform import PlatformBotHub

    assert "/app" in HELP and TelegramHub.webapp_enabled is True and PlatformBotHub.webapp_enabled is False
