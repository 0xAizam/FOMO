import pytest

import app.providers.gmgn as _gmgn_module

# Keep the real implementations so the limiter's own tests can use them.
_REAL_RESERVE, _REAL_BAN = _gmgn_module._shared_reserve, _gmgn_module._shared_ban


@pytest.fixture(autouse=True)
def _isolated_gmgn_rate_limit(monkeypatch, tmp_path):
    """Tests must never touch the real cross-process GMGN rate-limit file (or a live ban)."""
    import app.providers.gmgn as gmgn

    monkeypatch.setattr(gmgn, "_RATE_FILE", tmp_path / "gmgn_rate.json")
    monkeypatch.setattr(gmgn, "_shared_reserve", lambda spacing: 0.0)
    monkeypatch.setattr(gmgn, "_shared_ban", lambda seconds: None)


@pytest.fixture
def real_limiter(monkeypatch, tmp_path):
    """The real cross-process limiter pointed at a temp file."""
    import app.providers.gmgn as gmgn

    monkeypatch.setattr(gmgn, "_RATE_FILE", tmp_path / "rate.json")
    return gmgn, _REAL_RESERVE, _REAL_BAN
