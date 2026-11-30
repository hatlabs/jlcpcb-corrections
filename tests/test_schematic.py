"""Tests for the schematic hierarchy reader."""

import ast
import importlib
import os
import re
from pathlib import Path
import sys
import types
from typing import Callable, Dict, Iterator, List, Optional, Tuple

import pytest

from jlcpcb_corrections._vendor.kikit_sexpr import Atom, SExpr
from jlcpcb_corrections.schematic import (
    Exclusion,
    Schematic,
    SchematicError,
    SymbolInstance,
    read_schematic,
)

FIXTURES = Path(__file__).parent / "fixtures"
ROOT = FIXTURES / "reader" / "project.kicad_sch"

BomKey = Tuple[Optional[str], Optional[str], Optional[str]]
# kikit.fab.jlcpcb.collectBom(components, lcsc_fields, ignore): BOM key to references.
CollectBom = Callable[[List[object], List[str], List[str]], Dict[BomKey, List[str]]]
KiKit = Tuple[types.ModuleType, CollectBom]
BomPart = Tuple[str, str, str]


@pytest.fixture(scope="module")
def schematic() -> Schematic:
    return read_schematic(ROOT)


def instances_of(schematic: Schematic, reference: str) -> List[SymbolInstance]:
    return [i for i in schematic.instances if i.reference == reference]


def the_instance(schematic: Schematic, reference: str) -> SymbolInstance:
    [instance] = instances_of(schematic, reference)
    return instance


def property_value(node: Optional[SExpr]) -> str:
    assert node is not None
    value = node[2]
    assert isinstance(value, Atom)
    return value.value


def test_sheet_instantiated_twice_gives_two_references_sharing_one_symbol_node(
    schematic: Schematic,
) -> None:
    r10 = the_instance(schematic, "R10")
    r11 = the_instance(schematic, "R11")

    assert r10.symbol is r11.symbol
    assert r10.symbol.file.path.name == "channel.kicad_sch"
    assert (r10.lcsc, r10.correction) == ("C23162", "1;2;180")
    assert (r11.lcsc, r11.correction) == ("C23162", "1;2;180")


def test_each_schematic_file_is_read_once(schematic: Schematic) -> None:
    assert [f.path.name for f in schematic.files] == [
        "project.kicad_sch",
        "channel.kicad_sch",
    ]
    channel = schematic.files[1]
    assert the_instance(schematic, "#PWR02").symbol.file is channel
    assert the_instance(schematic, "R11").symbol.file is channel


def test_symbol_node_is_the_placed_symbol_in_its_file(schematic: Schematic) -> None:
    r1 = the_instance(schematic, "R1")

    assert r1.symbol.node in r1.symbol.file.tree.items
    assert r1.symbol.node[0] == "symbol"


def test_lcsc_and_correction_are_read(schematic: Schematic) -> None:
    r1 = the_instance(schematic, "R1")

    assert (r1.lcsc, r1.correction) == ("C25804", "0.5;-0.25;90")
    assert property_value(r1.symbol.correction_property) == "0.5;-0.25;90"
    assert r1.symbol.correction_property in r1.symbol.node.items


def test_empty_correction_field_is_no_correction_and_the_property_exists(schematic: Schematic) -> None:
    r2 = the_instance(schematic, "R2")

    assert r2.correction == ""
    assert r2.symbol.correction_property is not None
    assert property_value(r2.symbol.correction_property) == ""


def test_missing_correction_field_is_no_correction_and_no_property(schematic: Schematic) -> None:
    r3 = the_instance(schematic, "R3")

    assert r3.correction == ""
    assert r3.symbol.correction_property is None


def test_missing_lcsc_field_reads_as_no_number(schematic: Schematic) -> None:
    assert the_instance(schematic, "R4").lcsc == ""


def test_first_non_empty_lcsc_field_wins() -> None:
    default = read_schematic(ROOT)
    both = read_schematic(ROOT, lcsc_fields=("LCSC", "LCSC_ALT"))
    alt_first = read_schematic(ROOT, lcsc_fields=("LCSC_ALT", "LCSC"))

    assert the_instance(default, "R5").lcsc == ""
    assert the_instance(both, "R5").lcsc == "C4190"
    assert the_instance(alt_first, "R1").lcsc == "C25804"


