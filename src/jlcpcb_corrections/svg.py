"""Review images: KiCad's pads against JLC's, as placed by the current and the new value.

One SVG per (KiCad footprint, LCSC part) pair and an ``index.html`` listing them.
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

from dataclasses import dataclass, field, replace
import hashlib
import html
import math
from pathlib import Path
import re
import textwrap
from typing import Callable, Dict, List, Optional, Sequence, Tuple, cast

from ._vendor.jlcfootprint.drawing import drawing_marks
from ._vendor.jlcfootprint.easyeda_parse import ComponentRecord
from ._vendor.jlcfootprint.geometry import (
    EASYEDA_UNIT_MM,
    FLIP_EASYEDA_Y,
    Pad,
    pad_geom,
    rotate,
)
from .report import CONFLICT, Row, natural_key, report_rows
from .resolve import PartResolution, Resolution

CORRECTION_PARTS = 3  # X;Y;Rotation
ELLIPSE_SHAPES = frozenset({"circle", "ellipse"})
OVAL_SHAPES = frozenset({"oval"})
ROUNDRECT_SHAPES = frozenset({"roundrect"})
INDEX = "index.html"
# Worst first: the order of the index.  A green pair whose value changes comes
# after yellow, and one whose value stays after that.
STATUS_ORDER = ("red", "unknown", CONFLICT, "yellow", "green")
UNCHANGED_GREEN_RANK = len(STATUS_ORDER)
NAME_CHARS = 80  # of the readable part of an image's file name
NAME_HASH_BYTES = 4
SHORT_REFERENCES = 8  # references listed before "and N more"
SHOWN_REFERENCES = 6
NONE = "none"  # how an empty correction reads

# The SVG's layout, in its user units (pixels at 100 %).
WIDTH = 760.0
MARGIN = 16.0
DRAWING_HEIGHT = 520.0  # at most; the drawing keeps the parts' aspect ratio
TITLE_FONT = 15.0
FONT = 13.0
SMALL_FONT = 12.0
LABEL_FONT_MAX = 13.0
LABEL_FONT_MIN = 9.0  # pad numbers smaller than this are left out
LABEL_FONT_PER_PX = 0.45  # of the pad's smaller side
LINE_HEIGHT = 1.4
NOTE_CHARS = 105  # per line of notes at SMALL_FONT
GAP = 10.0
SWATCH = 14.0
SWATCH_HEIGHT = SMALL_FONT * 0.8  # about the legend text's cap height
STROKE = 1.0
KICAD_STROKE = 1.5
PIN1_STROKE = 3.0
MARK_STROKE = 2.0
MARGIN_FRACTION = 0.08  # of the parts' larger extent, around the drawing
MARGIN_MM = 0.2
PIN1_DOT = (2.5, 6.0, 0.2)  # radius: least, most, fraction of the pad's smaller side
PLUS_SIZE = (6.0, 12.0, 0.5)  # likewise, the + mark's arm length
# Corner radius by pad shape, a fraction of the pad's smaller side: an oval ends
# in half circles.
CORNER_RADIUS = {"oval": 0.5, "roundrect": 0.25}
ORIGIN_RING = 5.0
ORIGIN_CROSS = 8.0
SCALE_BAR_STEPS_MM = (0.1, 0.2, 0.5, 1.0, 2.0, 5.0, 10.0, 20.0, 50.0, 100.0)
SCALE_BAR_MIN_PX = 60.0
SCALE_BAR_LABEL_DROP = SMALL_FONT / 3  # centres the label's text on the bar
FILL_OPACITY = 0.35
KICAD_COLOUR = "#212529"
TEXT_COLOUR = "#212529"
MUTED_COLOUR = "#495057"
CURRENT_COLOURS = ("#e8590c", "#c2255c", "#9c36b5")
NEW_COLOURS = ("#1971c2", "#0c8599", "#2f9e44")
STATUS_COLOURS = {
    "red": "#e03131",
    "unknown": "#868e96",
    CONFLICT: "#9c36b5",
    "yellow": "#f59f00",
    "green": "#2f9e44",
}
INDEX_IMAGE_WIDTH = 320

_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")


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
    shape: str = "rect"  # rect | roundrect | oval | ellipse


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
    if lowered in ROUNDRECT_SHAPES:
        return "roundrect"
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


# Which pairs get an image


@dataclass
class Pair:
    """The parts placing one LCSC part on one KiCad footprint, and their report rows."""

    footprint: str
    lcsc: str
    parts: List[PartResolution]  # in natural reference order
    rows: List[Row]  # one per part, in the same order

    @property
    def references(self) -> List[str]:
        return [row.reference for row in self.rows]

    @property
    def status(self) -> str:
        """The worst status among the parts."""
        return min((row.status for row in self.rows), key=STATUS_ORDER.index)

    @property
    def changed(self) -> bool:
        """Whether a write would change some part's value."""
        return any(row.correction != row.current for row in self.rows)

    @property
    def rank(self) -> int:
        """The index's order: red, unknown, conflict, yellow, changed green, green."""
        rank = STATUS_ORDER.index(self.status)
        return (
            UNCHANGED_GREEN_RANK
            if rank == len(STATUS_ORDER) - 1 and not self.changed
            else rank
        )

    @property
    def fits(self) -> str:
        """The parts' fit grades, each once."""
        return ", ".join(dict.fromkeys(row.fit for row in self.rows))

    @property
    def name(self) -> str:
        return image_name(self.footprint, self.lcsc)


