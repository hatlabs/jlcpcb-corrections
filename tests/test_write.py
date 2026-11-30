"""Tests for writing correction values into the schematic files."""

import difflib
import os
from pathlib import Path
import shutil
from typing import Callable, Dict, List, Optional, Tuple

import pytest

from jlcpcb_corrections import write
from jlcpcb_corrections._vendor.kikit_sexpr import Atom, SExpr
from jlcpcb_corrections.resolve import SymbolGroup
from jlcpcb_corrections.schematic import Schematic, SymbolNode, read_schematic
from jlcpcb_corrections.write import (
    WriteError,
    WriteResult,
    lock_files,
    lock_warning,
    result_lines,
    write_corrections,
)

from .helpers import OLD_NS, state
from .recorded_easyeda import FIXTURES, HALSPA, READER

FIELD = "JLCPCB_CORRECTION"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """A copy of the reader project's schematics; returns the root schematic."""
    for name in ("project.kicad_sch", "channel.kicad_sch"):
        shutil.copy(READER / name, tmp_path / name)
        os.utime(tmp_path / name, ns=(OLD_NS, OLD_NS))
    return tmp_path / "project.kicad_sch"


def nodes_of(schematic: Schematic, *references: str) -> List[SymbolNode]:
    """The symbol nodes placing ``references``, each once, in schematic order."""
    nodes: List[SymbolNode] = []
    for instance in schematic.instances:
        if instance.reference in references and instance.symbol not in nodes:
            nodes.append(instance.symbol)
    return nodes


def group(schematic: Schematic, value: Optional[str], *references: str) -> SymbolGroup:
    """One group for ``references`` whose parts all propose ``value``."""
    return SymbolGroup(
        nodes_of(schematic, *references), list(references), {value: list(references)}
    )


def corrections(root: Path, *references: str) -> List[str]:
    """The correction each instance of ``references`` reads, re-read from disk."""
    return [
        instance.correction
        for instance in read_schematic(root).instances
        if instance.reference in references
    ]


def property_text(node: SymbolNode, name: str) -> str:
    """The text of the node's last ``(property name …)``, leading whitespace too."""
    [*_, found] = [
        item
        for item in node.node.items
        if isinstance(item, SExpr)
        and item.items[0] == "property"
        and item.items[1] == name
    ]
    return str(found)


def property_names(node: SymbolNode) -> List[str]:
    return [
        str(item.items[1].value)
        for item in node.node.items
        if isinstance(item, SExpr)
        and item.items[0] == "property"
        and isinstance(item.items[1], Atom)
    ]


def diff(before: str, after: str) -> Tuple[List[str], List[str]]:
    """The lines a unified diff removes and adds."""
    lines = list(
        difflib.unified_diff(before.splitlines(), after.splitlines(), lineterm="")
    )[2:]
    removed = [line[1:] for line in lines if line.startswith("-")]
    added = [line[1:] for line in lines if line.startswith("+")]
    return removed, added


# Nothing to change


def test_values_already_in_place_leave_every_file_untouched(root: Path) -> None:
    schematic = read_schematic(root)
    before = state(root.parent)

    result = write_corrections(
        [
            group(schematic, "0.5;-0.25;90", "R1"),
            group(schematic, "", "R2"),
            group(schematic, "", "R3"),
            group(schematic, "1;2;180", "R10", "R11"),
        ],
        FIELD,
    )

    assert state(root.parent) == before
    assert (result.groups, result.changed, result.added) == (0, 0, 0)
    assert result.written == []


# Changing and adding fields


def test_a_changed_value_alters_only_that_value_text(root: Path) -> None:
    before = root.read_text("utf-8")
    channel = state(root.parent)["channel.kicad_sch"]

    result = write_corrections([group(read_schematic(root), "1;2;90", "R1")], FIELD)

    removed, added = diff(before, root.read_text("utf-8"))
    assert removed == ['\t\t(property "JLCPCB_CORRECTION" "0.5;-0.25;90"']
    assert added == ['\t\t(property "JLCPCB_CORRECTION" "1;2;90"']
    assert (result.groups, result.changed, result.added) == (1, 1, 0)
    assert result.written == [root]
    assert state(root.parent)["channel.kicad_sch"] == channel
    assert corrections(root, "R1") == ["1;2;90"]


