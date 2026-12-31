"""Models: regular Pydantic classes whose fields are declared with `Attr`."""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Any, ClassVar, Self, cast

from pydantic import BaseModel, ConfigDict

from .errors import InvalidModelError
from .fields import Attr
from .meta import metadata

if TYPE_CHECKING:
    from .context import OdeemContext
    from .contracts import Contract
    from .indexes import Index, IndexPlan
    from .query import Delete, Find, Update


class Embedded(BaseModel):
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


class Model(Embedded):
    """Document with an `id` identity (`_id` in MongoDB) and a collection."""

    # Read and written through `odeem.state`; a slot stays out of fields, dumps and equality.
    __slots__ = ("__odeem_snapshot__",)

    __odeem_collection__: ClassVar[str]

    def __init_subclass__(cls, *, collection: str | None = None, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        cls.__odeem_collection__ = collection or cls.__name__.lower()

    @classmethod
    def __pydantic_init_subclass__(cls, **kwargs: Any) -> None:
        if "id" not in cls.model_fields:
            raise InvalidModelError(f"{cls.__name__} needs an `id` field")
        reserved = {"find", "update", "delete", "insert", "contract", "save", "replace"}
        reserved |= {"indexes", "inspect_indexes", "insert_many", "save_many"}
        if clash := reserved & cls.model_fields.keys():
            raise InvalidModelError(f"{cls.__name__}: reserved names {sorted(clash)}")
        super().__pydantic_init_subclass__(**kwargs)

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
        from .state import restore, snapshot_of

        copied = super().__copy__()
        restore(copied, snapshot_of(self))
        return copied

    def __deepcopy__(self, memo: dict[int, Any] | None = None) -> Self:
        from .state import restore, snapshot_of

        copied = super().__deepcopy__(memo)
        restore(copied, snapshot_of(self))
        return copied

    @classmethod
    def contract(
        cls, name: str, *, include: tuple[str, ...], partial: bool = False, internal: bool = False
    ) -> type[Contract[Self]]:
        """Dynamic contract: validated at runtime, with no static field inference."""
        from .contracts import derive

        return cast("type[Contract[Self]]", derive(cls, name, include, partial, internal))
