"""Конфигурация из переменных окружения."""
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Config:
    bot_token: str = field(repr=False)
    api_id: int = field(repr=False)
    api_hash: str = field(repr=False)
    owner_id: int = 0
    telethon_session: str = field(default="", repr=False)
    data_dir: Path = Path("/app/data")
    request_delay: float = 1.5
    progress_interval: float = 5.0
    log_level: str = "INFO"

    @property
    def database_path(self) -> Path:
        return self.data_dir / "database.sqlite3"

    @property
    def session_path(self) -> Path:
        return self.data_dir / "telethon.session"

    @property
    def secrets(self) -> list[str]:
        return [self.bot_token, self.api_hash, self.telethon_session]


def load_config(env: Mapping[str, str] | None = None) -> Config:
    if env is None:
        load_dotenv()
        env = os.environ
    required = ("BOT_TOKEN", "API_ID", "API_HASH", "OWNER_ID")
    missing = [key for key in required if not env.get(key, "").strip()]
    if missing:
        raise ConfigError("Не заданы переменные окружения: " + ", ".join(missing))
    try:
        api_id = int(env["API_ID"])
        owner_id = int(env["OWNER_ID"])
        delay = float(env.get("REQUEST_DELAY") or 1.5)
        interval = float(env.get("PROGRESS_INTERVAL") or 5)
    except ValueError:
        # исходное значение не выводим: это может быть секрет, вставленный не в то поле
        raise ConfigError("API_ID, OWNER_ID, REQUEST_DELAY, PROGRESS_INTERVAL должны быть числами") from None
    return Config(
        bot_token=env["BOT_TOKEN"].strip(),
        api_id=api_id,
        api_hash=env["API_HASH"].strip(),
        owner_id=owner_id,
        telethon_session=env.get("TELETHON_SESSION", "").strip(),
        data_dir=Path(env.get("DATA_DIR") or "/app/data"),
        request_delay=max(delay, 0.5),
        progress_interval=max(interval, 3.0),
        log_level=(env.get("LOG_LEVEL") or "INFO").upper(),
    )


def check_storage(data_dir: Path, env: Mapping[str, str] | None = None) -> None:
    """Создаёт каталог данных; на Railway требует, чтобы он лежал на Volume."""
    env = os.environ if env is None else env
    if env.get("RAILWAY_SERVICE_ID"):
        mount = env.get("RAILWAY_VOLUME_MOUNT_PATH")
        if not mount or not data_dir.resolve().is_relative_to(Path(mount).resolve()):
            raise ConfigError(
                f"{data_dir} не находится на Railway Volume. Подключите Volume с точкой монтирования /app/data."
            )
    data_dir.mkdir(parents=True, exist_ok=True)
