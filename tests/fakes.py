"""Mock-клиент Telegram: настоящие TL-объекты, никаких сетевых запросов."""
from types import SimpleNamespace

from telethon.tl import functions, types

GROUP_ID = 555


def user(uid, premium=False, **kwargs):
    kwargs.setdefault("access_hash", 1)
    return types.User(id=uid, premium=premium, username=f"user{uid}", first_name="A", **kwargs)


def saved(gift):
    return types.SavedStarGift(date=None, gift=gift)


def regular_gift():
    return saved(types.StarGift(id=1, sticker=types.DocumentEmpty(1), stars=15, convert_stars=13))


def unique_gift(address=None):
    return saved(types.StarGiftUnique(
        id=2, gift_id=3, title="Plush Pepe", slug="PlushPepe-7", num=7, availability_issued=10,
        availability_total=100, gift_address=address,
        attributes=[types.StarGiftAttributeModel(name="Gold", document=types.DocumentEmpty(1),
                                                 rarity=types.StarGiftAttributeRarity(permille=5))],
    ))


def page(*gifts, count=None, next_offset=None):
    return SimpleNamespace(gifts=list(gifts), count=len(gifts) if count is None else count,
                           next_offset=next_offset)


class FakeClient:
    """gifts: {user_id: page | Exception | [очередь ответов]}"""

    def __init__(self, members=(), gifts=None, *, megagroup=True, can_view=True, hidden=False, total=None):
        self.members = list(members)
        self.gifts = gifts or {}
        self.megagroup, self.can_view, self.hidden = megagroup, can_view, hidden
        self.total = len(self.members) if total is None else total
        self.gift_calls: list[int] = []
        self.on_gift = None

    def is_connected(self):
        return True

    async def is_user_authorized(self):
        return True

    async def __call__(self, request):
        if isinstance(request, functions.contacts.ResolveUsernameRequest):
            chat = SimpleNamespace(id=GROUP_ID, access_hash=9, title="Example Group",
                                   megagroup=self.megagroup, gigagroup=False)
            return SimpleNamespace(peer=types.PeerChannel(GROUP_ID), chats=[chat])
        if isinstance(request, functions.channels.GetFullChannelRequest):
            return SimpleNamespace(full_chat=SimpleNamespace(
                can_view_participants=self.can_view, participants_hidden=self.hidden,
                participants_count=self.total))
        if isinstance(request, functions.channels.GetParticipantsRequest):
            chunk = self.members[request.offset:request.offset + request.limit]
            return SimpleNamespace(participants=[SimpleNamespace(user_id=u.id) for u in chunk], users=chunk)
        if isinstance(request, functions.payments.GetSavedStarGiftsRequest):
            uid = request.peer.user_id
            self.gift_calls.append(uid)
            if self.on_gift:
                await self.on_gift(uid)
            answer = self.gifts.get(uid, page())
            if isinstance(answer, list):
                answer = answer.pop(0)
            if isinstance(answer, BaseException):
                raise answer
            return answer
        raise AssertionError(f"неожиданный запрос {type(request).__name__}")
