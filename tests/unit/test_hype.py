"""Hype from sources that need no X key: scoring maths, tweet links, embed sampling, DexScreener parsing, the ranking and the API."""

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app.analyzers import hype as hy
from app.services import hype as svc
from tests.unit.test_api_v1 import Env

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
TOK = "HypeTok" + "1" * 36


def sample(minutes_ago, likes, replies):
    return {"t": (NOW - timedelta(minutes=minutes_ago)).isoformat(), "likes": likes, "replies": replies}


def test_velocity_needs_two_samples_and_measures_growth_per_hour():
    assert hy.post_velocity([]) is None and hy.post_velocity([sample(0, 10, 1)]) is None
    assert hy.post_velocity([sample(60, 100, 10), sample(0, 220, 20)]) == pytest.approx(140.0)         # (220+40)-(100+20)=140 in one hour
    assert hy.post_velocity([sample(600, 0, 0), sample(60, 100, 0), sample(0, 100, 0)], max_hours=2) == pytest.approx(0.0)
    assert hy.post_velocity([sample(0, 5, 0), sample(0, 9, 0)]) is None                                  # no time between samples


def test_score_combines_sources_marks_missing_ones_and_never_counts_unknown_as_zero_hype():
    nothing = hy.score_hype({"seen": {"dexscreener": True, "x_search": False}})
    assert nothing["score"] == 0 and nothing["level"] == "none" and nothing["unknown_sources"] == ["x_search"]
    paid = hy.score_hype({"boosts_active": 100, "fresh_boost_hours": 1, "links": {"twitter": "x", "telegram": "t", "website": "w"}})
    assert paid["level"] == "medium" and any("paid promotion" in e for e in paid["evidence"]) and "Paid boosts" in paid["organic_share_note"]
    organic = hy.score_hype({"gmgn_rank": 1, "tweets": [{"engagement": 5000, "velocity": 900}]})
    assert organic["level"] == "high" and {c["source"] for c in organic["components"]} == {"searches", "x_posts"}
    waiting = hy.score_hype({"tweets": [{"engagement": 300, "velocity": None}]})
    assert waiting["score"] == 0 and "needs a second sample" in waiting["evidence"][0]
    assert hy.score_hype({"boosts_active": 10000, "gmgn_rank": 1, "fresh_boost_hours": 0, "tweets": [{"engagement": 1, "velocity": 1e9}], "links": {"twitter": 1}})["score"] == 100.0


def test_tweet_links_are_parsed_strictly():
    assert svc.parse_tweet_url("https://x.com/jack/status/20") == ("jack", "20")
    assert svc.parse_tweet_url("see https://twitter.com/Some_User/status/1795503580547129500?s=20 now") == ("Some_User", "1795503580547129500")
    assert svc.parse_tweet_url("https://x.com/jack") is None
    assert svc.parse_tweet_url("hello") is None


def transport(tweets, boosts=None, profiles=None, gone=()):
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("tweet-result"):
            tid = request.url.params["id"]
            if tid in gone or tid not in tweets:
                return httpx.Response(200, content=b"")
            return httpx.Response(200, json={"id_str": tid, "text": "gm $WIF", "user": {"screen_name": "alpha"}, "favorite_count": tweets[tid][0], "conversation_count": tweets[tid][1],
                                             "created_at": "2026-12-02T10:00:00.000Z"})
        if "token-boosts" in path:
            return httpx.Response(200, json=boosts or [])
        if "token-profiles" in path:
            return httpx.Response(200, json=profiles or [])
        if "/tokens/v1/" in path:
            return httpx.Response(200, json=[{"baseToken": {"symbol": "NEWT"}}])
        return httpx.Response(404)
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.fixture
def env(tmp_path, monkeypatch):
    environment = Env(tmp_path, monkeypatch)
    yield environment
    environment.close()


def test_dexscreener_boosts_profiles_and_the_first_pass_is_not_called_fresh(env):
    boosts = [{"chainId": "solana", "tokenAddress": TOK, "totalAmount": 40}, {"chainId": "unknownchain", "tokenAddress": "x", "totalAmount": 5}]
    profiles = [{"chainId": "solana", "tokenAddress": TOK, "links": [{"type": "twitter", "url": "https://x.com/proj"}, {"label": "Website", "url": "https://p.io"}], "description": "a token"}]

    async def run(session):
        async with transport({}, boosts, profiles) as c:
            first = await svc.refresh(session, c, None, NOW)
            r1 = await svc.ranking(session, NOW)
            second = await svc.refresh(session, c, None, NOW + timedelta(minutes=10))
            return first, r1, second

    first, r1, second = env.run(run)
    assert first["tokens"] == 1 and first["dexscreener"] is True                               # an unsupported chain is ignored
    item = r1["items"][0]
    assert item["symbol"] == "NEWT" and item["boosts_active"] == 40 and item["links"] == {"twitter": "https://x.com/proj", "website": "https://p.io"}
    assert not any("last 3 hours" in e for e in item["evidence"])                              # first pass: freshness unknown, not "just now"
    assert r1["sources"]["x_search"] is False and any("X API key" in x for x in r1["limits"])


