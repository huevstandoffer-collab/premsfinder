"""Модели данных. None в булевых полях всегда означает UNKNOWN, а не «нет»."""
from dataclasses import dataclass, field

STATUS_OK = "OK"
STATUS_PARTIAL = "PARTIAL"
STATUS_UNKNOWN = "UNKNOWN"

SCAN_RUNNING = "running"
SCAN_COMPLETED = "completed"
SCAN_STOPPED = "stopped"
SCAN_INTERRUPTED = "interrupted"
SCAN_FAILED = "failed"


def premium_label(value: bool | int | None) -> str:
    if value is None:
        return "UNKNOWN"
    return "PREMIUM" if value else "NO PREMIUM"


def nft_label(value: bool | int | None) -> str:
    if value is None:
        return "UNKNOWN"
    return "YES" if value else "NO"


@dataclass
class GiftsResult:
    has_collectible: bool | None = None
    has_nft: bool | None = None
    count: int | None = None
    gifts: list[dict] | None = None

    @property
    def complete(self) -> bool:
        return self.has_collectible is not None and self.has_nft is not None


@dataclass
class UserResult:
    telegram_id: int
    username: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    is_premium: bool | None = None
    gifts: GiftsResult = field(default_factory=GiftsResult)

    @property
    def scan_status(self) -> str:
        if self.is_premium is not None and self.gifts.complete:
            return STATUS_OK
        if self.is_premium is None and self.gifts.count is None:
            return STATUS_UNKNOWN
        return STATUS_PARTIAL


@dataclass
class Scan:
    id: int
    group_id: int
    group_username: str
    group_title: str
    chat_id: int
    message_id: int | None
    started_at: str
    finished_at: str | None
    total_expected: int | None
    total_checked: int
    premium_count: int
    nft_count: int
    error_count: int
    status: str
    note: str | None


@dataclass
class Stats:
    total: int = 0
    premium: int = 0
    nft: int = 0
    collectible: int = 0
    both: int = 0
    premium_only: int = 0
    nft_only: int = 0
    neither: int = 0
    unknown: int = 0
