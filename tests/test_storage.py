import csv
import io
import logging

import pytest
from telethon.crypto import AuthKey
from telethon.sessions import StringSession

from config import ConfigError, check_storage, load_config
from database.database import Database
from database.models import GiftsResult, UserResult
from utils.exporter import build_csv
from utils.logger import RedactingFormatter
from utils.session import prepare_session


@pytest.fixture
async def db(tmp_path):
    database = Database(tmp_path / "database.sqlite3")
    await database.connect()
    yield database
    await database.close()


def result(uid, premium, nft, collectible=None):
    collectible = nft if collectible is None else collectible
    count = None if nft is None else 1
    return UserResult(uid, f"u{uid}", is_premium=premium,
                      gifts=GiftsResult(collectible, nft, count, None if count is None else []))


async def fill(db):
    scan = await db.create_scan(1, "g", "G", 1, None)
    cases = [(True, True), (True, False), (False, True), (False, False), (None, False), (True, None)]
    for uid, (premium, nft) in enumerate(cases, 1):
        await db.save_result(scan, result(uid, premium, nft))
    return scan


async def test_stats_partition_without_double_counting(db):
    scan = await fill(db)
    for stats in (await db.stats(), await db.stats(scan)):
        assert (stats.total, stats.premium, stats.nft) == (6, 3, 2)
        assert (stats.both, stats.premium_only, stats.nft_only, stats.neither, stats.unknown) == (1, 1, 1, 1, 2)


async def test_duplicates_are_not_counted_twice(db):
    scan = await fill(db)
    await db.save_result(scan, result(1, True, True))
    info = await db.get_scan(scan)
    assert (info.total_checked, info.premium_count, info.nft_count, info.error_count) == (6, 3, 2, 2)


async def test_unknown_does_not_erase_confirmed_value(db):
    scan = await db.create_scan(1, "g", "G", 1, None)
    await db.save_result(scan, result(1, True, True))
    await db.save_result(scan, result(1, None, None))
    row = await db.get_user(1)
    assert (row["is_premium"], row["has_nft"], row["scan_status"]) == (1, 1, "UNKNOWN")


async def test_results_survive_reopen(db, tmp_path):
    scan = await fill(db)
    await db.close()
    await db.connect()
    assert await db.scanned_ids(scan) == {1, 2, 3, 4, 5, 6}


@pytest.mark.parametrize("kind,ids", [("all", [1, 2, 3, 4, 5, 6]), ("premium", [1, 2, 6]),
                                      ("nft", [1, 3]), ("both", [1])])
async def test_csv_export(db, kind, ids):
    await fill(db)
    rows = list(csv.reader(io.StringIO(build_csv(await db.export_rows(kind)).decode())))
    assert rows[0] == ["telegram_id", "username", "premium", "nft", "gifts_count", "status"]
    assert [int(r[0]) for r in rows[1:]] == ids


async def test_csv_marks_unknown(db):
    await fill(db)
    text = build_csv(await db.export_rows("all")).decode()
    assert "5,u5,UNKNOWN,NO,1,PARTIAL" in text
    assert "6,u6,PREMIUM,UNKNOWN,UNKNOWN,PARTIAL" in text


async def test_nft_mode_and_deletion(db):
    scan = await db.create_scan(1, "g", "G", 1, None)
    await db.save_result(scan, result(1, False, False, collectible=True))
    assert (await db.stats()).nft == 0
    await db.set_nft_column("has_collectible_gifts")
    assert (await db.stats(nft_column=await db.nft_column())).nft == 1
    assert await db.delete_user(1) and (await db.stats()).total == 0
    await db.delete_all()
    assert await db.get_scan(scan) is None
    with pytest.raises(ValueError):
        await db.stats(nft_column="1; DROP TABLE users")


def test_config_and_storage(tmp_path):
    env = {"BOT_TOKEN": "t", "API_ID": "1", "API_HASH": "h", "OWNER_ID": "2"}
    assert load_config(env).owner_id == 2
    with pytest.raises(ConfigError, match="API_HASH"):
        load_config({**env, "API_HASH": ""})
    with pytest.raises(ConfigError):  # на Railway без Volume не стартуем
        check_storage(tmp_path / "data", {"RAILWAY_SERVICE_ID": "x"})
    check_storage(tmp_path / "data", {"RAILWAY_SERVICE_ID": "x", "RAILWAY_VOLUME_MOUNT_PATH": str(tmp_path / "data")})


def test_session_import(tmp_path):
    source = StringSession()
    source.set_dc(2, "149.154.167.51", 443)
    source.auth_key = AuthKey(bytes(range(256)))
    path = tmp_path / "telethon.session"
    for string in (source.save(), source.save(), ""):
        session = prepare_session(path, string)
        assert session.auth_key.key == source.auth_key.key and path.exists()
        session.close()
    with pytest.raises(ValueError):
        prepare_session(path, "1broken")


def test_logs_hide_secrets():
    record = logging.LogRecord("x", logging.INFO, "", 0, "hash=SECRET 123456789:" + "A" * 35, None, None)
    text = RedactingFormatter(["SECRET"]).format(record)
    assert "SECRET" not in text and "AAAA" not in text
