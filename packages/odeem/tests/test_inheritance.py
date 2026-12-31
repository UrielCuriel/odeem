"""Several models in one collection (docs/design-docs/inheritance.md)."""

import json
import os
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal, cast

import pytest
from bson import ObjectId
from odeem import (
    Attr,
    BsonName,
    Contract,
    CreatedAt,
    Embedded,
    Generated,
    Id,
    Index,
    Kind,
    Model,
    OdeemContext,
    Ref,
    Revision,
    UniqueIndex,
    UpdatedAt,
    declared_indexes,
    default,
    load_refs,
    metadata,
    query,
    save_command,
    transaction,
)
from odeem.errors import (
    InvalidContractError,
    InvalidIndexError,
    InvalidModelError,
    InvalidQueryError,
    NotFoundError,
    PartialWriteError,
    RevisionConflictError,
    UnknownKindError,
)
from pydantic import (
    Field,
    StringConstraints,
    TypeAdapter,
    ValidationError,
    field_validator,
    model_validator,
)
from pymongo import AsyncMongoClient
from pymongo.errors import DuplicateKeyError
from pymongo.monitoring import CommandListener

NOW = datetime(2026, 1, 2, tzinfo=UTC)


class Event(Model, collection="events"):
    id: Attr[Annotated[Id, Generated()]]
    kind: Attr[Annotated[str, Kind(), BsonName("k")]]
    user: Attr[str]
    revision: Attr[Annotated[int, Revision()]] = default(0)
    created_at: Attr[Annotated[datetime, CreatedAt()]]
    updated_at: Attr[Annotated[datetime, UpdatedAt()]]


class Pointer(Event):
    x: Attr[int]


class Click(Pointer, kind="click"):
    session: Attr[Annotated[str | None, UniqueIndex()]] = default(None)


class Hover(Pointer, kind="hover"):
    pass


class View(Event, kind="view"):
    url: Attr[str]

    @classmethod
    def indexes(cls) -> list[Index]:
        return [Index(cls.url.asc(), cls.id.asc())]


class EventCreate(Contract[Event]):
    user: str


class ClickCreate(Contract[Click]):
    kind: Literal["click"]
    user: str
    x: int


class EventRow(Contract[Event]):
    kind: str
    user: str


def events(**fields: Any) -> dict[str, Any]:
    """A new base model, so as not to register kinds in the one above."""
    return {"id": Attr[str], "kind": Attr[Annotated[str, Kind()]], **fields}


def define(
    name: str, base: type[Model], annotations: dict[str, Any], values: Any = None, **options: Any
) -> Any:
    namespace = {"__annotations__": annotations, "__module__": __name__, "__qualname__": name}
    return type(base)(name, (base,), namespace | (values or {}), **options)


# --------------------------------------------------------------- declaration and metadata


def test_subclasses_share_the_collection_and_fix_their_kind() -> None:
    assert {m.__odeem_collection__ for m in (Event, Pointer, Click, View)} == {"events"}
    meta = metadata(Click)
    assert meta.kind == "click"
    assert meta["kind"].bson_name == "k"
    assert meta["kind"].managed == "kind"
    assert dict(metadata(Event).kinds) == {"click": Click, "hover": Hover, "view": View}
    assert metadata(Event).kind is None
    assert Click.model_json_schema()["properties"]["kind"]["const"] == "click"
    described = json.loads(json.dumps(metadata(Event).describe()))
    assert described["kinds"][0] == {"value": "click", "model": "Click"}
    values = {"id": ObjectId(), "user": "a", "x": 1, "created_at": NOW, "updated_at": NOW}
    assert Click.model_validate(values).kind == "click"
    with pytest.raises(ValidationError):
        Click.model_validate({**values, "kind": "view"})


def test_a_subclass_without_kind_field_keeps_its_own_collection() -> None:
    base = define("Plain", Model, {"id": Attr[str]})
    other = define("Other", base, {})
    assert other.__odeem_collection__ == "other"
    assert dict(metadata(other).kinds) == {}
    assert other.find().compile().filter == {}


def test_kinds_can_be_integers() -> None:
    base = define("Numbered", Model, {"id": Attr[str], "kind": Attr[Annotated[int, Kind()]]})
    one = define("One", base, {}, kind=1)
    assert one.find().compile().filter == {"kind": {"$eq": 1}}


