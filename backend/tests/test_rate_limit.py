"""The code-guessing limiter on its own, with a controlled clock."""

from rate_limit import FailureLimiter

IP = "203.0.113.9"


def fail(limiter, times, at):
    for _ in range(times):
        limiter.record_failure(IP, now=at)


def test_ten_failures_in_a_minute_block_until_they_age_out():
    limiter = FailureLimiter()
    fail(limiter, 9, at=0)
    assert not limiter.blocked(IP, now=1)
    fail(limiter, 1, at=1)
    assert limiter.blocked(IP, now=2)
    assert not limiter.blocked(IP, now=62)


def test_twenty_failures_in_an_hour_block_for_the_hour():
    limiter = FailureLimiter()
    for minute in range(4):
        fail(limiter, 5, at=minute * 120)     # never 10 in one minute
    assert limiter.blocked(IP, now=500)
    assert limiter.blocked(IP, now=3500)
    assert not limiter.blocked(IP, now=3601)


def test_ipv4_counts_per_address():
    limiter = FailureLimiter()
    assert FailureLimiter.address("::ffff:203.0.113.9") == IP
    # Unparsable addresses share one count instead of escaping the limit
    assert FailureLimiter.address("testclient") == "unparsable"
    assert FailureLimiter.address("") == "unparsable"
    fail(limiter, 10, at=0)
    assert limiter.blocked("::ffff:203.0.113.9", now=1)
    assert not limiter.blocked("203.0.113.10", now=1)


def test_ipv6_counts_per_slash_64():
    limiter = FailureLimiter()
    assert FailureLimiter.address("2001:db8:1:2:aaaa::1") == "2001:db8:1:2::/64"
    for i in range(10):
        limiter.record_failure(f"2001:db8:1:2::{i + 1:x}", now=0)   # a new address each time
    assert limiter.blocked("2001:db8:1:2:ffff::9", now=1)
    assert not limiter.blocked("2001:db8:1:3::1", now=1)          # the next network


def test_checking_an_address_stores_nothing():
    limiter = FailureLimiter()
    for i in range(1000):
        assert not limiter.blocked(f"2001:db8:{i:x}::1", now=0)
    assert limiter._failures == {}


def test_failures_age_out_of_memory():
    limiter = FailureLimiter()
    fail(limiter, 3, at=0)
    assert not limiter.blocked(IP, now=4000)
    assert limiter._failures == {}


def test_attempt_checks_and_counts_together():
    limiter = FailureLimiter()
    for _ in range(10):
        assert not limiter.attempt(IP, failed=True, now=0)
    assert limiter.attempt(IP, failed=False, now=1)     # blocked: even a success waits
    assert len(limiter._failures[IP]) == 10             # and blocked attempts add nothing


def test_memory_stays_bounded():
    limiter = FailureLimiter(max_tracked=100)
    for i in range(1000):
        limiter.record_failure(f"10.0.{i // 256}.{i % 256}", now=i)
    assert len(limiter._failures) <= 101


def test_a_forged_address_cannot_switch_the_limit_off():
    limiter = FailureLimiter()
    fail_at = lambda host: limiter.attempt(host, failed=True, now=0)
    results = [fail_at(f"garbage-{i}") for i in range(12)]
    assert results[-1] is True          # all counted together, so blocked


def test_the_code_limiter_counts_per_code():
    from rate_limit import CodeLimiter
    limiter = CodeLimiter(limits=((60, 3),))
    assert [limiter.attempt("ABCD2345", failed=True, now=t) for t in range(4)] == [False, False, False, True]
    assert limiter.attempt("WXYZ7777", failed=True, now=4) is False    # another code is not affected
    assert limiter.attempt("ABCD2345", failed=True, now=61) is False   # the window moved on
