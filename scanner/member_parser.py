"""Разбор ссылки, поиск группы и получение доступных участников."""
import asyncio
import re
from dataclasses import dataclass

from telethon import errors
from telethon.tl import functions, types

from scanner.rate_limiter import RateLimiter

PAGE_SIZE = 200
_USERNAME = re.compile(
    r"^(?:@|(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me)/(?:s/)?)([A-Za-z][A-Za-z0-9_]{3,31})/?(?:\?.*)?$"
)


class GroupUnavailable(Exception):
    """Текст исключения показывается пользователю."""


@dataclass
class GroupInfo:
    id: int
    username: str
    title: str
    channel: types.InputChannel
    participants_count: int | None
    members_hidden: bool


def parse_group_link(text: str) -> str | None:
    """Username из @name или t.me/name. Приглашения (+hash) — приватные, не принимаются."""
    match = _USERNAME.match((text or "").strip())
    if not match or match.group(1).lower() in {"joinchat", "addstickers", "share", "proxy"}:
        return None
    return match.group(1)


async def resolve_group(client, username: str, limiter: RateLimiter,
                        stop: asyncio.Event | None = None) -> GroupInfo:
    try:
        found = await limiter.call(lambda: client(functions.contacts.ResolveUsernameRequest(username)), stop)
        if not isinstance(found.peer, types.PeerChannel):
            raise GroupUnavailable("Это не группа. Нужна ссылка на публичную супергруппу.")
        chat = next(c for c in found.chats if c.id == found.peer.channel_id)
        if isinstance(chat, types.ChannelForbidden):
            raise GroupUnavailable("Группа недоступна для этого аккаунта.")
        if not (chat.megagroup or chat.gigagroup):
            raise GroupUnavailable("Это канал, а не группа. Подписчики каналов доступны только администраторам.")
        channel = types.InputChannel(chat.id, chat.access_hash)
        full = (await limiter.call(lambda: client(functions.channels.GetFullChannelRequest(channel)), stop)).full_chat
    except (errors.UsernameInvalidError, errors.UsernameNotOccupiedError):
        raise GroupUnavailable("Такого username в Telegram нет.") from None
    except errors.ChannelPrivateError:
        raise GroupUnavailable("Группа приватная или аккаунт в ней заблокирован.") from None
    if not full.can_view_participants:
        raise GroupUnavailable("Список участников этой группы недоступен вашему аккаунту.")
    return GroupInfo(
        id=chat.id,
        username=username,
        title=chat.title,
        channel=channel,
        participants_count=full.participants_count,
        members_hidden=bool(full.participants_hidden),
    )


def _member_id(participant) -> int | None:
    user_id = getattr(participant, "user_id", None)
    if user_id is None:
        user_id = getattr(getattr(participant, "peer", None), "user_id", None)
    return user_id


async def fetch_members(client, group: GroupInfo, limiter: RateLimiter,
                        stop: asyncio.Event | None = None) -> list:
    """Всё, что отдаёт channels.getParticipants обычным поиском (обычно не более ~10 000).
    Перебор запросов для обхода лимита намеренно не используется."""
    members: dict[int, object] = {}
    offset = 0
    try:
        while True:
            page = await limiter.call(
                lambda offset=offset: client(functions.channels.GetParticipantsRequest(
                    channel=group.channel, filter=types.ChannelParticipantsSearch(""),
                    offset=offset, limit=PAGE_SIZE, hash=0,
                )),
                stop,
            )
            if not getattr(page, "participants", None):
                break
            users = {user.id: user for user in page.users}
            for participant in page.participants:
                user = users.get(_member_id(participant))
                if user is not None:
                    members[user.id] = user
            offset += len(page.participants)
    except errors.ChatAdminRequiredError:
        raise GroupUnavailable("Telegram отдаёт список участников только администраторам этой группы.") from None
    except errors.ChannelPrivateError:
        raise GroupUnavailable("Группа стала приватной или аккаунт заблокирован.") from None
    return list(members.values())