def test_types_declared_later() -> None:
    class Base(Model):
        id: Attr[str]
        kind: Attr[Annotated[str, Kind()]]

    class Uses(Base, kind="uses"):
        part: Attr[Part]

    class Part(Embedded):
        name: Attr[str]

    Uses.model_rebuild()
    assert Uses.model_validate({"id": "a", "part": {"name": "b"}}).kind == "uses"
    assert dict(metadata(Base).kinds) == {"uses": Uses}


def test_wrong_declarations_fail_at_definition() -> None:
    plain = define("Plain", Model, {"id": Attr[str]})
    base = define("Base", Model, events(name=Attr[str], size=Attr[int]))
    leaf = define("Leaf", base, {}, kind="leaf")
    cases: list[tuple[str, Any]] = [
        ("no base model", lambda: define("Bad", plain, {}, kind="a")),
        ("shares the collection", lambda: define("Bad", base, {}, kind="a", collection="b")),
        ("cannot be extended", lambda: define("Bad", leaf, {}, kind="a")),
        ("cannot be extended", lambda: define("Bad", leaf, {})),
        ("same kind", lambda: define("Bad", base, {}, kind="leaf")),
        ("given by kind=", lambda: define("Bad", base, {"kind": Attr[str]}, kind="a")),
        ("str or an int", lambda: define("Bad", base, {}, kind=1.5)),
        ("not a valid value", lambda: define("Bad", base, {}, kind=1)),
        ("only its default", lambda: define("Bad", base, {"name": Attr[int]}, kind="a")),
        (
            "only its default",
            lambda: define("Bad", base, {"name": Attr[Annotated[str, BsonName("n")]]}, kind="a"),
        ),
        (
            "declare it in Base",
            lambda: define("Bad", base, {"at": Attr[Annotated[datetime, UpdatedAt()]]}, kind="a"),
        ),
        ("has no default", lambda: define("Bad", Model, events(), {"kind": "a"})),
        (
            "str or an int",
            lambda: define("Bad", Model, events(kind=Attr[Annotated[float, Kind()]])),
        ),
        ("only one field", lambda: define("Bad", Model, events(b=Attr[Annotated[str, Kind()]]))),
    ]
    for message, declare in cases:
        with pytest.raises(InvalidModelError, match=message):
            declare()
    # A failed attempt leaves nothing registered.
    assert dict(metadata(base).kinds) == {"leaf": leaf}


def test_only_the_default_of_an_inherited_field_can_change() -> None:
    base = define("Base", Model, events(size=Attr[int]))
    leaf = define("Leaf", base, {"size": Attr[int]}, {"size": 3}, kind="leaf")
    assert leaf(id="a").size == 3


LIMITS: list[tuple[Any, Any, Any]] = [
    # The type, the same one written again, and a different one.
    (*(Annotated[int, Field(ge=3)] for _ in range(2)), Annotated[int, Field(ge=4)]),
    (*(Annotated[str, Field(pattern="a")] for _ in range(2)), Annotated[str, Field(pattern="b")]),
    (*(list[Annotated[int, Field(ge=3)]] for _ in range(2)), list[Annotated[int, Field(ge=4)]]),
    (*(Annotated[int, Field(ge=3)] | None for _ in range(2)), Annotated[int, Field(gt=3)] | None),
    (Annotated[int, Field(description="a")], Annotated[int, Field(description="b")], int | None),
    (
        *(Annotated[Decimal, Field(max_digits=3)] for _ in range(2)),
        Annotated[Decimal, Field(max_digits=3, decimal_places=1)],
    ),
]


@pytest.mark.parametrize(("declared", "again", "different"), LIMITS)
def test_limits_written_again_are_the_same(declared: Any, again: Any, different: Any) -> None:
    """Pydantic compares each `Field()` by identity."""
    base = define("Base", Model, events(size=Attr[declared]))
    leaf = define("Leaf", base, {"size": Attr[again]}, {"size": default(None)}, kind="leaf")
    assert not metadata(leaf)["size"].required
    for other, same in ((different, declared), (declared, different)):
        base = define("Base", Model, events(size=Attr[same]))
        with pytest.raises(InvalidModelError, match="only its default can change"):
            define("Leaf", base, {"size": Attr[other]}, {"size": default(None)}, kind="leaf")


def test_a_class_defined_again_takes_its_place() -> None:
    base = define("Base", Model, events())
    define("Leaf", base, {}, kind="leaf")
    again = define("Leaf", base, {}, kind="leaf")
    assert dict(metadata(base).kinds) == {"leaf": again}


def test_kind_with_constraints() -> None:
    kind = Attr[Annotated[str, Kind(), StringConstraints(max_length=3)]]
    base = define("Base", Model, events(kind=kind))
    define("Short", base, {}, kind="abc")
    with pytest.raises(InvalidModelError, match="not a valid value"):
        define("Long", base, {}, kind="abcd")


