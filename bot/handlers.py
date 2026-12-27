"""Команды и кнопки бота. Всё доступно только OWNER_ID в личном чате."""
import asyncio
import logging
import sqlite3
from html import escape

from aiogram import BaseMiddleware, Bot, F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import BufferedInputFile, CallbackQuery, ErrorEvent, Message, TelegramObject
from telethon import errors

from bot import keyboards
from bot.states import ScanStates
from database.database import Database
from database.models import (SCAN_COMPLETED, SCAN_FAILED, SCAN_INTERRUPTED, SCAN_RUNNING, SCAN_STOPPED,
                             Scan, Stats)
from scanner.member_parser import GroupUnavailable, parse_group_link
from scanner.rate_limiter import NetworkUnavailable
from scanner.scanner import ClientUnavailable, Progress, ScanBusy, ScanManager
from utils.exporter import EXPORT_KINDS, build_csv

log = logging.getLogger(__name__)

ASK_GROUP = "Отправьте @username или ссылку t.me/… публичной группы."
BUSY = "Уже идёт сканирование. Остановите его или дождитесь окончания."

INFO = """ℹ️ <b>Что и как проверяется</b>

💎 Premium — официальный флаг профиля в Telegram API.
🎁 Подарки — только те, что владелец показывает в профиле. Скрытые не видны никому.
NFT — коллекционный подарок, выгруженный в блокчейн TON (режим меняется в настройках).
❓ UNKNOWN — проверить не удалось. Это не «нет».

Telegram отдаёт обычно не более ~10 000 участников группы, а при скрытом списке — только часть. Каналы не сканируются.

/export — выгрузка CSV
/forget ID — удалить результаты по пользователю"""


class OwnerOnly(BaseMiddleware):
    def __init__(self, owner_id: int):
        self.owner_id = owner_id

    async def __call__(self, handler, event: TelegramObject, data: dict):
        user = data.get("event_from_user")
        chat = data.get("event_chat")
        if user and user.id == self.owner_id and (chat is None or chat.type == "private"):
            return await handler(event, data)
        if isinstance(event, Message) and chat and chat.type == "private":
            await event.answer(f"⛔ Бот закрыт. Ваш Telegram ID: {user.id if user else '?'}")
        elif isinstance(event, CallbackQuery):
            await event.answer("Нет доступа", show_alert=True)


def menu_text(stats: Stats) -> str:
    return (
        "💎 <b>PREMIUM &amp; NFT SCANNER</b>\n\n📊 Общая статистика:\n\n"
        f"👥 Проверено: {stats.total}\n💎 Premium: {stats.premium}\n🎁 NFT обнаружено: {stats.nft}"
    )


def stats_text(stats: Stats) -> str:
    return (
        "📊 <b>РЕЗУЛЬТАТЫ СКАНИРОВАНИЯ</b>\n\n"
        f"👥 Проверено: {stats.total}\n💎 Premium: {stats.premium}\n🎁 NFT: {stats.nft}\n"
        f"🏷 С коллекционными подарками: {stats.collectible}\n\n"
        f"💎 Premium + NFT: {stats.both}\n💎 Только Premium: {stats.premium_only}\n"
        f"🎁 Только NFT: {stats.nft_only}\n❌ Без обнаруженных признаков: {stats.neither}\n"
        f"❓ Не удалось проверить: {stats.unknown}"
    )


STATUS_TITLES = {
    SCAN_RUNNING: "🔍 <b>СКАНИРОВАНИЕ</b>",
    SCAN_COMPLETED: "✅ <b>СКАНИРОВАНИЕ ЗАВЕРШЕНО</b>",
    SCAN_STOPPED: "⏹ <b>СКАНИРОВАНИЕ ОСТАНОВЛЕНО</b>",
    SCAN_INTERRUPTED: "⚠️ <b>СКАНИРОВАНИЕ ПРЕРВАНО</b>",
    SCAN_FAILED: "❌ <b>СКАНИРОВАНИЕ НЕВОЗМОЖНО</b>",
}


def progress_text(scan: Scan, waiting: int = 0, nft: int | None = None) -> str:
    text = (
        f"{STATUS_TITLES[scan.status]}\n\nГруппа: @{escape(scan.group_username)}\n\n"
        f"Проверено: {scan.total_checked}\nPremium: {scan.premium_count}\n"
        f"NFT: {scan.nft_count if nft is None else nft}\nНе проверено полностью: {scan.error_count}\n\n"
    )
    if scan.total_expected is None:
        text += "Получаю список участников…"
    else:
        percent = scan.total_checked * 100 // scan.total_expected if scan.total_expected else 100
        text += f"Прогресс: {min(percent, 100)}%"
    if waiting and scan.status == SCAN_RUNNING:
        text += f"\n⏳ Telegram просит подождать {waiting} с (FloodWait)"
    if scan.note:
        text += f"\n\n{escape(scan.note)}"
    return text


