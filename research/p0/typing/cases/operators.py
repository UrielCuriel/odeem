"""Candidato C (control): operadores sobre los atributos de clase de Pydantic."""

from pydantic import BaseModel


class Note(BaseModel):
    title: str


class Other(BaseModel):
    title: str


def where(model: type[BaseModel], *exprs: bool) -> None: ...


def selector() -> None:
    where(Note, Note.title == "x")  # ok: S02
    Note.nope  # error: S03
    where(Note, Note.title == 1)  # error: S04
    where(Note, Other.title == "x")  # error: S05
