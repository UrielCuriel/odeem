"""What was last read or written for an instance, so that `save()` can compute a diff."""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .codec import encode
from .errors import OdeemError

if TYPE_CHECKING:
    from .model import Model


@dataclass(frozen=True, slots=True)
class Snapshot:
    """Never mutated: a write replaces it, so copies of an entity can share it."""

    stored: Mapping[str, Any]
    """The document as MongoDB had it, including keys the model does not declare."""
    values: Mapping[str, Any] | None
    """The entity as it was then, encoded. Differs from `stored` by defaults and normalization.

    `None` if it can be computed again from `stored`, so that reading does not pay for it.
    """


def remember(entity: Model, stored: Mapping[str, Any], *, filled: bool = False) -> None:
    """Keep what was read. `filled`: the document lacked fields that validation filled in."""
    values: Mapping[str, Any] | None = None
    # A default factory may return something else next time, which would look like a change.
    if filled:
        # Reading must keep working with types that cannot be written; `save()` will raise.
        with suppress(OdeemError):
            values = encode(entity)
    restore(entity, Snapshot(stored, values))


def restore(entity: Model, snapshot: Snapshot | None) -> None:
    # Bypasses Pydantic: this is not a field, and it must not affect equality or dumps.
    object.__setattr__(entity, "__odeem_snapshot__", snapshot)


def snapshot_of(entity: Model) -> Snapshot | None:
    try:
        found: Snapshot | None = object.__getattribute__(entity, "__odeem_snapshot__")
    except AttributeError:
        return None
    return found
