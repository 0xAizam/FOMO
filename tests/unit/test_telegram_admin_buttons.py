"""The admin's buttons: add / remove users without typing commands (reply keyboard + inline buttons)."""

from datetime import UTC, datetime

from aiogram import Bot
from aiogram.types import CallbackQuery, Chat, Message, Update, User

from app.telegram.bot import TelegramHub
from tests.unit.test_telegram_hub import settings


class Chatter:
    """Feeds messages / button presses to the dispatcher and records everything the bot answers."""

    def __init__(self, monkeypatch, hub):
        self.hub, self.bot = hub, Bot(f"123456:{'A' * 35}")
        self.dispatcher = hub.build_dispatcher()
        self.sent: list[dict] = []          # messages the bot sent (text + markup)
        self.edits: list[dict] = []         # messages the bot edited
        self.toasts: list[tuple] = []       # callback answers
        self._id = 0

        async def answer(message_self, text, **kw):
            self.sent.append({"text": text, "markup": kw.get("reply_markup")})

        async def edit_text(message_self, text, **kw):
            self.edits.append({"text": text, "markup": kw.get("reply_markup")})

        async def cb_answer(query_self, text=None, show_alert=None, **kw):
            self.toasts.append((text, show_alert))

        monkeypatch.setattr(Message, "answer", answer)
        monkeypatch.setattr(Message, "edit_text", edit_text)
        monkeypatch.setattr(CallbackQuery, "answer", cb_answer)

    def _message(self, username, text):
        self._id += 1
        uid = abs(hash(username)) % 10**9 + 10**6
        return Message(message_id=self._id, date=datetime.now(UTC), text=text, chat=Chat(id=uid, type="private"),
                       from_user=User(id=uid, is_bot=False, first_name="x", username=username))

    async def say(self, username, text):
        self.sent.clear()
        message = self._message(username, text)
        await self.dispatcher.feed_update(self.bot, Update(update_id=self._id, message=message))
        return self.sent[-1] if self.sent else None

    async def press(self, username, data):
        self.sent.clear(), self.edits.clear(), self.toasts.clear()
        message = self._message(username, "panel")
        self._id += 1
        query = CallbackQuery(id=str(self._id), from_user=message.from_user, chat_instance="x", message=message, data=data)
        await self.dispatcher.feed_update(self.bot, Update(update_id=self._id, callback_query=query))


def hub():
    return TelegramHub(settings(telegram_bot_token="t", telegram_allowed_users="boss_user", telegram_access_contact="AizaCT"))


def buttons(markup):
    return [b.text for row in markup.keyboard for b in row] if hasattr(markup, "keyboard") else \
        [(b.text, b.callback_data) for row in markup.inline_keyboard for b in row]


async def test_only_the_admin_sees_the_user_buttons_under_the_chat(monkeypatch):
    chat = Chatter(monkeypatch, hub())
    admin_start = await chat.say("boss_user", "/start")
    assert {"👥 Users", "➕ Add user", "➖ Remove user"} <= set(buttons(admin_start["markup"]))
    assert "🔥 Hot" in buttons(admin_start["markup"])                   # the normal buttons are still there
    await chat.say("boss_user", "/adduser @friend_one")
    friend = await chat.say("friend_one", "/start")
    assert "➕ Add user" not in buttons(friend["markup"]) and "🔥 Hot" in buttons(friend["markup"])


async def test_add_user_button_asks_for_the_username_and_the_next_message_adds_it(monkeypatch):
    h = hub()
    chat = Chatter(monkeypatch, h)
    await chat.say("boss_user", "/start")
    prompt = await chat.say("boss_user", "➕ Add user")
    assert "Send the" in prompt["text"] and "/cancel" in prompt["text"]
    done = await chat.say("boss_user", "@New_Friend")
    assert "new_friend" in done["text"] and "added" in done["text"] and "new_friend" in h.dynamic_users
    again = await chat.say("boss_user", "just chatting")                  # no longer waiting: free text from an admin is ignored
    assert again is None