# ---------------------------------------------------------------- compilation


def test_queries_only_see_their_kind() -> None:
    mine = {"k": {"$eq": "click"}}
    assert Event.find().compile().filter == {}
    assert Click.find().compile().filter == mine
    find = Click.find().where(Event.user.eq("a"), Click.x.gt(1))
    assert find.compile().filter == {"$and": [{"user": {"$eq": "a"}}, {"x": {"$gt": 1}}, mine]}
    assert Click.find().compile_page(5)[0].filter == mine
    # A write would not notice that the kind is inside an array; reading it fails.
    written = {"k": {"$eq": "click", "$not": {"$type": "array"}}}
    by_user = Click.delete().where(Click.user.eq("a"))
    assert by_user.compile().filter == {"$and": [{"user": {"$eq": "a"}}, written]}
    update = Click.update().where(Click.user.eq("a")).set(Click.x, 1).compile(now=NOW)
    assert update.filter == {"$and": [{"user": {"$eq": "a"}}, written]}
    assert "k" not in update.update["$set"]
    assert Event.find().where(Event.kind.in_(["click"])).compile().filter == {
        "k": {"$in": ["click"]}
    }
    with pytest.raises(InvalidQueryError, match="does not belong"):
        Event.find().where(Click.x.gt(1))  # type: ignore[arg-type]


def test_a_base_model_without_kind_cannot_be_used() -> None:
    with pytest.raises(InvalidQueryError, match="use Event"):
        Pointer.find().compile()
    with pytest.raises(InvalidQueryError, match="use Event"):
        Pointer.delete().where(Pointer.x.eq(1)).compile()


def test_the_kind_is_managed() -> None:
    everything = Event.update().where(Event.user.eq("a"))
    with pytest.raises(InvalidQueryError, match="managed"):
        everything.set(Event.kind, "view").compile(now=NOW)
    with pytest.raises(InvalidQueryError, match="managed"):
        everything.unset(Event.kind).compile(now=NOW)


def test_updates_of_the_base_respect_the_validators_of_every_kind() -> None:
    class Base(Model):
        id: Attr[str]
        kind: Attr[Annotated[str, Kind()]]
        size: Attr[int]

    class Limited(Base, kind="limited"):
        limit: Attr[int]

        @model_validator(mode="after")
        def check(self) -> Limited:
            return self

    class Free(Base, kind="free"):
        pass

    Free.update().where(Free.id.eq("a")).set(Free.size, 1).compile(now=NOW)
    update = Base.update().where(Base.id.eq("a")).set(Base.size, 1)
    with pytest.raises(InvalidQueryError, match="of Limited"):
        update.compile(now=NOW)
    update.without_model_validators().compile(now=NOW)


# ---------------------------------------------------------------- indexes


def test_indexes_of_one_kind_are_partial() -> None:
    specs = {s.name: s for s in declared_indexes(Event)}
    assert declared_indexes(Click) == declared_indexes(Event)
    assert specs.keys() == {"session_1_click", "url_1__id_1_view"}
    assert dict(specs["session_1_click"].options) == {
        "unique": True,
        "partialFilterExpression": {"k": {"$eq": "click"}},
    }


def test_inherited_indexes_are_not_repeated() -> None:
    class Base(Model):
        id: Attr[str]
        kind: Attr[Annotated[str, Kind()]]
        size: Attr[Annotated[int, UniqueIndex()]]
        name: Attr[str]

        @classmethod
        def indexes(cls) -> list[Index]:
            return [Index(cls.name.asc())]

    class Plain(Base, kind="plain"):
        pass

    class More(Base, kind="more"):
        extra: Attr[int]

        @classmethod
        def indexes(cls) -> list[Index]:
            where = cls.extra.gt(3)
            return [*super().indexes(), Index(cls.name.asc(), name="mine", where=where)]

    assert [s.name for s in declared_indexes(Plain)] == ["size_1", "name_1", "mine"]
    assert declared_indexes(Base)[2].options["partialFilterExpression"] == {
        "$and": [{"kind": {"$eq": "more"}}, {"extra": {"$gt": 3}}]
    }

    class Sparse(Base, kind="sparse"):
        extra: Attr[int]

        @classmethod
        def indexes(cls) -> list[Index]:
            return [Index(cls.extra.asc(), sparse=True)]

    with pytest.raises(InvalidIndexError, match="also sparse"):
        declared_indexes(Base)


