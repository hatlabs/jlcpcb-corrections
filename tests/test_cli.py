"""Tests for the command-line entry point."""

import csv
from functools import partial
from importlib.metadata import version
import logging
import os
from pathlib import Path
import shutil
import subprocess
import sysconfig
from typing import List, NamedTuple, NoReturn, Sequence, Set, Tuple

from click.testing import CliRunner
import pytest

from jlcpcb_corrections import __version__, cli
from jlcpcb_corrections._vendor.jlcfootprint.cache import Cache
from jlcpcb_corrections.cli import main
from jlcpcb_corrections.project import Project, read_project
from jlcpcb_corrections.resolve import fetch_missing
from jlcpcb_corrections.svg import image_name
from jlcpcb_corrections.write import WriteError

from .helpers import OLD_NS, state
from .recorded_easyeda import (
    FINAL_HTTP_ERROR,
    HALSPA,
    READER,
    RecordedEasyEda,
    fetcher,
    unreachable_client,
)

PROG = "jlcpcb-corrections"
BOARD = HALSPA / "halspa.kicad_pcb"
SCHEMATIC = HALSPA / "halspa.kicad_sch"
HEADER = "Reference\tJLCPCB_CORRECTION\tStatus\tFit\tNotes"
# The fixture's rows once EasyEDA's data is cached: reference, correction, status.
RESOLVED = [
    ("D7", "", "green"),
    ("D8", "", "yellow"),
    ("D22", "0.055;0;180", "green"),
    ("D23", "0.055;0;180", "green"),
    ("J108", "1.27;24.13;270", "green"),
    ("J115", "1.27;11.43;270", "green"),
    ("J119", "1.27;11.43;270", "green"),
    ("R15", "", "green"),
    ("U41", "0;0;270", "green"),
]
SUMMARY = "parts checked: 9 (green 8, yellow 1, red 0, unknown 0, conflict 0)"
# What --write does to the fixture: J115 and J119 change, D22 and D23 get a field.
WRITTEN = [
    "fields written: 2 changed, 2 added, in 4 symbol groups",
    "files written: 1",
]
NOTHING_WRITTEN = [
    "fields written: 0 changed, 0 added, in 0 symbol groups",
    "files written: 0",
]
# The fixture's (footprint, LCSC) pairs: those needing a look (D8 is yellow, the
# others change value), then the rest.
LOOK = [
    ("LED_SMD:LED_0603_1608Metric", "C2286"),
    ("Package_TO_SOT_SMD:SOT-23", "C32677"),
    ("HL_Connector_Pad_2.54mm:Pad_2x10_P2.54_1.7x1.7_4Rect_16Oct", "C7430406"),
]
REST = [
    ("LED_SMD:LED_0603_1608Metric", "C84267"),
    ("Connector_IDC:IDC-Header_2x20_P2.54mm_Vertical", "C9138"),
    ("Resistor_SMD:R_0603_1608Metric", "C25804"),
    ("Package_SO:SOIC-8_3.9x4.9mm_P1.27mm", "C2922538"),
]


class Run(NamedTuple):
    code: object
    stdout: str
    stderr: str

    def rows(self) -> List[List[str]]:
        lines = self.stdout.splitlines()
        assert lines[0].split("\t")[0] == "Reference"
        return [line.split("\t") for line in lines[1:]]


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Keep the user's cache and EasyEDA out of every test."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))
    monkeypatch.setattr(
        cli, "fetch_missing", partial(fetch_missing, client=unreachable_client())
    )


def run(capsys: pytest.CaptureFixture[str], *args: object) -> Run:
    with pytest.raises(SystemExit) as exited:
        main.main([str(a) for a in args], prog_name=PROG)
    stdout, stderr = capsys.readouterr()
    return Run(exited.value.code, stdout, stderr)


def columns(rows: Sequence[Sequence[str]], count: int = 3) -> List[Tuple[str, ...]]:
    return [tuple(row[:count]) for row in rows]


