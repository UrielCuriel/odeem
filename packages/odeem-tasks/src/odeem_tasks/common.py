"""What the parts of the worker share."""

from __future__ import annotations

import asyncio
from datetime import timedelta

from .errors import InvalidTaskError

UNAUTHORIZED = 13
"""Code of MongoDB for a missing privilege. Waiting does not fix it."""

ANSWER = 10.0
"""Seconds that MongoDB has to answer. A call without an answer is repeated or left to expire."""

LAST_ANSWER = 1.0
"""The same once the worker is stopping."""

LONGEST_WAIT = 60.0


def between(name: str, value: timedelta, least: timedelta, most: timedelta) -> None:
    if not least <= value <= most:
        raise InvalidTaskError(f"{name}= goes from {least} to {most}")


async def is_set(event: asyncio.Event, seconds: float) -> bool:
    """Wait for the event at most that long, and return whether it is set."""
    try:
        async with asyncio.timeout(seconds):
            await event.wait()
    except TimeoutError:
        return False
    return True
