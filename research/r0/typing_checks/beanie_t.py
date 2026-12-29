from typing import assert_type

from beanie import Document
from beanie.odm.operators.update.general import Set
from pydantic import BaseModel


class Meta(BaseModel):
    source: str = "web"


class Note(Document):
    title: str
    rating: int = 0
    meta: Meta = Meta()


class Other(Document):
    thing: str = ""


async def f(n: Note) -> None:
    Note.find(Note.title == "a")  # T1 ok
    Note.find(Note.titel == "a")  # T2 error
    Note.find(Note.rating > "x")  # T3 error
    Set({Note.rating: "x"})  # T4 error
    assert_type(await Note.find_one(Note.title == "a"), Note | None)  # T5 ok
    assert_type(n.title, str)  # T6 ok
    Note(title=1)  # T7 error
    Note.find(Other.thing == "a")  # T8 error
    Note.find(Note.meta.sourze == "a")  # T9 error
    Note.find().sort(-Note.title)  # T10 ok
    Set({Note.title: "b"})  # T11 ok
    Note.find(Note.rating == "x")  # T12 error
    Note(title="a")  # T13 ok
