"""Production monitoring: heartbeat, freshness, queues, providers, Prometheus text, access control."""

from datetime import UTC, datetime, timedelta

import pytest
from starlette.testclient import TestClient

from app.api.main import app
from app.database.models import AlertDelivery, FeedSnapshot, Signal
from app.services import monitoring, provider_health
from tests.unit.test_api_v1 import Env

NOW = datetime.now(UTC)


@pytest.fixture
def env(tmp_path, monkeypatch):
    provider_health.reset()
    environment = Env(tmp_path, monkeypatch)
    yield environment
    environment.close()
    provider_health.reset()


def seed(env, objects):
    async def go(session):
        session.add_all(objects)
        await session.commit()

    env.run(go)


def fresh_feeds():
    return [FeedSnapshot(key="hot_tokens", payload=[]), FeedSnapshot(key="smart_money_tokens", payload=[])]


def test_silent_worker_and_missing_feeds_are_reported_with_reasons(env):
    data = env.client().get("/api/v1/monitoring").json()["data"]
    assert data["status"] == "degraded" and data["worker"]["alive"] is False and data["worker"]["heartbeat_age_seconds"] is None
    assert any("worker has not reported" in r for r in data["reasons"]) and any("hot_tokens" in r for r in data["reasons"])
    assert data["schema"]["up_to_date"] is True and data["database"]["rows"]["bots"] == 0


def test_a_fresh_heartbeat_and_feeds_make_it_healthy_and_a_stale_one_does_not(env):
    seed(env, fresh_feeds())

    async def beat(session):
        await monitoring.beat(session, 4.2)

    env.run(beat)
    data = env.client().get("/api/v1/monitoring").json()["data"]
    assert data["worker"]["alive"] is True and data["worker"]["loop_seconds"] == 4.2 and data["worker"]["heartbeat_age_seconds"] < 30
    assert not any("worker" in r or "feed" in r for r in data["reasons"])

    async def collect_later(session):
        return await monitoring.collect(session, now=datetime.now(UTC) + timedelta(minutes=20))

    later = env.run(collect_later)
    assert later["worker"]["alive"] is False and later["status"] == "degraded"                     # the heartbeat went stale
    assert any("hot_tokens" in r for r in later["reasons"])


def test_queues_failed_deliveries_and_providers_show_up(env):
    seed(env, fresh_feeds() + [
        Signal(signal_key="s1", chain="sol", token_address="A" * 40, detected_at=NOW, level="strong", score=70, independent_buyers=3, status="pending"),
        Signal(signal_key="s2", chain="sol", token_address="B" * 40, detected_at=NOW, level="strong", score=70, independent_buyers=3, status="complete"),
        AlertDelivery(rule_id=1, bot_user_id=1, dedupe_key="k1", sent_at=NOW, status="failed"),
        AlertDelivery(rule_id=1, bot_user_id=1, dedupe_key="k2", sent_at=NOW, status="dead")])
    for _ in range(6):
        provider_health.record("gmgn", False, error="HTTP503")
    data = env.client().get("/api/v1/monitoring").json()["data"]
    assert data["queues"]["signals_pending"] == 1 and data["queues"]["alerts_retrying"] == 1 and data["queues"]["alerts_gave_up_24h"] == 1
    assert any("gave up" in r for r in data["reasons"]) and any("provider gmgn is down" in r for r in data["reasons"])


def test_prometheus_text_is_well_formed_and_carries_the_key_numbers(env):
    seed(env, fresh_feeds())
    provider_health.record("dexscreener", True, 120)
    text = env.client().get("/api/v1/metrics").text
    assert "# TYPE fomo_up gauge" in text and "fomo_up 0" in text and "fomo_worker_alive 0" in text
    assert 'fomo_provider_up{provider="dexscreener"} 1' in text and 'fomo_table_rows{table="bots"} 0' in text and "fomo_schema_up_to_date 1" in text
    for line in text.strip().splitlines():
        assert line.startswith("#") or len(line.rsplit(" ", 1)) == 2 and float(line.rsplit(" ", 1)[1]) is not None
    assert text.count("# HELP fomo_table_rows") == 1                                                # help text is not repeated per label set


def test_only_staff_can_read_monitoring_and_metrics(env):
    from app.services import accounts

    async def mk(session):
        await accounts.create_user(session, "alice", "correct horse battery")

    env.run(mk)
    client = env.client()
    token = client.post("/api/v1/auth/login", json={"username": "alice", "password": "correct horse battery"}).json()["data"]["token"]
    headers = {"Authorization": f"Bearer {token}"}
    for path in ("/api/v1/monitoring", "/api/v1/metrics"):
        assert client.get(path, headers=headers).status_code == 403
        assert TestClient(app, client=("203.0.113.9", 1)).get(path).status_code in (401, 403)
        assert client.get(path).status_code == 200                                                  # the local owner
