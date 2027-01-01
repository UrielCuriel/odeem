"""P3: diff per instance, revision and explicit replacement (A05 and A06)."""

import copy
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Annotated, Any, Self

import pytest
from bson import ObjectId
from models import Note, NoteCreate, Tag
from odeem import (
    Attr,
    BsonName,
    CreatedAt,
    Embedded,
    Generated,
    Id,
    Model,
    OdeemContext,
    Revision,
    UpdatedAt,
    default,
    default_factory,
    metadata,
    save_command,
    transaction,
)
from odeem.errors import (
    InvalidModelError,
    InvalidQueryError,
    NoActiveContextError,
    NotFoundError,
    NotLoadedError,
    RevisionConflictError,
    StaleDocumentError,
    UnknownFieldsError,
)
from odeem.state import kept_by, snapshot_of
from pydantic import AfterValidator, PlainValidator, ValidationError, model_validator

NOW = datetime(2026, 1, 1, tzinfo=UTC)


class City(Embedded):
    name: Attr[Annotated[str, BsonName("n")]]
    code: Attr[int] = default(0)


class Address(Embedded):
    street: Attr[str]
    zip: Attr[str] = default("")
    city: Attr[City | None] = default(None)


class Person(Model, collection="people"):
    id: Attr[str]
    name: Attr[Annotated[str, AfterValidator(str.strip)]] = default("")
    nick: Attr[str | None] = default(None)
    score: Attr[int | float] = default(0)
    address: Attr[Annotated[Address | None, BsonName("addr")]] = default(None)
    history: Attr[list[Address]] = default_factory(list[Address])
    places: Attr[dict[str, Address]] = default_factory(dict[str, Address])
    labels: Attr[set[str]] = default_factory(set[str])
    token: Attr[Id] = default_factory(ObjectId)


class Doc(Model, collection="docs"):
    id: Attr[Annotated[Id, Generated()]]
    title: Attr[str]
    body: Attr[str] = default("")
    revision: Attr[Annotated[int, Revision(), BsonName("rev")]] = default(0)
    created_at: Attr[Annotated[datetime, CreatedAt()]]
    updated_at: Attr[Annotated[datetime, UpdatedAt()]]


DocCreate = Doc.contract("DocCreate", include=("title",))


class Range(Model, collection="ranges"):
    id: Attr[str]
    low: Attr[int]
    high: Attr[int]

    @model_validator(mode="after")
    def ordered(self) -> Self:
        if self.low > self.high:
            raise ValueError("low > high")
        return self


class SafeRange(Range, collection="ranges"):
    revision: Attr[Annotated[int, Revision()]] = default(0)


@pytest.fixture
async def active(db: OdeemContext) -> AsyncIterator[OdeemContext]:
    async with db.scope():
        yield db


async def raw(db: OdeemContext, model: type[Model]) -> dict[str, Any]:
    found = await db.database[model.__odeem_collection__].find_one({})
    assert found is not None
    return found


async def two_copies[M: Model](model: type[M]) -> tuple[M, M]:
    return await model.find().one(), await model.find().one()


def test_revision_declaration() -> None:
    assert metadata(Doc).fields["revision"].managed == "revision"
    with pytest.raises(InvalidModelError, match="must be an int"):

        class Bad(Model):
            id: Attr[str]
            rev: Attr[Annotated[str, Revision()]]

    with pytest.raises(InvalidModelError, match="only one"):

        class Two(Model):
            id: Attr[str]
            a: Attr[Annotated[int, Revision()]]
            b: Attr[Annotated[int, Revision()]]

    with (
        pytest.warns(UserWarning, match="shadows"),
        pytest.raises(InvalidModelError, match="reserved"),
    ):

        class Taken(Model):
            id: Attr[str]
            save: Attr[str]  # type: ignore[assignment]


def test_offline_updates_increment_the_revision() -> None:
    command = Doc.update().set(Doc.title, "x").compile(now=NOW)
    assert command.update == {"$set": {"title": "x", "updated_at": NOW}, "$inc": {"rev": 1}}
    with pytest.raises(InvalidQueryError, match="managed"):
        Doc.update().set(Doc.revision, 3).compile(now=NOW)


async def test_an_instance_that_was_not_read_cannot_be_saved() -> None:
    with pytest.raises(NotLoadedError):
        save_command(Tag(id="a", label="b"), now=NOW)
    with pytest.raises(NoActiveContextError):
        await Tag(id="a", label="b").save()


