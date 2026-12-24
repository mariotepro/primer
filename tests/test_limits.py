"""Tests of the limits to what one person can do in a short time."""

from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from limits import MAX_REMEMBERED, WINDOW_MINUTES, Limiter


def test_each_one_has_their_own_limit_until_the_time_passes():
    # Data
    limiter = Limiter(2)
    seconds = WINDOW_MINUTES * 60

    # Mock methods
    with patch("limits.time.monotonic") as clock:
        # Invoke method
        clock.return_value = 0
        first = [limiter.allow("ana") for _ in range(3)]
        other = limiter.allow("luis")
        clock.return_value = seconds - 1
        just_before = limiter.allow("ana")
        clock.return_value = seconds
        after = limiter.allow("ana")

    # Asserts
    assert first == [True, True, False]
    assert other
    assert not just_before
    assert after


def test_the_memory_does_not_grow_for_ever():
    # Data
    limiter = Limiter(1)

    # Invoke method
    limiter.done.extend((0.0, str(number)) for number in range(MAX_REMEMBERED + 1))

    # Asserts
    assert len(limiter.done) == MAX_REMEMBERED


def test_attempts_at_the_same_time_do_not_exceed_the_limit():
    # Data
    limiter = Limiter(50)

    # Invoke method
    with ThreadPoolExecutor(max_workers=8) as pool:
        allowed = list(pool.map(limiter.allow, ["ana"] * 1000))

    # Asserts
    assert sum(allowed) == 50
