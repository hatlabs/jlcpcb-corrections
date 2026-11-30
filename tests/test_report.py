"""Tests for the report: TSV rows, the stderr summary and fetch progress."""

from dataclasses import replace
import io
from pathlib import Path
from typing import Dict, List, Optional

import pytest

from jlcpcb_corrections._vendor.jlcfootprint.cache import Cache
from jlcpcb_corrections._vendor.jlcfootprint.resolver import Verdict
from jlcpcb_corrections.project import Part, Project, read_project
from jlcpcb_corrections.report import (
    ProgressDisplay,
    Row,
    conflict_lines,
    duplicate_references,
    format_progress,
    format_tsv,
    natural_key,
    project_lines,
    report_rows,
    summary_lines,
)
from jlcpcb_corrections.resolve import (
    FetchProgress,
    PartResolution,
    Resolution,
    group_by_symbol,
    resolve_project,
)

from .recorded_easyeda import HALSPA, READER, RecordedEasyEda, fetcher

FIELD = "JLCPCB_CORRECTION"
D8_NOTE = (
    "JLC's pin-1 marker will sit on the other terminal; numbering difference, "
    "not a rotation error; do not renumber the footprint"
)


@pytest.fixture(scope="module")
def halspa() -> Project:
    return read_project(HALSPA / "halspa.kicad_pcb", HALSPA / "halspa.kicad_sch")


@pytest.fixture(scope="module")
def recorded_cache(halspa: Project, tmp_path_factory: pytest.TempPathFactory) -> Cache:
    cache = Cache(str(tmp_path_factory.mktemp("cache") / "jlcfootprint-cache.db"))
    fetcher(RecordedEasyEda())(cache, [p.lcsc for p in halspa.parts])
    return cache


@pytest.fixture(scope="module")
def resolved(halspa: Project, recorded_cache: Cache) -> Resolution:
    return resolve_project(halspa, recorded_cache, offline=True)


@pytest.fixture(scope="module")
def reader() -> Project:
    return read_project(READER / "project.kicad_pcb", READER / "project.kicad_sch")


def the_part(project: Project, reference: str) -> Part:
    [part] = [p for p in project.parts if p.reference == reference]
    return part


def row_of(rows: List[Row], reference: str) -> Row:
    [row] = [r for r in rows if r.reference == reference]
    return row


# Rows


def test_references_sort_in_natural_order() -> None:
    references = [
        "R10",
        "C1",
        "R2",
        "U1",
        "R1",
        "D22",
        "D7",
        "J108",
        "J11",
        "SW1",
        "S2",
    ]

    assert sorted(references, key=natural_key) == [
        "C1",
        "D7",
        "D22",
        "J11",
        "J108",
        "R1",
        "R2",
        "R10",
        "S2",
        "SW1",
        "U1",
    ]


def test_fixture_rows_carry_the_values_a_write_would_leave(
    resolved: Resolution,
) -> None:
    rows = report_rows(resolved)

    assert [r[:5] for r in rows] == [
        ("D7", "", "green", "fits", ""),
        ("D8", "", "yellow", "fits", D8_NOTE),
        ("D22", "0.055;0;180", "green", "fits_larger_pads", ""),
        ("D23", "0.055;0;180", "green", "fits_larger_pads", ""),
        ("J108", "1.27;24.13;270", "green", "fits", ""),
        ("J115", "1.27;11.43;270", "green", "fits", ""),
        ("J119", "1.27;11.43;270", "green", "fits", ""),
        ("R15", "", "green", "fits", ""),
        ("U41", "0;0;270", "green", "fits", ""),
    ]
    assert row_of(rows, "J115").current == "1.27;-11.43;270"


def test_a_red_part_keeps_its_current_value(
    halspa: Project, recorded_cache: Cache
) -> None:
    # A 0603 resistor's two pads under JLC's 40-pin IDC header, with a hand-set value.
    misfit = replace(the_part(halspa, "R15"), lcsc="C9138", correction="1;2;90")

    [row] = report_rows(
        resolve_project(replace(halspa, parts=[misfit]), recorded_cache, offline=True)
    )

    assert (row.reference, row.correction, row.status, row.fit) == (
        "R15",
        "1;2;90",
        "red",
        "count",
    )
    assert row.notes.startswith("kept: red; JLC pads 3, 4, ")
    assert row.notes.endswith("; does not fit: 2 vs 40 pads")


