"""The documents of `models.py` for Beanie, with and without tracking of changes."""

from datetime import datetime

from beanie import Document, Link
from models import Count, PlainAuthor, PlainLine, Title
from pydantic import BaseModel

# The fields come from mixins: if one Document inherited from another, Beanie would treat them as
# related and send both to the same database.


class NoteFields(BaseModel):
    title: Title
    body: str
    views: Count
    tags: list[str]
    author: PlainAuthor
    created_at: datetime


class OrderFields(BaseModel):
    customer: str
    lines: list[PlainLine]
    created_at: datetime


class Note(NoteFields, Document):
    class Settings:
        name = "notes"


class StateNote(NoteFields, Document):
    class Settings:
        name = "notes"
        use_state_management = True


class Order(OrderFields, Document):
    class Settings:
        name = "orders"


class StateOrder(OrderFields, Document):
    class Settings:
        name = "orders"
        use_state_management = True


class Event(Document):
    at: int
    name: str

    class Settings:
        name = "events"


class Comment(Document):
    text: str
    note: Link[Note]

    class Settings:
        name = "comments"
