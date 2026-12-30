from __future__ import annotations

from dataclasses import dataclass

import fitz


class ObjectLookupPending:
    """Answer of a non-blocking point lookup whose table analysis is still cold (H14, H15)."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "OBJECT_LOOKUP_PENDING"


OBJECT_LOOKUP_PENDING = ObjectLookupPending()


class TextLookupPending:
    """Answer of a non-blocking text lookup whose page text index is still being built (A6, H15)."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "TEXT_LOOKUP_PENDING"


TEXT_LOOKUP_PENDING = TextLookupPending()


@dataclass(frozen=True)
class ObjectRef:
    object_id: str
    object_kind: str
    page_num: int


@dataclass(frozen=True)
class OcrTextHit:
    """One line of the page managed OCR text.  ``digest`` names the layer it was read from: a later recognition or
    rewrite makes the hit stale.  ``rect`` is in displayed space."""

    page_num: int
    index: int
    digest: str
    text: str
    rect: fitz.Rect


@dataclass(frozen=True)
class ObjectHitInfo:
    object_kind: str
    object_id: str
    page_num: int
    bbox: fitz.Rect
    rotation: float = 0.0
    supports_move: bool = True
    supports_delete: bool = True
    supports_rotate: bool = False


@dataclass(frozen=True)
class MoveObjectRequest:
    object_id: str
    object_kind: str
    source_page: int
    destination_page: int
    destination_rect: fitz.Rect


@dataclass(frozen=True)
class BatchMoveObjectsRequest:
    moves: list[MoveObjectRequest]


@dataclass(frozen=True)
class RotateObjectRequest:
    object_id: str
    object_kind: str
    page_num: int
    rotation_delta: int
    # When set, the object is rotated to this absolute angle (degrees, screen
    # clockwise) about its centre — used by free drag-rotation. When None, the
    # legacy 90°-step ``rotation_delta`` "fit to rect" path is used.
    absolute_rotation: float | None = None


@dataclass(frozen=True)
class DeleteObjectRequest:
    object_id: str
    object_kind: str
    page_num: int


@dataclass(frozen=True)
class BatchDeleteObjectsRequest:
    objects: list[ObjectRef]


@dataclass(frozen=True)
class ResizeObjectRequest:
    object_id: str
    object_kind: str
    page_num: int
    destination_rect: fitz.Rect


@dataclass(frozen=True)
class InsertImageObjectRequest:
    page_num: int
    visual_rect: fitz.Rect
    image_bytes: bytes
    rotation: int = 0


@dataclass(frozen=True)
class VectorSelectionQuery:
    """A vector-path selection request in VISUAL page coordinates (a click is a zero-size rect plus tolerance).

    mode: click | touch | contain | all | clear;  combine: replace | add | toggle."""

    page_num: int
    rect: tuple[float, float, float, float]
    tolerance: float
    mode: str
    combine: str = "replace"
    # B7 drafts 5 (D32): the token the view has DRAWN when the click was made (0 = nothing drawn).  "add"/"toggle"
    # extend the live selection only when its token equals this; otherwise they start from an empty mask, so a
    # selection whose highlight was lost (scene rebuild) is never revived.  None = no view (model callers, tests).
    base_token: int | None = None


@dataclass(frozen=True)
class VectorSelectionInfo:
    page_num: int
    token: int
    stream_digest: bytes  # sha256(the index's stream digests + its ExtGState table digest) (B7 drafts 6c, C-4 (4))
    count: int
    skipped: int
    bbox: tuple[float, float, float, float] | None  # visual coordinates
    supports_move: bool
    supports_delete: bool
    movable_count: int = 0  # rows of the selection that can move; the rest can only be deleted
    # "timed_out" (D9) | "unresolved" (D11): a click that picked nothing for a reason.  The live selection and its token
    # are unchanged (unlike a blank click, which clears under "replace"); token is then the live selection's token, or 0
    # when none is live any more (an index eviction during this click); the other fields describe nothing.
    no_pick_reason: str | None = None
