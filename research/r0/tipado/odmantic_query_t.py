from odmantic import AIOEngine, EmbeddedModel, Model, query


class Meta(EmbeddedModel):
    source: str = "web"


class Note(Model):
    title: str
    rating: int = 0
    meta: Meta = Meta()


class Otro(Model):
    cosa: str = ""


async def f(n: Note, e: AIOEngine) -> None:
    e.find(Note, query.eq(Note.title, "a"))  # T1 ok
    e.find(Note, query.eq(Note.titel, "a"))  # T2 error
    e.find(Note, query.gt(Note.rating, "x"))  # T3 error
    e.find(Note, query.eq(Otro.cosa, "a"))  # T8 error
    e.find(Note, query.eq(Note.rating, "x"))  # T12 error