async def test_only_changes_are_sent(active: OdeemContext) -> None:
    person = await Person.insert(
        Person(id="a", address=Address(street="s", city=City(name="c")), history=[])
    )
    assert save_command(person, now=NOW) is None
    assert await person.save() is False

    assert person.address is not None and person.address.city is not None
    person.address.city.name = "d"
    person.history.append(Address(street="old"))
    person.nick = "n"
    command = save_command(person, now=NOW)
    assert command is not None
    assert command.filter == {
        "_id": {"$eq": "a"},
        "addr": {"$type": "object"},
        "addr.city": {"$type": "object"},
    }
    assert command.update == {
        "$set": {
            "nick": "n",
            "addr.city.n": "d",
            "history": [{"street": "old", "zip": "", "city": None}],
        }
    }
    assert await person.save() is True
    assert await person.save() is False
    assert await Person.find().one() == person

    # It is still the same nested object after saving.
    person.address.city.name = "e"
    person.nick = None
    assert await person.save() is True
    assert await Person.find().one() == person


async def test_a05_disjoint_changes_do_not_overwrite_each_other(active: OdeemContext) -> None:
    await Person.insert(Person(id="a", address=Address(street="s", city=City(name="c"))))
    left, right = await two_copies(Person)
    assert left.address and right.address and right.address.city
    left.name = "left"
    left.address.street = "left"
    right.score = 5
    right.address.city.code = 7
    await left.save()
    await right.save()
    final = await Person.find().one()
    assert (final.name, final.score) == ("left", 5)
    assert final.address == Address(street="left", city=City(name="c", code=7))


async def test_a06_stale_revision_fails(active: OdeemContext) -> None:
    inserted = await Doc.insert(DocCreate.model_validate({"title": "a"}))
    assert inserted.revision == 1
    left, right = await two_copies(Doc)
    left.title = "left"
    right.body = "right"
    await left.save()
    assert left.revision == 2 and left.updated_at >= left.created_at
    with pytest.raises(RevisionConflictError):
        await right.save()
    assert right.revision == 1
    with pytest.raises(RevisionConflictError):
        await right.replace()

    # The same instance can keep saving, and a write by filter also counts.
    left.body = "again"
    await left.save()
    assert await Doc.find().one() == left
    await Doc.update().where(Doc.id.eq(left.id)).set(Doc.title, "filter").one()
    left.title = "late"
    with pytest.raises(RevisionConflictError):
        await left.save()
    assert (await raw(active, Doc))["title"] == "filter"


async def test_revision_can_be_added_to_existing_documents(active: OdeemContext) -> None:
    await active.database["docs"].insert_one({"title": "a", "created_at": NOW, "updated_at": NOW})
    left, right = await two_copies(Doc)
    left.title, right.title = "left", "right"
    await left.save()
    with pytest.raises(RevisionConflictError):
        await right.save()
    assert left.revision == (await raw(active, Doc))["rev"] == 1


async def test_a_deleted_document_is_not_recreated(active: OdeemContext) -> None:
    note = await Note.insert(NoteCreate(title="a", body="b"))
    doc = await Doc.insert(DocCreate.model_validate({"title": "a"}))
    await Note.delete().where(Note.id.eq(note.id)).one()
    await Doc.delete().where(Doc.id.eq(doc.id)).one()
    note.body = "c"
    doc.title = "c"
    for entity in (note, doc):
        with pytest.raises(NotFoundError):
            await entity.save()
        with pytest.raises(NotFoundError):
            await entity.replace()
    assert await Note.find().count() == await Doc.find().count() == 0


async def test_a_removed_subdocument_is_not_recreated_incomplete(active: OdeemContext) -> None:
    await Person.insert(Person(id="a", address=Address(street="s")))
    for change in ({"$set": {"addr": None}}, {"$unset": {"addr": ""}}):
        person = await Person.find().one()
        person.address = Address(street="s")
        await person.save()
        await active.database["people"].update_one({}, change)
        person.address.zip = "1"
        with pytest.raises(StaleDocumentError):
            await person.save()


async def test_missing_keys_are_not_written_but_can_be_filled(active: OdeemContext) -> None:
    await active.database["people"].insert_one({"_id": "a", "addr": {"street": "s"}})
    person = await Person.find().one()
    # `token` has a random default: it does not count as a change.
    assert await person.save() is False
    person.history.append(Address(street="h"))
    assert person.address is not None
    person.address.zip = "1"
    await person.save()
    stored = await raw(active, Person)
    assert stored.keys() == {"_id", "addr", "history"}
    assert stored["addr"] == {"street": "s", "zip": "1"}


async def test_random_defaults_are_never_changes(active: OdeemContext) -> None:
    class Item(Embedded):
        key: Attr[Id] = default_factory(ObjectId)

    class Box(Model, collection="boxes"):
        id: Attr[str]
        one: Attr[Item | None] = default(None)
        many: Attr[list[Item]] = default_factory(list[Item])

    empty: dict[str, Any] = {}
    full = {"key": ObjectId()}
    documents = [{"one": empty, "many": [full]}, {"one": full, "many": [full, empty]}, {}]
    for number, document in enumerate(documents):
        await active.database["boxes"].insert_one({"_id": str(number), **document})
    for box in await Box.find().to_list():
        assert await box.save() is False


