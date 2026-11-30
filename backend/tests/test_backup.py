"""Dumps of the whole database: written when something changed, readable back."""

import os
import stat
from datetime import datetime, timedelta, timezone

import mongomock
import pytest
import zstandard
from bson import json_util

from backup import PeriodicDumper, dump_if_changed, dumps_in, read_dump

T0 = datetime(2026, 11, 30, 19, 0, 0, tzinfo=timezone.utc)


@pytest.fixture
def db():
    database = mongomock.MongoClient()["wedding"]
    database["invites"].insert_one({
        "key": "ABCD2345", "label": "Famille Duval", "notes": "Été 🎉",
        "guests": [{"id": "g1", "name": "Léa", "attending": True}],
        "created_at": datetime(2026, 11, 1, 12, 0, 0),
    })
    return database


def test_a_dump_holds_every_collection_and_reads_back(db, tmp_path):
    db["other"].insert_one({"x": 1})
    path = dump_if_changed(db, tmp_path, now=T0)
    assert path.name == "dump-20261130T190000Z.json.zst"

    data = json_util.loads(read_dump(path))
    assert set(data) == {"invites", "other"}
    invite = data["invites"][0]
    assert invite["notes"] == "Été 🎉"
    assert invite["guests"][0]["name"] == "Léa"
    assert invite["created_at"].replace(tzinfo=None) == datetime(2026, 11, 1, 12, 0, 0)
    assert "_id" in invite


def test_an_unchanged_database_is_not_dumped_again(db, tmp_path):
    assert dump_if_changed(db, tmp_path, now=T0) is not None
    assert dump_if_changed(db, tmp_path, now=T0 + timedelta(hours=1)) is None
    assert len(dumps_in(tmp_path)) == 1


def test_a_change_gives_a_new_dump(db, tmp_path):
    dump_if_changed(db, tmp_path, now=T0)
    db["invites"].update_one({"key": "ABCD2345"}, {"$set": {"notes": "changed"}})
    second = dump_if_changed(db, tmp_path, now=T0 + timedelta(hours=1))
    assert second is not None
    assert [p.name for p in dumps_in(tmp_path)] == [
        "dump-20261130T190000Z.json.zst", "dump-20261130T200000Z.json.zst"]
    assert json_util.loads(read_dump(second))["invites"][0]["notes"] == "changed"


def test_document_order_does_not_count_as_a_change(tmp_path):
    first = mongomock.MongoClient()["a"]
    first["invites"].insert_many([{"_id": 1, "k": "x"}, {"_id": 2, "k": "y"}])
    second = mongomock.MongoClient()["b"]
    second["invites"].insert_many([{"_id": 2, "k": "y"}, {"_id": 1, "k": "x"}])
    dump_if_changed(first, tmp_path, now=T0)
    assert dump_if_changed(second, tmp_path, now=T0 + timedelta(hours=1)) is None


def test_comparison_is_against_the_latest_dump(db, tmp_path):
    dump_if_changed(db, tmp_path, now=T0)
    db["invites"].update_one({}, {"$set": {"notes": "B"}})
    dump_if_changed(db, tmp_path, now=T0 + timedelta(hours=1))
    db["invites"].update_one({}, {"$set": {"notes": "Été 🎉"}})     # back to the first state
    assert dump_if_changed(db, tmp_path, now=T0 + timedelta(hours=2)) is not None


def test_an_unreadable_last_dump_is_replaced_by_a_fresh_one(db, tmp_path):
    (tmp_path / "dump-20261130T180000Z.json.zst").write_bytes(b"not zstd")
    assert dump_if_changed(db, tmp_path, now=T0) is not None


def test_dumps_are_private_and_leave_no_temporary_file(db, tmp_path):
    target = tmp_path / "dumps"
    path = dump_if_changed(db, target, now=T0)
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(target).st_mode) == 0o700
    assert [p.name for p in target.iterdir()] == [path.name]


def test_the_file_is_really_zstd(db, tmp_path):
    path = dump_if_changed(db, tmp_path, now=T0)
    assert path.read_bytes()[:4] == b"\x28\xb5\x2f\xfd"     # zstd magic number
    assert zstandard.ZstdDecompressor().decompress(path.read_bytes()).startswith(b"{")


def test_a_failing_dump_is_logged_not_raised(tmp_path, caplog):
    class Broken:
        def list_collection_names(self):
            raise RuntimeError("database down")
    assert PeriodicDumper(Broken(), tmp_path, 3600).run_once() is None
    assert "Database dump failed" in caplog.text


def test_the_dumper_dumps_at_start_and_stops_promptly(db, tmp_path):
    dumper = PeriodicDumper(db, tmp_path, interval=3600)
    dumper.start()
    dumper.stop()                      # must not wait for the hour
    assert not dumper._thread.is_alive()
    assert len(dumps_in(tmp_path)) == 1
