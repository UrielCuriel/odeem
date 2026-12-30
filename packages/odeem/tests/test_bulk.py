"""Bulk writes on a real MongoDB."""

import asyncio
from contextvars import copy_context
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any
from uuid import UUID

import pytest
from models import Author, Note, NoteCreate, Tag
from odeem import (
    Attr,
    Contract,
    Generated,
    Id,
    Internal,
    Model,
    OdeemContext,
    Revision,
    UpdatedAt,
    default,
)
from odeem import save as saving
from odeem import transaction as in_transaction
from odeem.errors import (
    ExpiredContextError,
    InvalidContractError,
    InvalidQueryError,
    NoActiveContextError,
    NotFoundError,
    NotLoadedError,
    PartialWriteError,
    RevisionConflictError,
    StaleDocumentError,
)
from pydantic import ValidationError
from pymongo import WriteConcern
from pymongo.errors import (
    AutoReconnect,
    DuplicateKeyError,
    PyMongoError,
    WriteConcernError,
    WriteError,
)


class Account(Model, collection="accounts"):
    id: Attr[Annotated[Id, Generated()]]
    name: Attr[str]
    tenant: Attr[Annotated[str, Internal()]]
    revision: Attr[Annotated[int, Revision()]] = default(0)


class AccountCreate(Contract[Account]):
    name: str


async def test_insert_many_returns_what_was_stored(db: OdeemContext) -> None:
    async with db:
        notes = await Note.insert_many(NoteCreate(title=f"n{i}", body="b") for i in range(50))
        assert [n.title for n in notes] == [f"n{i}" for i in range(50)]
        assert await Note.find().sort(Note.id.asc()).to_list() == notes
        assert len({n.created_at for n in notes}) == 1

        # The returned entities can be saved, like those of insert().
        notes[3].body = "c"
        assert await notes[3].save()


async def test_insert_many_shares_internal_values(db: OdeemContext) -> None:
    async with db:
        rows = [AccountCreate(name="a"), AccountCreate(name="b")]
        saved = await Account.insert_many(rows, tenant="t1")
        assert [(a.name, a.tenant, a.revision) for a in saved] == [("a", "t1", 1), ("b", "t1", 1)]
        with pytest.raises(InvalidContractError):
            await Account.insert_many(saved, tenant="t2")


async def test_insert_many_accepts_entities(db: OdeemContext) -> None:
    moment = datetime(2026, 1, 1, 0, 0, 0, 123456, tzinfo=UTC)
    async with db:
        first = await Note.insert(NoteCreate(title="a", body="b"))
        other = first.model_copy(update={"id": Id(), "created_at": moment})
        (saved,) = await Note.insert_many([other])
        assert saved.created_at == moment - timedelta(microseconds=456)


async def test_insert_many_without_documents(db: OdeemContext) -> None:
    with pytest.raises(NoActiveContextError):
        await Tag.insert_many([])
    assert await Tag.insert_many([], using=db) == []


async def test_insert_many_validates_everything_first(db: OdeemContext) -> None:
    broken = Tag(id="b", label="x")
    broken.label = 5  # type: ignore[assignment]
    async with db:
        with pytest.raises(ValidationError) as caught:
            await Tag.insert_many([Tag(id="a", label="x"), broken])
        assert caught.value.__notes__ == ["In document 1 of insert_many(). Nothing was written."]
        assert await Tag.find().count() == 0


async def test_insert_many_tells_what_was_rejected(db: OdeemContext) -> None:
    async with db:
        await Tag.insert(Tag(id="b", label="stored"))
        with pytest.raises(PartialWriteError) as caught:
            await Tag.insert_many([Tag(id=key, label="secret") for key in "abcad"])
        error = caught.value
        assert [t.id for t in error.written] == ["a", "c", "d"]
        assert list(error.failed) == [1, 3]
        assert all(type(e) is DuplicateKeyError for e in error.failed.values())
        assert str(error).startswith("Tag: 3 of 5 documents were written (DuplicateKeyError)")
        assert "secret" not in repr(error.failed) and "secret" not in str(error)
        assert await Tag.find().count() == 4

        error.written[0].label = "changed"
        assert await error.written[0].save()


async def test_insert_many_reports_other_server_errors(db: OdeemContext) -> None:
    rule: dict[str, Any] = {"label": {"$ne": "bad"}}
    await db.database.create_collection("tags", validator=rule)
    async with db:
        with pytest.raises(PartialWriteError) as caught:
            await Tag.insert_many([Tag(id="a", label="bad"), Tag(id="b", label="ok")])
        assert type(caught.value.failed[0]) is WriteError
        assert [t.id for t in caught.value.written] == ["b"]