def test_a_missing_field_is_added_hidden_like_the_lcsc_field(root: Path) -> None:
    before = root.read_text("utf-8")

    result = write_corrections([group(read_schematic(root), "1;2;90", "R3")], FIELD)

    [r3] = nodes_of(read_schematic(root), "R3")
    assert property_names(r3)[-2:] == ["LCSC", FIELD]
    lcsc = property_text(r3, "LCSC")
    assert "(hide yes)" in lcsc
    assert property_text(r3, FIELD) == lcsc.replace(
        '"LCSC" "C25804"', f'"{FIELD}" "1;2;90"'
    )
    removed, _ = diff(before, root.read_text("utf-8"))
    assert removed == []
    assert (result.groups, result.changed, result.added) == (1, 0, 1)
    assert corrections(root, "R3") == ["1;2;90"]


def test_a_second_write_of_the_same_values_changes_no_file(root: Path) -> None:
    def groups() -> List[SymbolGroup]:
        schematic = read_schematic(root)
        return [
            group(schematic, "1;2;90", "R1"),
            group(schematic, "1;2;90", "R3"),
            group(schematic, "", "R10", "R11"),
        ]

    first = write_corrections(groups(), FIELD)
    after_first = state(root.parent)
    second = write_corrections(groups(), FIELD)

    assert (first.groups, first.changed, first.added) == (3, 2, 1)
    assert len(first.written) == 2
    assert state(root.parent) == after_first
    assert (second.groups, second.changed, second.added) == (0, 0, 0)
    assert second.written == []


# Groups


def test_a_node_shared_by_two_references_is_written_once(root: Path) -> None:
    channel = root.parent / "channel.kicad_sch"
    before = channel.read_text("utf-8")

    result = write_corrections(
        [group(read_schematic(root), "0;1;0", "R10", "R11")], FIELD
    )

    removed, added = diff(before, channel.read_text("utf-8"))
    assert (len(removed), len(added)) == (1, 1)
    assert (result.groups, result.changed, result.added) == (1, 1, 0)
    assert result.written == [channel]
    assert corrections(root, "R10", "R11") == ["0;1;0", "0;1;0"]


def test_every_unit_node_of_a_reference_gets_the_value(root: Path) -> None:
    schematic = read_schematic(root)
    assert len(nodes_of(schematic, "U1")) == 2

    result = write_corrections([group(schematic, "1;0;90", "U1")], FIELD)

    assert (result.groups, result.changed, result.added) == (1, 2, 0)
    assert corrections(root, "U1") == ["1;0;90", "1;0;90"]


def test_a_conflicting_group_is_not_touched(root: Path) -> None:
    schematic = read_schematic(root)
    conflict = SymbolGroup(
        nodes_of(schematic, "R10", "R11"),
        ["R10", "R11"],
        {"0;1;0": ["R10"], "": ["R11"]},
    )
    before = state(root.parent)

    result = write_corrections([conflict], FIELD)

    assert state(root.parent) == before
    assert (result.groups, result.changed, result.added) == (0, 0, 0)


@pytest.mark.parametrize(
    "values", [{None: ["R1"]}, {None: ["R1"], "1;2;90": ["R1"]}], ids=["none", "mixed"]
)
def test_a_group_without_a_value_keeps_a_hand_set_one(
    root: Path, values: Dict[Optional[str], List[str]]
) -> None:
    # A red or unknown verdict gives no value.
    schematic = read_schematic(root)
    before = state(root.parent)

    write_corrections([SymbolGroup(nodes_of(schematic, "R1"), ["R1"], values)], FIELD)

    assert state(root.parent) == before
    assert corrections(root, "R1") == ["0.5;-0.25;90"]


# A zero correction