async def test_unknown_stored_fields(active: OdeemContext) -> None:
    people = active.database["people"]
    old = {"street": "s", "legacy": 1}
    await people.insert_one(
        {"_id": "a", "top": 1, "addr": {**old}, "history": [{**old}], "places": {"k": {**old}}}
    )
    person = await Person.find().one()
    person.address = Address(street="t", zip="9")
    await person.save()
    stored = await raw(active, Person)
    assert stored["top"] == 1
    assert stored["addr"] == {"street": "t", "legacy": 1, "zip": "9"}

    changes: list[tuple[str, Any, str]] = [
        ("address", None, "addr.legacy"),
        ("history", [], r"history\.\*\.legacy"),
        ("places", {}, r"places\.\*\.legacy"),
    ]
    for name, value, path in changes:
        person = await Person.find().one()
        setattr(person, name, value)
        with pytest.raises(UnknownFieldsError, match=path):
            await person.save()
    with pytest.raises(UnknownFieldsError, match=r"addr\.legacy.*top"):
        await person.replace()
    assert await raw(active, Person) == stored
    await person.replace(drop_unknown=True)
    assert (await raw(active, Person)).keys() == {
        f.bson_name for f in metadata(Person).fields.values()
    }


async def test_type_changes_nan_and_sets(active: OdeemContext) -> None:
    person = await Person.insert(Person(id="a", score=1, labels={str(i) for i in range(50)}))
    person.score = 1.0
    assert await person.save() is True
    person.score = float("nan")
    assert await person.save() is True
    person.labels = set(sorted(person.labels, reverse=True))
    assert await person.save() is False


async def test_the_entity_is_validated_and_normalized(active: OdeemContext) -> None:
    person = await Person.insert(Person(id="a", name="x"))
    person.name = "  y  "
    await person.save()
    assert person.name == "y" == (await raw(active, Person))["name"]
    person.name = 5  # type: ignore[assignment]
    with pytest.raises(ValidationError):
        await person.save()


async def test_identity_and_managed_fields_cannot_change(active: OdeemContext) -> None:
    for name, value in (("id", ObjectId()), ("created_at", NOW), ("revision", 9)):
        doc = await Doc.insert(DocCreate.model_validate({"title": "a"}))
        setattr(doc, name, value)
        with pytest.raises(InvalidQueryError, match=name):
            await doc.save()
        with pytest.raises(InvalidQueryError, match=name):
            await doc.replace()


async def test_model_validators_need_a_revision(active: OdeemContext) -> None:
    await Range.insert(Range(id="a", low=1, high=5))
    item = await Range.find().one()
    item.low = 3
    with pytest.raises(InvalidQueryError, match="Revision"):
        await item.save()
    await item.replace()

    left, right = await two_copies(SafeRange)
    left.low, right.high = 5, 4
    await left.save()
    with pytest.raises(RevisionConflictError):
        await right.save()
    left.low = 9
    with pytest.raises(ValidationError):
        await left.save()


async def test_replace(active: OdeemContext) -> None:
    doc = await Doc.insert(DocCreate.model_validate({"title": "a"}))
    # An instance built by hand, as in a PUT.
    put = Doc(id=doc.id, title="b", revision=1, created_at=NOW, updated_at=NOW)
    await put.replace()
    assert put.created_at == doc.created_at and put.revision == 2
    assert await Doc.find().one() == put
    put.title = "c"
    assert await put.save() is True
    with pytest.raises(RevisionConflictError):
        await doc.replace()


