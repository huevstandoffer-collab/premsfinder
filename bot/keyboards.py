from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from database.models import SCAN_INTERRUPTED, SCAN_RUNNING, SCAN_STOPPED, Scan
from utils.exporter import EXPORT_KINDS


def _keyboard(*rows: list[tuple[str, str]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=text, callback_data=data) for text, data in row] for row in rows
    ])


BACK = [("⬅️ Меню", "menu")]


def main_menu() -> InlineKeyboardMarkup:
    return _keyboard(
        [("🔍 Начать сканирование", "scan")],
        [("📊 Статистика", "stats")],
        [("📁 Экспорт результатов", "export")],
        [("⚙️ Настройки", "settings")],
        [("ℹ️ Информация", "info")],
    )


def back() -> InlineKeyboardMarkup:
    return _keyboard(BACK)


def confirm() -> InlineKeyboardMarkup:
    return _keyboard([("▶️ Начать сканирование", "confirm")], [("❌ Отмена", "cancel")])


def scan_controls(scan: Scan) -> InlineKeyboardMarkup:
    if scan.status == SCAN_RUNNING:
        return _keyboard([("⏹ Остановить", f"stop:{scan.id}")])
    if scan.status in (SCAN_STOPPED, SCAN_INTERRUPTED):
        return _keyboard([("▶️ Продолжить", f"resume:{scan.id}")], BACK)
    return _keyboard([("📁 Экспорт результатов", "export")], BACK)


def stats(last_unfinished: int | None) -> InlineKeyboardMarkup:
    rows = [[("▶️ Продолжить прерванный скан", f"resume:{last_unfinished}")]] if last_unfinished else []
    return _keyboard(*rows, BACK)


def export_menu() -> InlineKeyboardMarkup:
    return _keyboard(*[[(title, f"export:{kind}")] for kind, title in EXPORT_KINDS.items()], BACK)


def settings(nft_column: str) -> InlineKeyboardMarkup:
    mode = "только в блокчейне TON" if nft_column == "has_nft" else "все коллекционные"
    return _keyboard([(f"NFT: {mode}", "toggle_nft")], [("🗑 Удалить все результаты", "delete")], BACK)


def confirm_delete() -> InlineKeyboardMarkup:
    return _keyboard([("Да, удалить всё", "delete_yes")], [("Отмена", "settings")])
