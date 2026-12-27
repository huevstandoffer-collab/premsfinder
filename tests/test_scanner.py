import asyncio

import pytest
from telethon import errors

from fakes import FakeClient, page, unique_gift, user
from database.database import Database
from scanner.rate_limiter import RateLimiter
from scanner.scanner import ScanBusy, ScanManager

MEMBERS = [user(1, premium=True), user(2), user(3, deleted=True), user(4, bot=True), user(5, premium=True)]
GIFTS = {1: page(unique_gift("EQ")), 2: errors.BadRequestError(None, "PRIVACY")}


@pytest.fixture
async def db(tmp_path):
    database = Database(tmp_path / "database.sqlite3")
    await database.connect()
    yield database
    await database.close()


def make(db, client, reports=None):
    async def report(progress):
        if reports is not None:
            reports.append((progress.scan.status, progress.final))
    return ScanManager(db, client, RateLimiter(delay=0, backoff=()), report, progress_interval=60)


async def run(manager):
    scan_id = await manager.start(await manager.find_group("example"), 10, 20)
    await manager.wait()
    return await manager.db.get_scan(scan_id)


async def test_full_scan(db):
    reports = []
    scan = await run(make(db, FakeClient(MEMBERS, GIFTS, total=9), reports))
    assert (scan.status, scan.total_checked, scan.total_expected) == ("completed", 4, 4)
    assert "5 из 9" in scan.note
    assert reports[-1] == ("completed", True)
    assert (await db.get_user(3))["is_premium"] is None
    unavailable = await db.get_user(2)
    assert (unavailable["is_premium"], unavailable["has_nft"]) == (0, None)
    stats = await db.stats(scan.id)
    assert (stats.both, stats.premium_only, stats.unknown) == (1, 1, 2)


async def test_stop_keeps_results_and_blocks_duplicates(db):
    client = FakeClient(MEMBERS, GIFTS)
    manager = make(db, client)
    reached, release = asyncio.Event(), asyncio.Event()

    async def block(uid):
        if uid == 2:
            reached.set()
            await release.wait()

    client.on_gift = block
    group = await manager.find_group("example")
    scan_id = await manager.start(group, 10, 20)
    await reached.wait()
    with pytest.raises(ScanBusy):
        await manager.start(group, 10, 21)
    assert manager.stop(scan_id)
    release.set()
    await manager.wait()
    scan = await db.get_scan(scan_id)
    assert (scan.status, scan.total_checked) == ("stopped", 2)


async def test_resume_after_restart_skips_checked(db):
    client = FakeClient(MEMBERS, GIFTS)
    manager = make(db, client)
    reached = asyncio.Event()

    async def hang(uid):
        if uid == 5:
            reached.set()
            await asyncio.Event().wait()

    client.on_gift = hang
    scan_id = await manager.start(await manager.find_group("example"), 10, 20)
    await reached.wait()
    await manager.shutdown()  # перезапуск сервиса
    assert (await db.get_scan(scan_id)).status == "running"
    await db.close()
    await db.connect()

    fresh = FakeClient(MEMBERS, GIFTS)
    restarted = make(db, fresh)
    assert await restarted.resume_unfinished() == scan_id
    await restarted.wait()
    scan = await db.get_scan(scan_id)
    assert (scan.status, scan.total_checked) == ("completed", 4)
    assert fresh.gift_calls == [5]


async def test_network_outage_interrupts_and_can_continue(db):
    client = FakeClient(MEMBERS, {2: [ConnectionError(), page()]})
    manager = make(db, client)
    scan = await run(manager)
    assert (scan.status, scan.total_checked) == ("interrupted", 1)
    assert await manager.resume(scan.id)
    await manager.wait()
    assert (await db.get_scan(scan.id)).status == "completed"


async def test_admin_only_list_fails_honestly(db):
    client = FakeClient(MEMBERS)
    original = client.__class__.__call__

    class Closed(FakeClient):
        async def __call__(self, request):
            if type(request).__name__ == "GetParticipantsRequest":
                raise errors.ChatAdminRequiredError(None)
            return await original(self, request)

    scan = await run(make(db, Closed(MEMBERS)))
    assert scan.status == "failed" and "администратор" in scan.note
