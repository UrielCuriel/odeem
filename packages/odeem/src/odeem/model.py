"""Models: regular Pydantic classes whose fields are declared with `Attr`."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, ClassVar, Self, cast

from pydantic import BaseModel, ConfigDict

from .errors import InvalidModelError
from .fields import Attr
from .meta import metadata

if TYPE_CHECKING:
    from .context import OdeemContext
    from .contracts import Contract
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

    __odeem_collection__: ClassVar[str]

    def __init_subclass__(cls, *, collection: str | None = None, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        cls.__odeem_collection__ = collection or cls.__name__.lower()

    @classmethod
    def __pydantic_init_subclass__(cls, **kwargs: Any) -> None:
        if "id" not in cls.model_fields:
            raise InvalidModelError(f"{cls.__name__} needs an `id` field")
        if clash := {"find", "update", "delete", "insert", "contract"} & cls.model_fields.keys():
            raise InvalidModelError(f"{cls.__name__}: reserved names {sorted(clash)}")
        super().__pydantic_init_subclass__(**kwargs)

    @classmethod
    def find(cls) -> Find[Self, Self]:
        from .query import Find

        return Find(cls, cls)

    @classmethod
    def update(cls) -> Update[Self]:
        from .query import Update

        return Update(cls)

    @classmethod
    def delete(cls) -> Delete[Self]:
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
    def contract(
        cls, name: str, *, include: tuple[str, ...], partial: bool = False, internal: bool = False
    ) -> type[Contract[Self]]:
        """Dynamic contract: validated at runtime, with no static field inference."""
        from .contracts import derive

        return cast("type[Contract[Self]]", derive(cls, name, include, partial, internal))
