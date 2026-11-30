"""Join a KiCad board with its schematic: one record per part KiKit would place.

The schematic gives the LCSC number, the current correction and the symbol node
(see :mod:`jlcpcb_corrections.schematic`); the board gives the footprint, its
side, its pads and its courtyard.  They are joined by reference.  Parts that are
not checked, and references found on only one side, are reported, never fatal.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, NamedTuple, Optional, Sequence, Set, Tuple

from ._vendor.jlcfootprint import boardfile, geometry
from ._vendor.jlcfootprint.geometry import Pad
from ._vendor.kikit_sexpr import Atom, ParseError, SExpr, parseSexprF
from .schematic import (
    DEFAULT_CORRECTION_FIELD,
    DEFAULT_LCSC_FIELDS,
    Exclusion,
    Schematic,
    SymbolNode,
    read_schematic,
)

Box = Tuple[float, float, float, float]


class BoardError(RuntimeError):
    """The board file cannot be parsed."""


@dataclass
class BoardFootprint:
    """One footprint on the board, in its own frame whichever side it is on."""

    reference: str
    name: str  # library id, "Library:Footprint"
    bottom: bool
    # Millimetres in the footprint's own frame (KiCad Y down), placement rotation
    # removed and bottom-side footprints mirrored back: the frame jlcfootprint takes.
    pads: List[Pad]
    courtyard: Optional[Box]  # (x1, y1, x2, y2) in the same frame; None without one
    # Attribute exclude_from_pos_files: KiKit leaves the footprint out of the CPL.
    excluded_from_pos: bool
    board_only: bool  # attribute board_only: not expected in the schematic


@dataclass
class Part:
    """A placed part with an LCSC number: what gets checked."""

    reference: str
    lcsc: str
    correction: str  # the current correction field value; "" for none
    symbol: SymbolNode  # where the correction field lives; shared across instances
    footprint: BoardFootprint


class Excluded(NamedTuple):
    """A schematic instance that is not checked, and why."""

    reference: str
    reason: Exclusion


@dataclass
class Project:
    """The parts to check and everything left out.

    Each schematic instance lands in exactly one of the first four lists; in
    ``parts`` once per placed footprint with its reference.
    """

    parts: List[Part]
    excluded: List[Excluded]
    without_lcsc: List[str]  # placed parts with no LCSC number
    without_footprint: List[str]  # BOM parts with no footprint on the board
    # Footprints with no schematic reference, other than board-only footprints and
    # those excluded from position files.
    without_symbol: List[str]
    schematic: Schematic  # every file and instance, for rewriting fields


def read_board(path: Path) -> List[BoardFootprint]:
    """Read every footprint of a ``.kicad_pcb`` file, in file order."""
    try:
        with open(path, encoding="utf-8", newline="") as source:
            tree = parseSexprF(source)
    except (ParseError, UnicodeDecodeError) as error:
        raise BoardError(f"{path}: {error}") from error
    footprints: List[BoardFootprint] = []
    for node in tree.items:
        if not isinstance(node, SExpr) or _tag(node) != "footprint":
            continue
        # boardfile reads pads and courtyard but not the attributes; giving it each
        # node's own text keeps both readings of one footprint together.
        [parsed] = boardfile.parse_kicad_pcb_text(str(node))
        attributes = _attributes(node)
        pads = boardfile.footprint_pads(parsed)
        courtyard = parsed.courtyard
        if parsed.is_bottom:
            pads = geometry.mirror_y(pads)
            courtyard = None if courtyard is None else geometry.mirror_box(courtyard)
        footprints.append(
            BoardFootprint(
                reference=parsed.reference,
                name=parsed.footprint_name,
                bottom=parsed.is_bottom,
                pads=pads,
                courtyard=courtyard,
                excluded_from_pos="exclude_from_pos_files" in attributes,
                board_only="board_only" in attributes,
            )
        )
    return footprints


def read_project(
    board: Path,
    schematic: Path,
    lcsc_fields: Sequence[str] = DEFAULT_LCSC_FIELDS,
    correction_field: str = DEFAULT_CORRECTION_FIELD,
) -> Project:
    """Read the board and its root schematic and join them by reference."""
    sheets = read_schematic(schematic, lcsc_fields, correction_field)
    footprints = read_board(board)
    by_reference: Dict[str, List[BoardFootprint]] = defaultdict(list)
    for footprint in footprints:
        by_reference[footprint.reference].append(footprint)

    project = Project(
        parts=[],
        excluded=[],
        without_lcsc=[],
        without_footprint=[],
        without_symbol=[],
        schematic=sheets,
    )
    for instance in sheets.instances:
        reference = instance.reference
        if instance.exclusion is not None:
            project.excluded.append(Excluded(reference, instance.exclusion))
            continue
        on_board = by_reference.get(reference, [])
        placed = [f for f in on_board if not f.excluded_from_pos]
        if not on_board:
            project.without_footprint.append(reference)
        elif not placed:
            project.excluded.append(Excluded(reference, Exclusion.NOT_IN_POS))
        elif not instance.lcsc:
            project.without_lcsc.append(reference)
        else:
            project.parts.extend(
                Part(
                    reference=reference,
                    lcsc=instance.lcsc,
                    correction=instance.correction,
                    symbol=instance.symbol,
                    footprint=footprint,
                )
                for footprint in placed
            )

    in_schematic: Set[str] = {i.reference for i in sheets.instances}
    project.without_symbol = [
        f.reference
        for f in footprints
        if f.reference not in in_schematic
        and not f.excluded_from_pos
        and not f.board_only
    ]
    return project


def _tag(node: SExpr) -> Optional[str]:
    head = node.items[0] if node.items else None
    return head.value if isinstance(head, Atom) else None


def _attributes(footprint: SExpr) -> Set[str]:
    for child in footprint.items:
        if isinstance(child, SExpr) and _tag(child) == "attr":
            return {a.value for a in child.items[1:] if isinstance(a, Atom)}
    return set()
