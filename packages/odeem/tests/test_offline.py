"""R1 and R2 without MongoDB: metadata, contracts, creation and compilation."""

import json
import subprocess
import sys
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum, IntEnum, StrEnum
from pathlib import Path
from typing import Annotated, Any, Literal, NewType

import pytest
from bson import Decimal128, ObjectId
from models import Author, AuthorPublic, Note, NoteCreate, NotePatch, NoteSummary, Tag
from odeem import (
    Attr,
    BsonName,
    Contract,
    CreatedAt,
    Embedded,
    Id,
    Internal,
    Model,
    NotPersisted,
    contract_metadata,
    default,
    materialize,
    metadata,
)
from odeem.codec import decode
from odeem.errors import (
    ConflictingUpdateError,
    InvalidContractError,
    InvalidModelError,
    InvalidQueryError,
    InvalidValueError,
)
from pydantic import (
    BaseModel,
    Field,
    HttpUrl,
    JsonValue,
    PastDate,
    SecretStr,
    ValidationError,
    field_validator,
    model_validator,
)

NOW = datetime(2026, 1, 2, 3, 4, 5, 678901, tzinfo=UTC)


# ---------------------------------------------------------------- models and metadata


def test_model_is_validated_offline() -> None:
    tag = Tag(id="a", label="b")
    assert (tag.id, tag.label) == ("a", "b")
    with pytest.raises(ValidationError):
        Tag.model_validate({"id": "a", "label": 1})


def test_metadata_is_public_offline_and_json_serializable() -> None:
    meta = metadata(Note)
    assert meta["id"].bson_name == "_id"
    assert meta["title"].bson_name == "t"
    assert meta["internal_tag"].internal
    assert meta["updated_at"].managed == "updated_at"
    assert meta["author"].embedded is Author
    assert json.loads(json.dumps(meta.describe()))["collection"] == "notes"


def test_bson_name_collision_fails_at_definition() -> None:
    with pytest.raises(InvalidModelError, match="BSON name"):

        class Bad(Embedded):
            a: Attr[Annotated[str, BsonName("x")]]
            b: Attr[Annotated[str, BsonName("x")]]


class Plain(BaseModel):
    city: str


@dataclass
class Point:
    x: int


class Level(IntEnum):
    LOW = 1


class Tone(StrEnum):
    RED = "red"


class Opaque:
    pass


type Day = date
type Days = list[Day]
Birthday = NewType("Birthday", date)


def define(tp: Any) -> type[Embedded]:
    class Holder(Embedded):
        model_config = {"arbitrary_types_allowed": True}

        x: Attr[tp]

    return Holder


@pytest.mark.parametrize(
    ("tp", "reason"),
    [
        (Plain, r"class Plain\(Embedded\)"),
        (Point, r"class Point\(Embedded\)"),
        (date, "use datetime"),
        (PastDate, "use datetime"),
        (time, "use str"),
        (timedelta, "use a number"),
        (Path, "use str"),
        (HttpUrl, "use str"),
        (SecretStr, "Internal"),
        (dict[int, str], "keys"),
        (dict[Level, str], "keys"),
        (dict[Literal["a", 1], str], "keys"),
        # Wherever it is.
        (date | None, "use datetime"),
        (Annotated[date, Field(description="d")], "use datetime"),
        (Annotated[date, Field(description="d")] | str, "use datetime"),
        (list[date], "use datetime"),
        (tuple[str, date], "use datetime"),
        (dict[str, list[Plain] | None], r"class Plain\(Embedded\)"),
        (dict[str, dict[int, str]], "keys"),
        (Days, "use datetime"),
        (Birthday, "use datetime"),
    ],
)
def test_a_type_that_can_never_be_stored_fails_at_definition(tp: Any, reason: str) -> None:
    with pytest.raises(InvalidModelError, match=rf"^Holder\.x: .*{reason}"):
        define(tp)


