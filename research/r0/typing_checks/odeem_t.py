from typing import Annotated, assert_type

from odeem import Attr, Embedded, Generated, Id, Model, default, default_factory


class Meta(Embedded):
    source: Attr[str] = default("web")


class Note(Model, collection="notes"):
    id: Attr[Annotated[Id, Generated()]]
    title: Attr[str]
    rating: Attr[int] = default(0)
    meta: Attr[Meta] = default_factory(Meta)


class Other(Model, collection="others"):
    id: Attr[Annotated[Id, Generated()]]
    thing: Attr[str]


async def f(n: Note, i: Id) -> None:
    Note.find().where(Note.title.eq("a"))  # T1 ok
    Note.find().where(Note.titel.eq("a"))  # T2 error
    Note.find().where(Note.rating.gt("x"))  # T3 error
    Note.update().set(Note.rating, "x")  # T4 error
    assert_type(await Note.find().where(Note.title.eq("a")).one_or_none(), Note | None)  # T5 ok
    assert_type(n.title, str)  # T6 ok
    Note(id=i, title=1)  # T7 error
    Note.find().where(Other.thing.eq("a"))  # T8 error
    Note.find().where(Note.meta.at(Meta.sourze).eq("a"))  # T9 error
    Note.find().sort(Note.title.desc())  # T10 ok
    Note.update().set(Note.title, "b")  # T11 ok
    Note.find().where(Note.rating.eq("x"))  # T12 error
    Note(id=i, title="a")  # T13 ok
