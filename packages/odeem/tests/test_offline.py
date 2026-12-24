"""R1 y R2 sin MongoDB: metadatos, contratos, creación y compilación."""

import json
from datetime import UTC, datetime
from typing import Annotated

import pytest
from bson import ObjectId
from models import Author, AuthorPublic, Note, NoteCreate, NotePatch, NoteSummary, Tag
from odeem import (
    Attr,
    BsonName,
    Contract,
    Embedded,
    Id,
    Internal,
    Model,
    NotPersisted,
    materialize,
    metadata,
)
from odeem.errors import (
    ConflictingUpdateError,
    InvalidContractError,
    InvalidModelError,
    InvalidQueryError,
    InvalidValueError,
)
from pydantic import Field, ValidationError, field_validator

NOW = datetime(2026, 1, 2, 3, 4, 5, 678901, tzinfo=UTC)


# ---------------------------------------------------------------- modelos y metadatos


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
    with pytest.raises(InvalidModelError, match="nombre BSON"):

        class Bad(Embedded):
            a: Attr[Annotated[str, BsonName("x")]]
            b: Attr[Annotated[str, BsonName("x")]]


def test_misplaced_marker_is_not_ignored() -> None:
    with pytest.raises(InvalidModelError, match="marcadores"):

        class Bad(Embedded):
            a: Attr[Annotated[str, Internal()] | None]


def test_model_requires_identity() -> None:
    with pytest.raises(InvalidModelError, match="id"):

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
    with pytest.raises(InvalidContractError, match="no tiene ese campo"):

        class Unknown(Contract[Note]):
            nope: str

    with pytest.raises(InvalidContractError, match="tipo no coincide"):

        class WrongType(Contract[Note]):
            title: int

    with pytest.raises(InvalidContractError, match="tipo no coincide"):

        class WrongNull(Contract[Note]):
            title: str | None

    with pytest.raises(InvalidContractError, match="es interno"):

        class Leak(Contract[Note]):
            internal_tag: str

    with pytest.raises(InvalidContractError, match="campos internos"):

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


def test_output_does_not_expose_nested_internals() -> None:
    note = materialize(Note, NoteCreate(title="a", body="b"), now=NOW)
    note.author = Author(name="Ada", email="ada@example.org")
    public = NoteSummary.model_validate(note)
    assert "ada@example.org" not in public.model_dump_json()
    assert public.author == AuthorPublic(name="Ada")


# ---------------------------------------------------------------- creación


def test_materialize_returns_complete_entity() -> None:
    note = materialize(Note, NoteCreate(title="a", body="b"), now=NOW)
    assert isinstance(note.id, ObjectId)
    assert note.created_at == note.updated_at == NOW
    assert note.internal_tag == "default"


def test_materialize_requires_explicit_internals_and_rejects_managed() -> None:
    data = NoteCreate(title="a", body="b")
    assert materialize(Note, data, now=NOW, internal={"internal_tag": "x"}).internal_tag == "x"
    with pytest.raises(InvalidContractError, match="administra"):
        materialize(Note, data, now=NOW, internal={"created_at": NOW})

    class WithId(Contract[Note]):
        id: Id
        title: str
        body: str

    with pytest.raises(InvalidContractError, match="administra"):
        materialize(Note, WithId(id=ObjectId(), title="a", body="b"), now=NOW)

    class NoBody(Contract[Note]):
        title: str

    with pytest.raises(ValidationError, match="body"):
        materialize(Note, NoBody(title="a"), now=NOW)


# ---------------------------------------------------------------- compilación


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
    command = update.set(Note.title, "b").set(Note.body, "c").inc(Note.views, -1).compile(now=NOW)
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
