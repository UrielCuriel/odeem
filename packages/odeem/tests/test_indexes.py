"""P4: declared indexes and read-only inspection (A10 and A27)."""

from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Annotated, Any

import pytest
from odeem import (
    Attr,
    BsonName,
    Embedded,
    Index,
    IndexPlan,
    Model,
    OdeemContext,
    UniqueIndex,
    declared_indexes,
    default,
    default_factory,
    transaction,
)
from odeem.errors import InvalidIndexError, NoActiveContextError, TransactionError
from pymongo.collation import Collation


class Contact(Embedded):
    email: Attr[Annotated[str, UniqueIndex(), BsonName("e")]]


class Account(Model, collection="accounts"):
    id: Attr[str]
    slug: Attr[Annotated[str, UniqueIndex(), BsonName("s")]]
    kind: Attr[str] = default("")
    size: Attr[int] = default(0)
    tags: Attr[list[str]] = default_factory(list[str])
    contact: Attr[Contact | None] = default(None)
    seen: Attr[datetime | None] = default(None)

    @classmethod
    def indexes(cls) -> Iterable[Index]:
        return (
            Index(cls.kind.asc(), cls.size.desc()),
            Index(cls.size.asc(), name="big", where=cls.size.gt(100)),
            Index(cls.size.asc(), name="small", where=cls.size.lt(10)),
            Index(cls.seen.asc(), expire_after=timedelta(days=1)),
            Index(cls.kind.asc(), name="kind_ci", collation=Collation("es", strength=2)),
        )


def with_indexes(*indexes: Index) -> type[Model]:
    class Other(Account, collection="accounts"):
        @classmethod
        def indexes(cls) -> Iterable[Index]:
            return indexes

    return Other


def states(plan: IndexPlan) -> dict[str, str]:
    result: dict[str, str] = {}
    for check in plan.checks:
        assert check.declared or check.stored
        name = check.declared.name if check.declared else (check.stored or {})["name"]
        result[name] = check.state
    return result


async def create(db: OdeemContext, model: type[Model]) -> None:
    specs = [spec.to_pymongo() for spec in declared_indexes(model)]
    await db.database["accounts"].create_indexes(specs)


def test_declared_offline() -> None:
    found = {s.name: (s.keys, dict(s.options)) for s in declared_indexes(Account)}
    assert found["s_1"] == ((("s", 1),), {"unique": True})
    assert found["contact.e_1"] == ((("contact.e", 1),), {"unique": True})
    assert found["kind_1_size_-1"] == ((("kind", 1), ("size", -1)), {})
    # A10: same keys with different filters, neither disappears.
    assert found["big"][1] == {"partialFilterExpression": {"size": {"$gt": 100}}}
    assert found["small"][1] == {"partialFilterExpression": {"size": {"$lt": 10}}}
    assert found["seen_1"][1] == {"expireAfterSeconds": 86400}


class Foreign(Model):
    id: Attr[str]
    size: Attr[int]


day = timedelta(days=1)
size = Account.size


@pytest.mark.parametrize(
    ("indexes", "message"),
    [
        ([Index()], "at least one key"),
        ([Index(Account.id.asc())], "always has"),
        ([Index(Foreign.size.asc())], "does not belong"),
        ([Index(size.asc(), where=Foreign.size.gt(1))], "does not belong"),
        ([Index(size.asc(), size.desc())], "repeated"),
        ([Index(size.asc(), where=size.gt(1)), Index(size.asc())], "named 'size_1'"),
        ([Index(size.asc()), Index(size.asc(), name="x")], "same index"),
        ([Index(size.asc(), sparse=True, where=size.gt(1))], "sparse and partial"),
        ([Index(size.asc(), where=size.gt(1) & size.ne(5))], r"\$ne"),
        ([Index(size.asc(), where=Account.tags.contains("a"))], "contains"),
        ([Index(size.asc(), expire_after=day)], "never expires"),
        ([Index(Account.seen.asc(), size.asc(), expire_after=day)], "single key"),
        ([Index(Account.seen.asc(), expire_after=timedelta(milliseconds=5))], "whole seconds"),
    ],
)
def test_invalid_declarations(indexes: list[Index], message: str) -> None:
    with pytest.raises(InvalidIndexError, match=message):
        declared_indexes(with_indexes(*indexes))


