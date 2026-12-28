"""References to another document. Only the identity is stored, and nothing is loaded alone."""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Any, NoReturn, cast, get_args

from pydantic import GetCoreSchemaHandler, GetJsonSchemaHandler, ValidationError
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import CoreSchema, core_schema

from .errors import InvalidQueryError, InvalidValueError

if TYPE_CHECKING:
    from .context import OdeemContext
    from .model import Model


class Ref[M: Model]:
    """Identity of a document of `M`, which may not exist. Immutable and hashable."""

    # Not a dataclass: Pydantic would validate it as one and ignore the schema below.
    __slots__ = ("model", "id")

    model: type[M]
    id: Any

    def __init__(self, model: type[M], id: Any) -> None:
        from .meta import query_adapter

        try:
            query_adapter(model, "id").validate_python(id, strict=True)
        except ValidationError:
            raise InvalidValueError(
                f"Ref: the value is not an identity of {model.__name__}"
            ) from None
        object.__setattr__(self, "model", model)
        object.__setattr__(self, "id", id)

    def __setattr__(self, name: str, value: Any) -> NoReturn:
        raise AttributeError(f"Ref is immutable: cannot assign {name!r}")

    def __delattr__(self, name: str) -> NoReturn:
        raise AttributeError(f"Ref is immutable: cannot delete {name!r}")

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Ref):
            return NotImplemented
        return self.model is other.model and bool(self.id == other.id)

    def __hash__(self) -> int:
        return hash((self.model, self.id))

    def __repr__(self) -> str:
        return f"Ref({self.model.__name__}, {self.id!r})"

    def __reduce__(self) -> tuple[Any, ...]:
        return _trusted, (self.model, self.id)

    @classmethod
    def to[E: Model](cls, entity: E) -> Ref[E]:
        """Reference to an entity."""
        return Ref(type(entity), vars(entity)["id"])

    @classmethod
    def __get_pydantic_core_schema__(cls, source: Any, handler: GetCoreSchemaHandler) -> CoreSchema:
        from .meta import query_adapter
        from .model import Model

        target = next(iter(get_args(source)), None)
        if not (isinstance(target, type) and issubclass(target, Model)):
            raise TypeError("Ref needs a model: Ref[User]")

        # The adapter is resolved when validating: the model may be the one being defined.
        def same(value: Any) -> Any:
            if not isinstance(value, Ref) or not issubclass(value.model, target):
                raise ValueError(f"Expected a Ref of {target.__name__}")
            return value if value.model is target else _trusted(target, value.id)

        def convert(value: Any) -> Any:
            if isinstance(value, Ref):
                return same(value)
            try:
                return _trusted(target, query_adapter(target, "id").validate_python(value))
            except ValidationError:
                raise ValueError(f"Invalid identity of {target.__name__}") from None

        def dump(value: Any) -> Any:
            return query_adapter(target, "id").dump_python(value.id, mode="json")

        lax = core_schema.no_info_plain_validator_function(convert)
        return core_schema.json_or_python_schema(
            json_schema=lax,
            python_schema=core_schema.lax_or_strict_schema(
                lax_schema=lax, strict_schema=core_schema.no_info_plain_validator_function(same)
            ),
            serialization=core_schema.plain_serializer_function_ser_schema(dump, when_used="json"),
            metadata={"odeem_reference": target},
        )

    @classmethod
    def __get_pydantic_json_schema__(
        cls, schema: CoreSchema, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        from .meta import query_adapter

        target = cast("dict[str, Any]", schema)["metadata"]["odeem_reference"]
        return query_adapter(target, "id").json_schema(mode=handler.mode)


def _trusted[M: Model](model: type[M], identity: Any) -> Ref[M]:
    """Build a reference whose identity was already validated."""
    ref: Ref[M] = object.__new__(Ref)
    object.__setattr__(ref, "model", model)
    object.__setattr__(ref, "id", identity)
    return ref


async def load_refs[M: Model](
    refs: Iterable[Ref[M] | None], *, using: OdeemContext | None = None
) -> dict[Ref[M], M]:
    """Load the referenced entities with a single query.

    A reference to a document that does not exist is absent from the result.
    """
    from .context import operation
    from .fields import FieldRef
    from .query import Find

    # A dict removes duplicates and keeps the order, so the command is reproducible.
    wanted = list(dict.fromkeys(ref for ref in refs if ref is not None))
    models = {ref.model for ref in wanted}
    if len(models) > 1:
        names = ", ".join(sorted(m.__name__ for m in models))
        raise InvalidQueryError(f"load_refs() takes references to a single model, not to {names}")
    async with operation(using):
        # Fails without a scope even when there is nothing to load.
        if not wanted:
            return {}
    model = wanted[0].model
    identity: FieldRef[M, Any] = FieldRef(model, ("id",))
    found = await Find(model, model, (identity.in_(r.id for r in wanted),)).to_list(using=using)
    return {_trusted(model, vars(entity)["id"]): entity for entity in found}