@pytest.mark.parametrize(
    "tp",
    [
        *(Any, object, Opaque, JsonValue, dict[str, Any], dict[Any, Any], dict, list, tuple),
        *(datetime, Decimal, Level, Enum, Tone, set[str], frozenset[int], tuple[int, ...]),
        *(dict[str, int], dict[Tone, int], dict[Literal["a"], int], Literal["a", 1]),
        *(NewType("Name", str), Tag, list[Author] | None),
    ],
)
def test_a_type_that_may_be_stored_is_accepted(tp: Any) -> None:
    assert metadata(define(tp))["x"].bson_name == "x"


def test_misplaced_marker_is_not_ignored() -> None:
    with pytest.raises(InvalidModelError, match="markers"):

        class Bad(Embedded):
            a: Attr[Annotated[str, Internal()] | None]


def test_model_requires_identity() -> None:
    with pytest.raises(InvalidModelError, match="`id`"):

        class Bad(Model):
            a: Attr[str]


def test_subclass_keeps_required_fields_and_binds_references() -> None:
    class Special(Note, collection="special"):
        extra: Attr[int]

    assert Special.model_fields["title"].is_required()
    assert Special.title.model is Special
    Special.find().where(Special.title.eq("x"), Special.extra.gt(1)).compile()


# ---------------------------------------------------------------- contratos


def test_contract_inherits_constraints_and_validators() -> None:
    schema = NoteCreate.model_json_schema()
    assert schema["properties"]["title"]["maxLength"] == 40
    with pytest.raises(ValidationError, match="no grites"):
        NoteCreate(title="HOLA", body="")
    with pytest.raises(ValidationError, match="extra_forbidden"):
        NoteCreate.model_validate({"title": "a", "body": "b", "internal_tag": "x"})


def test_contract_rejects_unknown_incompatible_and_internal_fields() -> None:
    with pytest.raises(InvalidContractError, match="no such field"):

        class Unknown(Contract[Note]):
            nope: str

    with pytest.raises(InvalidContractError, match="type does not match"):

        class WrongType(Contract[Note]):
            title: int

    with pytest.raises(InvalidContractError, match="type does not match"):

        class WrongNull(Contract[Note]):
            title: str | None

    with pytest.raises(InvalidContractError, match="is internal"):

        class Leak(Contract[Note]):
            internal_tag: str

    with pytest.raises(InvalidContractError, match="internal fields"):

        class NestedLeak(Contract[Note]):
            author: Author | None

    class Privileged(Contract[Note], internal=True):
        internal_tag: str

    assert Privileged(internal_tag="x").internal_tag == "x"


def test_contract_refuses_to_lose_a_method_validator() -> None:
    class Checked(Model):
        id: Attr[str]
        name: Attr[str]

        @field_validator("name")
        @classmethod
        def check(cls, value: str) -> str:
            return value

    with pytest.raises(InvalidContractError, match="@field_validator"):

        class Lost(Contract[Checked]):
            name: str

    with pytest.raises(InvalidQueryError, match="@field_validator"):
        Checked.update().set(Checked.name, "x").compile(now=NOW)


def test_contract_can_narrow_and_add_non_persisted_fields() -> None:
    class Strict(Contract[Note]):
        title: Annotated[str, Field(min_length=3)]
        body: str
        captcha: Annotated[str, NotPersisted()]

    prop = Strict.model_json_schema()["properties"]["title"]
    assert (prop["minLength"], prop["maxLength"]) == (3, 40)
    note = materialize(Note, Strict(title="abc", body="", captcha="z"), now=NOW)
    assert not hasattr(note, "captcha")


def test_patch_distinguishes_omitted_from_null() -> None:
    assert NotePatch().provided() == {}
    assert NotePatch(subtitle=None).provided() == {"subtitle": None}
    with pytest.raises(ValidationError):
        NotePatch.model_validate({"title": None})
    with pytest.raises(AttributeError):
        _ = NotePatch().title
    assert NotePatch(subtitle=None).model_dump_json() == '{"subtitle":null}'
    assert "required" not in NotePatch.model_json_schema()


def test_dynamic_contract() -> None:
    patch = Note.contract("P", include=("title", "views"), partial=True)
    assert patch.model_validate({"views": 3}).provided() == {"views": 3}
    with pytest.raises(ValidationError):
        patch.model_validate({"views": -1})
    with pytest.raises(InvalidContractError):
        Note.contract("Q", include=("internal_tag",))
    assert Note.contract("R", include=("title", "views")).model_validate({"title": "a"})