async def test_add_flow_rejects_bad_input_cancels_and_never_applies_to_other_people(monkeypatch):
    h = hub()
    chat = Chatter(monkeypatch, h)
    await chat.say("boss_user", "➕ Add user")
    bad = await chat.say("boss_user", "not a user!!")
    assert "not a valid" in bad["text"] and not h.dynamic_users
    await chat.say("boss_user", "➕ Add user")
    assert "Cancelled" in (await chat.say("boss_user", "/cancel"))["text"]
    assert await chat.say("boss_user", "friend_two") is None and "friend_two" not in h.dynamic_users
    await chat.say("boss_user", "➕ Add user")                           # a stranger cannot complete the admin's pending add
    stranger = await chat.say("stranger_x", "friend_three")
    assert "not on the access list" in stranger["text"] and "friend_three" not in h.dynamic_users
    dup = await (chat.say("boss_user", "/adduser @boss_user"))
    assert "already has access" in dup["text"]


async def test_users_panel_lists_people_with_remove_buttons_and_asks_before_removing(monkeypatch):
    h = hub()
    chat = Chatter(monkeypatch, h)
    await chat.say("boss_user", "/adduser @friend_one")
    await chat.say("boss_user", "/adduser @friend_two")
    panel = await chat.say("boss_user", "👥 Users")
    assert "friend_one" in panel["text"] and "boss_user" in panel["text"]
    actions = buttons(panel["markup"])
    assert ("❌ Remove friend_one", "rmu:friend_one") in actions and ("➕ Add user", "addu") in actions
    assert all("boss_user" not in c for _, c in actions)                  # an admin has no remove button
    assert (await chat.say("boss_user", "➖ Remove user"))["markup"] is not None

    await chat.press("boss_user", "rmu:friend_one")
    assert "Remove <b>friend_one</b>" in chat.edits[0]["text"] and "friend_one" in h.dynamic_users      # asked, nothing removed yet
    assert ("✅ Yes, remove", "rmy:friend_one") in buttons(chat.edits[0]["markup"])
    await chat.press("boss_user", "rmy:friend_one")
    assert "removed" in chat.edits[0]["text"] and "friend_one" not in h.dynamic_users and "friend_two" in h.dynamic_users
    assert ("❌ Remove friend_two", "rmu:friend_two") in buttons(chat.edits[0]["markup"])               # the panel refreshes
    await chat.press("boss_user", "rmn")
    assert "Access list" in chat.edits[0]["text"] and "friend_two" in h.dynamic_users


async def test_removed_people_are_locked_out_with_the_contact_message(monkeypatch):
    h = hub()
    chat = Chatter(monkeypatch, h)
    await chat.say("boss_user", "/adduser @friend_one")
    assert "Registered" in (await chat.say("friend_one", "/start"))["text"]
    await chat.press("boss_user", "rmy:friend_one")
    denied = await chat.say("friend_one", "/hot")
    assert "not on the access list" in denied["text"] and "@AizaCT" in denied["text"]


async def test_only_admins_can_use_the_buttons_even_if_they_forge_the_callback(monkeypatch):
    h = hub()
    chat = Chatter(monkeypatch, h)
    await chat.say("boss_user", "/adduser @friend_one")
    await chat.say("boss_user", "/adduser @friend_two")
    await chat.press("friend_one", "rmy:friend_two")                     # a normal user presses a remove button
    assert chat.toasts[0] == ("Admins only.", True) and "friend_two" in h.dynamic_users and chat.edits == []
    await chat.press("friend_one", "addu")
    assert chat.toasts[0][0] == "Admins only." and chat.sent == []
    await chat.press("stranger_x", "rmy:friend_two")
    assert chat.toasts[0][0] == "Admins only." and "friend_two" in h.dynamic_users
    assert "Admins only" in (await chat.say("friend_one", "➕ Add user"))["text"]
    assert "Admins only" in (await chat.say("friend_one", "👥 Users"))["text"]
    await chat.press("boss_user", "rmy:boss_user")                       # the admin list cannot be emptied through a forged button either
    assert "boss_user" in h.allowed_users


async def test_the_inline_add_button_starts_the_same_flow(monkeypatch):
    h = hub()
    chat = Chatter(monkeypatch, h)
    await chat.press("boss_user", "addu")
    assert "Send the" in chat.sent[0]["text"]
    assert "friend_four" in (await chat.say("boss_user", "friend_four"))["text"] and "friend_four" in h.dynamic_users