def with_values(
    project: Project,
    values: Dict[str, Optional[str]],
    verdict: Optional[Verdict] = None,
) -> Resolution:
    parts = [
        PartResolution(
            part, None, replace(verdict or Verdict()), values[part.reference]
        )
        for part in project.parts
        if part.reference in values
    ]
    return Resolution(parts, group_by_symbol(parts, project.schematic), None)


def test_a_conflict_keeps_current_values_and_names_the_other_reference(
    reader: Project,
) -> None:
    # R10 and R11 share one symbol node, which holds 1;2;180 now.
    resolution = with_values(
        reader, {"R10": "0;0;90", "R11": ""}, Verdict(status="green", fit="fits")
    )

    assert [r[:5] for r in report_rows(resolution)] == [
        ("R10", "1;2;180", "conflict", "fits", "kept: conflict with R11"),
        ("R11", "1;2;180", "conflict", "fits", "kept: conflict with R10"),
    ]


def test_a_conflict_with_a_reference_without_a_value_is_named(
    reader: Project,
) -> None:
    resolution = with_values(reader, {"R10": "0;0;90", "R11": None})

    assert row_of(report_rows(resolution), "R10").notes == "kept: conflict with R11"


def test_unknown_parts_keep_their_current_values(
    halspa: Project, tmp_path: Path
) -> None:
    empty = Cache(str(tmp_path / "jlcfootprint-cache.db"))

    rows = report_rows(resolve_project(halspa, empty, offline=True))

    assert {r.status for r in rows} == {"unknown"}
    assert all(r.correction == r.current for r in rows)
    assert row_of(rows, "J115").correction == "1.27;-11.43;270"
    assert row_of(rows, "U41").notes == (
        "kept: unknown; EasyEDA data not in the cache: lookup"
    )


def test_notes_with_tabs_and_newlines_stay_on_one_line(reader: Project) -> None:
    verdict = Verdict(status="green", notes=["line one\nline two", "a\ttab\r\nend"])

    [row] = report_rows(with_values(reader, {"R1": ""}, verdict))

    assert row.notes == "line one line two; a tab end"


# TSV


def test_tsv_has_a_header_and_one_line_per_row() -> None:
    rows = [
        Row("R1", "1;2;90", "green", "fits", "", ""),
        Row("R2", "", "red", "count", "kept: red", "0;0;90"),
    ]

    assert format_tsv(rows, FIELD) == (
        "Reference\tJLCPCB_CORRECTION\tStatus\tFit\tNotes\n"
        "R1\t1;2;90\tgreen\tfits\t\n"
        "R2\t\tred\tcount\tkept: red\n"
    )


def test_tsv_header_names_the_correction_field() -> None:
    assert format_tsv([], "MY_CORRECTION") == (
        "Reference\tMY_CORRECTION\tStatus\tFit\tNotes\n"
    )


def test_tsv_cells_never_break_a_line_or_a_column() -> None:
    rows = [Row("R1", "", "green", "fits", "a\tb\nc", "")]

    [_, line] = format_tsv(rows, FIELD).splitlines()

    assert line.split("\t") == ["R1", "", "green", "fits", "a b c"]


# Summary on stderr


def test_summary_counts_statuses_and_changed_values(resolved: Resolution) -> None:
    assert summary_lines(report_rows(resolved)) == [
        "parts checked: 9 (green 8, yellow 1, red 0, unknown 0, conflict 0)",
        "values a write would change: 4 of 9",
    ]


def test_conflicts_are_listed_with_each_value(reader: Project) -> None:
    resolution = with_values(reader, {"R10": "0;0;90", "R11": "", "R1": "1;1;0"})

    assert conflict_lines(resolution) == [
        "conflict, fields kept: 0;0;90 for R10; empty for R11",
    ]


def test_a_missing_value_in_a_conflict_reads_as_no_value(reader: Project) -> None:
    resolution = with_values(reader, {"R10": None, "R11": "1;2;180"})

    assert conflict_lines(resolution) == [
        "conflict, fields kept: no value for R10; 1;2;180 for R11",
    ]