def image_pairs(resolution: Resolution, everything: bool = False) -> List[Pair]:
    """The pairs to draw, worst first: every pair, or those that need a look.

    A pair needs a look when a write would change a value, or when its status is
    yellow, red, unknown or a conflict.
    """
    rows = {row.reference: row for row in report_rows(resolution)}
    parts: Dict[Tuple[str, str], List[PartResolution]] = {}
    for part in sorted(resolution.parts, key=lambda p: natural_key(p.part.reference)):
        parts.setdefault((part.part.footprint.name, part.part.lcsc), []).append(part)
    pairs = [
        Pair(footprint, lcsc, members, [rows[p.part.reference] for p in members])
        for (footprint, lcsc), members in parts.items()
    ]
    chosen = [p for p in pairs if everything or p.rank < UNCHANGED_GREEN_RANK]
    return sorted(chosen, key=lambda pair: pair.rank)


def image_name(footprint: str, lcsc: str) -> str:
    """A file name for the pair's image: safe on any file system, one per pair.

    The readable part keeps letters, digits, dots, dashes and underscores; a hash
    of the exact pair keeps names apart that read alike or differ only in case.
    """
    readable = _UNSAFE.sub("_", f"{lcsc}_{footprint}").strip("._-")[:NAME_CHARS]
    key = f"{footprint}\0{lcsc}".encode("utf-8")
    digest = hashlib.blake2b(key, digest_size=NAME_HASH_BYTES).hexdigest()
    return f"{readable}_{digest}.svg" if readable else f"{digest}.svg"


# Writing


def write_images(
    directory: Path, resolution: Resolution, everything: bool, title: str
) -> int:
    """Write one SVG per pair and ``index.html`` into ``directory``; return the SVG count.

    The directory is created if missing.  Files of the same name are replaced and
    nothing else is touched.  Raises OSError when the directory cannot be written.
    """
    pairs = image_pairs(resolution, everything)
    directory.mkdir(parents=True, exist_ok=True)
    for pair in pairs:
        (directory / pair.name).write_text(render_svg(pair), "utf-8")
    (directory / INDEX).write_text(render_index(pairs, title), "utf-8")
    return len(pairs)


# The SVG


@dataclass
class _Layer:
    """JLC's pads under one value, with the roles that value plays for the pair."""

    value: str
    roles: List[str] = field(default_factory=lambda: [])  # "current", "new"
    references: List[str] = field(default_factory=lambda: [])  # whose value it is
    colour: str = ""
    correction: Optional[Correction] = None
    pads: List[Outline] = field(default_factory=lambda: [])

    @property
    def role_text(self) -> str:
        return " and ".join(self.roles)


@dataclass
class _Jlc:
    """JLC's drawing for a pair, or the reason there is none."""

    pads: List[Outline]
    positive_pad: Optional[str] = None
    reason: str = ""


def _jlc(record: Optional[ComponentRecord]) -> _Jlc:
    if record is None:
        return _Jlc([], reason="EasyEDA data not in the cache")
    if record.status != "ok":
        detail = f": {record.error}" if record.error else ""
        return _Jlc([], reason=f"EasyEDA has no footprint ({record.status}{detail})")
    try:
        pads = jlc_pads(record)
    except JlcPadsError as error:
        return _Jlc([], reason=f"JLC's pads cannot be read: {error}")
    if not pads:
        return _Jlc([], reason="JLC's footprint has no pads")
    marks = drawing_marks(
        record.symbol_shapes, record.footprint_shapes, record.footprint_origin
    )
    return _Jlc(pads, positive_pad=marks.positive_pad)