async def test_insert_many_in_a_transaction_is_all_or_nothing(db: OdeemContext) -> None:
    async with db:
        await Tag.insert(Tag(id="b", label="stored"))
        with pytest.raises(PartialWriteError) as caught:
            async with in_transaction():
                await Tag.insert_many([Tag(id=key, label="x") for key in "abc"])
        assert list(caught.value.written) == [] and list(caught.value.failed) == [1]
        assert await Tag.find().count() == 1


async def test_insert_many_forgets_an_aborted_transaction(db: OdeemContext) -> None:
    saved: list[Tag] = []
    async with db:
        with pytest.raises(ZeroDivisionError):
            async with in_transaction():
                saved = await Tag.insert_many([Tag(id="a", label="x")])
                raise ZeroDivisionError
        assert await Tag.find().count() == 0
        saved[0].label = "y"
        with pytest.raises(NotLoadedError):
            await saved[0].save()


async def test_insert_many_needs_a_live_scope(db: OdeemContext) -> None:
    async with db.scope():
        inherited = copy_context()
    with pytest.raises(ExpiredContextError):
        await asyncio.create_task(Tag.insert_many([Tag(id="a", label="x")]), context=inherited)


def unreachable(db: OdeemContext) -> OdeemContext:
    """The same database, asking for more copies than there are servers."""
    concern = WriteConcern(w=3, wtimeout=100)
    return OdeemContext(db.database.with_options(write_concern=concern))


async def test_insert_many_tells_that_the_write_concern_was_not_met(db: OdeemContext) -> None:
    async with unreachable(db):
        with pytest.raises(PartialWriteError, match="write concern was not met") as caught:
            await Tag.insert_many([Tag(id=key, label="x") for key in "aab"])
        assert [t.id for t in caught.value.written] == ["a", "b"]
        assert list(caught.value.failed) == [1]
        assert type(caught.value.__cause__) is WriteConcernError
        with pytest.raises(PyMongoError):
            await Tag.insert_many([Tag(id="c", label="x")])


# --------------------------------------------------------------------------- save_many()


class Job(Model, collection="jobs"):
    id: Attr[UUID]
    name: Attr[str]
    owner: Attr[Author | None] = default(None)
    revision: Attr[Annotated[int, Revision()]] = default(0)
    updated_at: Attr[Annotated[datetime, UpdatedAt()]]


async def add_jobs(count: int) -> list[Job]:
    now = datetime.now(UTC)
    return await Job.insert_many(
        Job(id=UUID(int=i), name=f"j{i}", owner=Author(name="A", email="a"), updated_at=now)
        for i in range(count)
    )


async def test_save_many_sends_only_changes(db: OdeemContext) -> None:
    async with db:
        jobs = await add_jobs(4)
        for job in jobs[1:]:
            job.name += "!"
        await db.database["jobs"].update_many({}, {"$set": {"owner.n": "B"}})
        assert await Job.save_many(jobs) == 3
        assert [j.revision for j in jobs] == [0, 1, 1, 1]
        stored = await Job.find().sort(Job.id.asc()).to_list()
        assert [j.name for j in stored] == ["j0", "j1!", "j2!", "j3!"]
        assert {j.owner.name for j in stored if j.owner} == {"B"}
        assert await Job.save_many(jobs) == 0 and await Job.save_many([]) == 0

        # The state is up to date: it can be saved again.
        jobs[1].name = "again"
        assert await jobs[1].save() and jobs[1].revision == 2


async def test_save_many_tells_what_was_not_saved(db: OdeemContext) -> None:
    async with db:
        jobs = await add_jobs(5)
        raw = db.database["jobs"]
        await raw.create_index("name", unique=True)
        await raw.delete_one({"name": "j1"})
        await raw.update_one({"name": "j2"}, {"$inc": {"revision": 1}})
        for job in jobs[1:]:
            job.name += "!"
        jobs[4].name = "j0"
        with pytest.raises(PartialWriteError) as caught:
            await Job.save_many(jobs)
        error = caught.value
        assert {i: type(e) for i, e in error.failed.items()} == {
            1: NotFoundError,
            2: RevisionConflictError,
            4: DuplicateKeyError,
        }
        assert error.written == [jobs[3]]
        assert "Job: 1 of 4 documents were written" in str(error)
        assert [j.revision for j in jobs] == [0, 0, 0, 1, 0]
        assert await Job.find().count() == 4

        # What was rejected is still pending.
        jobs[4].name = "free"
        assert await Job.save_many(jobs[4:]) == 1


async def test_save_many_does_not_rebuild_a_missing_subdocument(db: OdeemContext) -> None:
    async with db:
        (job,) = await add_jobs(1)
        await db.database["jobs"].update_one({}, {"$set": {"owner": None}})
        assert job.owner
        job.owner.name = "B"
        with pytest.raises(PartialWriteError) as caught:
            await Job.save_many([job])
        assert type(caught.value.failed[0]) is StaleDocumentError


