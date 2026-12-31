"""Models: regular Pydantic classes whose fields are declared with `Attr`."""

from __future__ import annotations

import annotationlib
import re
import warnings
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any, ClassVar, Literal, Self, cast

from pydantic import BaseModel, ConfigDict

from .errors import InvalidModelError
from .fields import Attr, Kind, Marker
from .meta import annotate as annotate_type
from .meta import metadata, unwrap

if TYPE_CHECKING:
    from .context import OdeemContext
    from .contracts import Contract
    from .indexes import Index, IndexPlan
    from .query import Delete, Find, Update
    from .upsert import Upsert, UpsertManyResult


_PydanticType: Any = type(BaseModel)


class _Redefinable(_PydanticType):  # type: ignore[misc]
    """Allow a subclass to declare an inherited field again, for its default or its `Kind()`.

    Pydantic warns that it shadows an attribute, which is only the reference of the same field.
    """

    def __new__(
        mcs, name: str, bases: tuple[type, ...], namespace: dict[str, Any], **kwargs: Any
    ) -> Any:
        fields = {field for base in bases for field in getattr(base, "model_fields", ())}
        if not fields:
            return super().__new__(mcs, name, bases, namespace, **kwargs)
        names = "|".join(map(re.escape, fields))
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", f'Field name "({names})" in .* shadows', UserWarning)
            return super().__new__(mcs, name, bases, namespace, **kwargs)


if TYPE_CHECKING:
    _Base = BaseModel  # Type checkers know its metaclass, and what it does with the fields.
else:

    class _Base(BaseModel, metaclass=_Redefinable):
        pass


class Embedded(_Base):
    """Subdocument: has fields and metadata, but no collection or identity."""

    model_config = ConfigDict(extra="forbid")

    @classmethod
    def __pydantic_init_subclass__(cls, **kwargs: Any) -> None:
        super().__pydantic_init_subclass__(**kwargs)
        for name in cls.model_fields:
            setattr(cls, name, Attr[Any](name))
        cls.__odeem_fields_ready__ = True  # type: ignore[attr-defined]

    @classmethod
    def __pydantic_on_complete__(cls) -> None:
        # Resolving here makes collisions fail at class definition, with no connection.
        metadata(cls)


def _kind_name(model: type[Model]) -> str | None:
    """Name of the field with `Kind()`. The metadata may not be available yet."""
    for name, info in model.model_fields.items():
        if any(isinstance(m, Kind) for m in (*unwrap(info.annotation)[1], *info.metadata)):
            return name
    return None


def _fix_kind(cls: type[Model], root: type[Model], kind: str | int) -> None:
    """Narrow the inherited `Kind()` field to its only value, before Pydantic reads it."""
    name = _kind_name(root)
    assert name is not None
    if type(kind) not in (str, int):
        raise InvalidModelError(f"{cls.__name__}: a kind must be a str or an int")
    if name in annotationlib.get_annotations(cls, format=annotationlib.Format.FORWARDREF):
        raise InvalidModelError(f"{cls.__name__}.{name}: its value is given by kind=")
    info = root.model_fields[name]
    markers = [m for m in (*unwrap(info.annotation)[1], *info.metadata) if isinstance(m, Marker)]
    literal: Any = Literal
    attr: Any = Attr
    narrowed = attr[annotate_type(literal[kind], tuple(markers))]
    original: Any = cls.__annotate__

    def annotate(format: annotationlib.Format, /) -> dict[str, Any]:
        own = annotationlib.call_annotate_function(original, format, owner=cls) if original else {}
        return {**own, name: narrowed}

    if original is None and "__annotations__" in cls.__dict__:
        cls.__annotations__[name] = narrowed  # `from __future__ import annotations`
    else:
        cls.__annotate__ = annotate
    setattr(cls, name, kind)
    cls.__odeem_kind__ = kind