def _layers(pair: Pair, jlc: _Jlc) -> List[_Layer]:
    """One layer per value: current values that change first, then the new ones."""
    layers: Dict[str, _Layer] = {}
    for row in pair.rows:
        for role, value in (("current", row.current), ("new", row.correction)):
            layer = layers.setdefault(value, _Layer(value))
            if role not in layer.roles:
                layer.roles.append(role)
            if row.reference not in layer.references:
                layer.references.append(row.reference)
    ordered = sorted(layers.values(), key=lambda layer: "new" in layer.roles)
    used = {CURRENT_COLOURS: 0, NEW_COLOURS: 0}
    for layer in ordered:
        palette = NEW_COLOURS if "new" in layer.roles else CURRENT_COLOURS
        layer.colour = palette[used[palette] % len(palette)]
        used[palette] += 1
        layer.correction = parse_correction(layer.value)
        if layer.correction is not None:
            layer.pads = place(jlc.pads, layer.correction)
    return ordered


class _Canvas:
    """Maps the footprint frame onto the drawing area, in the SVG's user units."""

    def __init__(self, boxes: Sequence[Tuple[float, float, float, float]], top: float):
        left = min(b[0] for b in boxes)
        upper = min(b[1] for b in boxes)
        right = max(b[2] for b in boxes)
        lower = max(b[3] for b in boxes)
        margin = MARGIN_FRACTION * max(right - left, lower - upper) + MARGIN_MM
        self.left, self.upper = left - margin, upper - margin
        extent_x = right - left + 2 * margin
        extent_y = lower - upper + 2 * margin
        area = WIDTH - 2 * MARGIN
        self.scale = min(area / extent_x, DRAWING_HEIGHT / extent_y)
        self.offset_x = MARGIN + (area - extent_x * self.scale) / 2
        self.top = top
        self.height = extent_y * self.scale

    def x(self, x: float) -> float:
        return self.offset_x + (x - self.left) * self.scale

    def y(self, y: float) -> float:
        return self.top + (y - self.upper) * self.scale


def _box(pad: Outline) -> Tuple[float, float, float, float]:
    theta = math.radians(pad.angle)
    cos, sin = abs(math.cos(theta)), abs(math.sin(theta))
    half_w = (pad.width * cos + pad.height * sin) / 2
    half_h = (pad.width * sin + pad.height * cos) / 2
    return (pad.x - half_w, pad.y - half_h, pad.x + half_w, pad.y + half_h)


def _point(x: float, y: float) -> Tuple[float, float, float, float]:
    return (x, y, x, y)


def render_svg(pair: Pair) -> str:
    """The pair's image: a title block, a legend and the pads in the footprint frame."""
    first = pair.parts[0]
    kicad = [outline(pad) for pad in first.part.footprint.pads]
    jlc = _jlc(first.record)
    layers = _layers(pair, jlc) if jlc.pads else []
    drawn = [layer for layer in layers if layer.correction is not None]

    body: List[str] = []
    y = MARGIN
    for text, size, weight, colour in _title_lines(pair):
        y += size
        body.append(_text(MARGIN, y, text, size, colour, weight=weight))
        y += size * (LINE_HEIGHT - 1)
    y += GAP
    for swatch, text, colour in _legend_lines(pair, layers, jlc):
        y += SMALL_FONT
        if swatch == "outline":
            body.append(_swatch(y, "none", KICAD_COLOUR))
        elif swatch == "fill":
            body.append(_swatch(y, colour, colour))
        indent = SWATCH + GAP / 2 if swatch else 0.0
        body.append(_text(MARGIN + indent, y, text, SMALL_FONT, colour))
        y += SMALL_FONT * (LINE_HEIGHT - 1)
    y += GAP

    boxes = [_box(p) for p in kicad] + [_point(0.0, 0.0)]
    for layer in drawn:
        assert layer.correction is not None
        boxes += [_box(p) for p in layer.pads]
        boxes.append(_point(layer.correction.x, layer.correction.y))
    canvas = _Canvas(boxes, y)

    for layer in drawn:
        body.append(
            f'<g data-layer="jlc" data-role="{_attr(" ".join(layer.roles))}" '
            f'data-value="{_attr(layer.value)}" fill="{layer.colour}" '
            f'fill-opacity="{FILL_OPACITY}" stroke="{layer.colour}" '
            f'stroke-width="{STROKE}">'
        )
        body += [_pad(canvas, pad) for pad in layer.pads]
        body.append("</g>")
    body.append(
        f'<g data-layer="kicad" fill="none" stroke="{KICAD_COLOUR}" '
        f'stroke-width="{KICAD_STROKE}">'
    )
    body += [
        _pad(
            canvas,
            pad,
            f' stroke-width="{PIN1_STROKE}" data-mark="kicad-pin1"'
            if pad.number == "1"
            else "",
        )
        for pad in kicad
    ]
    body.append("</g>")
    body += _pad_numbers(canvas, kicad)
    body.append('<g data-layer="marks" fill="none">')
    body += _origin_cross(canvas)
    for layer in drawn:
        body += _jlc_marks(canvas, layer, jlc.positive_pad)
    body.append("</g>")
    y = canvas.top + canvas.height + GAP
    body += _scale_bar(canvas, y)
    height = y + SMALL_FONT * LINE_HEIGHT + MARGIN
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{_n(WIDTH)}" '
        f'height="{_n(height)}" viewBox="0 0 {_n(WIDTH)} {_n(height)}" '
        f'font-family="sans-serif">\n'
        f'<rect width="{_n(WIDTH)}" height="{_n(height)}" fill="#ffffff"/>\n'
        + "\n".join(body)
        + "\n</svg>\n"
    )