class Branch(Embedded):
    name: Attr[str]
    child: Attr[Branch | None] = default(None)


class SecretBranch(Embedded):
    child: Attr[SecretBranch | None] = default(None)
    author: Attr[Author | None] = default(None)


class Tree(Model, collection="trees"):
    id: Attr[str]
    root: Attr[Branch]
    secret: Attr[SecretBranch]


def test_contract_with_a_recursive_embedded_model() -> None:
    class TreePublic(Contract[Tree]):
        root: Branch

    assert Tree.find().select(TreePublic).compile().projection == {"_id": 0, "root": 1}
    data = {"root": {"name": "a", "child": {"name": "b"}}}
    assert TreePublic.model_validate(data).root.child == Branch(name="b")

    with pytest.raises(InvalidContractError, match="internal fields"):

        class Leak(Contract[Tree]):
            secret: SecretBranch


def test_output_does_not_expose_nested_internals() -> None:
    note = materialize(Note, NoteCreate(title="a", body="b"), now=NOW)
    note.author = Author(name="Ada", email="ada@example.org")
    public = NoteSummary.model_validate(note)
    assert "ada@example.org" not in public.model_dump_json()
    assert public.author == AuthorPublic(name="Ada")


# ---------------------------------------------------------------- creation


def test_materialize_returns_complete_entity() -> None:
    note = materialize(Note, NoteCreate(title="a", body="b"), now=NOW)
    assert isinstance(note.id, ObjectId)
    assert note.created_at == note.updated_at == NOW
    assert note.internal_tag == "default"


def test_materialize_requires_explicit_internals_and_rejects_managed() -> None:
    data = NoteCreate(title="a", body="b")
    assert materialize(Note, data, now=NOW, internal={"internal_tag": "x"}).internal_tag == "x"
    with pytest.raises(InvalidContractError, match="managed by"):
        materialize(Note, data, now=NOW, internal={"created_at": NOW})

    class WithId(Contract[Note]):
        id: Id
        title: str
        body: str

    with pytest.raises(InvalidContractError, match="managed by"):
        materialize(Note, WithId(id=ObjectId(), title="a", body="b"), now=NOW)

    class NoBody(Contract[Note]):
        title: str

    with pytest.raises(ValidationError, match="body"):
        materialize(Note, NoBody(title="a"), now=NOW)


# ---------------------------------------------------------------- compilation


def test_find_compiles_offline_with_bson_names() -> None:
    command = (
        Note.find()
        .where(Note.title.eq("x") | ~Note.views.gt(-1), Note.author.at(Author.name).ne("y"))
        .sort(Note.created_at.desc())
        .limit(5)
        .select(NoteSummary)
        .compile()
    )
    assert command.filter == {
        "$and": [
            {"$or": [{"t": {"$eq": "x"}}, {"$nor": [{"views": {"$gt": -1}}]}]},
            {"author.n": {"$ne": "y"}},
        ]
    }
    assert command.projection == {"_id": 1, "t": 1, "author.n": 1, "created_at": 1}
    assert command.sort == (("created_at", -1),)


def test_builders_are_immutable() -> None:
    base = Note.find()
    base.where(Note.title.eq("x")).limit(1)
    assert base.compile().filter == {}


def test_runtime_rejects_what_types_reject() -> None:
    with pytest.raises(InvalidValueError) as error:
        Note.find().where(Note.title.eq({"$ne": "secreto"})).compile()  # type: ignore
    assert "secreto" not in str(error.value)
    with pytest.raises(InvalidValueError):
        Note.find().where(Note.id.eq("5f5f5f5f5f5f5f5f5f5f5f5f")).compile()  # type: ignore
    with pytest.raises(InvalidQueryError):
        Note.find().where(Tag.label.eq("x"))  # type: ignore
    with pytest.raises(InvalidQueryError):
        Note.find().where(Note.title.eq("x") & Tag.label.eq("x"))  # type: ignore
    with pytest.raises(InvalidQueryError):
        Note.find().where(True)  # type: ignore
    with pytest.raises(TypeError):
        bool(Note.title.eq("x"))
    with pytest.raises(AttributeError):
        _ = Note.nope  # type: ignore


