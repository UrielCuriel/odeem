from typing import TypedDict, assert_type

from pymongo.asynchronous.collection import AsyncCollection


class Note(TypedDict):
    title: str
    rating: int


async def f(col: AsyncCollection[Note]) -> None:
    await col.find_one({"title": "a"})  # T1 ok
    await col.find_one({"titel": "a"})  # T2 error
    await col.find_one({"rating": {"$gt": "x"}})  # T3 error
    await col.update_one({}, {"$set": {"rating": "x"}})  # T4 error
    assert_type(await col.find_one({"title": "a"}), Note | None)  # T5 ok
    await col.insert_one({"title": 1, "rating": 0})  # T7 error
    col.find({}, sort=[("title", -1)])  # T10 ok
    await col.update_one({}, {"$set": {"title": "b"}})  # T11 ok
    await col.find_one({"rating": "x"})  # T12 error
