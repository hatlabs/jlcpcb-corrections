"""Read a KiCad 7+ schematic hierarchy as KiKit does, keeping where each field lives.

KiKit's reader (``kikit/eeschema_v6.py``) resolves every symbol instance in the
hierarchy and applies the BOM filters of ``kikit/fab/jlcpcb.py`` ``collectBom``.
This module walks the hierarchy and filters the same way, but keeps the symbol
node each field was read from, so the field can be rewritten in place.

Since KiCad 7 a symbol's fields live on its ``(symbol …)`` node and are shared by
every instance of a sheet that is instantiated more than once; only the reference
and the unit are per instance, in the node's ``(instances (project (path …)))``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from ._vendor.kikit_sexpr import Atom, ParseError, SExpr, parseSexprF

DEFAULT_LCSC_FIELDS = ("LCSC",)
DEFAULT_CORRECTION_FIELD = "JLCPCB_CORRECTION"
IGNORE_FIELD = "JLCPCB_IGNORE"
POWER_AND_FLAG_PREFIXES = ("#PWR", "#FL")


class SchematicError(RuntimeError):
    """The schematic hierarchy cannot be read as KiKit would read it."""


class Exclusion(Enum):
    """Why a part is not checked: KiKit leaves it out of its BOM or its CPL."""

    UNIT = "unit other than 1"
    POWER_OR_FLAG = "power or flag symbol"
    IGNORED = "JLCPCB_IGNORE is set"
    NOT_IN_BOM = "excluded from BOM"
    NOT_ON_BOARD = "excluded from board"
    DNP = "do not populate"
    NOT_IN_POS = "footprint excluded from position files"


@dataclass(eq=False)
class SchematicFile:
    """One ``.kicad_sch`` file, parsed once however often it is instantiated.

    ``tree`` round-trips byte for byte, so editing a node and writing ``str(tree)``
    back to ``path`` changes nothing else.
    """

    path: Path
    tree: SExpr = field(repr=False)


@dataclass(eq=False)
class SymbolNode:
    """A placed ``(symbol …)`` node: where a part's fields live.

    Every instance of a multiply-instantiated sheet shares one node, and with it the
    fields.  Compared by identity, so it can key a grouping.
    """

    file: SchematicFile
    node: SExpr = field(repr=False)
    # The correction field's ``(property name value …)`` node, None when the symbol
    # has no such field.  An empty value and a missing field both mean no correction.
    correction_property: Optional[SExpr] = field(repr=False)


@dataclass
class SymbolInstance:
    """One instance of a placed symbol: a symbol node seen through one sheet path."""

    reference: str
    unit: Optional[int]
    lcsc: str  # the first non-empty LCSC field, stripped; "" when there is none
    correction: str  # the correction field's value; "" when empty or missing
    symbol: SymbolNode
    exclusion: Optional[Exclusion]  # why KiKit's BOM leaves it out; None when it is in


@dataclass
class Schematic:
    """Every file of a hierarchy (root first) and every symbol instance in it."""

    files: List[SchematicFile]
    instances: List[SymbolInstance]


def read_schematic(
    root: Path,
    lcsc_fields: Sequence[str] = DEFAULT_LCSC_FIELDS,
    correction_field: str = DEFAULT_CORRECTION_FIELD,
) -> Schematic:
    """Read the hierarchy under the root schematic ``root``.

    ``lcsc_fields`` are tried in order and the first non-empty one gives the LCSC
    number, as KiKit's ``--field``; ``correction_field`` names the correction field,
    as KiKit's ``--corrections`` with a single name.
    """
    reader = _Reader(tuple(lcsc_fields), correction_field)
    root_file = reader.load(Path(root))
    root_uuid = _child_value(root_file.tree, "uuid")
    if root_uuid is None:
        raise SchematicError(f"{root}: the root schematic has no uuid")
    reader.walk(root_file, "/" + root_uuid)
    return Schematic(files=list(reader.files.values()), instances=reader.instances)


class _Reader:
    def __init__(self, lcsc_fields: Tuple[str, ...], correction_field: str):
        self.lcsc_fields = lcsc_fields
        self.correction_field = correction_field
        self.files: Dict[Path, SchematicFile] = {}
        self.symbols: Dict[Path, List[SymbolNode]] = {}
        self.instances: List[SymbolInstance] = []

    def load(self, path: Path) -> SchematicFile:
        key = path.resolve()
        if key not in self.files:
            try:
                with open(key, encoding="utf-8", newline="") as source:
                    tree = parseSexprF(source)
            except (ParseError, UnicodeDecodeError) as error:
                raise SchematicError(f"{key}: {error}") from error
            schematic_file = SchematicFile(path=key, tree=tree)
            self.files[key] = schematic_file
            self.symbols[key] = [
                SymbolNode(
                    file=schematic_file,
                    node=node,
                    correction_property=_property_node(node, self.correction_field),
                )
                for node in _children(tree, "symbol")
            ]
        return self.files[key]

    def walk(self, schematic_file: SchematicFile, sheet_path: str) -> None:
        for symbol in self.symbols[schematic_file.path]:
            self.instances.append(self._instance(symbol, sheet_path))
        for sheet in _children(schematic_file.tree, "sheet"):
            child_name = _properties(sheet).get("Sheetfile")
            sheet_uuid = _child_value(sheet, "uuid")
            if child_name is None or sheet_uuid is None:
                raise SchematicError(
                    f"{schematic_file.path}: a sheet has no Sheetfile or no uuid"
                )
            child = self.load(schematic_file.path.parent / child_name)
            self.walk(child, sheet_path + "/" + sheet_uuid)

    def _instance(self, symbol: SymbolNode, sheet_path: str) -> SymbolInstance:
        node = symbol.node
        properties = _properties(node)
        placed = _instance_entry(node, sheet_path)
        if placed is None:
            raise SchematicError(
                f"{symbol.file.path}: symbol {_child_value(node, 'uuid')} has no "
                f"instance for sheet path {sheet_path}"
            )
        reference, unit = placed
        if reference is None:
            reference = properties.get("Reference", "")
        if unit is None:
            # KiKit never reads the node's own unit (eeschema_v6.py tests "lib_id"
            # twice), so it drops such an instance; KiCad always writes the unit.
            unit = _int_or_none(_child_value(node, "unit"))
        return SymbolInstance(
            reference=reference,
            unit=unit,
            lcsc=self._lcsc(properties),
            correction=properties.get(self.correction_field) or "",
            symbol=symbol,
            exclusion=_exclusion(node, reference, unit, properties),
        )

    def _lcsc(self, properties: Dict[str, str]) -> str:
        for name in self.lcsc_fields:
            code = (properties.get(name) or "").strip()
            if code:
                return code
        return ""


def _exclusion(
    node: SExpr, reference: str, unit: Optional[int], properties: Dict[str, str]
) -> Optional[Exclusion]:
    """The first of ``collectBom``'s filters that drops this instance, in its order."""
    if unit != 1:
        return Exclusion.UNIT
    if reference.startswith(POWER_AND_FLAG_PREFIXES):
        return Exclusion.POWER_OR_FLAG
    if properties.get(IGNORE_FIELD):
        return Exclusion.IGNORED
    if not _flag(node, "in_bom", default=True):
        return Exclusion.NOT_IN_BOM
    if not _flag(node, "on_board", default=True):
        return Exclusion.NOT_ON_BOARD
    if _flag(node, "dnp", default=False):
        return Exclusion.DNP
    return None


