"""Candidate A (chosen): dual-access descriptor `Attr[T]`."""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal, assert_type

from odeem import (
    Attr,
    Contract,
    Embedded,
    FieldRef,
    Generated,
    Group,
    Id,
    Kind,
    Model,
    Page,
    Ref,
    count,
    default,
    default_factory,
    load_refs,
    omitted,
)
from odeem.fields import Expr
from odeem.query import Find
from odeem_filters import Filters, PagedFilters, filter_by, sort_by
from pydantic import Field


class Author(Embedded):
    name: Attr[str]


class Editor(Embedded):
    alias: Attr[str]


class Note(Model, collection="notes"):
    id: Attr[Annotated[Id, Generated()]]
    title: Attr[str]
    views: Attr[int] = default(0)
    subtitle: Attr[str | None] = default(None)
    tags: Attr[list[str]] = default_factory(list[str])
    readers: Attr[set[str]] = default_factory(set[str])
    editors: Attr[frozenset[str]] = default_factory(frozenset[str])
    path: Attr[tuple[str, ...]] = default_factory(tuple[str, ...])
    author: Attr[Author | None] = default(None)
    authors: Attr[list[Author | Editor]] = default_factory(list[Author | Editor])
    aliases: Attr[list[str] | None] = default(None)


class Other(Model):
    id: Attr[str]
    tags: Attr[list[str]] = default_factory(list[str])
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
    title = filter_by(Note.title.eq, Note.title.in_)  # ok: P5 filters
    subtitle = filter_by(Note.subtitle.eq)  # ok: P5 filters
    tags = filter_by(Note.tags.contains)  # ok: P5 filters
    author = filter_by(Note.author.at(Author.name).eq)  # ok: P5 filters
    sort = sort_by(Note.views.desc(), Note.title.asc())  # ok: P5 filters


class WrongFilters(Filters[Note]):
    title = filter_by(Note.title)  # error: P5 filters
    order = filter_by(Note.title.asc)  # error: P5 filters
    sort = sort_by(Note.title)  # error: P5 filters


class Sale(Model):
    id: Attr[int]
    price: Attr[Decimal]
    discount: Attr[Decimal | None] = default(None)
    rating: Attr[int | None] = default(None)
    at: Attr[datetime]
    paid: Attr[bool] = default(False)


class Sales(Group[Sale]):
    day: Attr[datetime] = Sale.at.trunc("day")  # ok: P6 groups
    sales: Attr[int] = count()  # ok: P6 groups
    price: Attr[Decimal] = Sale.price.sum()  # ok: P6 groups
    discount: Attr[Decimal] = Sale.discount.sum()  # ok: P6 groups
    average: Attr[Decimal | None] = Sale.discount.avg()  # ok: P6 groups
    rating: Attr[float | None] = Sale.rating.avg()  # ok: P6 groups
    best: Attr[int | None] = Sale.rating.max()  # ok: P6 groups


class WrongSales(Group[Sale]):
    day: Attr[str] = Sale.at.trunc("day")  # error: P6 groups
    unit: Attr[datetime] = Sale.at.trunc("days")  # error: P6 groups
    sales: Attr[str] = count()  # error: P6 groups
    price: Attr[float] = Sale.price.sum()  # error: P6 groups
    rating: Attr[float] = Sale.rating.avg()  # error: P6 groups
    paid: Attr[int] = Sale.paid.sum()  # error: P6 groups


class Tags(Group[Note], unwind=Note.tags):
    tag: Attr[str] = Note.tags.key()  # ok: P6 groups
    author: Attr[str | None] = Note.author.at(Author.name).nullable().min()  # ok: P6 groups


