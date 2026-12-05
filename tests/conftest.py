import os

# Tests must NEVER touch the real database: point the app at a throwaway file BEFORE anything
# imports the settings or creates the engine (environment variables beat the .env file).
os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///./.pytest-fomo.db"
os.environ["AUTO_MIGRATE"] = "true"
os.environ["MIGRATION_BACKUP"] = "false"  # the throwaway test database needs no backups

import pytest  # noqa: E402

import app.providers.gmgn as _gmgn_module  # noqa: E402
from app.providers.public_markets import PublicMarkets

# Keep the real implementations so dedicated tests can use them.
_REAL_RESERVE, _REAL_BAN = _gmgn_module._shared_reserve, _gmgn_module._shared_ban
_REAL_FIND_TOKEN = PublicMarkets.find_token


@pytest.fixture(autouse=True)
def _isolated_gmgn_rate_limit(monkeypatch, tmp_path):
    """Tests must never touch the real cross-process GMGN rate-limit file (or a live ban)."""
    import app.providers.gmgn as gmgn

    monkeypatch.setattr(gmgn, "_RATE_FILE", tmp_path / "gmgn_rate.json")
    monkeypatch.setattr(gmgn, "_shared_reserve", lambda spacing: 0.0)
    monkeypatch.setattr(gmgn, "_shared_ban", lambda seconds: None)


@pytest.fixture(autouse=True)
def _no_real_network_lookups(monkeypatch):
    """Contract lookups must not hit DexScreener from tests; override per test when needed."""

    async def nothing(self, address):
        return None

    monkeypatch.setattr(PublicMarkets, "find_token", nothing)


@pytest.fixture
def real_limiter(monkeypatch, tmp_path):
    """The real cross-process limiter pointed at a temp file."""
    import app.providers.gmgn as gmgn

    monkeypatch.setattr(gmgn, "_RATE_FILE", tmp_path / "rate.json")
    return gmgn, _REAL_RESERVE, _REAL_BAN


@pytest.fixture
def real_find_token():
    return _REAL_FIND_TOKEN


@pytest.fixture(autouse=True)
def _fresh_rate_limiters():
    """The login / sign-up limiters are per process; every test starts with a clean allowance."""
    from app.api.v1 import accounts as accounts_api

    accounts_api.LOGIN_LIMITER.reset()
    accounts_api.REGISTER_LIMITER.reset()
    yield


@pytest.fixture(autouse=True)
def _no_live_market_lookup(monkeypatch):
    """Alerts fill a missing market cap from DexScreener / GeckoTerminal; tests stay offline."""
    from app.services.alert_service import AlertService

    async def offline(chain, address):
        return {}
    monkeypatch.setattr(AlertService, "_live_market", staticmethod(offline))


@pytest.fixture(autouse=True)
def _no_real_social_lookups(monkeypatch):
    """Token messages look up X / website / Telegram links on DexScreener; tests stay offline and start with an empty cache."""
    from app.services import token_socials

    async def offline(self, chain, addresses):
        return None
    monkeypatch.setattr(PublicMarkets, "token_socials", offline)
    token_socials._cache.clear()


@pytest.fixture(autouse=True)
def _fresh_signal_scan_memory():
    """The signal scan remembers tokens rated critical for 30 minutes (module state); every test starts without that memory."""
    from app.services import signals

    signals._RISKY_UNTIL.clear()