def _title_lines(pair: Pair) -> List[Tuple[str, float, str, str]]:
    """(text, size, weight, colour) per line of the title block."""
    lines = [
        (f"{_short(pair.references)} · {pair.lcsc}", TITLE_FONT, "bold", TEXT_COLOUR),
        (pair.footprint, FONT, "normal", TEXT_COLOUR),
    ]
    bottom = [p.part.reference for p in pair.parts if p.part.footprint.bottom]
    if bottom:
        lines.append(
            (
                f"bottom side: {_short(bottom)}, drawn as seen from the component side",
                SMALL_FONT,
                "normal",
                MUTED_COLOUR,
            )
        )
    current = _values(pair, lambda row: row.current)
    new = _values(pair, lambda row: row.correction)
    lines.append((f"current: {current}  →  new: {new}", FONT, "normal", TEXT_COLOUR))
    status = f"status: {pair.status} · fit: {pair.fits}"
    lines.append((status, FONT, "bold", _status_colour(pair.status)))
    notes = "; ".join(dict.fromkeys(row.notes for row in pair.rows if row.notes))
    lines += [
        (line, SMALL_FONT, "normal", MUTED_COLOUR)
        for line in textwrap.wrap(notes, NOTE_CHARS)
    ]
    return lines


def _legend_lines(
    pair: Pair, layers: List[_Layer], jlc: _Jlc
) -> List[Tuple[str, str, str]]:
    """(swatch, text, colour) per legend line; swatch is "outline", "fill" or ""."""
    first = pair.references[0]
    whose = f" of {first}" if len(pair.references) > 1 else ""
    lines = [("outline", f"KiCad pads{whose}, pad 1 drawn bold", KICAD_COLOUR)]
    if not jlc.pads:
        lines.append(("", f"No JLC data: {jlc.reason}", STATUS_COLOURS["red"]))
        return lines
    for layer in layers:
        for_whom = (
            f" ({_short(layer.references)})"
            if layer.references != pair.references
            else ""
        )
        value = _display(layer.value)
        if layer.correction is None:
            lines.append(
                (
                    "",
                    f"{layer.role_text} value {value} cannot be read; "
                    f"KiKit would refuse it{for_whom}",
                    STATUS_COLOURS["red"],
                )
            )
        else:
            lines.append(
                (
                    "fill",
                    f"JLC pads under the {layer.role_text} value {value}{for_whom}",
                    layer.colour,
                )
            )
    marks = "dot: JLC pad 1 · ring: JLC origin · cross: footprint origin"
    if jlc.positive_pad is not None:
        marks += f" · +: JLC's + pad ({jlc.positive_pad})"
    lines.append(("", marks, MUTED_COLOUR))
    return lines


def _values(pair: Pair, value: Callable[[Row], str]) -> str:
    """The pair's values of one kind; with several, each with its references."""
    references: Dict[str, List[str]] = {}
    for row in pair.rows:
        references.setdefault(value(row), []).append(row.reference)
    if len(references) == 1:
        return _display(next(iter(references)))
    return "; ".join(f"{_display(v)} ({_short(r)})" for v, r in references.items())