class ProgressReporter:
    """Редактирует одно сообщение; новое отправляет, только если старое удалено."""

    def __init__(self, bot: Bot, db: Database):
        self.bot = bot
        self.db = db

    async def __call__(self, progress: Progress) -> None:
        scan = progress.scan
        nft = (await self.db.stats(scan.id, await self.db.nft_column())).nft
        text = progress_text(scan, progress.waiting, nft)
        markup = keyboards.scan_controls(scan)
        try:
            await self._send(scan, text, markup)
        except TelegramRetryAfter as e:
            if not progress.final:  # следующий тик обновит сообщение
                log.warning("Лимит Bot API, пропускаю обновление (%s с)", e.retry_after)
                return
            await asyncio.sleep(e.retry_after)
            await self._send(scan, text, markup)

    async def _send(self, scan: Scan, text: str, markup) -> None:
        try:
            if scan.message_id is not None:
                await self.bot.edit_message_text(text=text, chat_id=scan.chat_id,
                                                 message_id=scan.message_id, reply_markup=markup)
                return
        except TelegramBadRequest as e:
            if "message is not modified" in e.message:
                return
        message = await self.bot.send_message(scan.chat_id, text, reply_markup=markup)
        await self.db.set_scan_message(scan.id, message.message_id)


async def show(callback: CallbackQuery, text: str, markup) -> None:
    try:
        await callback.message.edit_text(text, reply_markup=markup)
    except TelegramBadRequest as e:
        if "message is not modified" not in e.message:
            await callback.message.answer(text, reply_markup=markup)


