"""Review images: KiCad's pads against JLC's, as placed by the current and the new value.

Everything is drawn in the KiCad footprint's own frame: millimetres, KiCad's Y
down, a bottom-side footprint mirrored back to its component side, as the
resolver sees it.  A correction ``x;y;r`` puts JLC's package origin at ``(x, y)``
in that frame and turns JLC's drawing ``r`` degrees counter-clockwise as KiCad
counts rotation (KiKit's semantics with the bottom-side frame fix), so a JLC pad
at ``p`` in its own drawing lands at ``(x, y) + rotate(p, -r)``: jlcfootprint's
``rotate`` turns +X towards +Y, clockwise on a Y-down screen.  This is the
inverse of the resolver's placement, whose origin is ``fit.package_origin``.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import math
from typing import Dict, List, Optional, Sequence, cast

from ._vendor.jlcfootprint.easyeda_parse import ComponentRecord
from ._vendor.jlcfootprint.geometry import (
    EASYEDA_UNIT_MM,
    FLIP_EASYEDA_Y,
    Pad,
    pad_geom,
    rotate,
)

CORRECTION_PARTS = 3  # X;Y;Rotation
ELLIPSE_SHAPES = frozenset({"circle", "ellipse"})
OVAL_SHAPES = frozenset({"oval"})


class JlcPadsError(ValueError):
    """The cached record's pads are not what jlcfootprint's parser writes."""


@dataclass(frozen=True)
class Correction:
    """A correction value: JLC's origin in the footprint frame and its turn."""

    x: float  # millimetres
    y: float
    rotation: float  # degrees, counter-clockwise as KiCad counts


@dataclass(frozen=True)
class Outline:
    """A pad as drawn, in the footprint frame: its box and the turn of that box.

    ``angle`` is SVG's sense, clockwise on the Y-down screen; it is 0 for every
    turn by a multiple of 90 degrees, which swaps width and height instead.
    """

    number: str
    x: float
    y: float
    width: float
    height: float
    angle: float = 0.0
    shape: str = "rect"  # rect | oval | ellipse


def parse_correction(text: str) -> Optional[Correction]:
    """Read a correction as KiKit does; "" is none.  None when KiKit would refuse it."""
    if not text.strip():
        return Correction(0.0, 0.0, 0.0)
    try:
        values = [float(part) for part in text.split(";")]
    except ValueError:
        return None
    if len(values) != CORRECTION_PARTS or not all(map(math.isfinite, values)):
        return None
    return Correction(*values)


def place(pads: Sequence[Outline], correction: Correction) -> List[Outline]:
    """Return JLC's pads where JLC places them under ``correction``, in the footprint frame."""
    turn = correction.rotation % 360
    quarter = turn % 90 == 0
    placed: List[Outline] = []
    for pad in pads:
        dx, dy = rotate(pad.x, pad.y, -turn)
        width, height = pad.width, pad.height
        if quarter and turn % 180 == 90:
            width, height = height, width
        placed.append(
            replace(
                pad,
                x=correction.x + dx,
                y=correction.y + dy,
                width=width,
                height=height,
                angle=pad.angle if quarter else pad.angle - turn,
            )
        )
    return placed


def outline(pad: Pad) -> Outline:
    """A jlcfootprint pad's outline: its box after its own turn, as the fit judges it."""
    x, y, width, height = pad_geom(pad)
    return Outline(pad.number, x, y, width, height, shape=_shape(pad.shape))


def _shape(name: str) -> str:
    lowered = name.lower()
    if lowered in ELLIPSE_SHAPES:
        return "ellipse"
    if lowered in OVAL_SHAPES:
        return "oval"
    return "rect"


def jlc_pads(record: ComponentRecord) -> List[Outline]:
    """JLC's pads in its own drawing, in millimetres with KiCad's Y down.

    jlcfootprint types the raw pads as bare dicts, so they are read as objects and
    every field used is checked; the conversion is ``geometry.easyeda_pads_to_mm``'s.
    Raises JlcPadsError when a pad is not as the parser writes it.
    """
    raw: object = getattr(record, "pads")
    if not isinstance(raw, list):
        raise JlcPadsError(f"pads are {type(raw).__name__}, not a list")
    sign = -1.0 if FLIP_EASYEDA_Y else 1.0
    pads: List[Outline] = []
    for entry in cast(List[object], raw):
        if not isinstance(entry, dict):
            raise JlcPadsError(f"a pad is {type(entry).__name__}, not a dict")
        item = cast(Dict[object, object], entry)
        number = item.get("number")
        shape = item.get("shape") or ""
        if not isinstance(number, (str, int)) or isinstance(number, bool):
            raise JlcPadsError(f"a pad number is {number!r}")
        if not isinstance(shape, str):
            raise JlcPadsError(f"pad {number}: shape {shape!r}")
        x, y, width, height = (_number(item, key, number) for key in "xywh")
        rotation = _number(item, "rotation", number) if item.get("rotation") else 0.0
        pad = Pad(
            number=str(number),
            x=x * EASYEDA_UNIT_MM,
            y=sign * y * EASYEDA_UNIT_MM,
            width=width * EASYEDA_UNIT_MM,
            height=height * EASYEDA_UNIT_MM,
            rotation=rotation,
            shape=shape,
        )
        pads.append(outline(pad))
    return pads


def _number(item: Dict[object, object], key: str, pad: object) -> float:
    value = item.get(key)
    if (
        not isinstance(value, (int, float))
        or isinstance(value, bool)
        or not math.isfinite(value)
    ):
        raise JlcPadsError(f"pad {pad}: {key} is {value!r}")
    return float(value)