def use_network(monkeypatch: pytest.MonkeyPatch, network: RecordedEasyEda) -> None:
    monkeypatch.setattr(cli, "fetch_missing", fetcher(network))


def copy_fixture(tmp_path: Path, old: str = "", new: str = "") -> Path:
    """Copy the resolve fixture into ``tmp_path``; ``old`` becomes ``new`` in the board.

    The copies get an old mtime, so any rewrite shows.
    """
    tmp_path.mkdir(parents=True, exist_ok=True)
    board = tmp_path / BOARD.name
    board.write_text(BOARD.read_text("utf-8").replace(old, new), "utf-8")
    shutil.copy(SCHEMATIC, tmp_path / SCHEMATIC.name)
    for path in (board, tmp_path / SCHEMATIC.name):
        os.utime(path, ns=(OLD_NS, OLD_NS))
    return board


# Basics


def test_version_prints_package_version():
    result = CliRunner().invoke(main, ["--version"])

    assert result.exit_code == 0
    assert result.output == f"{PROG}, version {__version__}\n"


def test_distribution_version_matches_package():
    assert version(PROG) == __version__


def test_help_describes_the_tool():
    result = CliRunner().invoke(main, ["--help"])

    assert result.exit_code == 0
    assert "Usage:" in result.output
    assert "JLCPCB_CORRECTION" in result.output
    for option in (
        "--schematic",
        "--field",
        "--corrections",
        "--cache",
        "--offline",
        "--refresh",
        "--write",
        "--images",
        "--images-all",
    ):
        assert option in result.output
    assert "--version" in result.output


def test_unknown_option_is_a_usage_error():
    result = CliRunner().invoke(main, ["--no-such-option"])

    assert result.exit_code == 2
    assert "No such option" in result.output


def test_a_missing_board_argument_is_a_usage_error():
    result = CliRunner().invoke(main, [])

    assert result.exit_code == 2
    assert "Missing argument" in result.output


# Happy paths


def test_a_run_prints_one_row_per_checked_part_in_natural_order(
    capsys: pytest.CaptureFixture[str], recorded_cache_file: Path
) -> None:
    result = run(capsys, BOARD, "--cache", recorded_cache_file)

    assert result.code == 0
    assert result.stdout.splitlines()[0] == HEADER
    assert columns(result.rows()) == RESOLVED
    assert all(len(row) == 5 for row in result.rows())
    assert SUMMARY in result.stderr.splitlines()
    assert "EasyEDA" not in result.stderr, "nothing to fetch, no progress"


