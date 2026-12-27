"""Обработчики бота через настоящий Dispatcher с подменённым Bot API."""
import asyncio
import datetime

import pytest
from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.types import CallbackQuery, Chat, Message, Update, User

from bot.handlers import ProgressReporter, build_router
from database.database import Database
from fakes import FakeClient, page, unique_gift, user
from scanner.rate_limiter import RateLimiter
from scanner.scanner import ScanManager

OWNER = 42


def message(text, uid=OWNER, message_id=1):
    return Message(message_id=message_id, date=datetime.datetime.now(), text=text,
                   chat=Chat(id=uid, type="private"), from_user=User(id=uid, is_bot=False, first_name="o"))


class FakeSession(BaseSession):
    def __init__(self):
        super().__init__()
        self.calls = []

    async def make_request(self, bot, method, timeout=None):
        self.calls.append(method)
        if type(method).__name__ == "AnswerCallbackQuery":
            return True
        return message("ok", message_id=100).as_(bot)

    async def stream_content(self, *args, **kwargs):
        yield b""

    async def close(self):
        pass

    def texts(self):
        return "\n".join(getattr(c, "text", None) or "" for c in self.calls)


@pytest.fixture
async def app(tmp_path):
    db = Database(tmp_path / "database.sqlite3")
    await db.connect()
    session = FakeSession()
    bot = Bot("1:test", session=session)
    client = FakeClient([user(1, premium=True), user(2)], {1: page(unique_gift("EQ"))})
    manager = ScanManager(db, client, RateLimiter(delay=0), ProgressReporter(bot, db), 60)
    dispatcher = Dispatcher()
    dispatcher.include_router(build_router(db, manager, OWNER))
    counter = [0]

    async def send(text, uid=OWNER):
        counter[0] += 1
        await dispatcher.feed_update(bot, Update(update_id=counter[0], message=message(text, uid)))

    async def press(data, uid=OWNER):
        counter[0] += 1
        query = CallbackQuery(id=str(counter[0]), chat_instance="c", data=data, message=message("m", uid),
                              from_user=User(id=uid, is_bot=False, first_name="o"))
        await dispatcher.feed_update(bot, Update(update_id=counter[0], callback_query=query))

    yield send, press, session, manager, db
    await db.close()


async def test_stranger_is_rejected(app):
    send, press, session, manager, db = app
    await send("/start", uid=7)
    await press("delete_yes", uid=7)
    assert "Бот закрыт" in session.texts() and "PREMIUM &" not in session.texts()


async def test_whole_dialog(app):
    send, press, session, manager, db = app
    await send("/start")
    assert "Проверено: 0" in session.texts()
    await send("https://t.me/example")
    assert "Группа найдена" in session.texts()
    await press("confirm")
    await manager.wait()
    assert "СКАНИРОВАНИЕ ЗАВЕРШЕНО" in session.texts() and "Прогресс: 100%" in session.texts()
    for data in ("stats", "settings", "toggle_nft", "info", "export", "menu"):
        await press(data)
    assert "Premium + NFT: 1" in session.texts()
    await send("/export premium")
    document = session.calls[-1].document
    assert document.data.decode().splitlines()[1] == "1,user1,PREMIUM,YES,1,OK"
    await press("delete_yes")
    assert (await db.stats()).total == 0