# ---------------------------------------------------------------- MongoDB


async def seed() -> tuple[Click, View]:
    click = await Click.insert(ClickCreate(kind="click", user="ada", x=1))
    view = await View.insert(EventCreate(user="ada"), url="/")
    return click, view


async def test_read_each_document_as_its_model(db: OdeemContext) -> None:
    async with db:
        click, view = await seed()
        raw = await db.database["events"].find_one({"_id": click.id})
        assert raw is not None
        assert raw["k"] == "click"
        assert await Event.find().sort(Event.kind.asc()).to_list() == [click, view]
        assert await Click.find().to_list() == [click]
        assert await Hover.find().count() == 0
        page = await Event.find().sort(Event.kind.desc()).page(1)
        assert page.items == [view]
        assert (await Event.find().sort(Event.kind.desc()).page(1, page.next)).items == [click]
        async with Event.find().stream() as rows:
            assert {type(row) async for row in rows} == {Click, View}
        found = await load_refs([Ref(Event, click.id), Ref(Event, view.id)])
        assert found[Ref(Event, view.id)] == view
        rows_ = await Event.find().select(EventRow).sort(Event.kind.asc()).to_list()
        assert [r.kind for r in rows_] == ["click", "view"]


async def test_insert_through_the_base_model(db: OdeemContext) -> None:
    async with db:
        click = Click(id=ObjectId(), kind="click", user="a", x=1, created_at=NOW, updated_at=NOW)
        assert type(await Event.insert(click)) is Click
        with pytest.raises(InvalidQueryError, match="Event has no kind"):
            await Event.insert(EventCreate(user="a"))
        with pytest.raises(InvalidQueryError, match="Pointer has no kind"):
            await Pointer.insert(EventCreate(user="a"), x=1)
        click.id = ObjectId()
        assert type(await Pointer.insert(click)) is Click
        nothing = Event(id=ObjectId(), kind="nope", user="a", created_at=NOW, updated_at=NOW)
        with pytest.raises(UnknownKindError):
            await Event.insert(nothing)
        with pytest.raises(InvalidQueryError, match="Event has no kind"):
            await nothing.replace()
        wrong = EventRow(kind="view", user="a")
        with pytest.raises(InvalidContractError, match="managed"):
            await Click.insert(wrong, x=1)


async def test_unknown_kind_is_not_skipped(db: OdeemContext) -> None:
    async with db:
        await seed()
        for kind in ("purchase", ["purchase"], None):
            await db.database["events"].replace_one({"_id": 1}, {"k": kind}, upsert=True)
            with pytest.raises(UnknownKindError, match="'kind'"):
                await Event.find().to_list()
        assert len(await Click.find().to_list()) == 1


async def test_save_and_replace_keep_the_kind(db: OdeemContext) -> None:
    async with db:
        await seed()
        event = await Event.find().where(Event.kind.eq("click")).one()
        assert isinstance(event, Click)
        event.x = 2
        command = save_command(event, now=NOW)
        assert command is not None
        assert command.filter["k"] == {"$eq": "click"}
        assert await event.save()
        event.user = "grace"
        await event.replace()
        assert (await Click.find().one()).user == "grace"

        # Another model with the same identity cannot take its place.
        view = View(id=event.id, kind="view", user="a", url="/", created_at=NOW, updated_at=NOW)
        with pytest.raises(NotFoundError):
            await view.replace()

        event.x = 3
        await db.database["events"].update_one({"_id": event.id}, {"$set": {"k": "hover"}})
        with pytest.raises(NotFoundError):
            await event.save()


async def test_write_several_models_at_once(db: OdeemContext) -> None:
    async with db:
        values: dict[str, Any] = {"user": "a", "created_at": NOW, "updated_at": NOW}
        click = Click(id=ObjectId(), kind="click", x=1, **values)
        view = View(id=ObjectId(), kind="view", url="/", **values)
        saved = await Event.insert_many([click, view])
        assert [type(e) for e in saved] == [Click, View]
        with pytest.raises(InvalidQueryError, match="Event has no kind"):
            await Event.insert_many([EventCreate(user="a")])
        with pytest.raises(InvalidContractError):
            await Click.insert_many([view])  # type: ignore[list-item]

        for event in saved:
            event.user = "b"
        assert await Event.save_many(saved) == 2
        assert [e.user for e in await Event.find().to_list()] == ["b", "b"]
        with pytest.raises(InvalidQueryError, match="not an entity of Click"):
            await Click.save_many(saved)  # type: ignore[arg-type]

        # The document now belongs to another model: for this one, it does not exist.
        await db.database["events"].update_one({"_id": click.id}, {"$set": {"k": "hover"}})
        for event in saved:
            event.user = "c"
        with pytest.raises(PartialWriteError) as caught:
            await Event.save_many(saved)
        assert {i: type(e) for i, e in caught.value.failed.items()} == {0: NotFoundError}
        assert caught.value.written == [saved[1]]