def test_a_run_fetches_what_the_cache_lacks_and_shows_progress(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    network = RecordedEasyEda()
    use_network(monkeypatch, network)

    result = run(capsys, BOARD, "--cache", tmp_path / "cache.db")

    assert result.code == 0
    assert columns(result.rows()) == RESOLVED
    progress = [line for line in result.stderr.splitlines() if "EasyEDA" in line]
    assert progress[0].startswith("EasyEDA: 7 parts to look up, ")
    assert progress[-1] == f"EasyEDA: done, {len(network.requests)} requests"


def test_refresh_empties_the_cache_and_fetches_every_part_again(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    recorded_cache_file: Path,
    tmp_path: Path,
) -> None:
    cache = tmp_path / "cache.db"
    shutil.copy(recorded_cache_file, cache)
    Cache(str(cache)).store_lookup_miss("C99999999")  # another project's part
    network = RecordedEasyEda()
    use_network(monkeypatch, network)
    codes = sorted({part.lcsc for part in read_project(BOARD, SCHEMATIC).parts})

    cached = run(capsys, BOARD, "--cache", cache)
    asked_before = list(network.requests)
    result = run(capsys, BOARD, "--cache", cache, "--refresh")

    assert (cached.code, result.code) == (0, 0)
    assert asked_before == []
    [lookup, *documents] = network.requests
    assert sorted(lookup.split()[1:]) == codes
    assert len(documents) == 2 * len(codes), "a footprint and a symbol each"
    assert columns(result.rows()) == RESOLVED
    assert Cache(str(cache)).status("C99999999") is None


def test_refresh_with_offline_is_a_usage_error(tmp_path: Path) -> None:
    cache = tmp_path / "cache.db"
    Cache(str(cache)).store_lookup_miss("C99999999")

    result = CliRunner().invoke(
        main, [str(BOARD), "--cache", str(cache), "--refresh", "--offline"]
    )

    assert result.exit_code == 2
    assert "--refresh cannot be used with --offline" in result.output
    assert Cache(str(cache)).status("C99999999") == "none", "the cache is kept"


def test_a_backoff_shows_its_wait_in_the_progress(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    # The first request, the batch lookup, gets HTTP 429: the client's first
    # backoff step is 60 s.
    use_network(monkeypatch, RecordedEasyEda(refusals=1))

    result = run(capsys, BOARD, "--cache", tmp_path / "cache.db")

    assert result.code == 0
    assert columns(result.rows()) == RESOLVED
    progress = [line for line in result.stderr.splitlines() if "EasyEDA" in line]
    assert progress[1] == "EasyEDA request failed; waiting 60 s before retrying"


def test_a_red_part_keeps_its_current_value(
    capsys: pytest.CaptureFixture[str], recorded_cache_file: Path, tmp_path: Path
) -> None:
    # R15, a 0603 resistor, given the LCSC number of a 40-pin IDC header.
    shutil.copy(BOARD, tmp_path / BOARD.name)
    schematic = tmp_path / SCHEMATIC.name
    schematic.write_text(
        SCHEMATIC.read_text("utf-8").replace('"C25804"', '"C9138"'), "utf-8"
    )

    result = run(capsys, tmp_path / BOARD.name, "--cache", recorded_cache_file)

    assert result.code == 0
    [r15] = [row for row in result.rows() if row[0] == "R15"]
    assert r15[:4] == ["R15", "", "red", "count"]
    assert r15[4].startswith("kept: red; ")
    assert "red 1" in result.stderr


def test_offline_with_an_empty_cache_keeps_every_value_and_asks_nothing(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def refuse(*args: object, **kwargs: object) -> NoReturn:
        pytest.fail("offline runs do not fetch")

    monkeypatch.setattr(cli, "fetch_missing", refuse)

    result = run(capsys, BOARD, "--cache", tmp_path / "empty.db", "--offline")

    assert result.code == 0
    rows = result.rows()
    assert {row[2] for row in rows} == {"unknown"}
    assert columns(rows, 2) == [
        ("D7", ""),
        ("D8", ""),
        ("D22", ""),
        ("D23", ""),
        ("J108", "1.27;24.13;270"),
        ("J115", "1.27;-11.43;270"),
        ("J119", "1.27;-11.43;270"),
        ("R15", ""),
        ("U41", "0;0;270"),
    ]
    assert all(row[4].startswith("kept: unknown; ") for row in rows)
    assert "parts checked: 9 (green 0, yellow 0, red 0, unknown 9, conflict 0)" in (
        result.stderr.splitlines()
    )


def test_the_schematic_option_names_the_root_schematic(
    capsys: pytest.CaptureFixture[str], recorded_cache_file: Path, tmp_path: Path
) -> None:
    other = tmp_path / "other-name.kicad_sch"
    shutil.copy(SCHEMATIC, other)

    result = run(
        capsys, BOARD, "--schematic", other, "--cache", recorded_cache_file, "--offline"
    )

    assert result.code == 0
    assert columns(result.rows()) == RESOLVED


def test_field_options_are_tried_in_order(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    board = READER / "project.kicad_pcb"
    cache = tmp_path / "empty.db"

    default = run(capsys, board, "--cache", cache, "--offline")
    both = run(
        capsys,
        board,
        "--cache",
        cache,
        "--offline",
        "--field",
        "LCSC",
        "--field",
        "LCSC_ALT",
    )

    assert "R5" not in [row[0] for row in default.rows()]
    assert "placed parts without an LCSC number (2): R4, R5" in default.stderr
    assert "R5" in [row[0] for row in both.rows()]
    assert "placed parts without an LCSC number (1): R4" in both.stderr


@pytest.mark.parametrize(
    ("options", "fields"),
    [
        (["--field", "LCSC,LCSC_ALT"], ("LCSC", "LCSC_ALT")),
        (["--field", " LCSC , ,LCSC_ALT "], ("LCSC", "LCSC_ALT")),
        (["--field", "LCSC_ALT", "--field", "LCSC,"], ("LCSC_ALT", "LCSC")),
    ],
    ids=["kikit-list", "spaces-and-empty-names", "list-and-repeat"],
)
def test_field_takes_kikits_comma_separated_list(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    options: List[str],
    fields: Tuple[str, ...],
) -> None:
    board = READER / "project.kicad_pcb"
    asked: List[Tuple[str, ...]] = []

    def recording(
        board: Path, schematic: Path, lcsc_fields: Sequence[str], correction_field: str
    ) -> Project:
        asked.append(tuple(lcsc_fields))
        return read_project(board, schematic, lcsc_fields, correction_field)

    monkeypatch.setattr(cli, "read_project", recording)

    result = run(capsys, board, "--cache", tmp_path / "empty.db", "--offline", *options)

    assert result.code == 0
    assert asked == [fields], "the first non-empty field wins, so order matters"
    assert {"R1", "R5"} <= {row[0] for row in result.rows()}
    assert "placed parts without an LCSC number (1): R4" in result.stderr


def test_a_comma_in_corrections_is_a_usage_error() -> None:
    result = CliRunner().invoke(
        main, [str(BOARD), "--corrections", "JLCPCB_CORRECTION,ROT"]
    )

    assert result.exit_code == 2
    assert (
        "Invalid value for '--corrections': one field name, not a comma-separated "
        "list: 'JLCPCB_CORRECTION,ROT'"
    ) in result.output


def test_the_corrections_option_names_the_field_read_and_reported(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    result = run(
        capsys,
        BOARD,
        "--cache",
        tmp_path / "empty.db",
        "--offline",
        "--corrections",
        "MY_CORRECTION",
    )

    assert result.code == 0
    assert result.stdout.splitlines()[0] == (
        "Reference\tMY_CORRECTION\tStatus\tFit\tNotes"
    )
    [j115] = [row for row in result.rows() if row[0] == "J115"]
    assert j115[1] == "", "the fixture has no MY_CORRECTION field"


# Writing


def test_write_sets_the_printed_values_and_prints_the_same_report(
    capsys: pytest.CaptureFixture[str], recorded_cache_file: Path, tmp_path: Path
) -> None:
    board = copy_fixture(tmp_path)
    report = run(capsys, board, "--cache", recorded_cache_file)

    result = run(capsys, board, "--cache", recorded_cache_file, "--write")

    assert result.code == 0
    assert result.stdout == report.stdout
    stderr = result.stderr.splitlines()
    assert stderr[-2:] == WRITTEN
    assert not any(line.startswith("warning:") for line in stderr)
    project = read_project(board, tmp_path / SCHEMATIC.name)
    assert sorted((p.reference, p.correction) for p in project.parts) == sorted(
        (reference, value) for reference, value, _ in RESOLVED
    )


def test_a_second_write_changes_nothing(
    capsys: pytest.CaptureFixture[str], recorded_cache_file: Path, tmp_path: Path
) -> None:
    board = copy_fixture(tmp_path)
    run(capsys, board, "--cache", recorded_cache_file, "--write")
    after_first = state(tmp_path)

    result = run(capsys, board, "--cache", recorded_cache_file, "--write")

    assert result.code == 0
    assert state(tmp_path) == after_first
    stderr = result.stderr.splitlines()
    assert "values a write would change: 0 of 9" in stderr
    assert stderr[-2:] == NOTHING_WRITTEN


def test_write_offline_with_an_empty_cache_writes_nothing(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    board = copy_fixture(tmp_path / "project")
    before = state(tmp_path / "project")

    result = run(
        capsys, board, "--cache", tmp_path / "empty.db", "--offline", "--write"
    )

    assert result.code == 0
    assert state(tmp_path / "project") == before
    assert result.stderr.splitlines()[-2:] == NOTHING_WRITTEN


def test_write_warns_once_about_kicad_lock_files_and_writes_anyway(
    capsys: pytest.CaptureFixture[str], recorded_cache_file: Path, tmp_path: Path
) -> None:
    board = copy_fixture(tmp_path)
    for name in ("~halspa.kicad_sch.lck", "~halspa.kicad_pro.lck"):
        (tmp_path / name).write_text("{}", "utf-8")

    report = run(capsys, board, "--cache", recorded_cache_file)
    result = run(capsys, board, "--cache", recorded_cache_file, "--write")

    assert "warning:" not in report.stderr
    assert result.code == 0
    warnings = [line for line in result.stderr.splitlines() if "warning" in line]
    assert warnings == [
        "warning: KiCad has the project open (~halspa.kicad_pro.lck, "
        "~halspa.kicad_sch.lck); writing anyway: reload the schematic in eeschema "
        "before saving it there"
    ]
    assert result.stderr.splitlines()[-2:] == WRITTEN


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes read-only files")
def test_a_schematic_that_cannot_be_written_exits_1_after_the_report(
    capsys: pytest.CaptureFixture[str], recorded_cache_file: Path, tmp_path: Path
) -> None:
    board = copy_fixture(tmp_path / "project")
    schematic = tmp_path / "project" / SCHEMATIC.name
    schematic.chmod(0o444)
    before = state(tmp_path / "project")

    result = run(capsys, board, "--cache", recorded_cache_file, "--write")

    assert result.code == 1
    assert columns(result.rows()) == RESOLVED
    assert state(tmp_path / "project") == before
    assert result.stderr.splitlines()[-4:] == [
        "fields written: 2 changed, 2 added, in 4 symbol groups",
        "files written: 0, not written: 1",
        f"not written: {schematic.resolve()}: Permission denied",
        "Error: not every field was written",
    ]


def test_an_edit_that_does_not_parse_back_exits_1_with_one_line(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    recorded_cache_file: Path,
    tmp_path: Path,
) -> None:
    def broken(*args: object, **kwargs: object) -> NoReturn:
        raise WriteError("x.kicad_sch: the edited file does not parse; no file written")

    monkeypatch.setattr(cli, "write_corrections", broken)
    board = copy_fixture(tmp_path)

    result = run(capsys, board, "--cache", recorded_cache_file, "--write")

    assert result.code == 1
    assert result.stderr.splitlines()[-1] == (
        "Error: x.kicad_sch: the edited file does not parse; no file written"
    )


# Images


def image_files(pairs: Sequence[Tuple[str, str]]) -> Set[str]:
    return {image_name(footprint, lcsc) for footprint, lcsc in pairs} | {"index.html"}


def test_images_draw_the_pairs_needing_a_look_and_leave_stdout_alone(
    capsys: pytest.CaptureFixture[str], recorded_cache_file: Path, tmp_path: Path
) -> None:
    images = tmp_path / "new" / "images"
    report = run(capsys, BOARD, "--cache", recorded_cache_file, "--offline")

    result = run(
        capsys, BOARD, "--cache", recorded_cache_file, "--offline", "--images", images
    )

    assert result.code == 0
    assert result.stdout == report.stdout
    assert {p.name for p in images.iterdir()} == image_files(LOOK)
    assert result.stderr.splitlines()[-1] == (
        f"images written: 3, see {images / 'index.html'}"
    )


def test_images_all_draws_every_pair(
    capsys: pytest.CaptureFixture[str], recorded_cache_file: Path, tmp_path: Path
) -> None:
    images = tmp_path / "images"

    result = run(
        capsys,
        BOARD,
        "--cache",
        recorded_cache_file,
        "--offline",
        "--images",
        images,
        "--images-all",
    )

    assert result.code == 0
    assert {p.name for p in images.iterdir()} == image_files(LOOK + REST)


def test_images_with_write_draw_the_values_before_the_write(
    capsys: pytest.CaptureFixture[str], recorded_cache_file: Path, tmp_path: Path
) -> None:
    board = copy_fixture(tmp_path / "project")
    images = tmp_path / "images"
    report = run(capsys, board, "--cache", recorded_cache_file)

    result = run(
        capsys, board, "--cache", recorded_cache_file, "--write", "--images", images
    )

    assert result.code == 0
    assert result.stdout == report.stdout
    assert {p.name for p in images.iterdir()} == image_files(LOOK)
    assert result.stderr.splitlines()[-2:] == WRITTEN


def test_images_all_without_images_is_a_usage_error() -> None:
    result = CliRunner().invoke(main, [str(BOARD), "--images-all"])

    assert result.exit_code == 2
    assert "--images-all needs --images" in result.output


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes read-only directories")
def test_an_unwritable_images_directory_exits_1_with_one_line_after_the_report(
    capsys: pytest.CaptureFixture[str], recorded_cache_file: Path, tmp_path: Path
) -> None:
    images = tmp_path / "images"
    images.mkdir()
    images.chmod(0o555)
    try:
        result = run(
            capsys,
            BOARD,
            "--cache",
            recorded_cache_file,
            "--offline",
            "--images",
            images,
        )
    finally:
        images.chmod(0o755)

    assert result.code == 1
    assert columns(result.rows()) == RESOLVED
    assert list(images.iterdir()) == []
    assert [line for line in result.stderr.splitlines() if "images" in line] == [
        f"Error: cannot write images to {images}: Permission denied"
    ]
    assert result.stderr.splitlines()[-1].startswith("Error: ")


def test_an_images_path_that_is_a_file_exits_1_with_one_line(
    capsys: pytest.CaptureFixture[str], recorded_cache_file: Path, tmp_path: Path
) -> None:
    images = tmp_path / "images"
    images.write_text("not a directory", "utf-8")

    result = run(
        capsys, BOARD, "--cache", recorded_cache_file, "--offline", "--images", images
    )

    assert result.code == 1
    assert columns(result.rows()) == RESOLVED
    assert result.stderr.splitlines()[-1] == (
        f"Error: cannot write images to {images}: File exists"
    )


# Error paths


def test_a_missing_board_exits_1_with_one_line(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    board = tmp_path / "absent.kicad_pcb"

    result = run(capsys, board, "--schematic", SCHEMATIC)

    assert result.code == 1
    assert result.stdout == ""
    assert result.stderr == f"Error: {board}: No such file or directory\n"


def test_a_missing_schematic_exits_1_with_one_line(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    board = tmp_path / BOARD.name
    shutil.copy(BOARD, board)

    result = run(capsys, board)

    assert result.code == 1
    assert result.stdout == ""
    [line] = result.stderr.splitlines()
    assert line.startswith("Error: ")
    assert line.endswith("halspa.kicad_sch: No such file or directory")


def test_an_unparseable_board_exits_1_with_one_line_naming_it(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    board = tmp_path / "broken.kicad_pcb"
    board.write_text("not a board", "utf-8")

    result = run(capsys, board, "--schematic", SCHEMATIC)

    assert result.code == 1
    [line] = result.stderr.splitlines()
    assert line.startswith(f"Error: {board}: ")


def test_an_unusable_cache_exits_1_with_one_line(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    result = run(capsys, BOARD, "--cache", tmp_path, "--offline")

    assert result.code == 1
    assert result.stdout == ""
    [line] = result.stderr.splitlines()
    assert line.startswith(f"Error: cannot open the cache {tmp_path}: ")


def test_duplicate_placed_references_exit_1_before_fetching(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    # D23's footprint renamed D22: D22 is placed twice.
    board = copy_fixture(tmp_path, '"Reference" "D23"', '"Reference" "D22"')

    result = run(capsys, board, "--cache", tmp_path / "cache.db")

    assert result.code == 1
    assert result.stdout == ""
    assert result.stderr.splitlines()[-1] == (
        "Error: references placed more than once: D22"
    )
    assert "schematic references without a footprint (1): D23" in result.stderr


def test_a_stopped_fetch_exits_1_after_printing_the_rows(
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    use_network(monkeypatch, RecordedEasyEda(failing=["*"]))

    result = run(capsys, BOARD, "--cache", tmp_path / "cache.db")

    assert result.code == 1
    assert [row[0] for row in result.rows()] == [r[0] for r in RESOLVED]
    assert {row[2] for row in result.rows()} == {"unknown"}
    stderr = result.stderr.splitlines()
    assert stderr[-1].startswith("Error: EasyEDA fetching stopped after 3 failed ")
    assert "parts checked: 9 (green 0, yellow 0, red 0, unknown 9, conflict 0)" in (
        stderr
    )
    # The vendored worker's own stop warning is written for the KiCad plugin
    # ("wait until the plugin is reopened"); the CLI's error line replaces it.
    assert [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING] == []


def failed_requests(count: int) -> str:
    return (
        f"Error: EasyEDA requests failed: {count} (last: HTTP {FINAL_HTTP_ERROR}); "
        "their parts are unknown until the next run"
    )


def test_a_failed_lookup_exits_1_after_printing_the_rows(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    use_network(monkeypatch, RecordedEasyEda(failing_lookup=FINAL_HTTP_ERROR))

    result = run(capsys, BOARD, "--cache", tmp_path / "cache.db")

    assert result.code == 1
    assert [row[0] for row in result.rows()] == [r[0] for r in RESOLVED]
    assert {row[2] for row in result.rows()} == {"unknown"}
    assert result.stderr.splitlines()[-1] == failed_requests(1)


def test_a_failed_document_exits_1_after_the_rows_and_the_write(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    # R15's symbol fails; the other parts resolve and are written.
    network = RecordedEasyEda(failing=[RecordedEasyEda().symbol_uuid("C25804")])
    use_network(monkeypatch, network)
    board = copy_fixture(tmp_path / "project")

    result = run(capsys, board, "--cache", tmp_path / "cache.db", "--write")

    assert result.code == 1
    assert columns(result.rows()) == [
        ("R15", "", "unknown") if reference == "R15" else (reference, value, status)
        for reference, value, status in RESOLVED
    ]
    assert result.stderr.splitlines()[-3:] == WRITTEN + [failed_requests(1)]


# The installed command


def test_installed_console_script_runs():
    script = Path(sysconfig.get_path("scripts")) / PROG

    version_run = subprocess.run(
        [str(script), "--version"], capture_output=True, text=True, check=True
    )
    help_run = subprocess.run(
        [str(script), "--help"], capture_output=True, text=True, check=True
    )

    assert version_run.stdout == f"{PROG}, version {__version__}\n"
    assert "JLCPCB_CORRECTION" in help_run.stdout


def test_installed_command_prints_only_the_tsv_on_stdout(
    recorded_cache_file: Path,
) -> None:
    script = Path(sysconfig.get_path("scripts")) / PROG
    # Any request would go to a proxy that refuses it at once.
    environment = {k: v for k, v in os.environ.items() if k.lower() != "no_proxy"}
    environment.update(
        HTTP_PROXY="http://127.0.0.1:9",
        HTTPS_PROXY="http://127.0.0.1:9",
        XDG_CACHE_HOME=str(recorded_cache_file.parent / "unused"),
    )

    completed = subprocess.run(
        [str(script), str(BOARD), "--cache", str(recorded_cache_file)],
        capture_output=True,
        text=True,
        env=environment,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    table = list(csv.reader(completed.stdout.splitlines(), delimiter="\t"))
    assert table[0] == HEADER.split("\t")
    assert all(len(row) == 5 for row in table)
    assert [tuple(row[:3]) for row in table[1:]] == RESOLVED
    assert SUMMARY in completed.stderr.splitlines()
    assert "EasyEDA" not in completed.stderr
