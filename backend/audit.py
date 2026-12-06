"""An append-only record of every change made to the database.

One JSON object per line (JSON Lines) in `dumps/audit.jsonl` by default, next to
the database dumps. Where the dumps are snapshots, this says what happened in
between: who did what to which invitation, and what changed.

    {"at": "2026-12-01T20:15:02.114Z", "action": "edit", "by": "admin",
     "key": "9R9ETTHA", "changes": [{"field": "...", "from": ..., "to": ...}]}

Actions: `create` (the whole new invitation), `edit`, `clear` and `rsvp` (the
changes, field by field), `open` (an invitation was looked at), `delete` (the
whole invitation as it was, since nothing else keeps it).

The file holds guests' answers: it is readable by its owner only. A failure to
write it is logged and never stops the request that caused it. It stops growing
at 1 GB (with a warning in the server log), so it can never fill the disk.

To read it back:

    from bson import json_util
    entries = [json_util.loads(line) for line in open(path, encoding="utf-8")]
"""

import logging
import os
import threading
from datetime import datetime, timezone
from pathlib import Path

from bson import json_util

log = logging.getLogger("uvicorn.error")    # so it lands in the server's log


# Past this size nothing more is written (with one warning in the server log), so
# a flood can never fill the disk. Far beyond what the wedding will ever produce.
DEFAULT_MAX_BYTES = 1024 ** 3


class AuditLog:
    def __init__(self, path, max_bytes: int = DEFAULT_MAX_BYTES):
        self.path = Path(path)
        self.max_bytes = max_bytes
        self._lock = threading.Lock()
        self._warned_full = False

    def record(self, action: str, key: str, by: str, **details) -> None:
        """Append one entry. Never raises."""
        entry = {"at": datetime.now(timezone.utc), "action": action, "by": by, "key": key, **details}
        try:
            line = json_util.dumps(entry, json_options=json_util.RELAXED_JSON_OPTIONS,
                                   ensure_ascii=False, sort_keys=True)
            with self._lock:
                if self.path.exists() and self.path.stat().st_size >= self.max_bytes:
                    if not self._warned_full:
                        self._warned_full = True
                        log.warning("Audit log %s is full (%d bytes): no longer written", self.path, self.max_bytes)
                    return
                self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
                with os.fdopen(fd, "a", encoding="utf-8") as f:
                    f.write(line + "\n")
        except Exception:
            log.exception("Could not write the audit log %s", self.path)

    def entries(self) -> list:
        """Everything recorded so far, oldest first (for tests and quick checks)."""
        if not self.path.exists():
            return []
        with open(self.path, encoding="utf-8") as f:
            return [json_util.loads(line) for line in f if line.strip()]
