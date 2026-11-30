"""Tests for the command-line entry point."""

import csv
from functools import partial
from importlib.metadata import version
import os
from pathlib import Path
import shutil
import subprocess
import sysconfig
from typing import List, NamedTuple, NoReturn, Sequence, Tuple

from click.testing import CliRunner
import pytest

from jlcpcb_corrections import __version__, cli
from jlcpcb_corrections._vendor.jlcfootprint.cache import Cache
from jlcpcb_corrections.cli import main
from jlcpcb_corrections.project import read_project
from jlcpcb_corrections.resolve import fetch_missing

from .recorded_easyeda import (
    HALSPA,
    READER,
    RacingClock,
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


@pytest.fixture(scope="module")
def recorded_cache(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A cache file holding EasyEDA's recorded answers for the fixture's parts."""
    path = tmp_path_factory.mktemp("cache") / "jlcfootprint-cache.db"
    project = read_project(BOARD, SCHEMATIC)
    fetcher(RecordedEasyEda())(Cache(str(path)), [p.lcsc for p in project.parts])
    return path


def run(capsys: pytest.CaptureFixture[str], *args: object) -> Run:
    with pytest.raises(SystemExit) as exited:
        main.main([str(a) for a in args], prog_name=PROG)
    stdout, stderr = capsys.readouterr()
    return Run(exited.value.code, stdout, stderr)


def columns(rows: Sequence[Sequence[str]], count: int = 3) -> List[Tuple[str, ...]]:
    return [tuple(row[:count]) for row in rows]


def use_network(monkeypatch: pytest.MonkeyPatch, network: RecordedEasyEda) -> None:
    monkeypatch.setattr(
        cli,
        "fetch_missing",
        partial(fetch_missing, client=network.client(), clock=RacingClock()),
    )


def copy_fixture(tmp_path: Path, old: str = "", new: str = "") -> Path:
    """Copy the resolve fixture to ``tmp_path``, replacing ``old`` by ``new`` in the board."""
    board = tmp_path / BOARD.name
    board.write_text(BOARD.read_text("utf-8").replace(old, new), "utf-8")
    shutil.copy(SCHEMATIC, tmp_path / SCHEMATIC.name)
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
    for option in ("--schematic", "--field", "--corrections", "--cache", "--offline"):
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
    capsys: pytest.CaptureFixture[str], recorded_cache: Path
) -> None:
    result = run(capsys, BOARD, "--cache", recorded_cache)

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


def test_a_red_part_keeps_its_current_value(
    capsys: pytest.CaptureFixture[str], recorded_cache: Path, tmp_path: Path
) -> None:
    # R15, a 0603 resistor, given the LCSC number of a 40-pin IDC header.
    shutil.copy(BOARD, tmp_path / BOARD.name)
    schematic = tmp_path / SCHEMATIC.name
    schematic.write_text(
        SCHEMATIC.read_text("utf-8").replace('"C25804"', '"C9138"'), "utf-8"
    )

    result = run(capsys, tmp_path / BOARD.name, "--cache", recorded_cache)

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
    capsys: pytest.CaptureFixture[str], recorded_cache: Path, tmp_path: Path
) -> None:
    other = tmp_path / "other-name.kicad_sch"
    shutil.copy(SCHEMATIC, other)

    result = run(
        capsys, BOARD, "--schematic", other, "--cache", recorded_cache, "--offline"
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


def test_installed_command_prints_only_the_tsv_on_stdout(recorded_cache: Path) -> None:
    script = Path(sysconfig.get_path("scripts")) / PROG
    # Any request would go to a proxy that refuses it at once.
    environment = {k: v for k, v in os.environ.items() if k.lower() != "no_proxy"}
    environment.update(
        HTTP_PROXY="http://127.0.0.1:9",
        HTTPS_PROXY="http://127.0.0.1:9",
        XDG_CACHE_HOME=str(recorded_cache.parent / "unused"),
    )

    completed = subprocess.run(
        [str(script), str(BOARD), "--cache", str(recorded_cache)],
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