def _pad(canvas: _Canvas, pad: Outline, extra: str = "") -> str:
    cx, cy = canvas.x(pad.x), canvas.y(pad.y)
    width, height = pad.width * canvas.scale, pad.height * canvas.scale
    turn = (
        f' transform="rotate({_n(pad.angle)} {_n(cx)} {_n(cy)})"' if pad.angle else ""
    )
    number = f' data-number="{_attr(pad.number)}"'
    if pad.shape == "ellipse":
        return (
            f'<ellipse cx="{_n(cx)}" cy="{_n(cy)}" rx="{_n(width / 2)}" '
            f'ry="{_n(height / 2)}"{turn}{number}{extra}/>'
        )
    radius = CORNER_RADIUS.get(pad.shape, 0.0) * min(width, height)
    rounded = f' rx="{_n(radius)}"' if radius else ""
    return (
        f'<rect x="{_n(cx - width / 2)}" y="{_n(cy - height / 2)}" '
        f'width="{_n(width)}" height="{_n(height)}"{rounded}{turn}{number}{extra}/>'
    )


def _pad_numbers(canvas: _Canvas, pads: List[Outline]) -> List[str]:
    labels: List[str] = []
    for pad in pads:
        if not pad.number:
            continue
        size = min(
            LABEL_FONT_MAX,
            LABEL_FONT_PER_PX * min(pad.width, pad.height) * canvas.scale,
        )
        if size < LABEL_FONT_MIN:
            continue
        labels.append(
            _text(
                canvas.x(pad.x),
                canvas.y(pad.y),
                pad.number,
                size,
                MUTED_COLOUR,
                anchor="middle",
                baseline="central",
            )
        )
    return labels


def _origin_cross(canvas: _Canvas) -> List[str]:
    x, y, arm = canvas.x(0.0), canvas.y(0.0), ORIGIN_CROSS
    return [
        f'<path d="M {_n(x - arm)} {_n(y)} H {_n(x + arm)} M {_n(x)} {_n(y - arm)} '
        f'V {_n(y + arm)}" stroke="{KICAD_COLOUR}" stroke-width="{MARK_STROKE}" '
        f'data-mark="kicad-origin"/>'
    ]


def _jlc_marks(
    canvas: _Canvas, layer: _Layer, positive_pad: Optional[str]
) -> List[str]:
    assert layer.correction is not None
    colour = layer.colour
    marks = [
        f'<circle cx="{_n(canvas.x(layer.correction.x))}" '
        f'cy="{_n(canvas.y(layer.correction.y))}" r="{_n(ORIGIN_RING)}" '
        f'stroke="{colour}" stroke-width="{MARK_STROKE}" data-mark="jlc-origin"/>'
    ]
    for pad in layer.pads:
        cx, cy = canvas.x(pad.x), canvas.y(pad.y)
        side = min(pad.width, pad.height) * canvas.scale
        if pad.number == "1":
            # In the pad's upper-left quarter, clear of KiCad's pad number.
            dot_x = cx - pad.width * canvas.scale / 4
            dot_y = cy - pad.height * canvas.scale / 4
            marks.append(
                f'<circle cx="{_n(dot_x)}" cy="{_n(dot_y)}" '
                f'r="{_n(_clamp(PIN1_DOT, side))}" fill="{colour}" '
                f'data-mark="jlc-pin1"/>'
            )
        if positive_pad is not None and pad.number == positive_pad:
            arm = _clamp(PLUS_SIZE, side) / 2
            px = cx + pad.width * canvas.scale / 2 + arm
            py = cy - pad.height * canvas.scale / 2 - arm
            marks.append(
                f'<path d="M {_n(px - arm)} {_n(py)} H {_n(px + arm)} '
                f'M {_n(px)} {_n(py - arm)} V {_n(py + arm)}" stroke="{colour}" '
                f'stroke-width="{MARK_STROKE}" data-mark="jlc-plus"/>'
            )
    return marks


def _scale_bar(canvas: _Canvas, y: float) -> List[str]:
    length = next(
        (s for s in SCALE_BAR_STEPS_MM if s * canvas.scale >= SCALE_BAR_MIN_PX),
        SCALE_BAR_STEPS_MM[-1],
    )
    x2 = MARGIN + length * canvas.scale
    return [
        f'<path d="M {_n(MARGIN)} {_n(y)} H {_n(x2)}" stroke="{KICAD_COLOUR}" '
        f'stroke-width="{MARK_STROKE}"/>',
        _text(
            x2 + GAP / 2,
            y + SCALE_BAR_LABEL_DROP,
            f"{length:g} mm",
            SMALL_FONT,
            MUTED_COLOUR,
        ),
    ]


