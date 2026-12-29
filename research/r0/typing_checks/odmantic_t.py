from typing import assert_type

from odmantic import AIOEngine, EmbeddedModel, Model, query


class Meta(EmbeddedModel):
    source: str = "web"


class Note(Model):
    title: str
    rating: int = 0
    meta: Meta = Meta()


class Other(Model):
    thing: str = ""


async def f(n: Note, e: AIOEngine) -> None:
    e.find(Note, Note.title == "a")  # T1 ok
    e.find(Note, Note.titel == "a")  # T2 error
    e.find(Note, Note.rating > "x")  # T3 error
    assert_type(await e.find_one(Note, Note.title == "a"), Note | None)  # T5 ok
    assert_type(n.title, str)  # T6 ok
    Note(title=1)  # T7 error
    e.find(Note, Other.thing == "a")  # T8 error
    e.find(Note, Note.meta.sourze == "a")  # T9 error
    e.find(Note, sort=query.desc(Note.title))  # T10 ok
    e.find(Note, Note.rating == "x")  # T12 error
    Note(title="a")  # T13 ok
