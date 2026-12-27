"""Точка входа: python main.py"""
import asyncio
import fcntl
import logging
import sys

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from telethon import TelegramClient

from bot.handlers import ProgressReporter, build_router
from config import Config, ConfigError, check_storage, load_config
from database.database import Database
from scanner.rate_limiter import RateLimiter
from scanner.scanner import ClientUnavailable, ScanManager
from utils.logger import setup_logging
from utils.session import prepare_session

log = logging.getLogger("main")


def acquire_instance_lock(config: Config):
    """Не даёт двум процессам работать с одной базой и сессией."""
    handle = open(config.data_dir / "scanner.lock", "w")
    fcntl.flock(handle, fcntl.LOCK_EX)  # ждём, пока старый процесс завершится
    return handle


async def run(config: Config) -> None:
    lock = await asyncio.to_thread(acquire_instance_lock, config)
    db = Database(config.database_path)
    await db.connect()
    client = TelegramClient(
        prepare_session(config.session_path, config.telethon_session),
        config.api_id, config.api_hash,
        flood_sleep_threshold=0,  # FloodWait обрабатывает RateLimiter
        request_retries=2,
        raise_last_call_error=True,  # иначе ServerError превращается в ValueError
    )
    bot = Bot(config.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    manager = ScanManager(db, client, RateLimiter(config.request_delay), ProgressReporter(bot, db),
                          config.progress_interval)
    dispatcher = Dispatcher()
    dispatcher.include_router(build_router(db, manager, config.owner_id))

    async def on_startup() -> None:
        try:
            await manager.ensure_client()
            log.info("Telethon подключён и авторизован")
        except ClientUnavailable as e:
            log.warning("%s", e)
        resumed = await manager.resume_unfinished()
        if resumed:
            log.info("Продолжаю незавершённый скан %s", resumed)
        log.info("Бот запущен, данные в %s", config.data_dir)

    async def on_shutdown() -> None:
        log.info("Завершение: сохраняю прогресс")
        await manager.shutdown()

    dispatcher.startup.register(on_startup)
    dispatcher.shutdown.register(on_shutdown)
    try:
        await dispatcher.start_polling(bot)  # сам обрабатывает SIGTERM и SIGINT
    finally:
        await manager.shutdown()
        await client.disconnect()
        await db.close()
        await bot.session.close()
        lock.close()


def main() -> None:
    setup_logging()
    try:
        config = load_config()
        setup_logging(config.log_level, config.secrets)
        check_storage(config.data_dir)
        asyncio.run(run(config))
    except ConfigError as e:
        log.error("%s", e)
        sys.exit(1)
    except KeyboardInterrupt:
        pass
    except Exception:
        # через logging, чтобы секреты были вырезаны и из traceback
        log.critical("Аварийное завершение", exc_info=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
