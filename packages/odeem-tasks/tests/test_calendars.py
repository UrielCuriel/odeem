import random
from datetime import UTC, datetime, time, timedelta, timezone
from itertools import pairwise
from typing import Any

import pytest
from odeem_tasks import Calendar, CalendarError, InvalidTaskError, daily, every, monthly
from odeem_tasks.calendars import describe, latest, next_after

NOW = datetime(2026, 12, 31, 12, 0, 3, tzinfo=UTC)
SECOND = timedelta(seconds=1)


def at(*parts: int) -> datetime:
    return datetime(*parts, tzinfo=UTC)  # type: ignore[misc, arg-type]


def several(calendar: Calendar, start: datetime, count: int) -> list[datetime]:
    found = [next_after(calendar, start)]
    while len(found) < count:
        found.append(next_after(calendar, found[-1]))
    return found


def test_every() -> None:
    quarter = every(timedelta(minutes=15))
    assert several(quarter, at(2026, 1, 1, 0, 1), 2) == [
        at(2026, 1, 1, 0, 15),
        at(2026, 1, 1, 0, 30),
    ]
    assert quarter(at(2026, 1, 1)) == at(2026, 1, 1, 0, 15)  # Later, never the same.


@pytest.mark.parametrize(
    ("calendar", "start", "expected"),
    [
        # A normal day, in a zone without changes.
        (daily(time(3), zone="America/Mexico_City"), at(2026, 7, 1), at(2026, 7, 1, 9)),
        # The clocks skip an hour, or half: 02:30 runs at 03:30, and 02:15 at 02:45.
        (daily(time(2, 30), zone="America/New_York"), at(2027, 3, 14), at(2027, 3, 14, 7, 30)),
        (daily(time(2, 15), zone="Australia/Lord_Howe"), at(2024, 10, 5), at(2024, 10, 5, 15, 45)),
        # They repeat 01:30: only the first.
        (daily(time(1, 30), zone="America/New_York"), at(2024, 11, 3), at(2024, 11, 3, 5, 30)),
        (
            daily(time(1, 30), zone="America/New_York"),
            at(2024, 11, 3, 5, 30),
            at(2024, 11, 4, 6, 30),
        ),
        # Samoa had no Friday 30 December 2011.
        (daily(time(3), zone="Pacific/Apia"), at(2011, 12, 29, 13), at(2011, 12, 30, 13)),
        (daily(time(3), zone="Pacific/Apia", days=[4]), at(2011, 12, 29), at(2012, 1, 5, 13)),
        # The days are those of the zone: it is still Sunday in UTC.
        (daily(time(1), zone="Asia/Tokyo", days=[0]), at(2026, 7, 1), at(2026, 7, 5, 16)),
        (monthly(28, time(0), zone="UTC"), at(2028, 2, 28), at(2028, 3, 28)),
        (monthly(1, time(0), zone="UTC"), at(2026, 12, 1), at(2027, 1, 1)),
    ],
)
def test_local_times(calendar: Calendar, start: datetime, expected: datetime) -> None:
    assert next_after(calendar, start) == expected


@pytest.mark.parametrize(
    "zone", ["America/New_York", "Australia/Lord_Howe", "America/Sao_Paulo", "Asia/Kathmandu"]
)
def test_once_a_day(zone: str) -> None:
    for moment in (time(0), time(2, 15), time(23, 59)):
        found = several(daily(moment, zone=zone), at(2012, 1, 1), 366 * 8)
        gaps = {b - a for a, b in pairwise(found)}
        assert timedelta(hours=22) < min(gaps) and max(gaps) < timedelta(hours=26)


