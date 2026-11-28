"""Accounts, tokens, tenant isolation and the admin API."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from starlette.testclient import TestClient

from app.api.main import app
from app.database.models import AuditLog, AuthToken, User
from app.services import accounts, bot_crypto
from tests.unit.test_api_v1 import Env, make_settings

PASSWORD = "correct horse battery"
TOKEN1 = "123456789:AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"
TOKEN2 = "987654321:ZyXwVuTsRqPoNmLkJiHgFeDcBa9876543210"
TOKEN3 = "555555555:QwErTyUiOpAsDfGhJkLzXcVbNm1234567890"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(bot_crypto, "DEFAULT_KEY_FILE", tmp_path / "bot.key")
    monkeypatch.setattr(bot_crypto, "_from_settings", lambda: None)
    monkeypatch.delenv("BOT_ENCRYPTION_KEY", raising=False)
    environment = Env(tmp_path, monkeypatch)
    environment.settings = make_settings()
    monkeypatch.setattr("app.api.v1.bots.get_settings", lambda: environment.settings)

    async def fake_verify(token):
        return {"username": "b" + token[:3], "telegram_id": int(token.split(":")[0])}

    monkeypatch.setattr("app.api.v1.bots.verify_token", fake_verify)
    yield environment
    environment.close()


def make_user(env, name="alice", password=PASSWORD, role="user"):
    async def go(session):
        return (await accounts.create_user(session, name, password, role)).id

    return env.run(go)


def login(client, name="alice", password=PASSWORD):
    r = client.post("/api/v1/auth/login", json={"username": name, "password": password})
    return r


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------- passwords / service

def test_password_hashing_and_policy():
    stored = accounts.hash_password(PASSWORD)
    assert stored.startswith("scrypt$") and PASSWORD not in stored and accounts.hash_password(PASSWORD) != stored   # salted
    assert accounts.verify_password(PASSWORD, stored) and not accounts.verify_password("wrong password!", stored)
    assert not accounts.verify_password(PASSWORD, "garbage") and not accounts.verify_password(PASSWORD, "")
    for bad in ("short", "alice", "1234567890"):
        with pytest.raises(accounts.AccountError):
            accounts.check_password_policy("alice", bad)


def test_create_user_validation(env):
    make_user(env)

    async def attempts(session):
        for args in (("ab", PASSWORD), ("Bad Name", PASSWORD), ("alice", PASSWORD), ("carol", "short"), ("carol", PASSWORD, "root")):
            with pytest.raises(accounts.AccountError):
                await accounts.create_user(session, *args)
        assert (await accounts.create_user(session, "Carol.99", PASSWORD)).username == "carol.99"

    env.run(attempts)


# ---------------------------------------------------------------- login

def test_login_issues_a_token_that_works_and_is_stored_hashed(env):
    make_user(env)
    client = env.client()
    r = login(client)
    assert r.status_code == 200
    token = r.json()["data"]["token"]
    assert token.startswith("sess_") and "password_hash" not in r.text and PASSWORD not in r.text
    me = client.get("/api/v1/auth/me", headers=bearer(token)).json()["data"]
    assert me["role"] == "user" and me["via"] == "token" and me["account"]["username"] == "alice"

    async def stored(session):
        return (await session.scalars(select(AuthToken))).one()

    row = env.run(stored)
    assert token not in row.token_hash and row.token_hash == accounts.hash_token(token) and row.kind == "session"


def test_wrong_login_is_generic_audited_and_locks_after_five_tries(env):
    make_user(env)
    client = env.client()
    unknown = login(client, "nobody_here", PASSWORD)
    wrong = login(client, "alice", "wrong password!")
    assert unknown.status_code == wrong.status_code == 401 and unknown.json()["error"]["message"] == wrong.json()["error"]["message"]
    for _ in range(4):
        login(client, "alice", "wrong password!")
    locked = login(client, "alice", PASSWORD)           # correct password but now locked
    assert locked.status_code == 401 and "too many" in locked.json()["error"]["message"]

    async def unlock_and_read(session):
        user = await accounts.get_by_name(session, "alice")
        assert user.locked_until is not None
        user.locked_until = datetime.now(UTC) - timedelta(seconds=1)
        await session.commit()
        return [a.action for a in (await session.scalars(select(AuditLog))).all()]

    actions = env.run(unlock_and_read)
    assert actions.count("login_failed") >= 6
    assert login(client).status_code == 200            # lock expired, counters reset


def test_disabled_user_cannot_login_and_tokens_die(env):
    make_user(env)
    client = env.client()
    token = login(client).json()["data"]["token"]

    async def disable(session):
        user = await accounts.get_by_name(session, "alice")
        user.disabled = True
        await session.commit()

    env.run(disable)
    assert client.get("/api/v1/auth/me", headers=bearer(token)).status_code == 401
    assert login(client).status_code == 401


def test_logout_revokes_and_expired_or_garbage_tokens_are_refused(env):
    make_user(env)
    client = env.client()
    token = login(client).json()["data"]["token"]
    assert client.post("/api/v1/auth/logout", headers=bearer(token)).status_code == 200
    assert client.get("/api/v1/auth/me", headers=bearer(token)).status_code == 401
    token2 = login(client).json()["data"]["token"]

    async def expire(session):
        row = (await session.scalars(select(AuthToken).where(AuthToken.token_hash == accounts.hash_token(token2)))).one()
        row.expires_at = datetime.now(UTC) - timedelta(minutes=1)
        await session.commit()

    env.run(expire)
    assert client.get("/api/v1/auth/me", headers=bearer(token2)).status_code == 401
    assert client.get("/api/v1/auth/me", headers=bearer("sess_garbage")).status_code == 401


def test_api_keys_are_shown_once_listed_and_revocable(env):
    make_user(env)
    client = env.client()
    session_token = login(client).json()["data"]["token"]
    created = client.post("/api/v1/auth/tokens", json={"name": "my script", "days": 30}, headers=bearer(session_token))
    secret = created.json()["data"]["token"]
    assert created.status_code == 201 and secret.startswith("fomo_")
    listing = client.get("/api/v1/auth/tokens", headers=bearer(session_token))
    assert secret not in listing.text and any(t["name"] == "my script" and t["kind"] == "api" for t in listing.json()["data"])
    assert client.get("/api/v1/auth/me", headers=bearer(secret)).status_code == 200      # the API key authenticates
    tid = next(t["id"] for t in listing.json()["data"] if t["kind"] == "api")
    assert client.delete(f"/api/v1/auth/tokens/{tid}", headers=bearer(session_token)).status_code == 200
    assert client.get("/api/v1/auth/me", headers=bearer(secret)).status_code == 401
    assert client.delete("/api/v1/auth/tokens/9999", headers=bearer(session_token)).status_code == 404


def test_change_password_ends_sessions(env):
    make_user(env)
    client = env.client()
    token = login(client).json()["data"]["token"]
    assert client.post("/api/v1/auth/password", json={"current": "nope nope nope", "new": "another long pass"}, headers=bearer(token)).status_code == 401
    assert client.post("/api/v1/auth/password", json={"current": PASSWORD, "new": "short"}, headers=bearer(token)).status_code == 422
    assert client.post("/api/v1/auth/password", json={"current": PASSWORD, "new": "another long pass"}, headers=bearer(token)).status_code == 200
    assert client.get("/api/v1/auth/me", headers=bearer(token)).status_code == 401
    assert login(client).status_code == 401 and login(client, password="another long pass").status_code == 200


def test_owner_has_no_account_for_account_endpoints(env):
    client = env.client()
    assert client.get("/api/v1/auth/me").json()["data"] == {"role": "owner", "via": "loopback", "account": None}
    assert client.get("/api/v1/auth/tokens").status_code == 403


# ---------------------------------------------------------------- access control

def test_remote_caller_needs_a_token_but_a_valid_account_token_is_enough(env):
    make_user(env)
    token = login(env.client()).json()["data"]["token"]
    remote = TestClient(app, client=("203.0.113.9", 5000))
    assert remote.get("/api/v1/auth/me").status_code == 403
    assert remote.get("/api/v1/auth/me", headers=bearer(token)).status_code == 200


def test_reverse_proxy_headers_disable_the_local_trust(env):
    client = env.client()
    assert client.get("/api/v1/auth/me").status_code == 200
    for header in ("X-Forwarded-For", "Forwarded", "X-Real-IP"):
        assert client.get("/api/v1/auth/me", headers={header: "198.51.100.7"}).status_code == 403


def test_with_api_keys_an_account_token_still_works_and_nothing_is_open(env):
    make_user(env)
    token = login(env.client()).json()["data"]["token"]
    env.use(make_settings(api_auth_keys="owner-key-123"))
    client = env.client()
    assert client.get("/api/v1/auth/me").status_code == 401
    assert client.get("/api/v1/auth/me", headers=bearer("owner-key-123")).json()["data"]["role"] == "owner"
    assert client.get("/api/v1/auth/me", headers=bearer(token)).json()["data"]["role"] == "user"


# ---------------------------------------------------------------- tenant isolation

def test_users_only_see_and_manage_their_own_bots(env):
    make_user(env, "alice")
    make_user(env, "bobby_b")
    client = env.client()
    a = bearer(login(client, "alice").json()["data"]["token"])
    b = bearer(login(client, "bobby_b").json()["data"]["token"])
    alice_bot = client.post("/api/v1/bots", json={"name": "A", "token": TOKEN1}, headers=a).json()["data"]
    assert alice_bot["owner_user_id"] is not None
    client.post("/api/v1/bots", json={"name": "B", "token": TOKEN2}, headers=b)
    assert [x["name"] for x in client.get("/api/v1/bots", headers=a).json()["data"]] == ["A"]
    assert [x["name"] for x in client.get("/api/v1/bots", headers=b).json()["data"]] == ["B"]
    bid = alice_bot["id"]
    for method, url, kw in (("get", f"/api/v1/bots/{bid}/users", {}), ("post", f"/api/v1/bots/{bid}/users", {"json": {"username": "friend_one"}}),
                            ("get", f"/api/v1/bots/{bid}/rules", {}), ("patch", f"/api/v1/bots/{bid}", {"json": {"enabled": False}}),
                            ("delete", f"/api/v1/bots/{bid}", {})):
        assert getattr(client, method)(url, headers=b, **kw).status_code == 404       # bob cannot even tell it exists
    assert client.post(f"/api/v1/bots/{bid}/users", json={"username": "friend_one"}, headers=a).status_code == 201
    assert len(client.get("/api/v1/bots").json()["data"]) == 2                          # the local owner sees every tenant


def test_bot_limit_per_account_and_audit_entries(env):
    make_user(env, "alice")
    env.settings.max_bots_per_user = 1
    client = env.client()
    a = bearer(login(client, "alice").json()["data"]["token"])
    assert client.post("/api/v1/bots", json={"name": "A", "token": TOKEN1}, headers=a).status_code == 201
    refused = client.post("/api/v1/bots", json={"name": "A2", "token": TOKEN2}, headers=a)
    assert refused.status_code == 422 and "limit" in refused.json()["error"]["message"] and TOKEN2 not in refused.text
    assert client.post("/api/v1/bots", json={"name": "Owner", "token": TOKEN3}).status_code == 201   # the owner has no limit
    audit = client.get("/api/v1/admin/audit?action=bot_added").json()
    assert audit["meta"]["pagination"]["total"] == 2 and all("token" not in (e["detail"] or "") for e in audit["data"])


# ---------------------------------------------------------------- admin panel

def test_admin_endpoints_need_staff(env):
    make_user(env, "alice")
    make_user(env, "root_admin", role="admin")
    client = env.client()
    user = bearer(login(client, "alice").json()["data"]["token"])
    admin = bearer(login(client, "root_admin").json()["data"]["token"])
    for url in ("/api/v1/admin/users", "/api/v1/admin/stats", "/api/v1/admin/audit"):
        assert client.get(url, headers=user).status_code == 403
        assert client.get(url, headers=admin).status_code == 200
        assert client.get(url).status_code == 200            # the local owner is staff


def test_admin_manages_accounts(env):
    make_user(env, "root_admin", role="admin")
    client = env.client()
    admin = bearer(login(client, "root_admin", PASSWORD).json()["data"]["token"])
    created = client.post("/api/v1/admin/users", json={"username": "dave_d", "password": PASSWORD}, headers=admin)
    assert created.status_code == 201 and created.json()["data"]["role"] == "user" and "password" not in created.text
    uid = created.json()["data"]["id"]
    assert client.post("/api/v1/admin/users", json={"username": "dave_d", "password": PASSWORD}, headers=admin).status_code == 422
    assert client.post("/api/v1/admin/users", json={"username": "erin_e", "password": "short"}, headers=admin).status_code == 422
    dave = bearer(login(client, "dave_d").json()["data"]["token"])
    assert client.patch(f"/api/v1/admin/users/{uid}", json={"role": "root"}, headers=admin).status_code == 422
    assert client.patch(f"/api/v1/admin/users/{uid}", json={"disabled": True}, headers=admin).json()["data"]["disabled"] is True
    assert client.get("/api/v1/auth/me", headers=dave).status_code == 401           # disabling ends the sessions
    client.patch(f"/api/v1/admin/users/{uid}", json={"disabled": False, "password": "a brand new secret"}, headers=admin)
    assert login(client, "dave_d").status_code == 401 and login(client, "dave_d", "a brand new secret").status_code == 200
    me = client.get("/api/v1/auth/me", headers=admin).json()["data"]["account"]["id"]
    assert client.patch(f"/api/v1/admin/users/{me}", json={"disabled": True}, headers=admin).status_code == 422
    assert client.delete(f"/api/v1/admin/users/{me}", headers=admin).status_code == 422
    assert client.delete("/api/v1/admin/users/9999", headers=admin).status_code == 404
    dave_token = bearer(login(client, "dave_d", "a brand new secret").json()["data"]["token"])
    client.post("/api/v1/bots", json={"name": "D", "token": TOKEN1}, headers=dave_token)
    blocked = client.delete(f"/api/v1/admin/users/{uid}", headers=admin)
    assert blocked.status_code == 422 and "owns 1 bot" in blocked.json()["error"]["message"]
    bot_id = client.get("/api/v1/bots", headers=dave_token).json()["data"][0]["id"]
    client.delete(f"/api/v1/bots/{bot_id}", headers=admin)
    assert client.delete(f"/api/v1/admin/users/{uid}", headers=admin).status_code == 200


def test_admin_stats_and_audit_never_contain_secrets(env):
    make_user(env, "root_admin", role="admin")
    client = env.client()
    admin = bearer(login(client, "root_admin").json()["data"]["token"])
    client.post("/api/v1/admin/users", json={"username": "dave_d", "password": PASSWORD}, headers=admin)
    stats = client.get("/api/v1/admin/stats", headers=admin).json()["data"]
    assert stats["users"] == 2 and stats["admins"] == 1 and stats["schema"]["up_to_date"] is True
    audit = client.get("/api/v1/admin/audit?limit=50", headers=admin)
    assert PASSWORD not in audit.text and "scrypt" not in audit.text and "sess_" not in audit.text
    actions = {e["action"] for e in audit.json()["data"]}
    assert {"login", "user_created"} <= actions
    assert client.get("/api/v1/admin/audit?actor=root_admin").json()["meta"]["pagination"]["total"] >= 2


def test_validation_errors_do_not_echo_passwords(env):
    client = env.client()
    r = client.post("/api/v1/auth/login", json={"username": "alice", "password": ""})
    assert r.status_code == 422 and PASSWORD not in r.text
    r = client.post("/api/v1/auth/login", json={"username": "a" * 90, "password": "super secret value"})
    assert r.status_code == 422 and "super secret value" not in r.text


def test_users_table_is_unique_by_name(env):
    make_user(env, "alice")

    async def count(session):
        return len((await session.scalars(select(User))).all())

    assert env.run(count) == 1
