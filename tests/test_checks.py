import asyncio

import pytest
from telethon import errors
from telethon.tl import types

from fakes import FakeClient, page, regular_gift, saved, unique_gift, user
from scanner.gifts import GiftsChecker
from scanner.member_parser import GroupUnavailable, parse_group_link, resolve_group
from scanner.premium import check_premium
from scanner.rate_limiter import NetworkUnavailable, RateLimiter, ScanStopped

PEER = types.InputPeerUser(1, 1)


def limiter(sleeps=None):
    async def sleep(seconds):
        if sleeps is not None:
            sleeps.append(seconds)
    return RateLimiter(delay=0, backoff=(1, 2), sleep=sleep)


def test_premium_tri_state():
    assert check_premium(user(1, premium=True)) is True
    assert check_premium(user(1)) is False
    for unreadable in (None, types.UserEmpty(1), user(1, deleted=True), user(1, min=True)):
        assert check_premium(unreadable) is None


async def check(answer):
    return await GiftsChecker(FakeClient(gifts={1: answer}), limiter()).check(PEER)


async def test_regular_gift_is_not_nft():
    result = await check(page(regular_gift()))
    assert (result.has_collectible, result.has_nft, result.count) == (False, False, 1)
    assert result.gifts[0]["kind"] == "regular"


async def test_collectible_and_nft_are_separate():
    collectible = await check(page(unique_gift()))
    assert (collectible.has_collectible, collectible.has_nft) == (True, False)
    nft = await check(page(unique_gift("EQaddress")))
    assert (nft.has_collectible, nft.has_nft) == (True, True)
    assert nft.gifts[0]["collection"] == "Plush Pepe"
    assert nft.gifts[0]["attributes"] == [{"type": "model", "name": "Gold", "rarity_permille": 5}]


async def test_pagination():
    result = await check([page(regular_gift(), count=2, next_offset="x"), page(unique_gift("EQ"), count=2)])
    assert result.has_nft is True and len(result.gifts) == 2


async def test_unavailable_is_unknown_not_false():
    failed = await check(errors.BadRequestError(None, "PEER_ID_INVALID"))
    assert (failed.has_collectible, failed.has_nft, failed.count, failed.gifts) == (None, None, None, None)
    truncated = await check(page(regular_gift(), count=50))
    assert truncated.has_nft is None
    unrecognised = await check(page(saved(object())))
    assert unrecognised.has_nft is None
    partial = await check([page(unique_gift(), count=2, next_offset="x"), errors.BadRequestError(None, "X")])
    assert (partial.has_collectible, partial.has_nft) == (True, None)


async def test_flood_wait_is_honoured():
    sleeps = []
    client = FakeClient(gifts={1: [errors.FloodWaitError(None, capture=30), page()]})
    result = await GiftsChecker(client, limiter(sleeps)).check(PEER)
    assert result.has_nft is False and sleeps == [31]


async def test_network_errors_retry_then_give_up():
    assert (await check([ConnectionError(), asyncio.TimeoutError(), page()])).count == 0
    with pytest.raises(NetworkUnavailable):
        await check([OSError(), OSError(), OSError()])


async def test_stop_interrupts_long_flood_wait():
    stop = asyncio.Event()
    client = FakeClient(gifts={1: errors.FloodWaitError(None, capture=3600)})
    task = asyncio.create_task(GiftsChecker(client, RateLimiter(delay=0)).check(PEER, stop))
    await asyncio.sleep(0.05)
    stop.set()
    with pytest.raises(ScanStopped):
        await asyncio.wait_for(task, 1)


def test_parse_group_link():
    for text in ("@example_group", "t.me/example_group", "https://t.me/example_group/", "https://t.me/example_group?x=1"):
        assert parse_group_link(text) == "example_group"
    for text in ("https://t.me/+AbCdEf", "t.me/joinchat/AbC", "example", "@ab", "https://evil.com/example"):
        assert parse_group_link(text) is None


async def test_channel_and_closed_list_are_rejected():
    with pytest.raises(GroupUnavailable):
        await resolve_group(FakeClient(megagroup=False), "news", limiter())
    with pytest.raises(GroupUnavailable):
        await resolve_group(FakeClient(can_view=False), "closed", limiter())


@pytest.mark.parametrize("error", [errors.UsernameNotOccupiedError, errors.UsernameInvalidError,
                                   errors.ChannelPrivateError])
async def test_resolve_errors_become_messages(error):
    async def client(request):
        raise error(None)
    with pytest.raises(GroupUnavailable):
        await resolve_group(client, "gone", limiter())