def test_without_conflicts_nothing_is_listed(resolved: Resolution) -> None:
    assert conflict_lines(resolved) == []


def test_project_lines_report_what_is_not_checked(reader: Project) -> None:
    assert project_lines(reader) == [
        "not checked: unit other than 1 (1), power or flag symbol (4), "
        "JLCPCB_IGNORE is set (1), excluded from BOM (1), excluded from board (1), "
        "do not populate (1), footprint excluded from position files (1)",
        "placed parts without an LCSC number (2): R4, R5",
        "schematic references without a footprint (1): R14",
        "footprints without a schematic reference (1): R99",
    ]


def test_a_project_with_nothing_left_out_reports_nothing(halspa: Project) -> None:
    assert project_lines(halspa) == []


def test_duplicate_placed_references_are_found(reader: Project) -> None:
    r1, r3 = the_part(reader, "R1"), the_part(reader, "R3")
    twice = replace(reader, parts=reader.parts + [r3, r1])
    # A reference checked once and also listed without an LCSC number.
    mixed = replace(reader, without_lcsc=reader.without_lcsc + ["R12"])

    assert duplicate_references(reader) == []
    assert duplicate_references(twice) == ["R1", "R3"]
    assert duplicate_references(mixed) == ["R12"]


# Fetch progress


def progress(
    lookups: int, footprints: int, symbols: int, requests: int
) -> FetchProgress:
    return FetchProgress(lookups, footprints, symbols, requests, 2.0 * requests + 0.4)


def test_progress_line_shows_the_queue_and_the_estimate() -> None:
    assert format_progress(FetchProgress(12, 40, 38, 25, 95.4)) == (
        "EasyEDA: 12 parts to look up, 40 footprints and 38 symbols to fetch; "
        "25 requests so far, about 95 s left"
    )
    assert format_progress(FetchProgress(0, 0, 0, 156, 0.0)) == (
        "EasyEDA: done, 156 requests"
    )


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_progress_on_a_terminal_updates_one_line_in_place() -> None:
    stream = io.StringIO()
    display = ProgressDisplay(stream, tty=True)

    display.update(progress(3, 0, 0, 0))
    display.update(progress(0, 2, 2, 1))
    display.update(progress(0, 0, 0, 5))
    display.finish()

    assert stream.getvalue() == (
        f"\r{format_progress(progress(3, 0, 0, 0))}\x1b[K"
        f"\r{format_progress(progress(0, 2, 2, 1))}\x1b[K"
        f"\r{format_progress(progress(0, 0, 0, 5))}\x1b[K"
        "\n"
    )


def test_progress_elsewhere_prints_sparse_lines_and_the_last_state() -> None:
    stream = io.StringIO()
    clock = FakeClock()
    display = ProgressDisplay(stream, tty=False, clock=clock, interval=10.0)

    display.update(progress(3, 0, 0, 0))  # printed: the first
    clock.now = 4.0
    display.update(progress(0, 2, 2, 1))  # within the interval: held
    clock.now = 10.0
    display.update(progress(0, 1, 2, 2))  # the interval has passed: printed
    clock.now = 12.0
    display.update(progress(0, 0, 0, 5))  # held, then printed by finish
    display.finish()

    assert stream.getvalue().splitlines() == [
        format_progress(progress(3, 0, 0, 0)),
        format_progress(progress(0, 1, 2, 2)),
        format_progress(progress(0, 0, 0, 5)),
    ]


def test_progress_elsewhere_does_not_repeat_a_printed_last_state() -> None:
    stream = io.StringIO()
    display = ProgressDisplay(stream, tty=False, clock=FakeClock(), interval=10.0)

    display.update(progress(1, 0, 0, 0))
    display.finish()

    assert stream.getvalue() == format_progress(progress(1, 0, 0, 0)) + "\n"


@pytest.mark.parametrize("tty", [True, False])
def test_progress_with_nothing_to_fetch_prints_nothing(tty: bool) -> None:
    stream = io.StringIO()
    display = ProgressDisplay(stream, tty=tty)

    display.update(progress(0, 0, 0, 0))
    display.finish()

    assert stream.getvalue() == ""
