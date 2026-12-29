from typing import assert_type

import mongoz
from mongoz import Document, Q


class Note(Document):
    title: str = mongoz.String()
    rating: int = mongoz.Integer(default=0)


class Other(Document):
    thing: str = mongoz.String()


async def f(n: Note) -> None:
    Note.objects.filter(title="a")  # T1 ok
    Note.objects.filter(titel="a")  # T2 error
    Note.objects.filter(rating__gt="x")  # T3 error
    await n.update(rating="x")  # T4 error
    assert_type(await Note.objects.first(), Note | None)  # T5 ok
    assert_type(n.title, str)  # T6 ok
    Note(title=1)  # T7 error
    Note.query(Q.eq(Other.thing, "a"))  # T8 error
    Note.objects.sort("title", mongoz.Order.DESCENDING)  # T10 ok
    await n.update(title="b")  # T11 ok
    Note.objects.filter(rating="x")  # T12 error
    Note(title="a")  # T13 ok