def test_a_zero_correction_empties_a_set_value(root: Path) -> None:
    before = root.read_text("utf-8")

    result = write_corrections([group(read_schematic(root), "", "R1")], FIELD)

    _, added = diff(before, root.read_text("utf-8"))
    assert added == ['\t\t(property "JLCPCB_CORRECTION" ""']
    assert (result.groups, result.changed, result.added) == (1, 1, 0)
    assert corrections(root, "R1") == [""]


def test_a_zero_correction_adds_no_field(root: Path) -> None:
    schematic = read_schematic(root)
    before = state(root.parent)

    result = write_corrections(
        [group(schematic, "", "R2"), group(schematic, "", "R3")], FIELD
    )

    assert state(root.parent) == before
    assert (result.groups, result.changed, result.added) == (0, 0, 0)
    [r3] = nodes_of(read_schematic(root), "R3")
    assert FIELD not in property_names(r3)


# The format of an added field


def hide_markers(node: SymbolNode) -> None:
    """Make every field of the node visible, whatever form its ``hide`` takes."""
    for item in node.node.items:
        if isinstance(item, SExpr) and item.items[0] == "property":
            item.items = [i for i in item.items if not _is_hide(i)]
            for effects in item.items:
                if isinstance(effects, SExpr) and effects.items[0] == "effects":
                    effects.items = [i for i in effects.items if not _is_hide(i)]


def _is_hide(item: object) -> bool:
    if isinstance(item, SExpr):
        return item.items[0] == "hide"
    return isinstance(item, Atom) and item.value == "hide"


def test_an_added_field_copies_a_kicad_8_hide_in_effects(tmp_path: Path) -> None:
    root = tmp_path / "halspa.kicad_sch"
    shutil.copy(HALSPA / root.name, root)

    write_corrections([group(read_schematic(root), "0.055;0;180", "D22")], FIELD)

    [d22] = nodes_of(read_schematic(root), "D22")
    lcsc = property_text(d22, "LCSC")
    assert "(hide yes)" in lcsc
    assert property_text(d22, FIELD) == lcsc.replace(
        '"LCSC" "C32677"', f'"{FIELD}" "0.055;0;180"'
    )


def test_an_added_field_copies_a_kicad_7_bare_hide(tmp_path: Path) -> None:
    # KiKit's KiCad 7 sheet, its R3 instance made a root-level one.
    root = tmp_path / "sheet.kicad_sch"
    sheet = (FIXTURES / "kikit_bottom_sheet.kicad_sch").read_text("utf-8")
    root.write_text(
        sheet.replace(
            "/676365b0-5210-41e5-b353-6ca9818a4635"
            "/55a3aecb-b068-4d06-8a14-6f2c5720ab84"
            "/a12e3674-b5af-4a18-96d5-6b5fe6e3dfec",
            "/50b3b4ad-3854-4a06-94ce-10ffa3b4f354",
        ),
        "utf-8",
    )

    write_corrections([group(read_schematic(root), "1;2;90", "R3")], FIELD)

    [r3] = nodes_of(read_schematic(root), "R3")
    assert property_text(r3, FIELD) == (
        f'\n    (property "{FIELD}" "1;2;90" (at 144.78 92.71 90)\n'
        "      (effects (font (size 1.27 1.27)) hide)\n    )"
    )


def test_a_visible_lcsc_field_gives_way_to_a_hidden_one(root: Path) -> None:
    schematic = read_schematic(root)
    [r3] = nodes_of(schematic, "R3")
    lcsc = property_text(r3, "LCSC")
    [*_, lcsc_node] = [
        i for i in r3.node.items if isinstance(i, SExpr) and i.items[1] == "LCSC"
    ]
    lcsc_node.items = [i for i in lcsc_node.items if not _is_hide(i)]

    write_corrections([group(schematic, "1;2;90", "R3")], FIELD)

    [r3] = nodes_of(read_schematic(root), "R3")
    footprint = property_text(r3, "Footprint")
    assert property_text(r3, FIELD) == footprint.replace(
        '"Footprint" "Resistor_SMD:R_0603_1608Metric"', f'"{FIELD}" "1;2;90"'
    )
    assert property_text(r3, "LCSC") == lcsc.replace("\t\t\t(hide yes)\n", "")
    assert property_names(r3)[-1] == FIELD


