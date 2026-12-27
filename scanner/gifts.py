"""Подарки профиля через payments.getSavedStarGifts.

Telegram отдаёт только подарки, которые владелец показывает в профиле.
- regular: обычный подарок (starGift);
- collectible: коллекционный (starGiftUnique), не выгружен в блокчейн;
- nft: коллекционный с адресом в блокчейне TON;
- unknown: тип, который эта версия не распознаёт.
"""
import asyncio
import logging

from telethon import errors
from telethon.tl import functions, types

from database.models import GiftsResult
from scanner.rate_limiter import NetworkUnavailable, RateLimiter, ScanStopped

log = logging.getLogger(__name__)

PAGE_SIZE = 100
MAX_PAGES = 20

_ATTRIBUTES = {
    types.StarGiftAttributeModel: "model",
    types.StarGiftAttributePattern: "pattern",
    types.StarGiftAttributeBackdrop: "backdrop",
}


def _attributes(gift) -> list[dict]:
    result = []
    for attribute in gift.attributes:
        kind = _ATTRIBUTES.get(type(attribute))
        if not kind:
            continue  # originalDetails содержит данные дарителя — не сохраняем
        rarity = getattr(attribute, "rarity", None)
        result.append({
            "type": kind,
            "name": attribute.name,
            "rarity_permille": getattr(rarity, "permille", None),
        })
    return result


def describe_gift(saved) -> dict:
    gift = saved.gift
    if isinstance(gift, types.StarGiftUnique):
        on_chain = bool(gift.gift_address or gift.owner_address)
        return {
            "kind": "nft" if on_chain else "collectible",
            "id": gift.id,
            "gift_id": gift.gift_id,
            "name": f"{gift.title} #{gift.num}",
            "collection": gift.title,
            "slug": gift.slug,
            "number": gift.num,
            "attributes": _attributes(gift),
            "nft_address": gift.gift_address,
        }
    if isinstance(gift, types.StarGift):
        return {"kind": "regular", "id": gift.id, "name": gift.title, "stars": gift.stars}
    return {"kind": "unknown", "id": getattr(gift, "id", None), "name": None}


def classify(gifts: list[dict], count: int, complete: bool) -> GiftsResult:
    """Найденный признак — True; False только если просмотрен и распознан весь список."""
    kinds = {g["kind"] for g in gifts}
    certain = complete and "unknown" not in kinds
    absent = False if certain else None
    return GiftsResult(
        has_collectible=True if kinds & {"collectible", "nft"} else absent,
        has_nft=True if "nft" in kinds else absent,
        count=count,
        gifts=gifts,
    )


class GiftsChecker:
    def __init__(self, client, limiter: RateLimiter):
        self.client = client
        self.limiter = limiter

    async def check(self, peer, stop: asyncio.Event | None = None) -> GiftsResult:
        gifts: list[dict] = []
        offset, count, complete = "", 0, False
        try:
            for _ in range(MAX_PAGES):
                page = await self.limiter.call(
                    lambda offset=offset: self.client(
                        functions.payments.GetSavedStarGiftsRequest(peer=peer, offset=offset, limit=PAGE_SIZE)
                    ),
                    stop,
                )
                count = page.count
                gifts.extend(describe_gift(saved) for saved in page.gifts)
                offset = page.next_offset
                if not offset:
                    complete = len(gifts) >= count
                    break
        except (ScanStopped, NetworkUnavailable, errors.UnauthorizedError, errors.AuthKeyError):
            raise
        except Exception as e:  # ошибка по одному профилю не должна ронять сканирование
            log.info("Подарки недоступны: %s", type(e).__name__)
            return classify(gifts, count, False) if gifts else GiftsResult()
        return classify(gifts, count, complete)