def _swatch(baseline: float, fill: str, stroke: str) -> str:
    opacity = f' fill-opacity="{FILL_OPACITY}"' if fill != "none" else ""
    return (
        f'<rect x="{_n(MARGIN)}" y="{_n(baseline - SWATCH_HEIGHT)}" '
        f'width="{_n(SWATCH)}" height="{_n(SWATCH_HEIGHT)}" fill="{fill}"{opacity} '
        f'stroke="{stroke}" stroke-width="{KICAD_STROKE}"/>'
    )


def _text(
    x: float,
    y: float,
    text: str,
    size: float,
    colour: str,
    weight: str = "normal",
    anchor: str = "start",
    baseline: str = "auto",
) -> str:
    return (
        f'<text x="{_n(x)}" y="{_n(y)}" font-size="{_n(size)}" fill="{colour}" '
        f'font-weight="{weight}" text-anchor="{anchor}" '
        f'dominant-baseline="{baseline}">{html.escape(text, quote=False)}</text>'
    )


def _clamp(bounds: Tuple[float, float, float], side: float) -> float:
    least, most, fraction = bounds
    return max(least, min(most, fraction * side))


def _n(value: float) -> str:
    return f"{value:.2f}".rstrip("0").rstrip(".")


def _attr(text: str) -> str:
    return html.escape(text, quote=True)


def _display(value: str) -> str:
    return value or NONE


def _short(references: Sequence[str]) -> str:
    if len(references) <= SHORT_REFERENCES:
        return ", ".join(references)
    rest = len(references) - SHOWN_REFERENCES
    return f"{', '.join(references[:SHOWN_REFERENCES])} and {rest} more"


def _status_colour(status: str) -> str:
    return STATUS_COLOURS.get(status, TEXT_COLOUR)


# The index


def render_index(pairs: Sequence[Pair], title: str) -> str:
    """An HTML page listing each pair with its status, references and values, worst first."""
    counts: Dict[str, int] = {}
    for pair in pairs:
        counts[pair.status] = counts.get(pair.status, 0) + 1
    summary = ", ".join(f"{s} {counts[s]}" for s in STATUS_ORDER if s in counts)
    rows = "\n".join(_index_row(pair) for pair in pairs)
    styles = "\n".join(
        f".{s} .status {{ color: {c}; }}" for s, c in STATUS_COLOURS.items()
    )
    heading = html.escape(f"Placement review: {title}")
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>{heading}</title>
<style>
body {{ font-family: sans-serif; margin: 1.5em; color: {TEXT_COLOUR}; }}
table {{ border-collapse: collapse; }}
th, td {{ border-bottom: 1px solid #dee2e6; padding: 0.4em 0.6em; text-align: left; vertical-align: top; }}
.status {{ font-weight: bold; }}
.value {{ font-family: monospace; }}
.footprint {{ font-size: 0.85em; color: {MUTED_COLOUR}; overflow-wrap: anywhere; max-width: 22em; }}
{styles}
</style>
</head>
<body>
<h1>{heading}</h1>
<p>{len(pairs)} footprint and part pairs{": " + summary if summary else ""}.
Each image shows the KiCad footprint's pads and JLC's pads under the current and the new value.</p>
<table>
<thead><tr><th>Status</th><th>References</th><th>Value</th><th>Part</th><th>Fit</th><th>Image</th></tr></thead>
<tbody>
{rows}
</tbody>
</table>
</body>
</html>
"""


def _index_row(pair: Pair) -> str:
    current = _values(pair, lambda row: row.current)
    new = _values(pair, lambda row: row.correction)
    change = f"{current} → {new}" if pair.changed else f"{current} (unchanged)"
    name = _attr(pair.name)
    alt = _attr(f"{pair.lcsc} on {pair.footprint}")
    return (
        f'<tr class="{_attr(pair.status)}">'
        f'<td class="status">{html.escape(pair.status)}</td>'
        f"<td>{html.escape(_short(pair.references))}</td>"
        f'<td class="value">{html.escape(change)}</td>'
        f"<td>{html.escape(pair.lcsc)}"
        f'<div class="footprint">{html.escape(pair.footprint)}</div></td>'
        f"<td>{html.escape(pair.fits)}</td>"
        f'<td><a href="{name}"><img src="{name}" alt="{alt}" '
        f'width="{INDEX_IMAGE_WIDTH}" loading="lazy"></a></td>'
        "</tr>"
    )