def test_a_symbol_without_an_lcsc_field_copies_its_first_hidden_field(
    root: Path,
) -> None:
    write_corrections([group(read_schematic(root), "1;2;90", "R4")], FIELD)

    [r4] = nodes_of(read_schematic(root), "R4")
    assert property_text(r4, FIELD) == property_text(r4, "Footprint").replace(
        '"Footprint" "Resistor_SMD:R_0603_1608Metric"', f'"{FIELD}" "1;2;90"'
    )


def test_the_template_fields_are_tried_in_order(root: Path) -> None:
    # R5 carries LCSC (empty) and LCSC_ALT, both hidden.
    write_corrections(
        [group(read_schematic(root), "1;2;90", "R5")], FIELD, ("LCSC_ALT", "LCSC")
    )

    [r5] = nodes_of(read_schematic(root), "R5")
    assert property_text(r5, FIELD) == property_text(r5, "LCSC_ALT").replace(
        '"LCSC_ALT" "C4190"', f'"{FIELD}" "1;2;90"'
    )


def test_a_group_with_a_node_lacking_a_hidden_field_to_copy_is_not_written(
    root: Path,
) -> None:
    schematic = read_schematic(root)
    unit_1, unit_2 = nodes_of(schematic, "U1")
    hide_markers(unit_2)
    for node in (unit_1, unit_2):
        node.correction_property = None  # as if U1 had no correction field
    unwritable = group(schematic, "1;2;90", "U1")
    before = state(root.parent)["project.kicad_sch"]

    result = write_corrections(
        [unwritable, group(schematic, "0;1;0", "R10", "R11")], FIELD
    )

    assert result.no_template == [unwritable]
    assert [property_names(n).count(FIELD) for n in (unit_1, unit_2)] == [1, 1]
    assert state(root.parent)["project.kicad_sch"] == before
    assert result.written == [root.parent / "channel.kicad_sch"]
    assert (result.groups, result.changed, result.added) == (1, 1, 0)
    assert not result.complete


def test_a_field_without_a_value_text_gets_one(root: Path) -> None:
    root.write_text(
        root.read_text("utf-8").replace(
            '(property "JLCPCB_CORRECTION" "0.5;-0.25;90"',
            '(property "JLCPCB_CORRECTION"',
        ),
        "utf-8",
    )

    result = write_corrections([group(read_schematic(root), "1;2;90", "R1")], FIELD)

    assert result.changed == 1
    assert '\t\t(property "JLCPCB_CORRECTION" "1;2;90"\n' in root.read_text("utf-8")


# Quoting


def test_values_and_names_are_quoted_and_escaped_as_kicad_does(root: Path) -> None:
    write_corrections(
        [group(read_schematic(root), 'a"b\\c\nd', "R1", "R3")], 'MY "FIELD"'
    )

    text = root.read_text("utf-8")
    assert '(property "MY \\"FIELD\\"" "a\\"b\\\\c\\nd"' in text
    assert read_schematic(root, correction_field='MY \\"FIELD\\"').instances


# Writing files


def test_files_keep_their_permissions(root: Path) -> None:
    root.chmod(0o640)

    write_corrections([group(read_schematic(root), "1;2;90", "R1")], FIELD)

    assert root.stat().st_mode & 0o777 == 0o640
    assert sorted(p.name for p in root.parent.iterdir()) == [
        "channel.kicad_sch",
        "project.kicad_sch",
    ], "no temporary file is left behind"


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes read-only files")
def test_a_read_only_file_fails_alone(root: Path) -> None:
    channel = root.parent / "channel.kicad_sch"
    channel.chmod(0o444)
    before = state(root.parent)["channel.kicad_sch"]
    schematic = read_schematic(root)

    result = write_corrections(
        [group(schematic, "0;1;0", "R10", "R11"), group(schematic, "1;2;90", "R1")],
        FIELD,
    )

    assert result.failed == [(channel, "Permission denied")]
    assert result.written == [root]
    assert not result.complete
    assert state(root.parent)["channel.kicad_sch"] == before
    assert corrections(root, "R1") == ["1;2;90"]