async def test_save_many_checks_everything_first(db: OdeemContext) -> None:
    async with db:
        jobs = await add_jobs(2)
        jobs[0].name = "changed"
        jobs[1].name = 5  # type: ignore[assignment]
        with pytest.raises(ValidationError) as caught:
            await Job.save_many(jobs)
        assert caught.value.__notes__ == ["In entity 1 of save_many(). Nothing was written."]

        copy = jobs[0].model_copy(update={"name": "other"})
        with pytest.raises(InvalidQueryError, match="same identity"):
            await Job.save_many([jobs[0], copy])
        with pytest.raises(InvalidQueryError, match="not an entity"):
            await Job.save_many([Tag(id="a", label="x")])  # type: ignore[list-item]
        assert await Job.find().where(Job.name.eq("changed")).count() == 0


async def test_save_many_in_a_transaction(db: OdeemContext) -> None:
    async with db:
        jobs = await add_jobs(3)
        await db.database["jobs"].create_index("name", unique=True)
        jobs[0].name, jobs[1].name, jobs[2].name = "x", "j2", "z"
        # Any rejection undoes everything, also in memory.
        with pytest.raises(PartialWriteError) as caught:
            async with in_transaction():
                await Job.save_many(jobs)
        assert list(caught.value.written) == [] and list(caught.value.failed) == [1]
        assert [j.revision for j in jobs] == [0, 0, 0]

        jobs[1].name = "y"
        await db.database["jobs"].update_one({"name": "j2"}, {"$inc": {"revision": 1}})
        with pytest.raises(PartialWriteError):
            async with in_transaction():
                await Job.save_many(jobs)
        assert [j.revision for j in jobs] == [0, 0, 0]

        async with in_transaction():
            assert await Job.save_many(jobs[:2]) == 2
        names = {j.name for j in await Job.find().to_list()}
        assert names == {"x", "y", "j2"}


async def test_save_many_conflict_leaves_the_transaction_open(db: OdeemContext) -> None:
    async with db:
        jobs = await add_jobs(3)
        await db.database["jobs"].update_one({"name": "j1"}, {"$inc": {"revision": 1}})
        for job in jobs:
            job.name += "!"
        async with in_transaction():
            with pytest.raises(PartialWriteError) as caught:
                await Job.save_many(jobs)
        assert caught.value.written == [jobs[0], jobs[2]] and list(caught.value.failed) == [1]
        assert [j.revision for j in jobs] == [1, 0, 1]
        stored = await Job.find().sort(Job.id.asc()).to_list()
        assert [j.name for j in stored] == ["j0!", "j1", "j2!"]


async def test_save_many_tells_that_the_write_concern_was_not_met(db: OdeemContext) -> None:
    async with db:
        jobs = await add_jobs(2)
        await db.database["jobs"].update_one({"name": "j0"}, {"$inc": {"revision": 1}})
        hello = await db.database.client.admin.command("hello")
    for job in jobs:
        job.name += "!"
    async with unreachable(db):
        if hello["maxWireVersion"] < 25:
            # One write per entity: the first unconfirmed one stops the call.
            with pytest.raises(WriteConcernError):
                await Job.save_many(jobs)
            return
        with pytest.raises(PartialWriteError) as caught:
            await Job.save_many(jobs)
        assert caught.value.written == [jobs[1]]
        assert type(caught.value.failed[0]) is RevisionConflictError
        assert type(caught.value.__cause__) is WriteConcernError
        jobs[1].name += "!"
        with pytest.raises(PyMongoError):
            await Job.save_many(jobs[1:])
        assert jobs[1].revision == 1


async def test_save_many_after_losing_the_connection(
    db: OdeemContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What was stored is not known, so nothing is taken as saved, and trying again is safe."""
    send = saving._send_one

    async def one_by_one(scope: Any) -> bool:
        return False

    async def lose_the_answer(scope: Any, model: type[Model], command: Any) -> None:
        await send(scope, model, command)
        if command.filter["_id"]["$eq"] == UUID(int=1):
            raise AutoReconnect("connection closed")

    async with db:
        jobs = await add_jobs(3)
        for job in jobs:
            job.name += "!"
        monkeypatch.setattr(saving, "_reports_each_write", one_by_one)
        monkeypatch.setattr(saving, "_send_one", lose_the_answer)
        with pytest.raises(AutoReconnect):
            await Job.save_many(jobs)
        monkeypatch.undo()
        assert [j.revision for j in jobs] == [0, 0, 0]
        stored = await Job.find().sort(Job.id.asc()).to_list()
        assert [j.name for j in stored] == ["j0!", "j1!", "j2"]

        with pytest.raises(PartialWriteError) as caught:
            await Job.save_many(jobs)
        assert caught.value.written == [jobs[2]]
        assert {type(e) for e in caught.value.failed.values()} == {RevisionConflictError}
        assert {j.revision for j in await Job.find().to_list()} == {1}