async def groups() -> None:
    query = Sale.find().where(Sale.paid.eq(True)).group(Sales)
    assert_type(await query.to_list(), list[Sales])  # ok: P6 groups
    query.where(Sales.sales.gt(1)).sort(Sales.day.asc())  # ok: P6 groups
    query.where(Sales.sales.gt("1"))  # error: P6 groups
    query.where(Sale.paid.eq(True))  # error: P6 groups
    query.sort(Tags.tag.asc())  # error: P6 groups
    assert_type(await Note.find().aggregate([], Note).one(), Note)  # ok: P6 groups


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
    Note.update().push(Note.tags, "a").add_to_set(Note.path, "a")  # ok: S02 item
    Note.update().pull(Note.aliases, "a", limits="check")  # ok: S02 item
    Note.update().push(Note.authors, Author(name="a"))  # ok: S02 item
    Note.update().pull_where(Note.authors, Author.name.eq("a"))  # ok: S02 item
    Note.update().pull_where(
        Note.authors, Author.name.eq("a"), ~Author.name.eq("b")
    )  # ok: S02 item
    Note.update().pull_where(Note.authors, Note.title.eq("a"))  # error: S04 item
    Note.update().pull_where(Note.authors, "a")  # error: S04 item
    Note.update().pull_where(Note.authors)  # error: S04 item
    Note.update().pull_where(Note.author, Author.name.eq("a"))  # error: S04 item
    Note.update().push(Note.tags, 1)  # error: S04 item
    Note.update().push(Note.tags, ["a"])  # error: S04 item
    Note.update().add_to_set(Note.aliases, None)  # error: S04 item
    Note.update().pull(Note.authors, "a")  # error: S04 item
    Note.update().add_to_set(Note.readers, "a")  # error: S04 item
    Note.update().push(Note.title, "a")  # error: S04 item
    Note.update().push(Other.tags, "a")  # error: S04 item
    Note.find().where(Other.title.eq("x"))  # error: S05
    Note.find().sort(Other.title.asc())  # error: S05
    Note.update().set(Other.title, "x")  # error: S05
    Note.find().where(True)  # error: S05


def nested() -> None:
    assert_type(Note.author.at(Author.name), FieldRef[Note, str])  # ok: S07 nested
    Note.author.at(Author.name).eq(1)  # error: S07 nested
    Note.tags.contains("a")  # ok: S07 list
    Note.tags.contains(1)  # error: S07 list
    Note.readers.contains("a")  # ok: S07 set
    Note.readers.contains(1)  # error: S07 set
    Note.editors.contains("a")  # ok: S07 set
    Note.path.contains("a")  # ok: S07 tuple
    Note.path.contains(1)  # error: S07 tuple
    Note.title.contains("a")  # error: S07 list
    Note.subtitle.eq(None)  # ok: S07 nullable
    Note.title.eq(None)  # error: S07 nullable


def unions(order: Order) -> None:
    assert_type(Order.payment.at(Card.last4), FieldRef[Order, str])  # ok: S08 unions
    assert_type(Order.refund.at(Transfer.iban), FieldRef[Order, str])  # ok: S08 unions
    assert_type(Order.tries.at(Card.last4), FieldRef[Order, str])  # ok: S08 unions
    Order.update().set(Order.payment, Card(last4="1"))  # ok: S08 unions
    if isinstance(order.payment, Card):
        assert_type(order.payment.last4, str)  # ok: S08 unions
    assert_type(Order.payment.matches(Card.last4.eq("1")), Expr[Order])  # ok: S08 unions
    assert_type(Order.refund.matches(Transfer.iban.eq("1")), Expr[Order])  # ok: S08 unions
    Order.find().where(
        ~Order.tries.matches(~Card.last4.eq("1"), Card.kind.eq("card"))
    )  # ok: S08 unions
    assert_type(Note.author.matches(Author.name.eq("Ada")), Expr[Note])  # ok: S07 nested
    Note.author.matches(Note.title.eq("Ada"))  # error: S07 nested
    Order.payment.matches(Author.name.eq("x"))  # error: S08 unions
    Order.refund.matches(Author.name.eq("x"))  # error: S08 unions
    Order.tries.matches(Author.name.eq("x"))  # error: S08 unions
    Order.payment.matches()  # error: S08 unions
    Order.payment.matches(Card.last4)  # error: S08 unions
    Order.payment.at(Author.name)  # error: S08 unions
    Order.tries.at(Author.name)  # error: S08 unions
    Order.payment.at(Card.last4).eq(1)  # error: S08 unions
    Order.update().set(Order.payment, Author(name="x"))  # error: S08 unions


