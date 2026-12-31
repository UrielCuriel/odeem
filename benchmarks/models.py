"""The same two documents for Odeem and for plain Pydantic, with the same constraints."""

from datetime import datetime
from typing import Annotated

from bson import ObjectId
from odeem import Attr, Contract, Embedded, Generated, Group, Id, Model, Ref
from pydantic import BaseModel, Field, InstanceOf

Title = Annotated[str, Field(max_length=60)]
Count = Annotated[int, Field(ge=0)]


class Author(Embedded):
    name: Attr[str]
    email: Attr[str]


class Note(Model, collection="notes"):
    id: Attr[Annotated[Id, Generated()]]
    title: Attr[Annotated[str, Field(max_length=60)]]
    body: Attr[str]
    views: Attr[Annotated[int, Field(ge=0)]]
    tags: Attr[list[str]]
    author: Attr[Author]
    created_at: Attr[datetime]


class NoteCreate(Contract[Note]):
    title: str
    body: str
    views: int
    tags: list[str]
    author: Author
    created_at: datetime


class NoteSummary(Contract[Note]):
    title: str
    views: int


class Line(Embedded):
    sku: Attr[str]
    quantity: Attr[Annotated[int, Field(ge=0)]]
    price: Attr[float]


class Order(Model, collection="orders"):
    id: Attr[Annotated[Id, Generated()]]
    customer: Attr[str]
    lines: Attr[list[Line]]
    created_at: Attr[datetime]


class SkuTotals(Group[Order], unwind=Order.lines):
    sku: Attr[str] = Order.lines.at(Line.sku).key()
    quantity: Attr[int] = Order.lines.at(Line.quantity).sum()
    price: Attr[float] = Order.lines.at(Line.price).avg()


class Event(Model, collection="events"):
    id: Attr[Annotated[Id, Generated()]]
    at: Attr[int]
    name: Attr[str]


class Comment(Model, collection="comments"):
    id: Attr[Annotated[Id, Generated()]]
    text: Attr[str]
    note: Attr[Ref[Note]]


class PlainAuthor(BaseModel):
    name: str
    email: str


class PlainNote(BaseModel):
    id: InstanceOf[ObjectId] = Field(alias="_id")
    title: Title
    body: str
    views: Count
    tags: list[str]
    author: PlainAuthor
    created_at: datetime


class PlainSummary(BaseModel):
    title: Title
    views: Count


class PlainLine(BaseModel):
    sku: str
    quantity: Count
    price: float


class PlainOrder(BaseModel):
    id: InstanceOf[ObjectId] = Field(alias="_id")
    customer: str
    lines: list[PlainLine]
    created_at: datetime


class PlainSkuTotals(BaseModel):
    sku: str
    quantity: int
    price: float


class PlainEvent(BaseModel):
    id: InstanceOf[ObjectId] = Field(alias="_id")
    at: int
    name: str


class PlainComment(BaseModel):
    id: InstanceOf[ObjectId] = Field(alias="_id")
    text: str
    note: InstanceOf[ObjectId]
