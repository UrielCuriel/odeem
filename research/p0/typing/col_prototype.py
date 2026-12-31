"""Minimal prototype of candidate B: unchanged Pydantic annotations + `fields()` and `col()`."""

from collections.abc import Iterable
from typing import Any, cast

from pydantic import BaseModel


class _Path:
    def __init__(self, model: type[BaseModel], path: tuple[str, ...] = ()) -> None:
        self.model, self.path = model, path

    def __getattr__(self, name: str) -> _Path:
        if not self.path and name not in self.model.model_fields:
            raise AttributeError(name)
        return _Path(self.model, (*self.path, name))

    def __getitem__(self, index: int) -> _Path:
        return _Path(self.model, (*self.path, str(index)))


class Col[T]:
    def __init__(self, path: _Path) -> None:
        self.path = path

    def eq(self, value: T) -> tuple[str, str, T]:
        return (".".join(self.path.path), "$eq", value)

    def in_(self, values: Iterable[T]) -> tuple[str, str, list[T]]:
        return (".".join(self.path.path), "$in", list(values))


def fields[M: BaseModel](model: type[M]) -> M:
    """Lies to the type checker: returns a proxy of paths with the type of an instance."""
    return cast(M, _Path(model))


def col[T](value: T) -> Col[T]:
    if not isinstance(value, _Path):
        raise TypeError("col() expects a field of fields(Model)")
    return Col[Any](value)


def where[M: BaseModel](model: type[M], *exprs: tuple[str, str, object]) -> None: ...
