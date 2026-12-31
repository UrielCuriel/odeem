"""What was last read or written for an instance, so that `save()` can compute a diff."""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import bson

from .codec import encode
from .context import CODEC, Document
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


def restore(entity: Model, kept: Snapshot | bytes | None) -> None:
    """Attach a snapshot, or the BSON of a document that had every field of the model.

    BSON takes several times less memory than the decoded document, so lists keep that.
    """
    # Bypasses Pydantic: this is not a field, and it must not affect equality or dumps.
    object.__setattr__(entity, "__odeem_snapshot__", kept)


def kept_by(entity: Model) -> Snapshot | bytes | None:
    """What `restore()` attached, as it is, to give it to another instance."""
    try:
        found: Snapshot | bytes | None = object.__getattribute__(entity, "__odeem_snapshot__")
    except AttributeError:
        return None
    return found


def snapshot_of(entity: Model) -> Snapshot | None:
    """What was last read or written. BSON is decoded on every call: only writes need it."""
    kept = kept_by(entity)
    if isinstance(kept, bytes):
        document: Document = bson.decode(kept, CODEC)
        return Snapshot(document, None)
    return kept
