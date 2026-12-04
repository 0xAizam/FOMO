"""X / website / Telegram links in the token messages: parsed from what the token itself lists, cached, never guessed."""

from app.providers.public_markets import PublicMarkets
from app.services import token_socials as ts
from app.telegram.formatter import format_token_alert, social_line, token_links

TOK = "Tok1111111111111111111111111111111111111111"


def test_links_are_read_from_dexscreener_info_and_gmgn_links():
    info = {"websites": [{"url": "https://example.xyz/", "label": "Website"}],
            "socials": [{"type": "twitter", "url": "https://twitter.com/someone"}, {"type": "telegram", "url": "https://t.me/group"}, {"type": "discord", "url": "https://discord.gg/x"}]}
    assert ts.from_dexscreener_info(info) == {"x": "https://x.com/someone", "telegram": "https://t.me/group", "website": "https://example.xyz/"}
    assert ts.from_gmgn_links({"twitter_username": "@Handle_1", "website": "https://a.io", "telegram": ""}) == {"x": "https://x.com/Handle_1", "website": "https://a.io"}
    assert ts.from_dexscreener_info(None) == {} and ts.x_url("bad handle!") is None
    assert ts.clean_url("javascript:alert(1)") is None and ts.clean_url("https://ok.io/a b") is None


async def test_prefetch_caches_links_and_misses_and_a_failed_lookup_is_not_cached(monkeypatch):
    calls = []

    async def found(self, chain, addresses):
        calls.append(list(addresses))
        return {TOK.lower(): {"x": "https://x.com/tok"}}
    monkeypatch.setattr(PublicMarkets, "token_socials", found)
    other = "Oth" + "2" * 40
    await ts.prefetch([("sol", TOK), ("sol", other)])
    assert ts.cached("sol", TOK) == {"x": "https://x.com/tok"} and ts.cached("sol", other) == {} and len(calls) == 1
    await ts.prefetch([("sol", TOK), ("sol", other)])
    assert len(calls) == 1                                                     # both are cached now (one as "no links")

    async def failed(self, chain, addresses):
        return None
    monkeypatch.setattr(PublicMarkets, "token_socials", failed)
    third = "Thr" + "3" * 40
    await ts.prefetch([("sol", third)])
    assert third.lower() not in {k[1] for k in ts._cache}                      # a failed request is retried next time


def test_messages_show_only_the_links_the_token_has():
    assert social_line({}) == "" and social_line({"x": "https://x.com/a", "website": "https://a.io"}) == '🔗 <a href="https://x.com/a">X</a> · <a href="https://a.io">Website</a>'
    assert "🔗" not in token_links("sol", TOK)
    ts.remember("sol", TOK, {"x": "https://x.com/tok", "telegram": "https://t.me/tok"})
    assert token_links("sol", TOK).endswith('🔗 <a href="https://x.com/tok">X</a> · <a href="https://t.me/tok">Telegram</a>')
    assert "🔗" not in token_links("sol", TOK, socials=False)
    payload = {"type": "GMGN_HOT_TOKEN", "chain": "sol", "address": TOK, "symbol": "TOK", "text": "x"}
    assert "https://x.com/tok" in format_token_alert("GMGN_HOT_TOKEN", payload)