def test_correction_field_name_is_a_parameter() -> None:
    schematic = read_schematic(ROOT, correction_field="LCSC_ALT")

    r5 = the_instance(schematic, "R5")
    assert r5.correction == "C4190"
    assert property_value(r5.symbol.correction_property) == "C4190"
    assert the_instance(schematic, "R1").symbol.correction_property is None


@pytest.mark.parametrize(
    "reference, reason",
    [
        ("R6", Exclusion.NOT_IN_BOM),
        ("R7", Exclusion.NOT_ON_BOARD),
        ("R8", Exclusion.DNP),
        ("R9", Exclusion.IGNORED),
        ("#PWR01", Exclusion.POWER_OR_FLAG),
        ("#PWR02", Exclusion.POWER_OR_FLAG),
        ("#PWR03", Exclusion.POWER_OR_FLAG),
        ("#FLG01", Exclusion.POWER_OR_FLAG),
    ],
)
def test_kikit_bom_filters_exclude_with_a_reason(
    schematic: Schematic, reference: str, reason: Exclusion
) -> None:
    assert the_instance(schematic, reference).exclusion is reason


def test_empty_jlcpcb_ignore_field_does_not_exclude(schematic: Schematic) -> None:
    assert the_instance(schematic, "R12").exclusion is None


def test_units_other_than_one_are_excluded(schematic: Schematic) -> None:
    unit_1, unit_2 = sorted(instances_of(schematic, "U1"), key=lambda i: i.unit or 0)

    assert (unit_1.unit, unit_1.exclusion) == (1, None)
    assert (unit_2.unit, unit_2.exclusion) == (2, Exclusion.UNIT)
    assert unit_1.symbol is not unit_2.symbol
    assert (unit_1.lcsc, unit_1.correction) == ("C7950", "0;0;270")


def test_included_parts_are_exactly_those_kikit_puts_in_its_bom(schematic: Schematic) -> None:
    included = sorted(i.reference for i in schematic.instances if i.exclusion is None)

    assert included == sorted(
        ["J1", "J2", "Q1", "Q2", "R1", "R2", "R3", "R4", "R5", "R10", "R11", "R12"]
        + ["R13", "R14", "U1"]
    )


def test_instance_paths_of_another_project_are_ignored(schematic: Schematic) -> None:
    assert instances_of(schematic, "R100") == []


def _minimal_root(path: Path, instance_path: str) -> Path:
    path.write_text(
        "(kicad_sch\n"
        "\t(version 20260306)\n"
        '\t(generator "eeschema")\n'
        '\t(uuid "11111111-1111-4111-8111-111111111111")\n'
        "\t(symbol\n"
        '\t\t(lib_id "Device:R")\n'
        "\t\t(unit 1)\n"
        '\t\t(uuid "22222222-2222-4222-8222-222222222222")\n'
        '\t\t(property "Reference" "R1")\n'
        "\t\t(instances\n"
        '\t\t\t(project "p"\n'
        f'\t\t\t\t(path "{instance_path}"\n'
        '\t\t\t\t\t(reference "R7")\n'
        "\t\t\t\t\t(unit 1)\n"
        "\t\t\t\t)\n"
        "\t\t\t)\n"
        "\t\t)\n"
        "\t)\n"
        ")\n",
        encoding="utf-8",
    )
    return path


def test_reference_comes_from_the_instance_path(tmp_path: Path) -> None:
    root = _minimal_root(
        tmp_path / "p.kicad_sch", "/11111111-1111-4111-8111-111111111111"
    )

    [instance] = read_schematic(root).instances

    assert (instance.reference, instance.unit) == ("R7", 1)


def test_symbol_without_an_instance_for_its_sheet_is_an_error(tmp_path: Path) -> None:
    root = _minimal_root(tmp_path / "p.kicad_sch", "/somewhere-else")

    with pytest.raises(SchematicError, match="22222222-2222-4222-8222-222222222222"):
        read_schematic(root)


# Cross-check against KiKit's own reader: the oracle for which parts KiKit exports.
# Dev-only; set KIKIT_SRC to a KiKit checkout, and JLCPCB_CORRECTIONS_HALSPA to a
# copy of a real KiCad project directory to include it.


