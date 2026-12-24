"""Candidato B: `fields(Note)` tipado como instancia y `col()` para fijar el tipo."""

from typing import assert_type

from col_prototype import Col, col, fields, where
from pydantic import BaseModel


class Author(BaseModel):
    name: str


class Note(BaseModel):
    title: str
    subtitle: str | None = None
    tags: list[str] = []
    author: Author | None = None


class Other(BaseModel):
    title: str


n = fields(Note)
o = fields(Other)


def instance(note: Note) -> None:
    assert_type(note.title, str)  # ok: S01
    note.title = "x"  # ok: S01
    note.title = 1  # error: S01
    note.nope  # error: S01


def selector() -> None:
    assert_type(col(n.title), Col[str])  # ok: S02
    where(Note, col(n.title).eq("x"))  # ok: S02
    n.nope  # error: S03
    col(n.title).eq(1)  # error: S04
    col(n.title).in_([1])  # error: S04
    where(Note, col(o.title).eq("x"))  # error: S05


def nested() -> None:
    col(n.author.name)  # ok: S07 anidado
    col(n.tags[0]).eq(1)  # error: S07 lista
    col(n.subtitle).eq(None)  # ok: S07 nullable
    col(n.title).eq(None)  # error: S07 nullable
