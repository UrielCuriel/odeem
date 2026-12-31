"""Candidato A (elegido): descriptor de acceso dual `Attr[T]`."""

from datetime import datetime
from typing import Annotated, Literal, assert_type

from odeem import (
    Attr,
    Contract,
    Embedded,
    FieldRef,
    Generated,
    Id,
    Kind,
    Model,
    Page,
    Ref,
    default,
    default_factory,
    load_refs,
    omitted,
)
from odeem.query import Find
from odeem_filters import Filters, PagedFilters, filter_by, sort_by
from pydantic import Field


class Author(Embedded):
    name: Attr[str]


class Note(Model, collection="notes"):
    id: Attr[Annotated[Id, Generated()]]
    title: Attr[str]
    views: Attr[int] = default(0)
    subtitle: Attr[str | None] = default(None)
    tags: Attr[list[str]] = default_factory(list[str])
    author: Attr[Author | None] = default(None)


class Other(Model):
    id: Attr[str]
    title: Attr[str]


class NoteCreate(Contract[Note]):
    title: str


class NotePatch(Contract[Note]):
    title: str = omitted()


class OtherCreate(Contract[Other]):
    title: str


class Link(Model):
    id: Attr[str]
    note: Attr[Ref[Note]]
    maybe: Attr[Ref[Note] | None] = default(None)


class Card(Embedded):
    kind: Attr[Literal["card"]] = default("card")
    last4: Attr[str]


class Transfer(Embedded):
    kind: Attr[Literal["transfer"]] = default("transfer")
    iban: Attr[str]


type Method = Annotated[Card | Transfer, Field(discriminator="kind")]


class Order(Model):
    id: Attr[str]
    payment: Attr[Method]
    refund: Attr[Method | None] = default(None)
    tries: Attr[list[Method]] = default_factory(list[Method])


class Event(Model, collection="events"):
    id: Attr[Annotated[Id, Generated()]]
    kind: Attr[Annotated[str, Kind()]]
    user: Attr[str]


class Click(Event, kind="click"):
    x: Attr[int]


class EventCreate(Contract[Event]):
    user: str


class NoteFilters(PagedFilters[Note]):
    title = filter_by(Note.title.eq, Note.title.in_)  # ok: P5 filtros
    subtitle = filter_by(Note.subtitle.eq)  # ok: P5 filtros
    tags = filter_by(Note.tags.contains)  # ok: P5 filtros
    author = filter_by(Note.author.at(Author.name).eq)  # ok: P5 filtros
    sort = sort_by(Note.views.desc(), Note.title.asc())  # ok: P5 filtros


class WrongFilters(Filters[Note]):
    title = filter_by(Note.title)  # error: P5 filtros
    order = filter_by(Note.title.asc)  # error: P5 filtros
    sort = sort_by(Note.title)  # error: P5 filtros


def instance(note: Note) -> None:
    assert_type(note.title, str)  # ok: S01
    assert_type(note.views, int)  # ok: S01
    note.title = "x"  # ok: S01
    note.title = 1  # error: S01
    note.nope  # error: S01


def selector() -> None:
    assert_type(Note.title, FieldRef[Note, str])  # ok: S02
    Note.find().where(Note.title.eq("x"), Note.views.gt(1))  # ok: S02
    Note.update().set(Note.title, "x").inc(Note.views, 1)  # ok: S02
    Note.nope  # error: S03
    Note.title.eq(1)  # error: S04
    Note.title.in_([1])  # error: S04
    Note.update().set(Note.title, 1)  # error: S04
    Note.update().inc(Note.title, 1)  # error: S04
    Note.find().where(Other.title.eq("x"))  # error: S05
    Note.find().sort(Other.title.asc())  # error: S05
    Note.update().set(Other.title, "x")  # error: S05
    Note.find().where(True)  # error: S05


def nested() -> None:
    assert_type(Note.author.at(Author.name), FieldRef[Note, str])  # ok: S07 anidado
    Note.author.at(Author.name).eq(1)  # error: S07 anidado
    Note.tags.contains("a")  # ok: S07 lista
    Note.tags.contains(1)  # error: S07 lista
    Note.subtitle.eq(None)  # ok: S07 nullable
    Note.title.eq(None)  # error: S07 nullable


