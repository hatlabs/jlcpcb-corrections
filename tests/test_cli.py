"""Tests for the command-line entry point."""

from importlib.metadata import version
from pathlib import Path
import subprocess
import sysconfig

from click.testing import CliRunner

from jlcpcb_corrections import __version__
from jlcpcb_corrections.cli import main

PROG = "jlcpcb-corrections"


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
    assert "--version" in result.output


def test_unknown_option_is_a_usage_error():
    result = CliRunner().invoke(main, ["--no-such-option"])

    assert result.exit_code == 2
    assert "No such option" in result.output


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
