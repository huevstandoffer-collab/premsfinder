"""Проверка Premium только по официальному флагу user.premium (MTProto)."""
from telethon.tl import types


def is_readable(user) -> bool:
    """Удалённые, пустые и усечённые (min) объекты не позволяют судить о профиле."""
    return isinstance(user, types.User) and not user.deleted and not user.min


def check_premium(user) -> bool | None:
    """True — Premium, False — нет Premium, None — UNKNOWN."""
    if not is_readable(user):
        return None
    return bool(user.premium)