def test_unique_inside_dynamic_keys_or_recursion_is_rejected() -> None:
    class ByKey(Model):
        id: Attr[str]
        contacts: Attr[dict[str, Contact]]

    class Tree(Embedded):
        code: Attr[Annotated[str, UniqueIndex()]]
        children: Attr[list[Tree]]

    class Forest(Model):
        id: Attr[str]
        root: Attr[Tree]

    class Nested(Model):
        id: Attr[str]
        contacts: Attr[list[list[Contact]]]

    class Either(Model):
        id: Attr[str]
        contacts: Attr[Contact | dict[str, Contact]]

    for model in (ByKey, Nested, Either):
        with pytest.raises(InvalidIndexError, match="a dict or a list of lists"):
            declared_indexes(model)
    with pytest.raises(InvalidIndexError, match="recursive"):
        declared_indexes(Forest)


async def test_inspection_never_changes_the_collection(db: OdeemContext) -> None:
    with pytest.raises(NoActiveContextError):
        await Account.inspect_indexes()
    async with db:
        # It does not even create the collection.
        plan = await Account.inspect_indexes()
        assert set(states(plan).values()) == {"missing"} and not plan.satisfied
        assert await db.database.list_collection_names() == []

        await Account.insert(Account(id="a", slug="a"))
        assert await Account.inspect_indexes() == plan
        assert list(await db.database["accounts"].index_information()) == ["_id_"]
        async with transaction():
            with pytest.raises(TransactionError):
                await Account.inspect_indexes()


async def test_created_indexes_are_equivalent(db: OdeemContext) -> None:
    async with db:
        await create(db, Account)
        plan = await Account.inspect_indexes()
        assert plan.satisfied and len(plan.equivalent) == len(declared_indexes(Account))
        assert [c.unverified for c in plan.checks if c.unverified] == []


async def test_differences_conflicts_and_additional(db: OdeemContext) -> None:
    accounts = db.database["accounts"]
    await accounts.create_index([("s", 1)], name="s_1")
    await accounts.create_index([("contact.e", 1)], name="renamed", unique=True)
    await accounts.create_index([("kind", 1)], name="big")
    await accounts.create_index([("seen", 1)], name="ttl", expireAfterSeconds=5)
    await accounts.create_index([("kind", "text")], name="search")
    plan = await Account.inspect_indexes(using=db)
    assert states(plan) == {
        "s_1": "different",
        "contact.e_1": "equivalent",
        "kind_1_size_-1": "missing",
        "big": "conflict",
        "small": "missing",
        "seen_1": "different",
        "kind_ci": "missing",
        "search": "additional",
    }
    assert [c.differences for c in plan.different] == [("unique",), ("expireAfterSeconds",)]
    assert not plan.satisfied


async def test_plan_matches_what_the_server_accepts(db: OdeemContext) -> None:
    """What is missing can be created; what is different or in conflict cannot."""
    from pymongo.errors import OperationFailure

    accounts = db.database["accounts"]
    model = with_indexes(
        Index(size.asc(), name="mine", unique=True),
        Index(Account.seen.asc(), name="other", expire_after=day),
        Index(Account.kind.asc(), name="taken"),
        Index(Account.kind.desc(), name="partial", where=size.gt(1)),
    )
    await accounts.create_index([("size", 1)])
    await accounts.create_index([("seen", 1)])
    await accounts.create_index([("s", -1)], name="taken")
    await accounts.create_index([("kind", -1)])
    plan = await model.inspect_indexes(using=db)
    assert {n: s for n, s in states(plan).items() if s != "additional"} == {
        "s_1": "missing",
        "contact.e_1": "missing",
        "mine": "missing",
        "other": "different",
        "taken": "conflict",
        "partial": "missing",
    }
    for check in plan.checks:
        if check.state == "missing" and check.declared:
            await accounts.create_indexes([check.declared.to_pymongo()])
        elif check.declared:
            with pytest.raises(OperationFailure):
                await accounts.create_indexes([check.declared.to_pymongo()])


async def test_collection_collation_is_inherited(db: OdeemContext) -> None:
    options: dict[str, Any] = {"collation": Collation("fr_CA")}
    await db.database.create_collection("accounts", **options)
    model = with_indexes(Index(size.asc()), Index(size.desc(), collation=Collation("fr_CA")))
    await create(db, model)
    plan = await model.inspect_indexes(using=db)
    assert plan.satisfied
    # `backwards` is a default of fr_CA that the declaration does not mention.
    assert ("collation.backwards",) in [c.unverified for c in plan.equivalent]