async def test_update_and_delete_reach_what_they_name(db: OdeemContext) -> None:
    async with db:
        await seed()
        assert (
            await Click.update().where(Click.user.eq("ada")).set(Click.x, 9).many()
        ).matched == 1
        everything = Event.update().where(Event.user.eq("ada")).set(Event.user, "grace")
        assert (await everything.many()).matched == 2
        after = await everything.where(Event.user.ne("x")).one_and_return("after")
        assert after is None
        found = await Event.find().to_list()
        assert [e.revision for e in found] in ([3, 2], [2, 3])
        assert await View.delete().where(View.user.eq("grace")).many() == 1
        assert await Event.find().count() == 1


async def test_mongodb_accepts_and_uses_the_indexes(db: OdeemContext) -> None:
    async with db:
        await seed()
        await seed_without_session()
        models = [spec.to_pymongo() for spec in declared_indexes(Event)]
        await db.database["events"].create_indexes(models)
        assert (await View.inspect_indexes()).satisfied
        assert not (await Click.inspect_indexes()).additional
        plan = await View.find().where(View.url.eq("/")).explain()
        assert "url_1__id_1_view" in json.dumps(plan["queryPlanner"]["winningPlan"], default=str)


async def seed_without_session() -> None:
    """Views have no `session`: a full unique index would make them clash."""
    for _ in range(2):
        await View.insert(EventCreate(user="b"), url="/")


# ---------------------------------------------------------------- contratos


async def test_output_union_of_contracts(db: OdeemContext) -> None:
    class ClickOut(Contract[Click]):
        kind: Literal["click"]
        x: int

    class ViewOut(Contract[View]):
        kind: Literal["view"]
        url: str

    out = TypeAdapter(list[Annotated[ClickOut | ViewOut, Field(discriminator="kind")]])
    async with db:
        await seed()
        found = await Event.find().sort(Event.kind.asc()).to_list()
    assert out.dump_python(out.validate_python(found, from_attributes=True)) == [
        {"kind": "click", "x": 1},
        {"kind": "view", "url": "/"},
    ]


# ---------------------------------------------------------------- two versions of the application


def shapes(version: int) -> tuple[type[Model], ...]:
    """The models of a deployed version. Only the second one knows about squares."""
    base = define(
        "Shape",
        Model,
        {
            "id": Attr[int],
            "kind": Attr[Annotated[str, Kind(), BsonName("k")]],
            "size": Attr[int],
            "revision": Attr[Annotated[int, Revision()]],
        },
        {"revision": default(0)},
        collection="shapes",
    )
    circle = define("Circle", base, {}, kind="circle")
    if version == 1:
        return base, circle
    square = define("Square", base, {"side": Attr[int]}, kind="square")
    return base, circle, square


async def test_a_version_that_does_not_know_a_kind(db: OdeemContext) -> None:
    old: Any
    circle: Any
    new: Any
    square: Any
    old, circle = shapes(1)
    new, _, square = shapes(2)
    async with db:
        await circle.insert(circle(id=1, size=1))
        await square.insert(square(id=2, size=1, side=1))

        # Reading never leaves it out, whichever way it is read.
        with pytest.raises(UnknownKindError):
            await old.find().to_list()
        with pytest.raises(UnknownKindError):
            await old.find().sort(old.id.desc()).page(1)
        with pytest.raises(UnknownKindError):
            async with old.find().stream() as rows:
                _ = [row async for row in rows]
        with pytest.raises(UnknownKindError):
            await load_refs([Ref(old, 2)])
        row: Any = Contract.__class_getitem__(old)
        row = type("Row", (row,), {"__annotations__": {"kind": str}, "__module__": __name__})
        with pytest.raises(UnknownKindError):
            await old.find().select(row).to_list()
        rows_ = await old.find().any_kind().select(row).sort(old.id.asc()).to_list()
        assert [r.kind for r in rows_] == ["circle", "square"]
        # Asking for the kinds that it knows is explicit.
        known = old.kind.in_(list(metadata(old).kinds))
        assert [s.id for s in await old.find().where(known).to_list()] == [1]

        # A write of the base reaches it only if it says so, and a newer process notices.
        stale = await square.find().one()
        everything = old.update().where(old.size.eq(1))
        with pytest.raises(UnknownKindError):
            await everything.set(old.size, 2).many()
        assert (await everything.any_kind().set(old.size, 2).many()).matched == 2
        assert [s.revision for s in await new.find().to_list()] == [1, 1]
        stale.side = 5
        with pytest.raises(RevisionConflictError):
            await stale.save()
        assert await old.delete().where(old.size.eq(2), known).many() == 1
        assert (await new.find().one()).side == 1