@pytest.fixture
def kikit() -> Iterator[KiKit]:
    """KiKit's schematic reader and BOM filter, loaded without pcbnew.

    The package's ``__init__`` may import pcbnew, so a bare package module stands in
    for it.  ``collectBom`` is taken from ``kikit/fab/jlcpcb.py`` by source, because
    that module imports pcbnew at the top.
    """
    source = os.environ.get("KIKIT_SRC")
    if not source:
        pytest.skip("set KIKIT_SRC to a KiKit checkout")
    package_dir = Path(source) / "kikit"
    before = set(sys.modules)
    package = types.ModuleType("kikit")
    package.__path__ = [str(package_dir)]
    sys.modules["kikit"] = package
    try:
        eeschema = importlib.import_module("kikit.eeschema_v6")
        jlcpcb = ast.parse((package_dir / "fab" / "jlcpcb.py").read_text("utf-8"))
        [collect_bom] = [
            node
            for node in jlcpcb.body
            if isinstance(node, ast.FunctionDef) and node.name == "collectBom"
        ]
        namespace = {
            "getUnit": eeschema.getUnit,
            "getReference": eeschema.getReference,
            "getField": eeschema.getField,
        }
        module = ast.Module(body=[collect_bom], type_ignores=[])
        exec(compile(module, str(package_dir / "fab" / "jlcpcb.py"), "exec"), namespace)
        assert "pcbnew" not in sys.modules
        yield eeschema, namespace["collectBom"]
    finally:
        for name in set(sys.modules) - before:
            del sys.modules[name]


def _kikit_bom_parts(
    kikit: KiKit, root: Path
) -> Tuple[List[object], List[BomPart]]:
    """(reference, LCSC, correction) of each part in KiKit's BOM, as KiKit reads it."""
    eeschema, collect_bom = kikit
    components: List[object] = list(eeschema.extractComponents(str(root)))
    bom = collect_bom(components, ["LCSC"], [])
    lcsc = {ref: code for (_, _, code), refs in bom.items() for ref in refs}
    assert len(lcsc) == sum(len(refs) for refs in bom.values()), "duplicate references"
    by_reference = {str(eeschema.getReference(c)): c for c in components}
    by_reference = {ref: c for ref, c in by_reference.items() if ref in lcsc}
    parts: List[BomPart] = sorted(
        (
            ref,
            (lcsc[ref] or "").strip(),
            str(eeschema.getField(component, "JLCPCB_CORRECTION") or ""),
        )
        for ref, component in by_reference.items()
    )
    return components, parts


def _reader_bom_parts(schematic: Schematic) -> List[BomPart]:
    return sorted(
        (i.reference, i.lcsc, i.correction)
        for i in schematic.instances
        if i.exclusion is None
    )


def _real_project_root() -> Path:
    directory = os.environ.get("JLCPCB_CORRECTIONS_HALSPA")
    if not directory:
        pytest.skip("set JLCPCB_CORRECTIONS_HALSPA to a copy of a KiCad project")
    [project] = Path(directory).glob("*.kicad_pro")
    return project.with_suffix(".kicad_sch")


@pytest.mark.parametrize("root", ["fixture", "real project"])
def test_bom_parts_match_kikit(kikit: KiKit, root: str) -> None:
    path = ROOT if root == "fixture" else _real_project_root()

    components, expected = _kikit_bom_parts(kikit, path)
    schematic = read_schematic(path)

    assert _reader_bom_parts(schematic) == expected
    assert len(schematic.instances) == len(components)


@pytest.mark.parametrize(
    "content",
    [b"not a schematic", b"(kicad_sch (version 20250114)", b"\xff\xfe(kicad_sch)"],
    ids=["not s-expression", "truncated", "not utf-8"],
)
def test_a_file_that_cannot_be_parsed_is_an_error_naming_it(
    tmp_path: Path, content: bytes
) -> None:
    root = tmp_path / "broken.kicad_sch"
    root.write_bytes(content)

    with pytest.raises(SchematicError, match=f"^{re.escape(str(root))}: "):
        read_schematic(root)
