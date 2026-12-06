"""Slows down anyone guessing invitation codes.

Only failed lookups (an unknown code) count, so guests opening their own
invitation as often as they like are never affected, even many of them behind
one shared connection. Once an address has too many recent failures, every
code lookup from it is refused until the oldest ones age out.

IPv4 addresses count one by one. An IPv6 visitor can switch between the addresses
of their network at will, so IPv6 counts per /64 network: one home or phone
connection. Kept in memory, so a restart clears it.
"""

import ipaddress
import threading
import time
from collections import deque

# (window in seconds, failures allowed in it)
DEFAULT_LIMITS = ((60, 10), (3600, 20))

UNPARSABLE = "unparsable"


class FailureLimiter:
    def __init__(self, limits=DEFAULT_LIMITS, max_tracked: int = 10_000):
        self.limits = limits
        self.longest = max(window for window, _ in limits)
        self.max_tracked = max_tracked
        self._failures: dict = {}
        self._lock = threading.Lock()

    @staticmethod
    def address(host: str):
        """What to count for `host`: its IPv4 address or its IPv6 /64.

        Anything unparsable is counted under one shared name rather than not at
        all, so a broken or forged address can never switch the limit off.
        """
        try:
            ip = ipaddress.ip_address(host or "")
        except ValueError:
            return UNPARSABLE
        if ip.version == 6:
            if ip.ipv4_mapped:      # an IPv4 client seen through an IPv6 socket
                return str(ip.ipv4_mapped)
            return str(ipaddress.ip_network(f"{ip}/64", strict=False))
        return str(ip)

    def _recent(self, address: str, now: float) -> deque:
        """Failures still in the window. Only addresses that failed are ever stored."""
        times = self._failures.get(address)
        if times is None:
            return deque()
        while times and times[0] <= now - self.longest:
            times.popleft()
        if not times:
            del self._failures[address]
        return times

    def _blocked(self, address: str, now: float) -> bool:
        times = self._recent(address, now)
        return any(
            sum(1 for t in times if t > now - window) >= allowed
            for window, allowed in self.limits
        )

    def _record(self, address: str, now: float) -> None:
        self._failures.setdefault(address, deque()).append(now)
        if len(self._failures) > self.max_tracked:
            self._forget_idle(now)

    def blocked(self, host: str, now: float = None) -> bool:
        address = self.address(host)
        if address is None:
            return False
        now = time.monotonic() if now is None else now
        with self._lock:
            return self._blocked(address, now)

    def record_failure(self, host: str, now: float = None) -> None:
        address = self.address(host)
        if address is None:
            return
        now = time.monotonic() if now is None else now
        with self._lock:
            self._record(address, now)

    def attempt(self, host: str, failed: bool, now: float = None) -> bool:
        """Check and count in one step, so a burst cannot slip in between.

        Returns True when the address is blocked; the attempt is then not counted.
        """
        address = self.address(host)
        if address is None:
            return False
        now = time.monotonic() if now is None else now
        with self._lock:
            if self._blocked(address, now):
                return True
            if failed:
                self._record(address, now)
            return False

    def _forget_idle(self, now: float) -> None:
        for address in list(self._failures):
            if not self._recent(address, now):
                del self._failures[address]
        # Still too many: drop the addresses that have been quiet the longest
        if len(self._failures) > self.max_tracked:
            by_last = sorted(self._failures, key=lambda a: self._failures[a][-1])
            for address in by_last[: len(by_last) // 2]:
                del self._failures[address]

    def reset(self) -> None:  # noqa: D401 (kept last for the subclass below)
        with self._lock:
            self._failures.clear()


class CodeLimiter(FailureLimiter):
    """Counts requests per invitation code instead of per address.

    Someone holding a valid code could otherwise hammer the guest routes, each
    request a database write and an audit line. Generous for real guests (a
    family opening and answering a few times), and a flood stops at once.
    """

    @staticmethod
    def address(code: str):
        return code or UNPARSABLE