async def test_an_identity_is_of_one_kind(db: OdeemContext) -> None:
    async with db:
        click, view = await seed()
        values: dict[str, Any] = {"user": "a", "created_at": NOW, "updated_at": NOW}
        with pytest.raises(DuplicateKeyError):
            await View.insert(View(id=click.id, kind="view", url="/", **values))
        # A reference of another kind finds nothing, as if the document did not exist.
        assert await load_refs([Ref(Click, view.id)]) == {}
        assert await load_refs([Ref(Click, click.id)]) == {Ref(Click, click.id): click}


def test_a_text_and_a_number_are_different_kinds() -> None:
    kind = Attr[Annotated[Literal["1", 1], Kind()]]
    base = define("Base", Model, events(kind=kind))
    text = define("Text", base, {}, kind="1")
    number = define("Number", base, {}, kind=1)
    assert dict(metadata(base).kinds) == {"1": text, 1: number}
    assert number.find().compile().filter == {"kind": {"$eq": 1}}
    with pytest.raises(InvalidModelError, match="a kind must be a str or an int"):
        define("Flag", base, {}, kind=True)


def test_a_subclass_cannot_be_stricter_about_what_it_inherits() -> None:
    base = define("Base", Model, events(size=Attr[int]))
    with pytest.raises(InvalidModelError, match="only its default can change"):
        define("Positive", base, {"size": Attr[Annotated[int, Field(gt=0)]]}, kind="positive")

    def check(cls: Any, value: int) -> int:
        return value

    with pytest.raises(InvalidModelError, match="only its default can change"):
        define("Checked", base, {}, {"check": field_validator("size")(check)}, kind="checked")


def test_references_to_inherited_fields() -> None:
    by_user = {"user": {"$eq": "ada"}}
    for user in (Event.user, Click.user):
        # The field is the same: it can be named through the base or the subclass.
        assert Click.find().where(user.eq("ada")).compile().filter["$and"][0] == by_user
        change = Click.update().where(user.eq("ada")).set(user, "grace").compile(now=NOW)
        kind = {"k": {"$eq": "click", "$not": {"$type": "array"}}}
        assert change.filter == {"$and": [by_user, kind]}
    for stray in (Click.user, Click.x):
        with pytest.raises(InvalidQueryError, match="does not belong to Event"):
            Event.find().where(stray.eq(cast("Any", "ada")))


def test_a_unique_index_of_an_intermediate_class_is_of_each_kind() -> None:
    base = define("Base", Model, events())
    middle = define("Middle", base, {"email": Attr[Annotated[str, UniqueIndex()]]})
    define("First", middle, {}, kind="first")
    define("Second", middle, {}, kind="second")
    found = {s.name: s.options["partialFilterExpression"] for s in declared_indexes(base)}
    # A First and a Second can have the same email.
    assert found == {
        "email_1_first": {"kind": {"$eq": "first"}},
        "email_1_second": {"kind": {"$eq": "second"}},
    }


async def test_indexes_of_a_kind_that_is_not_imported(db: OdeemContext) -> None:
    def models(kinds: str) -> Any:
        base = define("Base", Model, events(), collection="partly")
        for kind in kinds:
            define(kind, base, {f"f{kind}": Attr[Annotated[str, UniqueIndex()]]}, kind=kind)
        return base

    async with db:
        everything = models("ab")
        for spec in declared_indexes(everything):
            await db.database["partly"].create_index(
                list(spec.keys), name=spec.name, **spec.options
            )
        plan = await models("a").inspect_indexes()
        # The other index is reported, never as something to remove.
        assert plan.satisfied
        assert [c.state for c in plan.checks] == ["equivalent", "additional"]


async def test_two_families_in_a_collection_do_not_mix(db: OdeemContext) -> None:
    one = define("One", Model, events(), collection="mixed")
    first = define("First", one, {}, kind="first")
    other = define("Other", Model, events(), collection="mixed")
    second = define("Second", other, {}, kind="second")
    async with db:
        await first.insert(first(id="1"))
        await second.insert(second(id="2"))
        for base in (one, other):
            with pytest.raises(UnknownKindError):
                await base.find().to_list()
        assert [d.id for d in await first.find().to_list()] == ["1"]