def test_update_merges_and_detects_conflicts() -> None:
    update = Note.update().where(Note.title.eq("a"))
    command = (
        update.set(Note.title, "b")
        .set(Note.body, "c")
        .inc(Note.views, -1, limits="ignore")
        .compile(now=NOW)
    )
    stamp = NOW.replace(microsecond=678000)
    assert command.update == {
        "$set": {"t": "b", "body": "c", "updated_at": stamp},
        "$inc": {"views": -1},
    }
    author = Author(name="a", email="b")
    with pytest.raises(ConflictingUpdateError):
        update.set(Note.title, "b").set(Note.title, "c").compile(now=NOW)
    with pytest.raises(ConflictingUpdateError):
        update.set(Note.author, author).set(Note.author.at(Author.name), "x").compile(now=NOW)


def test_update_guards() -> None:
    update = Note.update()
    for bad in (
        update.set(Note.id, ObjectId()),
        update.set(Note.created_at, NOW),
        update.unset(Note.title),
        update.set(Note.views, -1),
        update,
    ):
        with pytest.raises(InvalidQueryError):
            bad.compile(now=NOW)


def test_patch_becomes_partial_update() -> None:
    command = Note.update().apply(NotePatch(subtitle=None)).compile(now=NOW)
    assert command.update["$set"].keys() == {"subtitle", "updated_at"}


# ---------------------------------------------------------------- P1: declaraciones ambiguas


@pytest.mark.filterwarnings("ignore::pydantic.warnings.UnsupportedFieldAttributeWarning")
def test_field_options_that_pydantic_would_ignore_are_rejected() -> None:
    for option in (Field(default=3), Field(alias="X"), Field(exclude=True)):
        with pytest.raises(InvalidModelError, match="inside Attr"):

            class Bad(Embedded):
                x: Attr[Annotated[int, option]]


def test_managed_values_need_a_model() -> None:
    with pytest.raises(InvalidModelError, match="managed values"):

        class Bad(Embedded):
            at: Attr[Annotated[datetime, CreatedAt()]]


def test_unresolved_types_fail_with_an_actionable_error() -> None:
    class Waiting(Embedded):
        other: Attr[DefinedLater]  # type: ignore[name-defined] # noqa: F821

    with pytest.raises(InvalidModelError, match="model_rebuild"):
        metadata(Waiting)


def test_metadata_resolves_text_paths() -> None:
    field, path = metadata(Note).resolve("author.name")
    assert (field.name, path) == ("name", "author.n")
    with pytest.raises(InvalidQueryError):
        metadata(Note).resolve("author.nope")


# ---------------------------------------------------------------- P1: contratos


def test_contract_metadata() -> None:
    meta = contract_metadata(NotePatch)
    assert meta.source is Note and not meta.internal
    title = meta.fields["title"]
    assert title.omittable and not title.required
    assert title.source is metadata(Note)["title"]
    assert json.loads(json.dumps(meta.describe()))["contract"] == "NotePatch"


def test_contract_inheritance_keeps_source_and_constraints() -> None:
    class Detailed(NoteCreate):
        views: int

    assert contract_metadata(Detailed).source is Note
    properties = Detailed.model_json_schema()["properties"]
    assert properties["title"]["maxLength"] == 40 and properties["views"]["minimum"] == 0


def test_boundary_alias_is_independent_from_bson_name() -> None:
    class Aliased(Contract[Note]):
        title: Annotated[str, Field(alias="noteTitle")]
        body: str

    data = Aliased.model_validate({"noteTitle": "a", "body": "b"})
    note = materialize(Note, data, now=NOW)
    assert Aliased.model_validate(note).model_dump(by_alias=True)["noteTitle"] == "a"
    assert contract_metadata(Aliased).fields["title"].alias == "noteTitle"
    assert Note.find().select(Aliased).compile().projection == {"t": 1, "body": 1, "_id": 0}