async def test_replace_detects_a_write_in_between(
    active: OdeemContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pymongo.asynchronous.collection import AsyncCollection

    tag = await Tag.insert(Tag(id="a", label="b"))
    original = AsyncCollection.replace_one

    async def slow(self: Any, *args: Any, **kwargs: Any) -> Any:
        await active.database["tags"].update_one({}, {"$set": {"new": 1}})
        return await original(self, *args, **kwargs)

    monkeypatch.setattr(AsyncCollection, "replace_one", slow)
    tag.label = "c"
    with pytest.raises(StaleDocumentError):
        await tag.replace()
    assert await raw(active, Tag) == {"_id": "a", "label": "b", "new": 1}


async def test_an_aborted_transaction_does_not_lose_changes(active: OdeemContext) -> None:
    doc = await Doc.insert(DocCreate.model_validate({"title": "a"}))
    before = doc.updated_at
    with pytest.raises(RuntimeError):
        async with transaction():
            created = await Doc.insert(DocCreate.model_validate({"title": "new"}))
            doc.title = "b"
            await doc.save()
            doc.body = "c"
            await doc.save()
            assert doc.revision == 3
            raise RuntimeError
    assert (doc.revision, doc.updated_at) == (1, before)
    created.title = "x"
    with pytest.raises(NotLoadedError):
        await created.save()

    async with transaction():
        assert await doc.save() is True
    assert await doc.save() is False
    stored = await Doc.find().one()
    assert stored == doc and (stored.title, stored.body, stored.revision) == ("b", "c", 2)


async def test_copies_keep_their_origin(active: OdeemContext) -> None:
    tag = await Tag.insert(Tag(id="a", label="b"))
    await tag.model_copy(update={"label": "c"}).save()
    assert (await Tag.find().one()).label == "c"
    clone = copy.deepcopy(tag)
    clone.label = "d"
    await clone.save()
    assert (await Tag.find().one()).label == "d"
    # The origin is not a field: it shows neither when serializing nor when comparing.
    assert tag.model_dump() == {"id": "a", "label": "b"} and tag == Tag(id="a", label="b")


async def test_reading_an_unencodable_value_still_works(active: OdeemContext) -> None:
    class Day:
        def __init__(self, at: datetime) -> None:
            self.text = at.date().isoformat()

    class Event(Model, collection="events"):
        id: Attr[str]
        day: Attr[Annotated[Day, PlainValidator(Day)]]

    await active.database["events"].insert_one({"_id": "a", "day": NOW})
    assert (await Event.find().one()).day.text == "2026-01-01"


async def test_save_with_using(db: OdeemContext) -> None:
    tag = await Tag.insert(Tag(id="a", label="b"), using=db)
    tag.label = "c"
    with pytest.raises(NoActiveContextError):
        await tag.save()
    assert await tag.save(using=db) is True


class Loose(Model, collection="loose"):
    id: Attr[int]
    text: Attr[str] = default("")
    data: Attr[Any] = default(None)


@pytest.mark.parametrize("read", ["get", "list", "page", "stream", "modify"])
@pytest.mark.parametrize("size", [1, 10_000])
async def test_every_read_remembers_the_document(
    active: OdeemContext, read: str, size: int
) -> None:
    people = active.database["loose"]
    documents: list[dict[str, Any]] = [
        {"_id": i, "text": "x" * size, "data": {"at": NOW, "list": [1, 2]}, "other": i}
        for i in range(3)
    ]
    await people.insert_many(documents)
    query = Loose.find().sort(Loose.id.asc())
    match read:
        case "get":
            found = [await Loose.find().where(Loose.id.eq(i)).one() for i in range(3)]
        case "list":
            found = await query.to_list()
        case "page":
            first = await query.page(2)
            found = [*first.items, *(await query.page(2, first.next)).items]
        case "stream":
            async with query.stream() as rows:
                found = [row async for row in rows]
        case _:
            change = Loose.update().where(Loose.id.eq(0)).set(Loose.text, "y")
            one = await change.one_and_return("before")
            assert one is not None
            found = [one]
            await people.update_one({"_id": 0}, {"$set": {"text": "x" * size}})
    for entity, document in zip(found, documents, strict=False):
        snapshot = snapshot_of(entity)
        assert snapshot is not None
        # Not a view: that would keep the whole batch of the driver in memory.
        assert (type(kept_by(entity)) is bytes) == (read == "list")
        assert snapshot.stored == document
        assert not await entity.save()
        entity.data["list"].append(3)
        assert await entity.save()
        assert not await entity.save()
        stored = await people.find_one({"_id": entity.id})
        assert stored == document | {"data": {"at": NOW.replace(tzinfo=None), "list": [1, 2, 3]}}


async def test_long_lists_are_read_in_order(active: OdeemContext) -> None:
    await active.database["loose"].insert_many([{"_id": i, "other": i} for i in range(250)])
    found = await Loose.find().sort(Loose.id.asc()).to_list()
    assert [e.id for e in found] == list(range(250))
    assert [s.stored["other"] for e in found if (s := snapshot_of(e))] == list(range(250))


async def test_copies_of_a_listed_entity_can_be_saved(active: OdeemContext) -> None:
    await active.database["loose"].insert_one({"_id": 1, "text": "a", "data": [1], "other": 1})
    [entity] = await Loose.find().to_list()
    for copied in (copy.copy(entity), copy.deepcopy(entity)):
        assert kept_by(copied) is kept_by(entity)
    copied = copy.deepcopy(entity)
    copied.data.append(2)
    assert await copied.save() and not await entity.save()


async def test_a_listed_document_with_missing_fields(active: OdeemContext) -> None:
    await active.database["loose"].insert_one({"_id": 1, "other": 1})
    [entity] = await Loose.find().to_list()
    assert not await entity.save()
    entity.text = "new"
    assert await entity.save()
    stored = await active.database["loose"].find_one({"_id": 1})
    assert stored == {"_id": 1, "other": 1, "text": "new"}