async def inheritance() -> None:
    assert_type(await Event.find().to_list(), list[Event])  # ok: S09 inheritance
    assert_type(await Click.find().one(), Click)  # ok: S09 inheritance
    assert_type(Click.user, FieldRef[Click, str])  # ok: S09 inheritance
    Event.find().where(Event.kind.in_(["click"]))  # ok: S09 inheritance
    for event in await Event.find().to_list():
        if isinstance(event, Click):
            assert_type(event.x, int)  # ok: S09 inheritance
    Event.find().where(Click.x.gt(1))  # error: S09 inheritance
    Event.x  # error: S09 inheritance


def construct(now: datetime) -> None:
    Tag = Other(id="a", title="b")  # ok: S06 constructor
    assert_type(Tag.id, str)  # ok: S06 constructor
    Other(id="a")  # error: S06 constructor
    Other(id="a", title=1)  # error: S06 constructor
    NoteCreate(title="x")  # ok: C01 contract
    NoteCreate()  # error: C01 contract
    NoteCreate(title=1)  # error: C01 contract
    NotePatch()  # ok: C02 partial contract


async def results() -> None:
    assert_type(await Note.find().to_list(), list[Note])  # ok: S07 result
    assert_type(await Note.find().one_or_none(), Note | None)  # ok: S07 result
    assert_type(Note.find().select(NoteCreate), Find[Note, NoteCreate])  # ok: S07 projection
    assert_type(await Note.insert(NoteCreate(title="x")), Note)  # ok: C03 creation
    await Note.insert(OtherCreate(title="x"))  # error: C03 creation
    assert_type(await Note.insert_many([NoteCreate(title="x")]), list[Note])  # ok: C03 in bulk
    await Note.insert_many([OtherCreate(title="x")])  # error: C03 in bulk
    await Note.insert_many(NoteCreate(title="x"))  # error: C03 in bulk


async def instance_writes(note: Note, other: Other) -> None:
    assert_type(await note.save(), bool)  # ok: P3 save
    await note.save(note)  # error: P3 save
    await Note.save()  # error: P3 save
    assert_type(await Note.save_many([note]), int)  # ok: P3 save in bulk
    await Note.save_many([other])  # error: P3 save in bulk


async def upserts(note: Note) -> None:
    query = Note.update().where(Note.title.eq("x"))
    upsert = query.or_insert(NoteCreate(title="x"))  # ok: P3 upsert
    assert_type(await upsert.one_and_return("after"), Note)  # ok: P3 upsert
    assert_type(await upsert.one_and_return("before"), Note | None)  # ok: P3 upsert
    await Note.upsert_many([upsert, query.or_insert(note)])  # ok: P3 upsert
    query.or_insert(OtherCreate(title="x"))  # error: P3 upsert
    await Other.upsert_many([upsert])  # error: P3 upsert


async def references(link: Link, note: Note, other: Other) -> None:
    assert_type(link.note, Ref[Note])  # ok: P4 references
    link.note = Ref.to(note)  # ok: P4 references
    Link.note.eq(Ref(Note, note.id))  # ok: P4 references
    Link.note.eq(Ref(Other, "a"))  # error: P4 references
    Link.note.eq(note)  # error: P4 references
    link.note.title  # error: P4 references
    assert_type(
        await load_refs([link.note, link.maybe]), dict[Ref[Note], Note]
    )  # ok: P4 references
    link.note = Ref.to(other)  # error: P4 references


async def pages() -> None:
    page = await Note.find().select(NoteCreate).page(20)
    assert_type(page, Page[NoteCreate])  # ok: P4 pagination
    assert_type(page.items, list[NoteCreate])  # ok: P4 pagination
    await Note.find().page(20, page.next)  # ok: P4 pagination
    await Note.find().page(20, 5)  # error: P4 pagination


async def filters(params: NoteFilters) -> None:
    assert_type(params.sort, list[str])  # ok: P5 filters
    assert_type(params.apply(Note.find()), Find[Note, Note])  # ok: P5 filters
    assert_type(
        await params.page(Note.find().select(NoteCreate)), Page[NoteCreate]
    )  # ok: P5 filters
    params.apply(Other.find())  # error: P5 filters
    Other.find().where(*params.predicates())  # error: P5 filters
    NoteFilters(sort=1)  # error: P5 filters
