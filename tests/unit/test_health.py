import random
from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from discountz.domain.health import (
    BreakerEvent,
    BreakerState,
    HealthWindow,
    breaker_transition,
    classify_health,
    effective_state,
    tick_quarantine,
)
from tests.unit.series import T

MIN = timedelta(minutes=1)
HOUR = timedelta(hours=1)
CLOSED = BreakerState("closed", None, 0, 0, 0, 0)


def step(state: BreakerState, event: BreakerEvent, now: datetime = T) -> BreakerState:
    return breaker_transition(state, event, now, random.Random(0))


def test_hard_block_opens_immediately_with_30_min_backoff() -> None:
    s = step(CLOSED, BreakerEvent.HARD_BLOCK)
    assert s.state == "open" and s.trips == 1 and s.last_trip_kind == "blocked"
    assert s.open_until is not None
    assert 30 * MIN <= s.open_until - T <= 33 * MIN


def test_five_unavailable_in_a_row_open() -> None:
    s = CLOSED
    for _ in range(4):
        s = step(s, BreakerEvent.UNAVAILABLE)
    assert s.state == "closed" and s.consecutive_unavailable == 4
    s = step(s, BreakerEvent.UNAVAILABLE)
    assert s.state == "open" and s.last_trip_kind == "unavailable"


def test_ok_resets_consecutive_counters() -> None:
    s = step(step(CLOSED, BreakerEvent.UNAVAILABLE), BreakerEvent.PARSE_ERROR)
    s = step(s, BreakerEvent.OK)
    assert (s.consecutive_unavailable, s.consecutive_parse) == (0, 0)


def test_three_parse_errors_open() -> None:
    s = CLOSED
    for _ in range(3):
        s = step(s, BreakerEvent.PARSE_ERROR)
    assert s.state == "open" and s.last_trip_kind == "parse"


def test_open_becomes_half_open_after_open_until() -> None:
    s = step(CLOSED, BreakerEvent.HARD_BLOCK)
    assert effective_state(s, T + 10 * MIN) == "open"
    assert s.open_until is not None
    assert effective_state(s, s.open_until) == "half_open"


def test_events_while_open_are_ignored() -> None:
    s = step(CLOSED, BreakerEvent.HARD_BLOCK)
    assert step(s, BreakerEvent.OK, T + MIN) == s


def test_probe_ok_closes_and_parse_trip_sets_quarantine() -> None:
    s = CLOSED
    for _ in range(3):
        s = step(s, BreakerEvent.PARSE_ERROR)
    assert s.open_until is not None
    closed = step(s, BreakerEvent.PROBE_OK, s.open_until)
    assert closed.state == "closed" and closed.open_until is None
    assert closed.quarantine_cycles == 3


def test_probe_ok_after_block_has_no_quarantine() -> None:
    s = step(CLOSED, BreakerEvent.HARD_BLOCK)
    assert s.open_until is not None
    assert step(s, BreakerEvent.PROBE_OK, s.open_until).quarantine_cycles == 0


@pytest.mark.parametrize(
    ("trips", "base"), [(1, 30 * MIN), (2, HOUR), (3, 2 * HOUR), (6, 12 * HOUR), (9, 12 * HOUR)]
)
def test_backoff_doubles_up_to_12h(trips: int, base: timedelta) -> None:
    s = replace(step(CLOSED, BreakerEvent.HARD_BLOCK), trips=trips - 1)
    assert s.open_until is not None
    reopened = step(s, BreakerEvent.PROBE_FAIL, s.open_until)
    assert reopened.state == "open" and reopened.trips == trips
    assert reopened.open_until is not None
    delta = reopened.open_until - s.open_until
    assert base <= delta <= base * 11 / 10


def test_trips_reset_after_24h_without_trips() -> None:
    s = step(CLOSED, BreakerEvent.HARD_BLOCK)
    assert s.open_until is not None
    closed = step(s, BreakerEvent.PROBE_OK, s.open_until)
    assert closed.trips == 1
    assert step(closed, BreakerEvent.OK, T + 25 * HOUR).trips == 0


def test_quarantine_ticks_down_only_on_clean_cycles() -> None:
    q = replace(CLOSED, quarantine_cycles=3)
    assert tick_quarantine(q, parse_errors=0, canary_in_range=True).quarantine_cycles == 2
    assert tick_quarantine(q, parse_errors=1, canary_in_range=True).quarantine_cycles == 3
    assert tick_quarantine(q, parse_errors=0, canary_in_range=False).quarantine_cycles == 3
    assert tick_quarantine(CLOSED, parse_errors=0, canary_in_range=True).quarantine_cycles == 0


def window(**kw: int) -> HealthWindow:
    zero = dict.fromkeys(("requests", "ok", "soft_empty", "confirm_mismatch"), 0)
    return HealthWindow(**(zero | {"requests_6h": 0, "blocked_6h": 0} | kw))


FINE = window(requests=240, ok=240, requests_6h=60)


def test_healthy() -> None:
    assert classify_health(FINE, CLOSED, True, 0) == "healthy"
    assert classify_health(window(), CLOSED, None, 0) == "healthy"


def test_broken_when_breaker_open_by_parse_or_canary_out_of_range() -> None:
    s = CLOSED
    for _ in range(3):
        s = step(s, BreakerEvent.PARSE_ERROR)
    assert classify_health(FINE, s, True, 0) == "broken"
    assert classify_health(FINE, CLOSED, False, 0) == "broken"
    assert classify_health(FINE, CLOSED, None, 3) == "broken"
    assert classify_health(FINE, CLOSED, None, 2) == "healthy"


def test_three_soft_empty_cycles_is_broken() -> None:
    assert classify_health(replace(FINE, soft_empty=3), CLOSED, True, 0) == "broken"
    assert classify_health(replace(FINE, soft_empty=2), CLOSED, True, 0) == "healthy"


def test_blocked_by_breaker_or_rate_in_last_6h() -> None:
    assert classify_health(window(), step(CLOSED, BreakerEvent.HARD_BLOCK), True, 0) == "blocked"
    half = window(requests=204, ok=202, requests_6h=4, blocked_6h=2)
    assert classify_health(half, CLOSED, True, 0) == "blocked"
    assert classify_health(replace(half, blocked_6h=1), CLOSED, True, 0) == "healthy"
    few = window(requests=203, ok=200, requests_6h=3, blocked_6h=3)
    assert classify_health(few, CLOSED, True, 0) == "healthy"


def test_degraded_by_success_rate_trip_or_mismatch() -> None:
    low = window(requests=20, ok=15)
    assert classify_health(low, CLOSED, True, 0) == "degraded"
    assert classify_health(replace(low, ok=16), CLOSED, True, 0) == "healthy"
    assert classify_health(window(requests=19, ok=0), CLOSED, True, 0) == "healthy"
    tripped = replace(CLOSED, trips=1, last_trip_at=T - HOUR, last_trip_kind="unavailable")
    assert classify_health(FINE, tripped, True, 0) == "degraded"
    assert classify_health(replace(FINE, confirm_mismatch=3), CLOSED, True, 0) == "degraded"
    assert classify_health(replace(FINE, confirm_mismatch=2), CLOSED, True, 0) == "healthy"
