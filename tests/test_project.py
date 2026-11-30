"""Tests for the project reader: the board, and its join with the schematic."""

from pathlib import Path

import pytest

from jlcpcb_corrections.project import read_board, read_project
from jlcpcb_corrections.schematic import Exclusion

READER = Path(__file__).parent / "fixtures" / "reader"
BOARD = READER / "project.kicad_pcb"
SCHEMATIC = READER / "project.kicad_sch"
ROUNDING_MM = 1e-9


@pytest.fixture(scope="module")
def project():
    return read_project(BOARD, SCHEMATIC)


def the_part(project, reference):
    [part] = [p for p in project.parts if p.reference == reference]
    return part


def the_footprint(footprints, reference):
    [footprint] = [f for f in footprints if f.reference == reference]
    return footprint


def test_checked_parts_are_placed_bom_parts_with_an_lcsc_number(project):
    assert sorted(p.reference for p in project.parts) == sorted(
        ["J1", "J2", "Q1", "Q2", "R1", "R2", "R3", "R10", "R11", "R12", "U1"]
    )


def test_part_carries_schematic_fields_and_footprint(project):
    r1 = the_part(project, "R1")

    assert (r1.lcsc, r1.correction) == ("C25804", "0.5;-0.25;90")
    assert r1.symbol.file.path.name == "project.kicad_sch"
    assert r1.footprint.name == "Resistor_SMD:R_0603_1608Metric"
    assert r1.footprint.bottom is False
    assert [(p.number, p.x, p.y) for p in r1.footprint.pads] == [
        ("1", -0.825, 0.0),
        ("2", 0.825, 0.0),
    ]
    assert r1.footprint.courtyard == pytest.approx((-1.48, -0.73, 1.48, 0.73))


def test_lcsc_number_comes_from_the_schematic_not_the_footprint(project):
    assert the_part(project, "R3").lcsc == "C25804"


def test_references_of_one_symbol_node_share_it_across_board_sides(project):
    r10 = the_part(project, "R10")
    r11 = the_part(project, "R11")

    assert r10.symbol is r11.symbol
    assert (r10.footprint.bottom, r11.footprint.bottom) == (False, True)
    assert r10.correction == r11.correction == "1;2;180"


def _by_reference(excluded):
    return sorted(excluded, key=lambda e: (e[0], e[1].name))


def test_excluded_parts_carry_the_reason(project):
    assert _by_reference(project.excluded) == _by_reference(
        [
            ("R6", Exclusion.NOT_IN_BOM),
            ("R7", Exclusion.NOT_ON_BOARD),
            ("R8", Exclusion.DNP),
            ("R9", Exclusion.IGNORED),
            ("R13", Exclusion.NOT_IN_POS),
            ("U1", Exclusion.UNIT),
            ("#PWR01", Exclusion.POWER_OR_FLAG),
            ("#PWR02", Exclusion.POWER_OR_FLAG),
            ("#PWR03", Exclusion.POWER_OR_FLAG),
            ("#FLG01", Exclusion.POWER_OR_FLAG),
        ]
    )


def test_footprint_excluded_from_position_files_is_excluded(project):
    assert ("R13", Exclusion.NOT_IN_POS) in project.excluded
    assert "R13" not in [p.reference for p in project.parts]


def test_parts_without_an_lcsc_number_are_listed_and_not_checked(project):
    assert sorted(project.without_lcsc) == ["R4", "R5"]


def test_schematic_reference_without_a_footprint_is_reported(project):
    assert project.without_footprint == ["R14"]


def test_footprint_without_a_schematic_reference_is_reported(project):
    # TP1 is board-only, H1 is excluded from position files, FID1 is both.
    assert project.without_symbol == ["R99"]


def test_schematic_files_are_available_for_writing(project):
    assert [f.path.name for f in project.schematic.files] == [
        "project.kicad_sch",
        "channel.kicad_sch",
    ]


def test_every_unit_node_of_a_checked_part_is_reachable(project):
    # Each unit of a multi-unit symbol is its own node with its own copy of the fields.
    u1 = the_part(project, "U1")
    nodes = [i.symbol for i in project.schematic.instances if i.reference == "U1"]

    assert len({id(node) for node in nodes}) == 2
    assert u1.symbol in nodes


def test_board_footprint_attributes_are_read():
    footprints = read_board(BOARD)

    assert the_footprint(footprints, "R13").excluded_from_pos is True
    assert the_footprint(footprints, "R13").board_only is False
    assert the_footprint(footprints, "TP1").board_only is True
    assert the_footprint(footprints, "TP1").excluded_from_pos is False
    assert the_footprint(footprints, "FID1").board_only is True
    assert the_footprint(footprints, "FID1").excluded_from_pos is True
    assert the_footprint(footprints, "R1").excluded_from_pos is False


def _pad_shapes(footprint):
    return sorted(
        (p.number, p.x, p.y, p.width, p.height, p.rotation % 180, p.pin_function)
        for p in footprint.pads
    )


@pytest.mark.parametrize("top, bottom", [("Q1", "Q2"), ("J1", "J2"), ("R10", "R11")])
def test_bottom_footprint_comes_back_in_the_footprint_frame(project, top, bottom):
    top = the_part(project, top).footprint
    bottom = the_part(project, bottom).footprint

    assert (top.bottom, bottom.bottom) == (False, True)
    assert top.name == bottom.name
    for top_pad, bottom_pad in zip(_pad_shapes(top), _pad_shapes(bottom)):
        assert top_pad == pytest.approx(bottom_pad, abs=ROUNDING_MM)
    assert len(top.pads) == len(bottom.pads)
    assert top.courtyard == pytest.approx(bottom.courtyard, abs=ROUNDING_MM)


def test_pin_functions_are_carried_on_both_sides(project):
    for reference in ("Q1", "Q2"):
        pads = the_part(project, reference).footprint.pads
        functions = {p.number: p.pin_function for p in pads}
        assert functions == {"1": "B", "2": "E", "3": "C"}


def test_header_courtyard_is_not_symmetric_so_the_mirror_matters(project):
    j1 = the_part(project, "J1").footprint

    assert j1.courtyard == pytest.approx((-1.77, -1.77, 1.77, 6.85))
    assert [(p.number, p.y) for p in j1.pads] == [("1", 0.0), ("2", 2.54), ("3", 5.08)]
