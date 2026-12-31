from typing import assert_type

from lightodm import MongoBaseModel


class Note(MongoBaseModel):
    title: str
    rating: int = 0

    class Settings:
        name = "notes"


async def f(n: Note) -> None:
    await Note.afind({"title": "a"})  # T1 ok
    await Note.afind({"titel": "a"})  # T2 error
    await Note.afind({"rating": {"$gt": "x"}})  # T3 error
    await Note.aupdate_one({}, {"$set": {"rating": "x"}})  # T4 error
    assert_type(await Note.afind_one({"title": "a"}), Note | None)  # T5 ok
    assert_type(n.title, str)  # T6 ok
    Note(title=1)  # T7 error
    await Note.afind({}, sort=[("title", -1)])  # T10 ok
    await Note.aupdate_one({}, {"$set": {"title": "b"}})  # T11 ok
    await Note.afind({"rating": "x"})  # T12 error
    Note(title="a")  # T13 ok