async def test_a_renamed_kind_needs_a_migration(db: OdeemContext) -> None:
    old = define("Old", define("Base", Model, events(), collection="renamed"), {}, kind="old")
    base = define("Base", Model, events(), collection="renamed")
    new = define("New", base, {}, kind="new")
    async with db:
        await old.insert(old(id="1"))
        assert await new.find().to_list() == []
        with pytest.raises(UnknownKindError):
            await base.find().to_list()
        await db.database["renamed"].update_many({"kind": "old"}, {"$set": {"kind": "new"}})
        assert await base.find().to_list() == [new(id="1")]


async def test_a_numeric_kind_is_what_mongodb_says(db: OdeemContext) -> None:
    kind = Attr[Annotated[int, Kind()]]
    base = define("Base", Model, events(kind=kind), collection="numbered")
    one = define("One", base, {}, kind=1)
    async with db:
        for stored, known in ((1, True), (1.0, True), (True, False), ("1", False)):
            await db.database["numbered"].replace_one({"_id": "1"}, {"kind": stored}, upsert=True)
            assert await one.find().count() == known
            if known:
                assert await base.find().to_list() == [one(id="1")]
            else:
                with pytest.raises(UnknownKindError):
                    await base.find().to_list()


@pytest.mark.parametrize(
    "stored",
    [{"k": "square"}, {}, {"k": None}, {"k": 1}, {"k": ["circle"]}, {"k": ["circle", "square"]}],
)
async def test_the_base_only_reaches_the_kinds_it_knows(
    db: OdeemContext, stored: dict[str, Any]
) -> None:
    base: Any
    circle: Any
    base, circle = shapes(1)
    row: Any = Contract.__class_getitem__(base)
    row = type("Row", (row,), {"__annotations__": {"size": int}, "__module__": __name__})
    async with db:
        await circle.insert(circle(id=1, size=1))
        raw = db.database["shapes"]
        await raw.insert_one({"_id": 2, "size": 2, "revision": 0, **stored})
        before = await raw.find().sort("_id").to_list()
        everything = base.id.gte(1)
        change = base.update().where(everything).set(base.size, 9)

        async def stream(find: Any) -> list[Any]:
            async with find.stream() as rows:
                return [r async for r in rows]

        for run in (
            base.find().count,
            base.find().where(everything).count,
            base.find().select(row).to_list,
            base.find().where(base.id.eq(2)).select(row).one,
            lambda: base.find().select(row).page(5),
            lambda: stream(base.find().select(row)),
            change.one,
            change.many,
            lambda: change.one_and_return("after"),
            base.delete().where(everything).one,
            base.delete().where(everything).many,
        ):
            with pytest.raises(UnknownKindError, match="Shape: the 'kind'"):
                await run()
            with pytest.raises(UnknownKindError):
                async with transaction():
                    await run()
            assert await raw.find().sort("_id").to_list() == before

        # The array has a known kind inside, and a write of the class leaves it out too.
        assert (await circle.update().where(circle.id.eq(2)).set(circle.size, 9).one()).matched == 0
        assert await circle.delete().where(circle.id.eq(2)).many() == 0

        # A filter that does not reach it works, and so does a class of its own.
        assert await base.find().where(base.size.eq(1)).count() == 1
        assert (await base.find().where(base.size.eq(1)).select(row).one()).size == 1
        readable = not isinstance(stored.get("k"), list)
        assert await circle.find().count() == (1 if readable else 2)  # See the design doc.
        assert (await base.update().where(base.size.eq(1)).set(base.size, 1).one()).matched == 1

        # The whole collection, when it is what is meant.
        find = base.find().any_kind()
        assert await find.count() == 2
        assert [r.size for r in await find.select(row).to_list()] == [1, 2]
        assert len((await base.find().select(row).any_kind().page(5)).items) == 2
        assert len(await stream(find.select(row))) == 2
        assert (await change.any_kind().many()).matched == 2
        assert await base.delete().any_kind().where(base.id.eq(2)).one() == 1
        assert await base.find().count() == 1


