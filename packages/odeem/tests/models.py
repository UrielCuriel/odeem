"""Synthetic entities of the common fixture in RESEARCH.md §4."""

from datetime import datetime
from typing import Annotated

from annotated_types import Ge
from odeem import (
    Attr,
    BsonName,
    Contract,
    CreatedAt,
    Embedded,
    Generated,
    Id,
    Internal,
    Model,
    UpdatedAt,
    default,
    default_factory,
    omitted,
)
from pydantic import AfterValidator, StringConstraints


def not_shouting(value: str) -> str:
    if value.isupper():
        raise ValueError("no grites")
    return value


class Author(Embedded):
    name: Attr[Annotated[str, BsonName("n")]]
    email: Attr[Annotated[str, Internal()]]


class Note(Model, collection="notes"):
    id: Attr[Annotated[Id, Generated()]]
    title: Attr[
        Annotated[
            str, StringConstraints(max_length=40), AfterValidator(not_shouting), BsonName("t")
        ]
    ]
    body: Attr[str]
    subtitle: Attr[str | None] = default(None)
    views: Attr[Annotated[int, Ge(0)]] = default(0)
    tags: Attr[list[str]] = default_factory(list[str])
    author: Attr[Author | None] = default(None)
    internal_tag: Attr[Annotated[str, Internal()]] = default("default")
    created_at: Attr[Annotated[datetime, CreatedAt()]]
    updated_at: Attr[Annotated[datetime, UpdatedAt()]]


class Tag(Model, collection="tags"):
    id: Attr[str]
    label: Attr[str]


class AuthorPublic(Contract[Author]):
    name: str


class NoteCreate(Contract[Note]):
    title: str
    body: str


class NotePatch(Contract[Note]):
    title: str = omitted()
    subtitle: str | None = omitted()


class NoteSummary(Contract[Note]):
    id: Id
    title: str
    author: AuthorPublic | None
    created_at: datetime