def test_followed_posts_are_sampled_and_their_growth_raises_the_score(env):
    async def run(session):
        async with transport({"111": (100, 10)}) as c:
            post = await svc.add_post(session, c, "https://x.com/alpha/status/111", "sol", TOK, now=NOW)
            with pytest.raises(ValueError, match="already"):
                await svc.add_post(session, c, "https://x.com/alpha/status/111", "sol", TOK, now=NOW)
            with pytest.raises(ValueError, match="not a link"):
                await svc.add_post(session, c, "https://example.com", "sol", TOK)
            with pytest.raises(ValueError, match="did not serve"):
                await svc.add_post(session, c, "https://x.com/alpha/status/999", "sol", TOK)
        async with transport({"111": (400, 60)}) as c:
            n = await svc.sample_posts(session, c, NOW + timedelta(hours=1), min_gap_minutes=0)
        post.samples[0]["t"] = (NOW).isoformat()
        await session.commit()
        return post.author, n, await svc.ranking(session, NOW + timedelta(hours=1))

    author, n, r = env.run(run)
    assert author == "alpha" and n == 1
    tw = r["items"][0]["tweets"][0]
    assert tw["likes"] == 400 and tw["replies"] == 60 and tw["velocity"] is not None and tw["velocity"] > 100
    assert r["items"][0]["level"] in ("low", "medium", "high") and r["sources"]["x_posts"] is True


def test_a_post_that_disappears_is_marked_unavailable_not_deleted(env):
    async def run(session):
        async with transport({"222": (5, 0)}) as c:
            await svc.add_post(session, c, "https://x.com/a/status/222", "sol", TOK, now=NOW)
        async with transport({}, gone=("222",)) as c:
            await svc.sample_posts(session, c, NOW + timedelta(hours=2), min_gap_minutes=0)
        return (await svc.ranking(session, NOW))["items"][0]["tweets"][0]["status"]

    assert env.run(run) == "unavailable"


def test_api_follow_list_and_remove(env, monkeypatch):
    async def fake_add(session, client, url, chain, token):
        return await real_add(session, transport({"333": (7, 1)}), url, chain, token)

    real_add = svc.add_post
    monkeypatch.setattr(svc, "add_post", fake_add)
    client = env.client()
    created = client.post("/api/v1/hype/posts", json={"url": "https://x.com/a/status/333", "chain": "sol", "token_address": TOK})
    assert created.status_code == 201 and created.json()["data"]["author"] == "alpha"
    posts = client.get("/api/v1/hype/posts").json()["data"]
    assert len(posts) == 1 and posts[0]["likes"] == 7
    ranking = client.get("/api/v1/hype").json()["data"]
    assert ranking["items"][0]["address"] == TOK and ranking["sources"]["x_posts"] is True
    assert client.post("/api/v1/hype/posts", json={"url": "nope", "chain": "sol", "token_address": TOK}).status_code == 422
    assert client.delete(f"/api/v1/hype/posts/{posts[0]['id']}").status_code == 200 and client.delete("/api/v1/hype/posts/999").status_code == 404


def test_telegram_hype_messages_in_both_languages_label_paid_promotion():
    from app.telegram.formatter import format_hype
    from app.telegram.formatter_fa import RLM, format_hype_fa

    data = {"sources": {"dexscreener": True, "gmgn_searches": False, "x_posts": False}, "items": [
        {"chain": "sol", "address": TOK, "symbol": "NEWT", "score": 38.0, "level": "medium",
         "evidence": ["DexScreener boost amount 100 (paid promotion, not organic)", "#2 in GMGN's hot searches right now", "links: twitter, website"]}]}
    en = format_hype(data)
    assert "TOKEN HYPE" in en and "NEWT" in en and "paid promotion" in en and "✅ DexScreener" in en and "❌ GMGN searches" in en and "X API key" in en
    fa = format_hype_fa(data)
    assert "هایپ توکن‌ها" in fa and "تبلیغ پولی" in fa and "رتبه 2" in fa and "لینک‌ها" in fa and "کلید API" in fa
    assert all(line.startswith(RLM) for line in fa.split("\n") if line)
    assert "Nothing to show yet" in format_hype({"sources": {}, "items": []})
