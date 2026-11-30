"""Regular dumps of the whole database, so nothing typed by a guest can be lost.

Every collection, every document, written as one Extended JSON file compressed
with zstd: `dumps/dump-20261130T190000Z.json.zst`. A dump identical to the latest
one is not written again, so a quiet week leaves a single file.

To read one back:

    import zstandard
    from bson import json_util
    data = json_util.loads(zstandard.ZstdDecompressor().decompress(open(path, "rb").read()))
    # data == {"invites": [ {...}, ... ]}, dates and ids restored
"""

import logging
import os
import threading
from datetime import datetime, timezone
from pathlib import Path

import zstandard
from bson import json_util

log = logging.getLogger("uvicorn.error")    # so it lands in the server's log

PREFIX = "dump-"
SUFFIX = ".json.zst"


def snapshot(db) -> bytes:
    """The whole database as JSON, always in the same order for the same content."""
    data = {
        name: list(db[name].find({}).sort("_id", 1))
        for name in sorted(db.list_collection_names())
        if not name.startswith("system.")
    }
    # Relaxed Extended JSON: readable, and dates and ObjectIds survive the round trip
    text = json_util.dumps(data, json_options=json_util.RELAXED_JSON_OPTIONS,
                           sort_keys=True, indent=1, ensure_ascii=False)
    return text.encode("utf-8")


def dumps_in(directory: Path) -> list:
    """Existing dumps, oldest first (the timestamp in the name sorts that way)."""
    return sorted(directory.glob(f"{PREFIX}*{SUFFIX}"))


def read_dump(path: Path) -> bytes:
    """The uncompressed JSON of a dump."""
    return zstandard.ZstdDecompressor().decompress(path.read_bytes())


def dump_if_changed(db, directory: Path, now: datetime = None):
    """Write a dump unless it would equal the latest one. Returns the new file, or None."""
    data = snapshot(db)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)

    existing = dumps_in(directory)
    if existing:
        try:
            if read_dump(existing[-1]) == data:
                return None
        except (OSError, zstandard.ZstdError):
            log.warning("Could not read the last dump %s; writing a new one", existing[-1])

    now = now or datetime.now(timezone.utc)
    path = directory / f"{PREFIX}{now.strftime('%Y%m%dT%H%M%SZ')}{SUFFIX}"
    compressed = zstandard.ZstdCompressor(level=19).compress(data)

    # Written aside then renamed, so a crash never leaves half a dump as "the latest".
    # Readable by the owner only: it holds every guest's answers.
    tmp = directory / f".{path.name}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(compressed)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    return path


class PeriodicDumper:
    """Dumps once at start, then every `interval` seconds, on a background thread."""

    def __init__(self, db, directory: Path, interval: float):
        self.db = db
        self.directory = Path(directory)
        self.interval = interval
        self._stop = threading.Event()
        self._thread = None

    def run_once(self):
        """One dump; a failure (database down, disk full…) is logged, never raised."""
        try:
            path = dump_if_changed(self.db, self.directory)
        except Exception:
            log.exception("Database dump failed")
            return None
        if path:
            log.info("Database dumped to %s", path)
        return path

    def _loop(self):
        while True:
            self.run_once()
            if self._stop.wait(self.interval):
                return

    def start(self):
        self._thread = threading.Thread(target=self._loop, name="db-dumper", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=30)
