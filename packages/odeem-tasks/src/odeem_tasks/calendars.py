"""When a schedule runs: calendars, and the search of the latest occurrence."""

from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from odeem.codec import utc_ms

from .common import between
from .errors import CalendarError, InvalidTaskError

type Calendar = Callable[[datetime], datetime]
"""Receives a date in UTC and returns the next occurrence, which must be later.

It must be fast, and give the same answer for the same date.
"""

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_MILLISECOND = timedelta(milliseconds=1)
_DAY = timedelta(days=1)
_NOON = time(12)
_MOST_CALLS = 1000


@dataclass(frozen=True, slots=True)
class _Every:
    interval: timedelta

    def __call__(self, after: datetime) -> datetime:
        return _EPOCH + self.interval * ((after - _EPOCH) // self.interval + 1)


@dataclass(frozen=True, slots=True)
class _OnDays:
    """At a local time, on the days of the calendar that match."""

    at: time
    zone: ZoneInfo
    weekdays: tuple[int, ...] | None = None
    day: int | None = None

    def __call__(self, after: datetime) -> datetime:
        # From before, because clocks that change can move an occurrence to another day.
        day = after.astimezone(self.zone).date() - 2 * _DAY
        while True:
            if self._matches(day):
                # A time that the clocks skip moves as much as they do. A repeated one is the first.
                found = datetime.combine(day, self.at, tzinfo=self.zone).astimezone(UTC)
                if found > after and self._exists(day):
                    return found
            day += _DAY

    def _matches(self, day: date) -> bool:
        if self.day is not None:
            return day.day == self.day
        return self.weekdays is None or day.weekday() in self.weekdays

    def _exists(self, day: date) -> bool:
        """Samoa, for example, had no 30 December 2011."""
        noon = datetime.combine(day, _NOON, tzinfo=self.zone)
        return noon.astimezone(UTC).astimezone(self.zone).date() == day


def every(interval: timedelta) -> Calendar:
    """Every so often, from 10 seconds to a year. It counts from 1970 in UTC, not from the start."""
    between("every", interval, timedelta(seconds=10), timedelta(days=366))
    if interval % _MILLISECOND:
        raise InvalidTaskError("every() takes whole milliseconds")
    return _Every(interval)


def daily(at: time, *, zone: str, days: Collection[int] | None = None) -> Calendar:
    """Every day at a local time, or only on some `days` of the week: Monday is 0, Sunday is 6.

    If the clocks skip that time, it runs as much later as they skip. If they repeat it, it runs
    once.
    """
    weekdays = None
    if days is not None:
        weekdays = tuple(sorted(set(days)))
        if not weekdays or not all(_whole(d) and 0 <= d <= 6 for d in weekdays):
            raise InvalidTaskError("days= needs numbers from 0, Monday, to 6, Sunday")
    return _OnDays(_local(at), _zone(zone), weekdays=weekdays)


def monthly(day: int, at: time, *, zone: str) -> Calendar:
    """On a day of every month, from 1 to 28, at a local time."""
    if not _whole(day) or not 1 <= day <= 28:
        raise InvalidTaskError("monthly() takes a day from 1 to 28, which every month has")
    return _OnDays(_local(at), _zone(zone), day=day)


def _whole(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _local(at: time) -> time:
    if at.tzinfo is not None or at.microsecond or at.fold:
        raise InvalidTaskError("The time needs whole seconds and no zone; pass the zone in zone=")
    return at


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (KeyError, ValueError, OSError) as error:
        raise InvalidTaskError(
            "zone= is not a time zone known here. If the system has none, install tzdata"
        ) from error


def describe(calendar: Calendar) -> str:
    """Text that changes with the calendar. That of a function says nothing of what it does."""
    match calendar:
        case _Every(interval):
            return f"every {interval // _MILLISECOND} ms"
        case _OnDays(at, zone, weekdays, day):
            return f"at {at.isoformat()} in {zone.key}, weekdays {weekdays}, day {day}"
        case _:
            return "function"


def next_after(calendar: Calendar, after: datetime) -> datetime:
    """The next occurrence as it is stored: in UTC, with milliseconds."""
    try:
        found: Any = calendar(after)
    except Exception as error:
        raise CalendarError(f"The calendar raised {type(error).__name__}") from error
    if not isinstance(found, datetime) or found.tzinfo is None:
        raise CalendarError("The calendar must return a datetime with a time zone")
    try:
        stored = utc_ms(found)
    except OverflowError as error:
        raise CalendarError("The calendar returned a date out of range") from error
    if stored <= after:
        raise CalendarError("The calendar must return a later date than the one it receives")
    return stored


def latest(calendar: Calendar, first: datetime, now: datetime) -> tuple[datetime, datetime]:
    """The latest occurrence from `first`, which is one, up to `now`; and the one that follows it.

    It looks back from `now`, twice as far each time, instead of going through all of them.
    """
    found = first
    calls = 0
    back = timedelta(seconds=1)
    while now - back > first:
        calls += 1
        candidate = next_after(calendar, now - back)
        if candidate <= now:
            found = candidate
            break
        back *= 2
    while calls < _MOST_CALLS:
        calls += 1
        following = next_after(calendar, found)
        if following > now:
            return found, following
        found = following
    raise CalendarError(f"The calendar needs over {_MOST_CALLS} calls: it has too many occurrences")
