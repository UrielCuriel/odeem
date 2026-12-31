"""Several models in one collection, and unions of embedded models."""

from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal

import pytest
from odeem import (
    Attr,
    BsonName,
    Embedded,
    Kind,
    Model,
    OdeemContext,
    Revision,
    UniqueIndex,
    UpdatedAt,
    default,
)
from odeem_migrations import (
    InvalidSeedError,
    Seed,
    SeedGroup,
    check_documents,
    draft_migrations,
    seed,
)
from odeem_migrations.models import by_collection, without_kinds
from pydantic import Field


class Event(Model, collection="events"):
    id: Attr[str]
    kind: Attr[Annotated[str, Kind()]]
    user: Attr[str]
    revision: Attr[Annotated[int, Revision()]] = default(0)


class Click(Event, kind="click"):
    x: Attr[int]


class View(Event, kind="view"):
    url: Attr[Annotated[str, UniqueIndex()]]


async def test_check_uses_the_kind(db: OdeemContext) -> None:
    await db.database["events"].insert_many(
        [
            {"_id": "1", "kind": "click", "user": "a", "x": 1, "revision": 1},
            {"_id": "2", "kind": "view", "user": "a", "x": 1, "revision": 1},
            {"_id": "3", "kind": "secret", "user": "a"},
            {"_id": "4", "user": "a"},
        ]
    )
    for models in ([Event], [Click], [Event, View]):
        [found] = await check_documents(models, using=db)
        assert (found.documents, found.unreadable) == (4, 3)
        assert found.problems == {("url", "missing"): 1, ("kind", "unknown_kind"): 2}
    assert by_collection([View]) == {"events": [Click, View]}
    assert without_kinds([Click, View]) == (Event,)


async def test_seed_each_kind(db: OdeemContext) -> None:
    def groups(x: int) -> list[SeedGroup]:
        clicks = [Click(id=str(i), kind="click", user="a", x=x) for i in range(3)]
        views = [View(id="v", kind="view", user="a", url="/")]
        return [
            SeedGroup("a", Seed(Click, clicks, update=True), Seed(View, views), environments=["*"])
        ]

    [first] = await seed(groups(1), using=db)
    [again] = await seed(groups(1), using=db)
    [changed] = await seed(groups(2), using=db)
    assert (first.inserted, again.unchanged, changed.updated) == (4, 4, 3)
    assert await db.database["events"].find_one({"_id": "0"}) == {
        "_id": "0", "kind": "click", "user": "a", "x": 2, "revision": 1,
    }  # fmt: skip
    with pytest.raises(InvalidSeedError, match="each of its kinds"):
        Seed(Event, [])
    with pytest.raises(InvalidSeedError, match="cannot have kind"):
        Seed(Click, [], update=[Click.kind])
    clicks = [Click(id="0", kind="click", user="b", x=9)]
    only = SeedGroup("a", Seed(Click, clicks, update=[Click.user]), environments=["*"])
    assert (await seed([only], using=db))[0].updated == 1
    assert await db.database["events"].find_one({"_id": "0"}) == {
        "_id": "0", "kind": "click", "user": "b", "x": 2, "revision": 2,
    }  # fmt: skip


def models(kinds: dict[str, dict[str, Any]], **shared: Any) -> list[type[Model]]:
    """Creates the hierarchy each time: the only way to have two versions of the models."""
    base: Any = type(Model)(
        "Doc",
        (Model,),
        {
            "__module__": __name__,
            "__annotations__": {"id": Attr[str], "kind": Attr[Annotated[str, Kind()]], **shared},
        },
        collection="docs",
    )
    return [
        type(Model)(
            name.title(), (base,), {"__module__": __name__, "__annotations__": fields}, kind=name
        )
        for name, fields in kinds.items()
    ]


def draft(folder: Path, name: str, found: list[type[Model]]) -> str:
    return "\n".join(p.read_text() for p in draft_migrations(folder, name, found))


def test_draft_with_kinds(tmp_path: Path) -> None:
    draft(tmp_path, "a", models({"a": {"x": Attr[int]}, "b": {"x": Attr[int], "y": Attr[int]}}))
    # A new kind has no documents to migrate.
    text = draft(
        tmp_path,
        "b",
        models({
            "a": {"x": Attr[int], "y": Attr[int]},
            "b": {"y": Attr[int]},
            "c": {"z": Attr[int]},
        }, user=Attr[str]),
    )  # fmt: skip
    assert "Update('docs', pending={'kind': 'a', 'y': {'$exists': False}}, set={'y': TODO})" in text
    assert "AddField('docs', 'user', TODO)" in text
    assert "'x' is no longer in the kind 'b' of 'docs'" in text
    assert "'z'" not in text and "DropField" not in text
    text = draft(tmp_path, "c", models({"a": {"x": Attr[int], "y": Attr[int]}}, user=Attr[str]))
    assert "No model is of the kind 'b', 'c' any more" in text and "DropField('docs', 'z')" in text


class Plain(Model, collection="docs"):
    id: Attr[str]
    x: Attr[int]


def test_draft_when_a_collection_gets_kinds(tmp_path: Path) -> None:
    draft(tmp_path, "a", [Plain])
    text = draft(tmp_path, "b", models({"a": {"x": Attr[int]}, "b": {"y": Attr[int]}}))
    kind = text.index("AddField('docs', 'kind', TODO)")
    assert kind < text.index("Update('docs', pending={'kind': 'b', 'y': {'$exists': False}}")
    text = draft(tmp_path, "c", [Plain])
    assert "DropField('docs', 'kind')" in text and "DropField('docs', 'y')" in text
    assert "Update('docs', pending={'kind': 'b', 'x': {'$exists': False}}, set={'x': TODO})" in text


class Versioned(Model, collection="docs"):
    id: Attr[str]
    z: Attr[int]
    revision: Attr[Annotated[int, Revision(), BsonName("rev")]] = default(0)


def test_draft_raises_the_revision(tmp_path: Path) -> None:
    draft(tmp_path, "a", [Plain])
    text = draft(tmp_path, "b", [Versioned])
    assert "AddField('docs', 'z', TODO, revision='rev')" in text
    assert "Rename('docs', 'x', 'z', revision='rev')" in text
    assert "DropField('docs', 'x', revision='rev')" in text
    assert "'rev', TODO" not in text


class Card(Embedded):
    type: Attr[Literal["card"]]


class NewCard(Embedded):
    type: Attr[Literal["card"]]
    brand: Attr[str]


class Cash(Embedded):
    type: Attr[Literal["cash"]]


class OldSale(Model, collection="sales"):
    id: Attr[str]
    payment: Attr[Annotated[Card | Cash, Field(discriminator="type")]]


class Sale(Model, collection="sales"):
    id: Attr[str]
    payment: Attr[Annotated[NewCard | Cash, Field(discriminator="type")]]


class Dated(Model, collection="sales"):
    id: Attr[str]
    payment: Attr[Annotated[NewCard | Cash, Field(discriminator="type")]]
    at: Attr[Annotated[datetime, UpdatedAt()]]


def test_draft_inside_a_union(tmp_path: Path) -> None:
    draft(tmp_path, "a", [OldSale])
    text = draft(tmp_path, "b", [Sale])
    assert "fields=['payment'], apply=TODO),  # payment.*.brand" in text
    assert "AddField('sales', 'at', TODO)" in draft(tmp_path, "c", [Dated])