@pytest.mark.parametrize(
    "broken",
    ['1;2;90")))', '1;2;90" ((((('],
    ids=["closes-the-file-early", "never-closes"],
)
def test_an_edit_that_does_not_parse_back_writes_no_file(
    root: Path, monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    def unescaped(value: str) -> str:
        return value

    # An escaping slip, simulated: the value goes in unescaped.
    monkeypatch.setattr(write, "_escaped", unescaped)
    schematic = read_schematic(root)
    before = state(root.parent)

    with pytest.raises(WriteError) as raised:
        write_corrections(
            [group(schematic, "1;2;90", "R1"), group(schematic, broken, "R10", "R11")],
            FIELD,
        )

    assert str(raised.value).startswith(f"{root.parent / 'channel.kicad_sch'}: ")
    assert str(raised.value).endswith("; no file written")
    assert state(root.parent) == before


def edit_on_disk(path: Path) -> None:
    """A save in an editor between the read and the write."""
    path.write_text(path.read_text("utf-8").replace("R10", "R99"), "utf-8")


def delete_on_disk(path: Path) -> None:
    path.unlink()


@pytest.mark.parametrize("change", [edit_on_disk, delete_on_disk])
def test_a_file_changed_on_disk_since_it_was_read_stops_every_write(
    root: Path, change: Callable[[Path], None]
) -> None:
    channel = root.parent / "channel.kicad_sch"
    schematic = read_schematic(root)
    change(channel)
    before = state(root.parent)

    with pytest.raises(WriteError) as raised:
        write_corrections(
            [group(schematic, "1;2;90", "R1"), group(schematic, "0;1;0", "R10", "R11")],
            FIELD,
        )

    assert str(raised.value) == (
        f"{channel}: changed on disk since being read; no file written, run again"
    )
    assert state(root.parent) == before


def test_a_file_saved_again_unchanged_is_still_written(root: Path) -> None:
    schematic = read_schematic(root)
    root.write_bytes(root.read_bytes())

    result = write_corrections([group(schematic, "1;2;90", "R1")], FIELD)

    assert result.written == [root]
    assert corrections(root, "R1") == ["1;2;90"]


# Lock files and the summary


def test_lock_files_are_kicads_tilde_lck_files(tmp_path: Path) -> None:
    for name in ("~b.kicad_sch.lck", "~a.kicad_pro.lck", "a.lck", "~a.kicad_sch"):
        (tmp_path / name).write_text("", "utf-8")

    assert lock_files(tmp_path) == [
        tmp_path / "~a.kicad_pro.lck",
        tmp_path / "~b.kicad_sch.lck",
    ]
    assert lock_files(tmp_path / "~a.kicad_sch") == []


def test_the_lock_warning_names_every_lock_file(tmp_path: Path) -> None:
    locks = [tmp_path / "~a.kicad_pro.lck", tmp_path / "~a.kicad_sch.lck"]

    warning = lock_warning(locks)

    assert warning == (
        "warning: KiCad has the project open (~a.kicad_pro.lck, ~a.kicad_sch.lck); "
        "writing anyway: reload the schematic in eeschema before saving it there"
    )


def test_result_lines_count_what_was_written_and_list_what_was_not(
    tmp_path: Path,
) -> None:
    result = WriteResult(
        groups=3,
        changed=2,
        added=4,
        written=[tmp_path / "a.kicad_sch"],
        failed=[(tmp_path / "b.kicad_sch", "Permission denied")],
        no_template=[SymbolGroup([], ["U1", "U2"], {"1;2;90": ["U1", "U2"]})],
    )

    assert result_lines(result, FIELD) == [
        "fields written: 2 changed, 4 added, in 3 symbol groups",
        "files written: 1, not written: 1",
        f"not written: {tmp_path / 'b.kicad_sch'}: Permission denied",
        f"not written, no hidden field to copy as {FIELD}: U1, U2",
    ]
    assert result_lines(WriteResult(), FIELD) == [
        "fields written: 0 changed, 0 added, in 0 symbol groups",
        "files written: 0",
    ]
