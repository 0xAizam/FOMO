"""People who are not on the access list get a clear warning that names who to contact - for every kind of message."""

from tests.unit.test_telegram_hub import Conversation, TelegramHub, settings


def hub(contact="AizaCT"):
    return TelegramHub(settings(telegram_bot_token="t", telegram_allowed_users="boss_user", telegram_access_contact=contact))


async def test_stranger_is_told_who_to_contact_for_commands_buttons_free_text_and_unknown_commands(monkeypatch):
    chat = Conversation(monkeypatch, hub())
    for text in ("/start", "/hot", "/check " + "A" * 40, "hello, is anyone there?", "/nonsense", "🔥 Hot", "0x" + "ab" * 20):
        reply = await chat.say("stranger_x", text)
        assert "private" in reply and "not on the access list" in reply, text
        assert "@AizaCT" in reply and "send a message to" in reply, text


async def test_the_warning_is_html_safe_and_a_leading_at_sign_in_the_setting_is_fine(monkeypatch):
    chat = Conversation(monkeypatch, hub(contact="@Aiza<CT>"))
    reply = await chat.say("stranger_x", "hi")
    assert "@Aiza&lt;CT&gt;" in reply and "@@" not in reply and "<CT>" not in reply


async def test_without_a_contact_the_warning_still_says_the_bot_is_private(monkeypatch):
    reply = await Conversation(monkeypatch, hub(contact="")).say("stranger_x", "hi")
    assert "private" in reply and "@" not in reply


async def test_people_on_the_list_are_not_warned_and_chat_normally(monkeypatch):
    chat = Conversation(monkeypatch, hub())
    assert "Registered" in await chat.say("boss_user", "/start")
    assert "not on the access list" not in await chat.say("boss_user", "/help")
    assert await chat.say("boss_user", "just some free text") == ""        # allowed users are left alone, no spam


async def test_a_user_removed_from_the_list_gets_the_warning_afterwards(monkeypatch):
    h = hub()
    chat = Conversation(monkeypatch, h)
    await chat.say("boss_user", "/adduser @friend_one")
    assert "Registered" in await chat.say("friend_one", "/start")
    await chat.say("boss_user", "/removeuser @friend_one")
    reply = await chat.say("friend_one", "/hot")
    assert "not on the access list" in reply and "@AizaCT" in reply


async def test_extra_bots_use_the_same_contact_and_expired_users_get_their_own_message(tmp_path, monkeypatch):
    from datetime import UTC, datetime, timedelta

    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.database.migrate import ensure_schema
    from app.services import bot_crypto
    from app.services import bots as svc
    from app.telegram.platform import PlatformBotHub

    monkeypatch.setattr(bot_crypto, "DEFAULT_KEY_FILE", tmp_path / "k.key")
    monkeypatch.setattr(bot_crypto, "_from_settings", lambda: None)
    url = f"sqlite+aiosqlite:///{tmp_path / 'd.db'}"
    await ensure_schema(url, backup=False)
    engine = create_async_engine(url)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    token = "123456789:AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"
    async with factory() as s:
        bot = await svc.add_bot(s, "B", token)
        await svc.add_user(s, bot.id, "friend_one", "viewer", datetime.now(UTC) + timedelta(minutes=30))
    extra = PlatformBotHub(settings(telegram_access_contact="AizaCT"), factory, bot.id, token)
    await extra.load_chats()
    chat = Conversation(monkeypatch, extra)
    stranger = await chat.say("stranger_x", "hello")
    assert "not on the access list" in stranger and "@AizaCT" in stranger
    extra.users["friend_one"]["expires_at"] = datetime.now(UTC) - timedelta(seconds=1)
    assert "expired" in (await chat.say("friend_one", "hello")).lower()
    await engine.dispose()
