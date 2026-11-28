"""Encrypted tokens, whitelist with levels/expiry, alert-rule delivery and the platform hub."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config.settings import Settings
from app.database.migrate import ensure_schema
from app.database.models import AlertDelivery, Bot, BotUser, EarlyEntry, Signal
from app.services import alert_rules, bot_crypto
from app.services import bots as svc
from app.telegram.platform import PlatformBotHub
from tests.unit.test_telegram_hub import Conversation

NOW = datetime.now(UTC)
TOKEN = "123456789:" + "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"[:35]
TOKEN2 = "987654321:" + "ZyXwVuTsRqPoNmLkJiHgFeDcBa9876543210"[:35]
SETTINGS = Settings(_env_file=None, database_url="sqlite+aiosqlite:///:memory:")


@pytest.fixture(autouse=True)
def key_file(tmp_path, monkeypatch):
    monkeypatch.setattr(bot_crypto, "DEFAULT_KEY_FILE", tmp_path / "bot.key")
    monkeypatch.delenv("BOT_ENCRYPTION_KEY", raising=False)
    monkeypatch.setattr(bot_crypto, "_from_settings", lambda: None)


@pytest.fixture
async def factory(tmp_path):
    url = f"sqlite+aiosqlite:///{tmp_path / 'bots.db'}"
    await ensure_schema(url, backup=False)
    engine = create_async_engine(url)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


# ---------------------------------------------------------------- crypto

def test_token_is_encrypted_and_roundtrips(tmp_path):
    blob = bot_crypto.encrypt_token(TOKEN)
    assert TOKEN not in blob and TOKEN.split(":")[1] not in blob
    assert bot_crypto.decrypt_token(blob) == TOKEN
    assert (tmp_path / "bot.key").exists()
    assert bot_crypto.fingerprint(TOKEN) != bot_crypto.fingerprint(TOKEN2) and TOKEN not in bot_crypto.fingerprint(TOKEN)


def test_wrong_key_cannot_decrypt_and_bad_key_is_reported(tmp_path, monkeypatch):
    blob = bot_crypto.encrypt_token(TOKEN)
    monkeypatch.setattr(bot_crypto, "DEFAULT_KEY_FILE", tmp_path / "other.key")
    with pytest.raises(bot_crypto.CryptoError):
        bot_crypto.decrypt_token(blob)
    monkeypatch.setenv("BOT_ENCRYPTION_KEY", "not-a-key")
    with pytest.raises(bot_crypto.CryptoError):
        bot_crypto.encrypt_token(TOKEN)


def test_token_format():
    assert bot_crypto.valid_token_format(TOKEN)
    for bad in ("", "abc", "123:short", "x" * 50, TOKEN.replace(":", "")):
        assert not bot_crypto.valid_token_format(bad)


# ---------------------------------------------------------------- service

async def test_add_bot_stores_only_ciphertext_and_never_returns_the_token(factory):
    async with factory() as s:
        bot = await svc.add_bot(s, "Main", TOKEN, username="my_bot")
        row = (await s.scalars(select(Bot))).one()
        assert TOKEN not in row.token_encrypted and row.token_fingerprint != TOKEN and row.telegram_id == 123456789
        public = svc.bot_dict(bot)
        assert TOKEN not in str(public) and "AbCdEf" not in str(public)
        assert svc.decrypt_bot_token(row) == TOKEN
        with pytest.raises(svc.BotError, match="already added"):
            await svc.add_bot(s, "Dup", TOKEN)
        with pytest.raises(svc.BotError, match="main bot"):
            await svc.add_bot(s, "Main2", TOKEN2, reserved_fingerprints={bot_crypto.fingerprint(TOKEN2)})
        with pytest.raises(svc.BotError):
            await svc.add_bot(s, "Bad", "nope")


async def test_whitelist_levels_expiry_and_cleanup(factory):
    async with factory() as s:
        bot = await svc.add_bot(s, "B", TOKEN)
        user = await svc.add_user(s, bot.id, "@Friend_One", "trader", NOW + timedelta(days=3))
        assert user.username == "friend_one" and svc.is_active(user) and svc.level_at_least("trader", "viewer")
        assert not svc.level_at_least("viewer", "trader")
        for args in (("x", "viewer"), ("friend_two", "root")):
            with pytest.raises(svc.BotError):
                await svc.add_user(s, bot.id, *args)
        with pytest.raises(svc.BotError, match="already"):
            await svc.add_user(s, bot.id, "friend_one")
        with pytest.raises(svc.BotError, match="future"):
            await svc.add_user(s, bot.id, "friend_three", expires_at=NOW - timedelta(days=1))
        await svc.update_user(s, bot.id, "friend_one", level="admin", clear_expiry=True)
        assert user.level == "admin" and user.expires_at is None
        with pytest.raises(LookupError):
            await svc.update_user(s, bot.id, "ghost_user", level="viewer")
        expired = BotUser(bot_id=bot.id, username="old_timer", level="viewer", expires_at=NOW - timedelta(hours=1))
        s.add(expired)
        await s.commit()
        assert not svc.is_active(expired) and svc.user_dict(expired)["expired"]
        rule = await svc.add_rule(s, bot.id, "r", "consensus_signal", {}, bot_user_id=user.id)
        assert await svc.remove_user(s, bot.id, "friend_one") and not await svc.remove_user(s, bot.id, "friend_one")
        assert await s.get(type(rule), rule.id) is None  # the user's rules go with the user


async def test_rule_validation(factory):
    assert svc.validate_rule("consensus_signal", {"min_level": "strong", "chains": ["SOL"]}) == {"min_level": "strong", "chains": ["sol"]}
    assert svc.validate_rule("early_entry", {}) == {"min_score": 60.0}
    for kind, params in (("nope", {}), ("consensus_signal", {"min_level": "huge"}), ("early_entry", {"min_score": 500}),
                         ("early_entry", {"min_score": True}), ("consensus_signal", {"chains": "sol"}), ("early_entry", {"x": 1})):
        with pytest.raises(svc.BotError):
            svc.validate_rule(kind, params)


async def test_delete_bot_removes_everything(factory):
    async with factory() as s:
        bot = await svc.add_bot(s, "B", TOKEN)
        user = await svc.add_user(s, bot.id, "friend_one")
        rule = await svc.add_rule(s, bot.id, "r", "consensus_signal", {})
        s.add(AlertDelivery(rule_id=rule.id, bot_user_id=user.id, dedupe_key="signal:1", sent_at=NOW))
        await s.commit()
        await svc.delete_bot(s, bot.id)
        for model in (Bot, BotUser, AlertDelivery):
            assert (await s.scalars(select(model))).all() == []
        with pytest.raises(LookupError):
            await svc.delete_bot(s, bot.id)


# ---------------------------------------------------------------- delivery

def signal(i, level="strong", chain="sol", minutes_ago=0):
    return Signal(signal_key=f"s{i}", chain=chain, token_address=f"TOK{i}", token_symbol=f"T{i}", detected_at=NOW - timedelta(minutes=minutes_ago),
                  level=level, score=75, independent_buyers=4, entry_price=0.01, status="pending", payload={"reasons": ["+30 voters"]})


class Outbox:
    def __init__(self, fail=False):
        self.sent, self.fail = [], fail

    async def __call__(self, bot_id, chat_id, text):
        if self.fail:
            return False
        self.sent.append((bot_id, chat_id, text))
        return True


async def make_bot(s, users):
    bot = await svc.add_bot(s, "B", TOKEN)
    out = {}
    for name, kw in users.items():
        u = await svc.add_user(s, bot.id, name, kw.get("level", "viewer"), kw.get("expires"))
        u.chat_id, u.muted = kw.get("chat", 1000 + len(out)), kw.get("muted", False)
        out[name] = u
    await s.commit()
    return bot, out


async def test_signal_rule_delivers_new_events_once_to_active_registered_users(factory):
    async with factory() as s:
        bot, users = await make_bot(s, {
            "friend_one": {}, "muted_one": {"muted": True}, "unstarted": {"chat": None},
            "expired_one": {"expires": NOW + timedelta(minutes=30)},
        })
        rule = await svc.add_rule(s, bot.id, "strong sol", "consensus_signal", {"min_level": "strong", "chains": ["sol"]})
        rule.created_at = NOW - timedelta(hours=1)
        old = signal(0, minutes_ago=120)   # before the rule: never delivered
        s.add_all([old, signal(1), signal(2, level="moderate"), signal(3, chain="bsc")])
        await s.commit()
        out = Outbox()
        stats = await alert_rules.dispatch(s, out, now=NOW)
        assert stats["sent"] == 2 and {c for _, c, _ in out.sent} == {users["friend_one"].chat_id, users["expired_one"].chat_id}
        assert all("T1" in t and "CONSENSUS SIGNAL" in t for _, _, t in out.sent)
        again = await alert_rules.dispatch(s, out, now=NOW)
        assert again["sent"] == 0 and again["skipped"] == 2
        later = await alert_rules.dispatch(s, out, now=NOW + timedelta(hours=1))  # expired_one lost access
        assert later["sent"] == 0
        s.add(signal(4))
        await s.commit()
        out2 = Outbox()
        await alert_rules.dispatch(s, out2, now=NOW + timedelta(hours=1))
        assert [c for _, c, _ in out2.sent] == [users["friend_one"].chat_id]


async def test_failed_sends_are_retried_not_marked_delivered(factory):
    async with factory() as s:
        bot, _ = await make_bot(s, {"friend_one": {}})
        rule = await svc.add_rule(s, bot.id, "r", "consensus_signal", {"min_level": "weak"})
        rule.created_at = NOW - timedelta(hours=1)
        s.add(signal(1))
        await s.commit()
        assert (await alert_rules.dispatch(s, Outbox(fail=True), now=NOW))["failed"] == 1
        row = (await s.scalars(select(AlertDelivery))).one()
        assert row.status == "failed" and row.attempts == 1 and row.last_error and row.next_retry_at is not None   # recorded, not delivered
        ok = Outbox()
        assert (await alert_rules.dispatch(s, ok, now=NOW))["skipped"] == 1 and ok.sent == []      # backoff: not retried immediately
        assert (await alert_rules.dispatch(s, ok, now=NOW + timedelta(minutes=2)))["retried"] == 1 and len(ok.sent) == 1
        assert (await s.scalars(select(AlertDelivery))).one().status == "sent"

        async def boom(*_):
            raise RuntimeError("telegram down")

        s.add(signal(2))
        await s.commit()
        assert (await alert_rules.dispatch(s, boom, now=NOW))["failed"] == 1  # an exception never escapes


async def test_user_scoped_rule_early_entries_and_disabled_bot(factory):
    async with factory() as s:
        bot, users = await make_bot(s, {"friend_one": {}, "friend_two": {}})
        mine = await svc.add_rule(s, bot.id, "mine", "early_entry", {"min_score": 70}, bot_user_id=users["friend_two"].id)
        mine.created_at = NOW - timedelta(hours=1)
        s.add_all([
            EarlyEntry(kind="entry", chain="sol", wallet="W" * 40, token_address="TOKX", token_symbol="TX", event_at=NOW,
                       delay_seconds=300, price_usd=1, status="partial", score=82, created_at=NOW),
            EarlyEntry(kind="entry", chain="sol", wallet="W" * 40, token_address="TOKY", token_symbol="TY", event_at=NOW,
                       delay_seconds=300, price_usd=1, status="partial", score=40, created_at=NOW),
            EarlyEntry(kind="exit", chain="sol", wallet="W" * 40, token_address="TOKZ", event_at=NOW, price_usd=1, status="partial",
                       score=95, created_at=NOW),
        ])
        await s.commit()
        out = Outbox()
        await alert_rules.dispatch(s, out, now=NOW)
        assert len(out.sent) == 1 and out.sent[0][1] == users["friend_two"].chat_id and "EARLY ENTRY" in out.sent[0][2]
        await svc.set_enabled(s, bot.id, False)
        s.add(EarlyEntry(kind="entry", chain="sol", wallet="W" * 40, token_address="TOKQ", event_at=NOW, delay_seconds=1,
                         price_usd=1, status="partial", score=99, created_at=NOW))
        await s.commit()
        out2 = Outbox()
        await alert_rules.dispatch(s, out2, now=NOW)
        assert out2.sent == []


# ---------------------------------------------------------------- hub

async def make_hub(factory, monkeypatch, users):
    async with factory() as s:
        bot = await svc.add_bot(s, "B", TOKEN)
        for name, (level, expires) in users.items():
            await svc.add_user(s, bot.id, name, level, expires)
    hub = PlatformBotHub(SETTINGS, factory, bot.id, TOKEN)
    await hub.load_chats()
    return hub, Conversation(monkeypatch, hub), bot


async def test_hub_whitelist_levels_expiry_and_empty_list_is_closed(factory, monkeypatch):
    hub, chat, bot = await make_hub(factory, monkeypatch, {
        "boss_user": ("admin", None), "trader_one": ("trader", None), "viewer_one": ("viewer", None),
        "soon_gone": ("viewer", NOW + timedelta(minutes=30)),
    })
    assert "private" in (await chat.say("stranger_x", "/start")).lower()
    assert "Registered" in await chat.say("boss_user", "/start") and "/setlevel" in chat.replies[-1]
    assert "Registered" in await chat.say("viewer_one", "/start") and "/setlevel" not in chat.replies[-1]
    assert "trader level" in await chat.say("viewer_one", "/watch " + "A" * 40)
    assert "trader level" not in await chat.say("trader_one", "/watch " + "A" * 40)
    assert "Admins only" in await chat.say("trader_one", "/users")
    assert "boss_user" in await chat.say("boss_user", "/users")
    async with factory() as s:
        assert {u.username: u.chat_id is not None for u in await svc.list_users(s, bot.id)}["viewer_one"]  # /start persisted
    expiring = hub.users["soon_gone"]
    expiring["expires_at"] = NOW - timedelta(seconds=1)   # time passes
    assert "expired" in (await chat.say("soon_gone", "/hot")).lower()
    async with factory() as s:
        for u in await svc.list_users(s, bot.id):
            await svc.remove_user(s, bot.id, u.username)
    await hub.refresh_users()
    assert "private" in (await chat.say("boss_user", "/hot")).lower()   # empty whitelist = nobody


async def test_hub_admin_manages_users_and_levels_through_the_bot(factory, monkeypatch):
    hub, chat, bot = await make_hub(factory, monkeypatch, {"boss_user": ("admin", None)})
    assert "added" in await chat.say("boss_user", "/adduser @New_Friend")
    async with factory() as s:
        added = (await svc.list_users(s, bot.id))[-1]
        assert added.username == "new_friend" and added.level == "viewer"
    assert "now <b>trader</b>" in await chat.say("boss_user", "/setlevel @new_friend trader 7")
    async with factory() as s:
        u = (await svc.list_users(s, bot.id))[-1]
        assert u.level == "trader" and u.expires_at is not None
    assert "Usage" in await chat.say("boss_user", "/setlevel @new_friend god")
    assert "days" in await chat.say("boss_user", "/setlevel @new_friend trader 0")
    assert "not on this bot" in await chat.say("boss_user", "/setlevel @nobody_here viewer")
    assert "cannot lower" in await chat.say("boss_user", "/setlevel @boss_user viewer")
    assert "admin of this bot" in await chat.say("boss_user", "/removeuser @boss_user")
    assert "removed" in await chat.say("boss_user", "/removeuser @new_friend")
    async with factory() as s:
        assert [u.username for u in await svc.list_users(s, bot.id)] == ["boss_user"]


async def test_hub_rules_commands(factory, monkeypatch):
    hub, chat, bot = await make_hub(factory, monkeypatch, {"boss_user": ("admin", None), "viewer_one": ("viewer", None),
                                                      "trader_one": ("trader", None)})
    assert "No alert rules" in await chat.say("boss_user", "/rules")
    assert "created" in await chat.say("boss_user", "/addrule signal strong sol")
    assert "created" in await chat.say("boss_user", "/addrule early 70")
    assert "Usage" in await chat.say("boss_user", "/addrule bogus")
    assert "trader level" in await chat.say("viewer_one", "/addrule signal")
    listing = await chat.say("boss_user", "/rules")
    assert "consensus_signal" in listing and "early_entry" in listing and "viewer_one" not in listing
    assert "No alert rules" in await chat.say("trader_one", "/rules")   # rules are per user
    async with factory() as s:
        rid = (await svc.list_rules(s, bot.id))[0].id
    assert "No such rule" in await chat.say("trader_one", f"/delrule {rid}")
    assert "removed" in await chat.say("boss_user", f"/delrule {rid}")
    assert "Usage" in await chat.say("boss_user", "/delrule abc")


def test_encryption_key_can_come_from_the_env_file_setting(tmp_path, monkeypatch):
    from cryptography.fernet import Fernet

    key = Fernet.generate_key().decode()
    monkeypatch.setattr(bot_crypto, "_from_settings", lambda: key)
    blob = bot_crypto.encrypt_token(TOKEN)
    assert not (tmp_path / "bot.key").exists()          # no key file is created when a key is configured
    assert Fernet(key.encode()).decrypt(blob.encode()).decode() == TOKEN