def test_contract_cannot_accept_extras() -> None:
    with pytest.raises(InvalidContractError, match="extra fields"):

        class Open(Contract[Note]):
            model_config = {"extra": "allow"}
            title: str


def test_dynamic_contract_names_are_stable() -> None:
    first = Note.contract("Stable", include=("title", "body"))
    assert Note.contract("Stable", include=("body", "title")) is first
    with pytest.raises(InvalidContractError, match="different contract"):
        Note.contract("Stable", include=("title",))


def test_growing_the_model_does_not_widen_a_contract() -> None:
    class Wider(Note, collection="notes"):
        secret: Attr[str]

    assert set(NoteSummary.model_fields) == {"id", "title", "author", "created_at"}
    assert "secret" not in str(Wider.find().select(NoteSummary).compile().projection)


# -------------------------------------------------------------- P2: invariants and deletion


class Range(Model):
    id: Attr[str]
    low: Attr[int]
    high: Attr[int]

    @model_validator(mode="after")
    def ordered(self) -> Range:
        if self.low > self.high:
            raise ValueError("rango invertido")
        return self


def test_partial_update_does_not_skip_model_validators_silently() -> None:
    update = Range.update().where(Range.id.eq("a")).set(Range.low, 9)
    with pytest.raises(InvalidQueryError, match="ordered"):
        update.compile(now=NOW)
    assert update.without_model_validators().compile(now=NOW).update == {"$set": {"low": 9}}


def test_delete_needs_a_filter() -> None:
    with pytest.raises(InvalidQueryError):
        Note.delete().compile()
    assert Note.delete().where(Note.title.eq("a")).compile().filter == {"t": {"$eq": "a"}}


def test_core_does_not_import_frameworks() -> None:
    code = (
        "import sys, odeem; "
        "print([m for m in ('fastapi', 'starlette', 'uvicorn') if m in sys.modules])"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert done.stdout.strip() == "[]"


def test_decode_follows_the_type_of_each_container() -> None:
    class Part(Embedded):
        price: Attr[Annotated[Decimal, BsonName("p")]]

    class Box(Model):
        id: Attr[int]
        one: Attr[Part | None]
        many: Attr[list[Part]]
        by_name: Attr[dict[str, Part]]
        pair: Attr[tuple[Part, Decimal]]
        nested: Attr[dict[str, list[Part] | None]]
        # Unhashable metadata inside a type must not matter.
        noted: Attr[list[Annotated[Decimal, {"unit": "kg"}]]]
        anything: Attr[Any]

    stored, plain = {"p": Decimal128("1.5")}, {"price": Decimal("1.5")}
    document = {
        "_id": 1,
        "one": stored,
        "many": [stored, stored],
        "by_name": {"p": stored},
        "pair": [stored, Decimal128("2")],
        "nested": {"a": [stored], "b": None},
        "noted": [Decimal128("3")],
        "anything": {"p": [Decimal128("4")]},
        "unknown": 1,
    }
    assert decode(Box, document) == {
        "id": 1,
        "one": plain,
        "many": [plain, plain],
        "by_name": {"p": plain},
        "pair": [plain, Decimal("2")],
        "nested": {"a": [plain], "b": None},
        "noted": [Decimal("3")],
        "anything": {"p": [Decimal("4")]},
    }


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({}, False),
        ({"many": [{"label": "a"}, {}]}, True),
        ({"by_name": {"a": {}}}, True),
        ({"pair": [{"label": "a"}, {}]}, True),
        ({"one": None, "many": [], "by_name": {}}, False),
    ],
)
def test_decode_reports_missing_fields_inside_containers(
    change: dict[str, Any], expected: bool
) -> None:
    class Part(Embedded):
        label: Attr[str] = default("none")

    class Box(Model):
        id: Attr[int]
        one: Attr[Part | None]
        many: Attr[list[Part]]
        by_name: Attr[dict[str, Part]]
        pair: Attr[tuple[Part, Part]]

    full = {"label": "a"}
    document = {"_id": 1, "one": full, "many": [full], "by_name": {"a": full}, "pair": [full, full]}
    missing: list[str] = []
    decode(Box, document | change, missing)
    assert bool(missing) is expected
