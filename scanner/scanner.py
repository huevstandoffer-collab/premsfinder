"""Жизненный цикл сканирования: запуск, прогресс, остановка, восстановление."""
import asyncio
import logging
import sqlite3
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from telethon import errors
from telethon.tl import types

from database.database import Database
from database.models import (SCAN_COMPLETED, SCAN_FAILED, SCAN_INTERRUPTED, SCAN_RUNNING, SCAN_STOPPED,
                             GiftsResult, Scan, UserResult)
from scanner.gifts import GiftsChecker
from scanner.member_parser import GroupInfo, GroupUnavailable, fetch_members, resolve_group
from scanner.premium import check_premium, is_readable
from scanner.rate_limiter import NetworkUnavailable, RateLimiter, ScanStopped

log = logging.getLogger(__name__)


class ScanBusy(Exception):
    pass


class ClientUnavailable(Exception):
    """Telethon не подключён или не авторизован."""


@dataclass
class Progress:
    scan: Scan
    waiting: int = 0
    final: bool = False


Reporter = Callable[[Progress], Awaitable[None]]


class ScanManager:
    """Одновременно выполняется не более одного сканирования: один аккаунт — один лимит запросов."""

    def __init__(self, db: Database, client, limiter: RateLimiter, report: Reporter,
                 progress_interval: float = 5.0):
        self.db = db
        self.client = client
        self.limiter = limiter
        self.gifts = GiftsChecker(client, limiter)
        # для ответа на сообщение пользователя: долгий FloodWait не ждём молча
        self.lookup_limiter = RateLimiter(limiter.delay, limiter.backoff[:2], max_flood=60)
        self.report = report
        self.progress_interval = progress_interval
        self.active_id: int | None = None
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self._lock = asyncio.Lock()

    @property
    def busy(self) -> bool:
        return self._task is not None and not self._task.done()

    async def ensure_client(self) -> None:
        try:
            if not self.client.is_connected():
                await asyncio.wait_for(self.client.connect(), 30)
            authorized = await asyncio.wait_for(self.client.is_user_authorized(), 30)
        except (OSError, asyncio.TimeoutError):
            raise ClientUnavailable("Нет связи с Telegram. Повторите позже.") from None
        except (errors.UnauthorizedError, errors.AuthKeyError):
            authorized = False
        if not authorized:
            raise ClientUnavailable("Telethon-сессия не авторизована. Задайте TELETHON_SESSION (см. README).")

    async def find_group(self, username: str) -> GroupInfo:
        await self.ensure_client()
        return await resolve_group(self.client, username, self.lookup_limiter)

    async def start(self, group: GroupInfo, chat_id: int, message_id: int | None) -> int:
        async with self._lock:
            if self.busy:
                raise ScanBusy
            # прерванный скан той же группы продолжаем, а не дублируем
            for old in await self.db.unfinished_scans():
                if old.group_id == group.id:
                    if message_id is not None:
                        await self.db.set_scan_message(old.id, message_id)
                    await self.db.set_scan_status(old.id, SCAN_RUNNING)
                    self._launch(old.id)
                    return old.id
            scan_id = await self.db.create_scan(group.id, group.username, group.title, chat_id, message_id)
            self._launch(scan_id)
            return scan_id

    async def resume(self, scan_id: int) -> bool:
        async with self._lock:
            if self.busy:
                raise ScanBusy
            scan = await self.db.get_scan(scan_id)
            if scan is None or scan.status == SCAN_COMPLETED:
                return False
            await self.db.set_scan_status(scan_id, SCAN_RUNNING)
            self._launch(scan_id)
            return True

    async def resume_unfinished(self) -> int | None:
        """После перезапуска продолжает самый новый незавершённый скан."""
        scans = await self.db.unfinished_scans()
        if not scans:
            return None
        for scan in scans[1:]:
            await self.db.set_scan_status(scan.id, SCAN_INTERRUPTED, "Ожидает ручного продолжения")
        await self.resume(scans[0].id)
        return scans[0].id

    def stop(self, scan_id: int) -> bool:
        if not self.busy or scan_id != self.active_id:
            return False
        self._stop.set()
        return True

    async def wait(self) -> None:
        if self._task:
            await asyncio.gather(self._task, return_exceptions=True)

    async def shutdown(self) -> None:
        """Завершение процесса: статус остаётся running, чтобы скан продолжился после старта."""
        if self.busy:
            self._task.cancel()
            await self.wait()

    def _launch(self, scan_id: int) -> None:
        self._stop = asyncio.Event()
        self.active_id = scan_id
        self._task = asyncio.create_task(self._run(scan_id, self._stop))

    async def _emit(self, scan_id: int, final: bool = False) -> None:
        try:
            scan = await self.db.get_scan(scan_id)
            await self.report(Progress(scan, self.limiter.waiting, final))
        except Exception:
            log.exception("Не удалось обновить прогресс")

    async def _ticker(self, scan_id: int) -> None:
        while True:
            await self._emit(scan_id)
            await asyncio.sleep(self.progress_interval)

    async def _run(self, scan_id: int, stop: asyncio.Event) -> None:
        ticker = asyncio.create_task(self._ticker(scan_id))
        status, note = SCAN_INTERRUPTED, None
        try:
            note = await self._scan(scan_id, stop)
            status = SCAN_COMPLETED
        except ScanStopped:
            status = SCAN_STOPPED
        except (GroupUnavailable, errors.ChatAdminRequiredError, errors.ChannelPrivateError) as e:
            status = SCAN_FAILED
            note = str(e) if isinstance(e, GroupUnavailable) else "Доступ к участникам закрыт."
        except NetworkUnavailable:
            note = "Telegram недоступен. Результаты сохранены, скан можно продолжить."
        except ClientUnavailable as e:
            note = str(e)
        except (errors.UnauthorizedError, errors.AuthKeyError):
            note = "Telethon-сессия больше не действует. Создайте новую TELETHON_SESSION."
        except sqlite3.Error:
            log.exception("Ошибка SQLite, скан %s прерван", scan_id)
            note = "Ошибка базы данных. Сохранённые результаты не потеряны."
        except asyncio.CancelledError:
            ticker.cancel()
            raise
        except Exception:
            log.exception("Скан %s прерван", scan_id)
            note = "Неожиданная ошибка, подробности в логах."
        ticker.cancel()
        await asyncio.gather(ticker, return_exceptions=True)
        try:
            await self.db.set_scan_status(scan_id, status, note)
        except sqlite3.Error:
            log.exception("Не удалось сохранить статус скана %s", scan_id)
        log.info("Скан %s: %s", scan_id, status)
        await self._emit(scan_id, final=True)

    async def _scan(self, scan_id: int, stop: asyncio.Event) -> str | None:
        scan = await self.db.get_scan(scan_id)
        await self.ensure_client()
        group = await resolve_group(self.client, scan.group_username, self.limiter, stop)
        if group.id != scan.group_id:
            raise GroupUnavailable("Username теперь принадлежит другой группе.")
        members = await fetch_members(self.client, group, self.limiter, stop)
        humans = [m for m in members if not getattr(m, "bot", False)]
        done = await self.db.scanned_ids(scan_id)
        await self.db.set_scan_total(scan_id, len(done | {m.id for m in humans}))
        log.info("Скан %s: доступно %s участников, уже проверено %s", scan_id, len(humans), len(done))

        for user in humans:
            if stop.is_set():
                raise ScanStopped
            if user.id not in done:
                await self.db.save_result(scan_id, await self._check_user(user, stop))

        notes = []
        if group.members_hidden:
            notes.append("Список участников скрыт: проверены только те, кого отдал Telegram.")
        if group.participants_count and len(members) < group.participants_count:
            notes.append(f"Telegram отдал {len(members)} из {group.participants_count} участников.")
        return " ".join(notes) or None

    async def _check_user(self, user, stop: asyncio.Event) -> UserResult:
        gifts = GiftsResult()
        if is_readable(user) and user.access_hash is not None:
            gifts = await self.gifts.check(types.InputPeerUser(user.id, user.access_hash), stop)
        return UserResult(
            telegram_id=user.id,
            username=getattr(user, "username", None),
            first_name=getattr(user, "first_name", None),
            last_name=getattr(user, "last_name", None),
            is_premium=check_premium(user),
            gifts=gifts,
        )