def unions(order: Order) -> None:
    assert_type(Order.payment.at(Card.last4), FieldRef[Order, str])  # ok: S08 uniones
    assert_type(Order.refund.at(Transfer.iban), FieldRef[Order, str])  # ok: S08 uniones
    assert_type(Order.tries.at(Card.last4), FieldRef[Order, str])  # ok: S08 uniones
    Order.update().set(Order.payment, Card(last4="1"))  # ok: S08 uniones
    if isinstance(order.payment, Card):
        assert_type(order.payment.last4, str)  # ok: S08 uniones
    Order.payment.at(Author.name)  # error: S08 uniones
    Order.tries.at(Author.name)  # error: S08 uniones
    Order.payment.at(Card.last4).eq(1)  # error: S08 uniones
    Order.update().set(Order.payment, Author(name="x"))  # error: S08 uniones


async def inheritance() -> None:
    assert_type(await Event.find().to_list(), list[Event])  # ok: S09 herencia
    assert_type(await Click.find().one(), Click)  # ok: S09 herencia
    assert_type(Click.user, FieldRef[Click, str])  # ok: S09 herencia
    Event.find().where(Event.kind.in_(["click"]))  # ok: S09 herencia
    for event in await Event.find().to_list():
        if isinstance(event, Click):
            assert_type(event.x, int)  # ok: S09 herencia
    Event.find().where(Click.x.gt(1))  # error: S09 herencia
    Event.x  # error: S09 herencia


def construct(now: datetime) -> None:
    Tag = Other(id="a", title="b")  # ok: S06 constructor
    assert_type(Tag.id, str)  # ok: S06 constructor
    Other(id="a")  # error: S06 constructor
    Other(id="a", title=1)  # error: S06 constructor
    NoteCreate(title="x")  # ok: C01 contrato
    NoteCreate()  # error: C01 contrato
    NoteCreate(title=1)  # error: C01 contrato
    NotePatch()  # ok: C02 contrato parcial


async def results() -> None:
    assert_type(await Note.find().to_list(), list[Note])  # ok: S07 resultado
    assert_type(await Note.find().one_or_none(), Note | None)  # ok: S07 resultado
    assert_type(Note.find().select(NoteCreate), Find[Note, NoteCreate])  # ok: S07 proyección
    assert_type(await Note.insert(NoteCreate(title="x")), Note)  # ok: C03 creación
    await Note.insert(OtherCreate(title="x"))  # error: C03 creación
    assert_type(await Note.insert_many([NoteCreate(title="x")]), list[Note])  # ok: C03 en bloque
    await Note.insert_many([OtherCreate(title="x")])  # error: C03 en bloque
    await Note.insert_many(NoteCreate(title="x"))  # error: C03 en bloque


async def instance_writes(note: Note, other: Other) -> None:
    assert_type(await note.save(), bool)  # ok: P3 guardar
    await note.save(note)  # error: P3 guardar
    await Note.save()  # error: P3 guardar
    assert_type(await Note.save_many([note]), int)  # ok: P3 guardar en bloque
    await Note.save_many([other])  # error: P3 guardar en bloque


async def references(link: Link, note: Note, other: Other) -> None:
    assert_type(link.note, Ref[Note])  # ok: P4 referencias
    link.note = Ref.to(note)  # ok: P4 referencias
    Link.note.eq(Ref(Note, note.id))  # ok: P4 referencias
    Link.note.eq(Ref(Other, "a"))  # error: P4 referencias
    Link.note.eq(note)  # error: P4 referencias
    link.note.title  # error: P4 referencias
    assert_type(
        await load_refs([link.note, link.maybe]), dict[Ref[Note], Note]
    )  # ok: P4 referencias
    link.note = Ref.to(other)  # error: P4 referencias


async def pages() -> None:
    page = await Note.find().select(NoteCreate).page(20)
    assert_type(page, Page[NoteCreate])  # ok: P4 paginación
    assert_type(page.items, list[NoteCreate])  # ok: P4 paginación
    await Note.find().page(20, page.next)  # ok: P4 paginación
    await Note.find().page(20, 5)  # error: P4 paginación


async def filters(params: NoteFilters) -> None:
    assert_type(params.sort, list[str])  # ok: P5 filtros
    assert_type(params.apply(Note.find()), Find[Note, Note])  # ok: P5 filtros
    assert_type(
        await params.page(Note.find().select(NoteCreate)), Page[NoteCreate]
    )  # ok: P5 filtros
    params.apply(Other.find())  # error: P5 filtros
    Other.find().where(*params.predicates())  # error: P5 filtros
    NoteFilters(sort=1)  # error: P5 filtros