def _instance_entry(
    node: SExpr, sheet_path: str
) -> Optional[Tuple[Optional[str], Optional[int]]]:
    """Reference and unit of the node's instance on ``sheet_path``, None if it has none.

    Paths are matched in every project, as KiKit does; a later match wins.
    """
    found = None
    for instances in _children(node, "instances"):
        for project in _children(instances, "project"):
            for path in _children(project, "path"):
                if _atom(path, 1) != sheet_path:
                    continue
                found = (
                    _child_value(path, "reference"),
                    _int_or_none(_child_value(path, "unit")),
                )
    return found


def _properties(node: SExpr) -> Dict[str, str]:
    """Field name to value; a repeated name keeps its last value, as in KiKit."""
    return {
        name: value
        for name, value in (
            (_atom(prop, 1), _atom(prop, 2)) for prop in _children(node, "property")
        )
        if name is not None and value is not None
    }


def _property_node(node: SExpr, name: str) -> Optional[SExpr]:
    found = None
    for prop in _children(node, "property"):
        if _atom(prop, 1) == name:
            found = prop
    return found


def _flag(node: SExpr, name: str, default: bool) -> bool:
    value = _child_value(node, name)
    return default if value is None else value == "yes"


def _children(node: SExpr, name: str) -> List[SExpr]:
    return [
        child
        for child in node.items
        if isinstance(child, SExpr)
        and child.items
        and isinstance(child.items[0], Atom)
        and child.items[0].value == name
    ]


def _child_value(node: SExpr, name: str) -> Optional[str]:
    """The first atom of the first ``(name value …)`` child, or None."""
    for child in _children(node, name):
        return _atom(child, 1)
    return None


def _atom(node: SExpr, index: int) -> Optional[str]:
    item = node.items[index] if len(node.items) > index else None
    return item.value if isinstance(item, Atom) else None


def _int_or_none(value: Optional[str]) -> Optional[int]:
    return None if value is None else int(value)