async def test_a_kind_that_changes_after_the_check_is_left_out(
    db: OdeemContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    base: Any
    circle: Any
    base, circle = shapes(1)
    check = query._reject_unknown

    async def then_change(*args: Any) -> None:
        await check(*args)
        await db.database["shapes"].update_one({"_id": 2}, {"$set": {"k": "square"}})

    async with db:
        await circle.insert_many([circle(id=1, size=1), circle(id=2, size=1)])
        monkeypatch.setattr(query, "_reject_unknown", then_change)
        change = base.update().where(base.size.eq(1)).set(base.size, 5)
        assert (await change.many()).matched == 1
        stored = await db.database["shapes"].find().sort("_id").to_list()
        assert [(d["k"], d["size"]) for d in stored] == [("circle", 5), ("square", 1)]


def test_any_kind_removes_no_other_check() -> None:
    base: Any
    base, _ = shapes(1)
    define(
        "Checked", base, {}, {"check": model_validator(mode="after")(lambda self: self)}, kind="x"
    )
    with pytest.raises(InvalidQueryError, match="without_model_validators"):
        change = base.update().any_kind().where(base.id.eq(1)).set(base.size, 1)
        change.compile(now=NOW)


async def test_a_document_that_arrives_after_the_check_is_not_changed(
    db: OdeemContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    base: Any
    circle: Any
    base, circle = shapes(1)
    late = {"_id": 2, "k": "square", "size": 1, "revision": 0}
    check = query._reject_unknown

    async def then_insert(*args: Any) -> None:
        await check(*args)
        await db.database["shapes"].insert_one(dict(late))

    monkeypatch.setattr(query, "_reject_unknown", then_insert)
    async with db:
        await circle.insert(circle(id=1, size=1))
        wanted = base.size.eq(1)
        for run in (
            base.update().where(wanted).set(base.size, 1).many,
            base.delete().where(wanted).many,
        ):
            result = await run()
            assert getattr(result, "matched", result) == 1
            assert await db.database["shapes"].find_one_and_delete({"_id": 2}) == late


async def test_a_kind_is_never_an_operator(db: OdeemContext) -> None:
    base = define("Base", Model, events(), collection="dollars")
    odd = define("Odd", base, {}, kind="$kind")
    async with db:
        await odd.insert(odd(id="1"))
        assert await base.find().count() == 1
        assert await base.find().where(base.id.eq("2")).count() == 0
        await db.database["dollars"].insert_one({"_id": "2", "kind": "other"})
        with pytest.raises(UnknownKindError):
            await base.find().count()


def test_any_kind_is_only_for_what_it_can_do() -> None:
    base: Any
    circle: Any
    base, circle = shapes(1)
    plain = define("Plain", Model, {"id": Attr[int]})
    for start in (circle.find, circle.update, circle.delete, plain.find):
        with pytest.raises(InvalidQueryError, match=r"any_kind\(\) is for a base model"):
            start().any_kind()
    wanted = base.size.eq(1)
    known = {"k": {"$in": ["circle"], "$not": {"$type": "array"}}}
    compiled = {"$and": [{"size": {"$eq": 1}}, known]}
    assert base.delete().where(wanted).compile().filter == compiled
    assert base.delete().where(wanted).any_kind().compile().filter == {"size": {"$eq": 1}}


async def test_any_kind_does_not_load_the_class(db: OdeemContext) -> None:
    base: Any
    base, _ = shapes(1)
    find = base.find().any_kind()
    update = base.update().where(base.id.eq(1)).set(base.size, 1).any_kind()
    async with db:
        for run in (find.to_list, find.one, lambda: find.page(1), find.stream().__aenter__):
            with pytest.raises(InvalidQueryError, match="no class to be loaded"):
                await run()
        with pytest.raises(InvalidQueryError, match="no class to be loaded"):
            await update.one_and_return("after")


async def test_only_the_base_pays_for_the_check(db: OdeemContext) -> None:
    commands: list[str] = []

    class Listener(CommandListener):
        def started(self, event: Any) -> None:
            commands.append(event.command_name)

        def succeeded(self, event: Any) -> None: ...
        def failed(self, event: Any) -> None: ...

    base: Any
    circle: Any
    base, circle = shapes(1)
    url = os.environ["ODEEM_MONGO_RS"]
    async with AsyncMongoClient[Any](url, event_listeners=[Listener()]) as client:
        async with OdeemContext(client[db.database.name]).scope():
            for model, extra in ((circle, []), (base, ["find"])):
                await model.update().where(model.id.eq(1)).set(model.size, 1).one()
                await model.delete().where(model.id.eq(1)).one()
                await model.find().count()
                expected = [*extra, "update", *extra, "delete", "aggregate"]
                assert commands == expected
                commands.clear()
