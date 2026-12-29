"""Varios modelos en una misma colección (docs/design-docs/herencia-en-una-coleccion.md)."""

import json
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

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
    save_command,
)
from odeem.errors import (
    InvalidContractError,
    InvalidIndexError,
    InvalidModelError,
    InvalidQueryError,
    NotFoundError,
    PartialWriteError,
    UnknownKindError,
)
from pydantic import Field, StringConstraints, TypeAdapter, ValidationError, model_validator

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
    """Modelo base nuevo, para no registrar tipos en el de arriba."""
    return {"id": Attr[str], "kind": Attr[Annotated[str, Kind()]], **fields}


def define(
    name: str, base: type[Model], annotations: dict[str, Any], values: Any = None, **options: Any
) -> Any:
    namespace = {"__annotations__": annotations, "__module__": __name__, "__qualname__": name}
    return type(base)(name, (base,), namespace | (values or {}), **options)


# ---------------------------------------------------------------- declaración y metadatos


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
    # Un intento fallido no deja nada registrado.
    assert dict(metadata(base).kinds) == {"leaf": leaf}


def test_only_the_default_of_an_inherited_field_can_change() -> None:
    base = define("Base", Model, events(size=Attr[int]))
    leaf = define("Leaf", base, {"size": Attr[int]}, {"size": 3}, kind="leaf")
    assert leaf(id="a").size == 3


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


# ---------------------------------------------------------------- compilación


def test_queries_only_see_their_kind() -> None:
    mine = {"k": {"$eq": "click"}}
    assert Event.find().compile().filter == {}
    assert Click.find().compile().filter == mine
    find = Click.find().where(Event.user.eq("a"), Click.x.gt(1))
    assert find.compile().filter == {"$and": [{"user": {"$eq": "a"}}, {"x": {"$gt": 1}}, mine]}
    assert Click.find().compile_page(5)[0].filter == mine
    by_user = Click.delete().where(Click.user.eq("a"))
    assert by_user.compile().filter == {"$and": [{"user": {"$eq": "a"}}, mine]}
    update = Click.update().where(Click.user.eq("a")).set(Click.x, 1).compile(now=NOW)
    assert update.filter == {"$and": [{"user": {"$eq": "a"}}, mine]}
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


# ---------------------------------------------------------------- índices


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

        # Otro modelo con la misma identidad no puede ocupar su lugar.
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

        # El documento ya es de otro modelo: para este, no existe.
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
    """Las vistas no tienen `session`: un índice único completo las haría chocar."""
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
