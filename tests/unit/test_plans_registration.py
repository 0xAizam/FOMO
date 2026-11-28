"""Self-registration, plans, usage limits and rate limiting."""

import pytest
from sqlalchemy import select

from app.config.settings import Settings
from app.database.models import AuditLog, User
from app.services import accounts, bot_crypto, plans
from app.utils.ratelimit import RateLimiter
from tests.unit.test_api_v1 import Env, make_settings

PASSWORD = "correct horse battery"
TOKENS = ["123456789:AbCdEfGhIjKlMnOpQrStUvWxYz0123456789", "987654321:ZyXwVuTsRqPoNmLkJiHgFeDcBa9876543210",
          "555555555:QwErTyUiOpAsDfGhJkLzXcVbNm1234567890", "444444444:PoIuYtReWqLkJhGfDsAzXcVbNm0987654321"]


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(bot_crypto, "DEFAULT_KEY_FILE", tmp_path / "bot.key")
    monkeypatch.setattr(bot_crypto, "_from_settings", lambda: None)
    monkeypatch.delenv("BOT_ENCRYPTION_KEY", raising=False)
    environment = Env(tmp_path, monkeypatch)
    environment.settings = make_settings()

    async def fake_verify(token):
        return {"username": "b" + token[:3], "telegram_id": int(token.split(":")[0])}

    monkeypatch.setattr("app.api.v1.bots.verify_token", fake_verify)
    for module in ("app.api.v1.bots", "app.api.v1.discovery", "app.api.v1.accounts"):
        monkeypatch.setattr(f"{module}.get_settings", lambda: environment.settings)
    yield environment
    environment.close()


def login(client, name, password=PASSWORD):
    return {"Authorization": "Bearer " + client.post("/api/v1/auth/login", json={"username": name, "password": password}).json()["data"]["token"]}


def test_rate_limiter_window_and_keys():
    limiter = RateLimiter(limit=3, window_seconds=10)
    assert [limiter.allow("a", now=t) for t in (0, 1, 2, 3)] == [True, True, True, False]
    assert limiter.allow("b", now=3) is True                       # another key has its own allowance
    assert limiter.allow("a", now=11.5) is True                    # the window slid past the first hits
    limiter.reset()
    assert limiter.allow("a", now=0) is True


def test_plan_limits_scale_for_premium_and_staff_are_unlimited():
    s = Settings(_env_file=None, database_url="sqlite+aiosqlite:///:memory:", max_bots_per_user=2, premium_limit_multiplier=5)
    assert plans.limits("free", s)["bots"] == 2 and plans.limits("premium", s)["bots"] == 10
    free = type("P", (), {"is_staff": False, "plan": "free"})()
    staff = type("P", (), {"is_staff": True, "plan": "free"})()
    assert plans.limit_for(free, "bots", s) == 2 and plans.limit_for(staff, "bots", s) is None
    assert set(plans.limits("free", s)) == set(plans.LIMIT_KEYS)


def test_registration_is_closed_by_default(env):
    client = env.client()
    r = client.post("/api/v1/auth/register", json={"username": "newbie_1", "password": PASSWORD})
    assert r.status_code == 403 and r.json()["error"]["code"] == "registration_disabled"

    async def count(session):
        return len((await session.scalars(select(User))).all())

    assert env.run(count) == 0


def test_open_registration_creates_free_accounts_only_and_is_rate_limited(env):
    env.settings.registration_enabled = True
    client = env.client()
    ok = client.post("/api/v1/auth/register", json={"username": "Newbie_1", "password": PASSWORD, "role": "admin", "plan": "premium"})
    assert ok.status_code == 201
    data = ok.json()["data"]
    assert data["username"] == "newbie_1" and data["role"] == "user" and data["plan"] == "free" and "password" not in ok.text   # extras are ignored
    assert client.post("/api/v1/auth/register", json={"username": "newbie_1", "password": PASSWORD}).status_code == 422          # taken
    assert client.post("/api/v1/auth/register", json={"username": "newbie_2", "password": "short"}).status_code == 422
    assert login(client, "newbie_1")
    for i in range(2):                                                   # 5 attempts per hour per address (three used above)
        assert client.post("/api/v1/auth/register", json={"username": f"extra_user_{i}", "password": PASSWORD}).status_code == 201
    limited = client.post("/api/v1/auth/register", json={"username": "one_more", "password": PASSWORD})
    assert limited.status_code == 429 and limited.json()["error"]["code"] == "rate_limited"

    async def audit(session):
        return [a.action for a in (await session.scalars(select(AuditLog))).all()]

    assert "registered" in env.run(audit)