def test_latest_is_the_same_as_going_through_all() -> None:
    chance = random.Random(1)
    calendars = [
        every(timedelta(seconds=10)),
        every(timedelta(hours=7)),
        daily(time(2, 30), zone="Europe/Madrid"),
        daily(time(3), zone="Europe/Madrid", days=[0, 3]),
        monthly(5, time(8), zone="Asia/Tokyo"),
    ]
    for calendar in calendars:
        for _ in range(30):
            now = NOW + timedelta(days=chance.random() * 300)
            first = next_after(calendar, now - timedelta(hours=1) * chance.random() * 9)
            if calendar is not calendars[0]:
                first = next_after(calendar, now - timedelta(days=chance.random() * 90))
            if first > now:
                continue
            found = first
            while (following := next_after(calendar, found)) <= now:
                found = following
            assert latest(calendar, first, now) == (found, following)


def test_latest_after_a_long_stop_needs_few_calls() -> None:
    calls = 0
    often = every(timedelta(seconds=10))

    def counted(after: datetime) -> datetime:
        nonlocal calls
        calls += 1
        return often(after)

    found, following = latest(counted, at(2006, 1, 1), NOW)
    assert (found, following) == (at(2026, 12, 31, 12), at(2026, 12, 31, 12, 0, 10))
    assert calls < 10


def test_latest_keeps_the_stored_date() -> None:
    """It may come from another version of the calendar, which has nothing in between."""
    first = NOW - timedelta(minutes=5)
    assert latest(every(timedelta(days=1)), first, NOW) == (first, at(2027, 1, 1))
    assert latest(every(timedelta(days=1)), NOW, NOW) == (NOW, at(2027, 1, 1))


def _raises(after: datetime) -> datetime:
    raise KeyError("secret")


@pytest.mark.parametrize(
    "calendar",
    [
        lambda after: after,
        lambda after: after - SECOND,
        lambda after: after + timedelta(microseconds=900),  # Lost when it is stored.
        lambda after: datetime(2050, 1, 1),
        lambda after: None,
        lambda after: datetime.max.replace(tzinfo=timezone(timedelta(hours=-5))),
        _raises,
    ],
)
def test_wrong_calendars(calendar: Any) -> None:
    with pytest.raises(CalendarError) as caught:
        next_after(calendar, NOW)
    assert "secret" not in str(caught.value) and "2050" not in str(caught.value)


def test_too_many_occurrences() -> None:
    def burst(after: datetime) -> datetime:
        if after < NOW - timedelta(hours=1):
            return after + timedelta(milliseconds=1)
        return NOW + SECOND

    with pytest.raises(CalendarError, match="1000 calls"):
        latest(burst, NOW - timedelta(days=1), NOW)


@pytest.mark.parametrize(
    "build",
    [
        lambda: every(timedelta(seconds=9)),
        lambda: every(timedelta(seconds=10, microseconds=1)),
        lambda: every(timedelta(days=400)),
        lambda: daily(time(3), zone="Nowhere/City"),
        lambda: daily(time(3), zone="../etc/passwd"),
        lambda: daily(time(3, tzinfo=UTC), zone="UTC"),
        lambda: daily(time(3, 0, 0, 5), zone="UTC"),
        lambda: daily(time(3), zone="UTC", days=[]),
        lambda: daily(time(3), zone="UTC", days=[7]),
        lambda: monthly(29, time(3), zone="UTC"),
        lambda: monthly(True, time(3), zone="UTC"),
    ],
)
def test_invalid_options(build: Any) -> None:
    with pytest.raises(InvalidTaskError):
        build()


def test_describe() -> None:
    texts = [
        describe(calendar)
        for calendar in (
            every(timedelta(minutes=1)),
            every(timedelta(minutes=2)),
            daily(time(3), zone="UTC"),
            daily(time(3), zone="Europe/Madrid"),
            daily(time(3), zone="UTC", days=[1, 0]),
            monthly(1, time(3), zone="UTC"),
            lambda after: after,
        )
    ]
    assert len(set(texts)) == len(texts)
    assert describe(daily(time(3), zone="UTC", days=[0, 1, 1])) == texts[4]