class Model(Embedded):
    """Document with an `id` identity (`_id` in MongoDB) and a collection.

    A subclass inherits the fields, and has a collection of its own. If the model has a `Kind()`
    field, its subclasses pass `kind=` and share its collection instead.
    """

    # Read and written through `odeem.state`; a slot stays out of fields, dumps and equality.
    __slots__ = ("__odeem_snapshot__",)

    __odeem_collection__: ClassVar[str]
    __odeem_root__: ClassVar[type[Model] | None] = None
    """Model that declares the `Kind()` field, or `None` if the collection is not shared."""
    __odeem_kind__: ClassVar[str | int | None] = None
    __odeem_kinds__: ClassVar[dict[str | int, type[Model]]]

    def __init_subclass__(
        cls, *, collection: str | None = None, kind: str | int | None = None, **kwargs: Any
    ) -> None:
        super().__init_subclass__(**kwargs)
        root = cls.__odeem_root__
        if root is None:
            if kind is not None:
                raise InvalidModelError(f"{cls.__name__}: no base model has a field with Kind()")
            cls.__odeem_collection__ = collection or cls.__name__.lower()
            return
        if collection is not None:
            raise InvalidModelError(
                f"{cls.__name__}: it shares the collection of {root.__name__}, so it cannot have "
                "another"
            )
        if cls.__odeem_kind__ is not None:
            raise InvalidModelError(
                f"{cls.__name__}: a model with a kind cannot be extended; move what is common to "
                "a base model without one"
            )
        if kind is not None:
            _fix_kind(cls, root, kind)

    @classmethod
    def __pydantic_init_subclass__(cls, **kwargs: Any) -> None:
        if "id" not in cls.model_fields:
            raise InvalidModelError(f"{cls.__name__} needs an `id` field")
        reserved = {"find", "update", "delete", "insert", "contract", "save", "replace"}
        reserved |= {"indexes", "inspect_indexes", "insert_many", "save_many", "upsert_many"}
        if clash := reserved & cls.model_fields.keys():
            raise InvalidModelError(f"{cls.__name__}: reserved names {sorted(clash)}")
        super().__pydantic_init_subclass__(**kwargs)
        root = cls.__odeem_root__
        if root is None:
            if _kind_name(cls) is not None:
                cls.__odeem_root__ = cls
                cls.__odeem_kinds__ = {}
        elif (kind := cls.__odeem_kind__) is not None:
            other = root.__odeem_kinds__.get(kind)
            # The same class defined again, as a notebook does, takes the place of the old one.
            if other and (other.__module__, other.__qualname__) != (
                cls.__module__,
                cls.__qualname__,
            ):
                raise InvalidModelError(f"{cls.__name__} and {other.__name__} have the same kind")
            root.__odeem_kinds__[kind] = cls

    @classmethod
    def __pydantic_on_complete__(cls) -> None:
        try:
            super().__pydantic_on_complete__()
        except InvalidModelError:
            if (root := cls.__odeem_root__) and cls.__odeem_kind__ is not None:
                root.__odeem_kinds__.pop(cls.__odeem_kind__, None)
            raise

    @classmethod
    def find(cls) -> Find[Self, Self]:
        """Start a query. Nothing runs until a method such as `to_list()` is awaited."""
        from .query import Find

        return Find(cls, cls)

    @classmethod
    def update(cls) -> Update[Self]:
        """Start an update of the documents that `where()` selects, without reading them."""
        from .query import Update

        return Update(cls)

    @classmethod
    def delete(cls) -> Delete[Self]:
        """Start a delete of the documents that `where()` selects."""
        from .query import Delete

        return Delete(cls)

    @classmethod
    async def insert(
        cls,
        data: Self | Contract[Self],
        /,
        *,
        using: OdeemContext | None = None,
        **internal: Any,
    ) -> Self:
        """Insert and return the full, validated entity.

        `internal` provides the business values the contract does not expose.
        """
        from .query import insert

        return await insert(cls, data, internal, using)

    @classmethod
    async def insert_many(
        cls,
        data: Iterable[Self | Contract[Self]],
        /,
        *,
        using: OdeemContext | None = None,
        **internal: Any,
    ) -> list[Self]:
        """Insert many documents at once and return the full entities, in the same order.

        Everything is validated before anything is sent. `internal` applies to every contract.
        If MongoDB rejects some documents the others are written, and `PartialWriteError` tells
        which is which. Use a transaction to write all or nothing.
        """
        from .query import insert_many

        return await insert_many(cls, data, internal, using)

    @classmethod
    async def upsert_many(
        cls, upserts: Iterable[Upsert[Self]], /, *, using: OdeemContext | None = None
    ) -> UpsertManyResult:
        """Send at once many upserts, each made with `update()...or_insert()`.

        All are compiled before anything is sent. If MongoDB rejects some the others are written,
        and `PartialWriteError` tells which is which.
        """
        from .upsert import upsert_many

        return await upsert_many(cls, upserts, using)

    @classmethod
    def indexes(cls) -> Iterable[Index]:
        """Override it to declare indexes. Nothing is created: see `inspect_indexes()`."""
        return ()

    @classmethod
    async def inspect_indexes(cls, *, using: OdeemContext | None = None) -> IndexPlan:
        """Compare the declared indexes with the ones in MongoDB, without changing them."""
        from .indexes import inspect_indexes

        return await inspect_indexes(cls, using)

    async def save(self, *, using: OdeemContext | None = None) -> bool:
        """Send only the fields that changed since the entity was read or written.

        Returns whether there was anything to write. The whole entity is validated first. A
        list or a dict is written as a unit; an embedded model, field by field.
        """
        from .save import save

        return await save(self, using)

    @classmethod
    async def save_many(
        cls, entities: Iterable[Self], /, *, using: OdeemContext | None = None
    ) -> int:
        """Send the changes of many entities at once, and return how many had any.

        The same as calling `save()` on each one, with one command. All are validated before
        anything is sent. If some cannot be saved the others are, and `PartialWriteError` has
        the error of each. Before MongoDB 8 it sends one command per entity.
        """
        from .save import save_many

        return await save_many(cls, entities, using)

    async def replace(
        self, *, drop_unknown: bool = False, using: OdeemContext | None = None
    ) -> None:
        """Overwrite the whole stored document, which must exist.

        Fails if it has fields the model does not declare, unless `drop_unknown` is set.
        """
        from .save import replace

        await replace(self, drop_unknown, using)

    def __copy__(self) -> Self:
        from .state import kept_by, restore

        copied = super().__copy__()
        restore(copied, kept_by(self))
        return copied

    def __deepcopy__(self, memo: dict[int, Any] | None = None) -> Self:
        from .state import kept_by, restore

        copied = super().__deepcopy__(memo)
        restore(copied, kept_by(self))
        return copied

    @classmethod
    def contract(
        cls, name: str, *, include: tuple[str, ...], partial: bool = False, internal: bool = False
    ) -> type[Contract[Self]]:
        """Dynamic contract: validated at runtime, with no static field inference."""
        from .contracts import derive

        return cast("type[Contract[Self]]", derive(cls, name, include, partial, internal))
