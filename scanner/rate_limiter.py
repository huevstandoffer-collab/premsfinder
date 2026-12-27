"""Темп запросов, FloodWait и повторы при сетевых ошибках."""
import asyncio
import logging
from collections.abc import Awaitable, Callable

from telethon import errors

log = logging.getLogger(__name__)

# ConnectionError и TimeoutError — подклассы OSError
NETWORK_ERRORS = (OSError, asyncio.TimeoutError, errors.ServerError, errors.RpcCallFailError, errors.TimedOutError)


class ScanStopped(Exception):
    """Пользователь остановил сканирование."""


class NetworkUnavailable(Exception):
    """Telegram недоступен дольше, чем покрывают повторы."""


class RateLimiter:
    def __init__(self, delay: float = 1.5, backoff: tuple[float, ...] = (2, 4, 8, 16, 32, 60, 60, 60),
                 sleep: Callable[[float], Awaitable] = asyncio.sleep, max_flood: int | None = None):
        self.delay = delay
        self.max_flood = max_flood  # длиннее этого не ждём, а отдаём ошибку вызывающему
        self.backoff = backoff
        self.waiting: int = 0  # длительность текущей паузы FloodWait, для прогресса
        self._sleep = sleep
        self._last = 0.0
        self._lock = asyncio.Lock()

    async def pause(self, seconds: float, stop: asyncio.Event | None = None) -> None:
        """Сон, который прерывается кнопкой остановки."""
        if stop is None:
            await self._sleep(seconds)
            return
        if not stop.is_set():
            sleeper = asyncio.ensure_future(self._sleep(seconds))
            stopper = asyncio.ensure_future(stop.wait())
            try:
                await asyncio.wait({sleeper, stopper}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                sleeper.cancel()
                stopper.cancel()
        if stop.is_set():
            raise ScanStopped

    async def call(self, request: Callable[[], Awaitable], stop: asyncio.Event | None = None):
        """Выполняет request(); при FloodWait ждёт ровно столько, сколько требует Telegram."""
        attempt = 0
        while True:
            if stop is not None and stop.is_set():
                raise ScanStopped
            async with self._lock:
                loop = asyncio.get_running_loop()
                wait = self._last + self.delay - loop.time()
                if wait > 0:
                    await self.pause(wait, stop)
                self._last = loop.time()
            try:
                return await request()
            except errors.FloodError as e:
                seconds = getattr(e, "seconds", None)
                if seconds is None or (self.max_flood is not None and seconds > self.max_flood):
                    raise
                log.warning("FloodWait: пауза %s с", seconds)
                self.waiting = seconds
                try:
                    await self.pause(seconds + 1, stop)
                finally:
                    self.waiting = 0
            except NETWORK_ERRORS as e:
                if attempt >= len(self.backoff):
                    raise NetworkUnavailable(type(e).__name__) from e
                log.warning("Сетевая ошибка %s, повтор через %s с", type(e).__name__, self.backoff[attempt])
                await self.pause(self.backoff[attempt], stop)
                attempt += 1