def build_router(db: Database, manager: ScanManager, owner_id: int) -> Router:
    router = Router()
    guard = OwnerOnly(owner_id)
    router.message.outer_middleware(guard)
    router.callback_query.outer_middleware(guard)

    async def current_stats() -> Stats:
        return await db.stats(nft_column=await db.nft_column())

    @router.message(CommandStart())
    async def start(message: Message, state: FSMContext):
        await state.clear()
        await message.answer(menu_text(await current_stats()), reply_markup=keyboards.main_menu())

    @router.callback_query(F.data.in_({"menu", "cancel"}))
    async def menu(callback: CallbackQuery, state: FSMContext):
        await callback.answer()
        await state.clear()
        await show(callback, menu_text(await current_stats()), keyboards.main_menu())

    @router.callback_query(F.data == "scan")
    async def ask_group(callback: CallbackQuery, state: FSMContext):
        await callback.answer()
        if manager.busy:
            await show(callback, BUSY, keyboards.back())
            return
        await state.set_state(ScanStates.waiting_group)
        await show(callback, ASK_GROUP, keyboards.back())

    @router.message(Command("export"))
    async def export_command(message: Message, command: CommandObject):
        kind = (command.args or "").strip().lower()
        if kind in EXPORT_KINDS:
            await send_export(message, kind)
        else:
            await message.answer("📁 Что выгрузить?", reply_markup=keyboards.export_menu())

    @router.message(Command("forget"))
    async def forget(message: Message, command: CommandObject):
        value = (command.args or "").strip()
        if not value.isdigit():
            await message.answer("Использование: /forget 123456789")
        elif await db.delete_user(int(value)):
            await message.answer("Результаты пользователя удалены.")
        else:
            await message.answer("Такого пользователя в базе нет.")

    @router.message(F.text, ~F.text.startswith("/"))
    async def receive_group(message: Message, state: FSMContext):
        username = parse_group_link(message.text)
        if not username:
            await message.answer("Не похоже на публичную группу. " + ASK_GROUP, reply_markup=keyboards.back())
            return
        if manager.busy:
            await message.answer(BUSY)
            return
        try:
            group = await manager.find_group(username)
        except (GroupUnavailable, ClientUnavailable) as e:
            await message.answer(f"❌ {escape(str(e))}", reply_markup=keyboards.back())
            return
        except NetworkUnavailable:
            await message.answer("❌ Telegram сейчас недоступен. Повторите позже.", reply_markup=keyboards.back())
            return
        except errors.FloodError as e:
            await message.answer(f"⏳ Telegram просит подождать {getattr(e, 'seconds', '?')} с. Повторите позже.",
                                 reply_markup=keyboards.back())
            return
        await state.set_state(ScanStates.confirming)
        await state.update_data(group=group)
        text = (f"🔍 <b>Группа найдена!</b>\n\nНазвание: {escape(group.title)}\n"
                f"Username: @{escape(group.username)}")
        if group.participants_count:
            text += f"\nУчастников: {group.participants_count}"
        if group.members_hidden:
            text += "\n\n⚠️ Список участников скрыт: полный список получить нельзя."
        elif (group.participants_count or 0) > 10_000:
            text += "\n\n⚠️ Telegram отдаёт не более ~10 000 участников."
        await message.answer(text, reply_markup=keyboards.confirm())

    @router.callback_query(ScanStates.confirming, F.data == "confirm")
    async def confirmed(callback: CallbackQuery, state: FSMContext):
        await callback.answer()
        group = (await state.get_data()).get("group")
        await state.clear()
        try:
            await show(callback, f"🔍 Запускаю сканирование @{escape(group.username)}…", None)
            await manager.start(group, callback.message.chat.id, callback.message.message_id)
        except ScanBusy:
            await show(callback, BUSY, keyboards.back())

    @router.callback_query(F.data == "confirm")
    async def stale_confirm(callback: CallbackQuery):
        await callback.answer("Подтверждение устарело, отправьте группу ещё раз.", show_alert=True)

    @router.callback_query(F.data.startswith("stop:"))
    async def stop(callback: CallbackQuery):
        stopped = manager.stop(int(callback.data.split(":")[1]))
        await callback.answer("Останавливаю…" if stopped else "Это сканирование уже не идёт.")

    @router.callback_query(F.data.startswith("resume:"))
    async def resume(callback: CallbackQuery):
        scan_id = int(callback.data.split(":")[1])
        try:
            await db.set_scan_message(scan_id, callback.message.message_id)
            ok = await manager.resume(scan_id)
            await callback.answer("Продолжаю" if ok else "Продолжать нечего")
        except ScanBusy:
            await callback.answer(BUSY, show_alert=True)

    @router.callback_query(F.data == "stats")
    async def stats(callback: CallbackQuery):
        await callback.answer()
        unfinished = [] if manager.busy else await db.unfinished_scans()
        await show(callback, stats_text(await current_stats()),
                   keyboards.stats(unfinished[0].id if unfinished else None))

    @router.callback_query(F.data == "export")
    async def export_menu(callback: CallbackQuery):
        await callback.answer()
        await show(callback, "📁 Что выгрузить?", keyboards.export_menu())

    async def send_export(message: Message, kind: str):
        column = await db.nft_column()
        rows = await db.export_rows(kind, column)
        if not rows:
            await message.answer("Нет записей для этой выгрузки.")
            return
        await message.answer_document(
            BufferedInputFile(build_csv(rows, column), filename=f"scan_{kind}.csv"),
            caption=f"{EXPORT_KINDS[kind]}: {len(rows)}",
        )

    @router.callback_query(F.data.startswith("export:"))
    async def export(callback: CallbackQuery):
        await callback.answer()
        kind = callback.data.split(":")[1]
        if kind in EXPORT_KINDS:
            await send_export(callback.message, kind)

    async def show_settings(callback: CallbackQuery):
        await show(callback, "⚙️ <b>Настройки</b>\n\nЧто считать NFT в статистике и экспорте:",
                   keyboards.settings(await db.nft_column()))

    @router.callback_query(F.data == "settings")
    async def settings(callback: CallbackQuery):
        await callback.answer()
        await show_settings(callback)

    @router.callback_query(F.data == "toggle_nft")
    async def toggle_nft(callback: CallbackQuery):
        current = await db.nft_column()
        await db.set_nft_column("has_collectible_gifts" if current == "has_nft" else "has_nft")
        await callback.answer("Сохранено")
        await show_settings(callback)

    @router.callback_query(F.data == "delete")
    async def ask_delete(callback: CallbackQuery):
        await callback.answer()
        await show(callback, "Удалить все результаты и историю сканирований? Это необратимо.",
                   keyboards.confirm_delete())

    @router.callback_query(F.data == "delete_yes")
    async def delete_all(callback: CallbackQuery):
        if manager.busy:
            await callback.answer("Сначала остановите сканирование.", show_alert=True)
            return
        await db.delete_all()
        await callback.answer("Удалено")
        await show(callback, menu_text(await current_stats()), keyboards.main_menu())

    @router.callback_query(F.data == "info")
    async def info(callback: CallbackQuery):
        await callback.answer()
        await show(callback, INFO, keyboards.back())

    @router.error()
    async def on_error(event: ErrorEvent):
        exception = event.exception
        log.error("Ошибка обработчика", exc_info=exception)
        text = ("Ошибка базы данных, повторите позже." if isinstance(exception, sqlite3.Error)
                else "Произошла ошибка, подробности в логах.")
        if event.update.callback_query:
            await event.update.callback_query.answer(text, show_alert=True)
        elif event.update.message:
            await event.update.message.answer(text)

    return router
