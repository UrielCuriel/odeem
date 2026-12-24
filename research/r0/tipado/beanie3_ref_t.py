from beanie import Document
from beanie.fields import ref
from pydantic import BaseModel


class Meta(BaseModel):
    source: str = "web"


class Note(Document):
    title: str
    rating: int = 0
    meta: Meta = Meta()


class Otro(Document):
    cosa: str = ""


async def f(n: Note) -> None:
    Note.find(ref(Note.title) == "a")  # T1 ok
    Note.find(ref(Note.titel) == "a")  # T2 error
    Note.find(ref(Note.rating) > "x")  # T3 error
    Note.find(ref(Otro.cosa) == "a")  # T8 error
    Note.find(ref(Note.meta).sourze == "a")  # T9 error
    Note.find().sort(-ref(Note.title))  # T10 ok
    Note.find(ref(Note.rating) == "x")  # T12 error
