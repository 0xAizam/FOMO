"""Cross-cutting security guarantees: every route is protected, secrets never reach logs, inputs cannot become options."""

import logging

import pytest
from starlette.testclient import TestClient

from app.api.main import app
from app.providers.gmgn import GmgnClient, GmgnProviderError, _check_args
from app.utils.logging import RedactSecrets, redact
from tests.unit.test_api_v1 import Env, make_settings

BOT_TOKEN = "123456789:AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"
PUBLIC = {("POST", "/api/v1/auth/login"), ("POST", "/api/v1/auth/register"), ("POST", "/api/v1/auth/telegram")}   # register answers 403 while closed (the default)
OPEN_LEGACY = {"/", "/ui", "/health", "/docs", "/redoc", "/openapi.json"}


@pytest.fixture
def env(tmp_path, monkeypatch):
    environment = Env(tmp_path, monkeypatch)
    yield environment
    environment.close()


def concrete(path: str) -> str:
    import re

    return re.sub(r"\{[^}]+\}", "1", path)


def documented_routes():
    """(METHOD, path) of every documented route, from the OpenAPI schema (independent of FastAPI's internals)."""
    methods = {"get", "post", "put", "patch", "delete"}
    return [(m.upper(), path) for path, item in app.openapi()["paths"].items() for m in item if m in methods]


def test_every_v1_route_requires_authentication_from_a_remote_caller(env):
    remote = TestClient(app, client=("203.0.113.9", 5000), raise_server_exceptions=False)
    checked = 0
    for method, path in documented_routes():
        if not path.startswith("/api/v1") or (method, path) in PUBLIC:
            continue
        response = remote.request(method, concrete(path), json={})
        assert response.status_code in (401, 403), f"{method} {path} answered {response.status_code} to an anonymous remote caller"
        checked += 1
    assert checked >= 45      # the whole API was enumerated, not a handful


def test_every_legacy_route_requires_authentication_from_a_remote_caller(env):
    remote = TestClient(app, client=("203.0.113.9", 5000), raise_server_exceptions=False)
    checked = 0
    for method, path in documented_routes():
        if path.startswith("/api/v1") or path in OPEN_LEGACY:
            continue
        response = remote.request(method, concrete(path))
        assert response.status_code in (401, 403), f"{method} {path} answered {response.status_code} to an anonymous remote caller"
        checked += 1
    assert checked >= 25
    assert remote.get("/health").status_code == 200 and remote.get("/ui").status_code in (200, 404)  # shell and health stay open


def test_legacy_routes_stay_open_locally_and_reject_proxied_requests(env):
    client = env.client()
    assert client.get("/watchlist").status_code == 200
    assert client.get("/watchlist", headers={"X-Forwarded-For": "198.51.100.7"}).status_code == 403
    env.use(make_settings(api_auth_keys="owner-key-123"))
    assert client.get("/watchlist").status_code == 401
    assert client.get("/watchlist", headers={"Authorization": "Bearer owner-key-123"}).status_code == 200


def test_user_accounts_can_read_legacy_data_but_not_change_it(env):
    from app.services import accounts

    async def mk(session):
        await accounts.create_user(session, "alice", "correct horse battery", "user")

    env.run(mk)
    client = env.client()
    token = client.post("/api/v1/auth/login", json={"username": "alice", "password": "correct horse battery"}).json()["data"]["token"]
    remote = TestClient(app, client=("203.0.113.9", 5000), raise_server_exceptions=False)
    headers = {"Authorization": f"Bearer {token}"}
    assert remote.get("/watchlist", headers=headers).status_code == 200
    assert remote.post("/watchlist?chain=sol&address=" + "A" * 40, headers=headers).status_code == 403
    assert remote.delete("/watchlist/sol/" + "A" * 40, headers=headers).status_code == 403
    assert remote.get("/watchlist", headers={"Authorization": "Bearer sess_nope"}).status_code == 401


# ---------------------------------------------------------------- secrets in logs

def test_redaction_masks_bot_tokens_and_bearer_secrets():
    text = f"GET https://api.telegram.org/bot{BOT_TOKEN}/getMe failed; Authorization: Bearer abcdefghijklmnopqrstuvwxyz0123456789; sess_{'a' * 43}"
    cleaned = redact(text)
    assert BOT_TOKEN not in cleaned and "abcdefghijklmnopqrstuvwxyz0123456789" not in cleaned and "sess_aaaa" not in cleaned
    assert "[bot-token]" in cleaned and "api.telegram.org" in cleaned          # context stays readable
    assert redact("price 1234.56 at 12:30:45") == "price 1234.56 at 12:30:45"    # ordinary text is untouched


def test_log_filter_masks_message_arguments_and_exceptions(caplog):
    logger = logging.getLogger("secret-test")
    handler = logging.StreamHandler()
    records = []
    handler.emit = lambda record: records.append(handler.format(record))
    handler.setFormatter(logging.Formatter("%(message)s"))
    handler.addFilter(RedactSecrets())
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        logger.info("token is %s", BOT_TOKEN)
        try:
            raise RuntimeError(f"request to /bot{BOT_TOKEN}/sendMessage failed")
        except RuntimeError:
            logger.exception("send failed")
    finally:
        logger.removeHandler(handler)
    assert records and all(BOT_TOKEN not in r for r in records)
    assert any("[bot-token]" in r for r in records)


# ---------------------------------------------------------------- argument injection

def test_provider_arguments_cannot_become_options():
    _check_args(("market", "kline", "--chain", "sol", "--address", "So11111111111111111111111111111111111111112", "--from", "-5"))
    for bad in ("--help", "-x", "--config=/etc/passwd"):
        with pytest.raises(GmgnProviderError):
            _check_args(("token", "info", "--address", bad))
    with pytest.raises(GmgnProviderError):
        _check_args(("token", "info", "--address", "abc\nrm"))
    with pytest.raises(GmgnProviderError):
        _check_args(("token", "info", "--address", "abc\x00def"))


async def test_client_refuses_before_running_anything():
    client = GmgnClient(command="definitely-not-installed", auto_install=False)
    with pytest.raises(GmgnProviderError, match="Invalid argument"):
        await client.raw("token", "info", "--chain", "sol", "--address", "--help")


def test_wallet_and_track_inputs_reject_odd_characters(env):
    client = env.client()
    for bad in ("--help" + "a" * 20, "a b " * 8, "addr;rm -rf /" + "a" * 10, "../../etc/passwd" + "a" * 10):
        assert client.post(f"/api/v1/wallets/tracked?chain=sol&address={bad}").status_code == 422
    assert client.post("/api/v1/wallets/tracked?chain=sol&address=" + "A" * 40).status_code == 201


def test_install_redaction_covers_existing_handlers_once():
    from app.utils.logging import install_redaction

    handler = logging.StreamHandler()
    logging.getLogger("uvicorn.error").addHandler(handler)
    try:
        assert install_redaction() >= 1
        assert sum(isinstance(f, RedactSecrets) for f in handler.filters) == 1
        install_redaction()
        assert sum(isinstance(f, RedactSecrets) for f in handler.filters) == 1      # not stacked
    finally:
        logging.getLogger("uvicorn.error").removeHandler(handler)