def test_login_is_rate_limited_per_address(env):
    from app.api.v1 import accounts as accounts_api

    accounts_api.LOGIN_LIMITER.limit = 4
    try:
        client = env.client()
        codes = [client.post("/api/v1/auth/login", json={"username": "nobody_x", "password": "whatever long"}).status_code for _ in range(6)]
    finally:
        accounts_api.LOGIN_LIMITER.limit = 30
    assert codes == [401, 401, 401, 401, 429, 429]


def test_usage_endpoint_and_plan_enforcement(env):
    env.settings.max_bots_per_user = 1
    env.settings.max_rules_per_bot = 2
    env.settings.premium_limit_multiplier = 3
    client = env.client()

    async def mk(session):
        await accounts.create_user(session, "alice", PASSWORD)
        await accounts.create_user(session, "root_admin", PASSWORD, "admin")

    env.run(mk)
    alice, admin = login(client, "alice"), login(client, "root_admin")
    usage = client.get("/api/v1/auth/usage", headers=alice).json()["data"]
    assert usage["plan"] == "free" and usage["items"]["bots"] == {"used": 0, "limit": 1} and usage["items"]["rules_per_bot"]["limit"] == 2
    bot_id = client.post("/api/v1/bots", json={"name": "A", "token": TOKENS[0]}, headers=alice).json()["data"]["id"]
    refused = client.post("/api/v1/bots", json={"name": "A2", "token": TOKENS[1]}, headers=alice)
    assert refused.status_code == 422 and "free plan" in refused.json()["error"]["message"]
    rules = f"/api/v1/bots/{bot_id}/rules"
    for i in range(2):
        assert client.post(rules, json={"name": f"r{i}", "kind": "consensus_signal"}, headers=alice).status_code == 201
    over = client.post(rules, json={"name": "r3", "kind": "consensus_signal"}, headers=alice)
    assert over.status_code == 422 and "Rule limit" in over.json()["error"]["message"]
    assert client.get("/api/v1/auth/usage", headers=alice).json()["data"]["items"]["rules_per_bot"] == {"used": 2, "limit": 2}

    uid = next(u["id"] for u in client.get("/api/v1/admin/users", headers=admin).json()["data"] if u["username"] == "alice")
    assert client.patch(f"/api/v1/admin/users/{uid}", json={"plan": "gold"}, headers=admin).status_code == 422
    assert client.patch(f"/api/v1/admin/users/{uid}", json={"plan": "premium"}, headers=admin).json()["data"]["plan"] == "premium"
    alice = login(client, "alice")                                       # the plan is read at every request from the account
    assert client.get("/api/v1/auth/usage", headers=alice).json()["data"]["items"]["bots"]["limit"] == 3
    assert client.post("/api/v1/bots", json={"name": "A2", "token": TOKENS[1]}, headers=alice).status_code == 201
    assert client.post(rules, json={"name": "r3", "kind": "consensus_signal"}, headers=alice).status_code == 201
    admin_usage = client.get("/api/v1/auth/usage", headers=admin).json()["data"]
    assert admin_usage["unlimited"] is True and admin_usage["items"]["bots"]["limit"] is None
    assert client.post("/api/v1/bots", json={"name": "O", "token": TOKENS[2]}, headers=admin).status_code == 201


def test_only_a_user_row_can_ask_for_usage(env):
    assert env.client().get("/api/v1/auth/usage").status_code == 403         # the local owner has no account
