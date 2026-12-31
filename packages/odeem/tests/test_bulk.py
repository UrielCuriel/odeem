"""Escrituras en bloque sobre MongoDB real."""

import asyncio
from contextvars import copy_context
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

import pytest
from models import Note, NoteCreate, Tag
from odeem import Attr, Contract, Generated, Id, Internal, Model, OdeemContext, Revision, default
from odeem import transaction as in_transaction
from odeem.errors import (
    ExpiredContextError,
    InvalidContractError,
    NoActiveContextError,
    NotLoadedError,
    PartialWriteError,
)
from pydantic import ValidationError
from pymongo.errors import DuplicateKeyError, WriteError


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

        # Las entidades devueltas se pueden guardar, como las de insert().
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
