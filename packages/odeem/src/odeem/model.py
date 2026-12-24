"""Modelos: clases Pydantic normales cuyos campos se declaran con `Attr`."""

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
    """Subdocumento: tiene campos y metadatos, pero no colección ni identidad."""

    model_config = ConfigDict(extra="forbid")

    @classmethod
    def __pydantic_init_subclass__(cls, **kwargs: Any) -> None:
        super().__pydantic_init_subclass__(**kwargs)
        for name in cls.model_fields:
            setattr(cls, name, Attr[Any](name))
        cls.__odeem_fields_ready__ = True  # type: ignore[attr-defined]

    @classmethod
    def __pydantic_on_complete__(cls) -> None:
        # Resolver aquí hace que las colisiones fallen al definir la clase, sin conexión.
        metadata(cls)


class Model(Embedded):
    """Documento con identidad `id` (`_id` en MongoDB) y colección."""

    __odeem_collection__: ClassVar[str]

    def __init_subclass__(cls, *, collection: str | None = None, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        cls.__odeem_collection__ = collection or cls.__name__.lower()

    @classmethod
    def __pydantic_init_subclass__(cls, **kwargs: Any) -> None:
        if "id" not in cls.model_fields:
            raise InvalidModelError(f"{cls.__name__} necesita un campo `id`")
        if clash := {"find", "update", "delete", "insert", "contract"} & cls.model_fields.keys():
            raise InvalidModelError(f"{cls.__name__}: nombres reservados {sorted(clash)}")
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
        """Inserta y devuelve la entidad completa y validada.

        `internal` aporta los valores de negocio que el contrato no expone.
        """
        from .query import insert

        return await insert(cls, data, internal, using)

    @classmethod
    def contract(
        cls, name: str, *, include: tuple[str, ...], partial: bool = False, internal: bool = False
    ) -> type[Contract[Self]]:
        """Contrato dinámico: se valida en ejecución, sin inferencia estática de campos."""
        from .contracts import derive

        return cast("type[Contract[Self]]", derive(cls, name, include, partial, internal))
