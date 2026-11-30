"""Command-line entry point for jlcpcb-corrections.

stdout carries only the TSV report, so it can be piped; progress, the summary
and errors go to stderr.
"""

from functools import partial
from pathlib import Path
import sqlite3
import sys
from typing import List, Optional, Tuple

import click

from jlcpcb_corrections import __version__

from .project import BoardError, read_project
from .report import (
    ProgressDisplay,
    conflict_lines,
    duplicate_references,
    format_tsv,
    project_lines,
    report_rows,
    summary_lines,
)
from .resolve import default_cache_path, fetch_missing, open_cache, resolve_project
from .schematic import (
    DEFAULT_CORRECTION_FIELD,
    DEFAULT_LCSC_FIELDS,
    SchematicError,
)


@click.command()
@click.version_option(__version__, prog_name="jlcpcb-corrections")
@click.argument("board", type=click.Path(path_type=Path))
@click.option(
    "--schematic",
    type=click.Path(path_type=Path),
    help="Root schematic.  [default: BOARD with the extension .kicad_sch]",
)
@click.option(
    "--field",
    "fields",
    metavar="NAME",
    multiple=True,
    default=DEFAULT_LCSC_FIELDS,
    show_default=True,
    help="Symbol field holding the LCSC number; repeat to try several in order, "
    "the first non-empty one wins.",
)
@click.option(
    "--corrections",
    metavar="NAME",
    default=DEFAULT_CORRECTION_FIELD,
    show_default=True,
    help="Symbol field holding the correction.",
)
@click.option(
    "--cache",
    type=click.Path(path_type=Path),
    help="EasyEDA cache file, shared by every project.  [default: "
    "$XDG_CACHE_HOME/jlcpcb-corrections/jlcfootprint-cache.db, with ~/.cache for "
    "an unset $XDG_CACHE_HOME]",
)
@click.option(
    "--offline",
    is_flag=True,
    help="Use the cache only; parts it lacks come out unknown.",
)
def main(
    board: Path,
    schematic: Optional[Path],
    fields: Tuple[str, ...],
    corrections: str,
    cache: Optional[Path],
    offline: bool,
) -> None:
    """Set KiKit's JLCPCB_CORRECTION fields from jlcfootprint's placement verdicts.

    Reads the KiCad BOARD and its schematic as KiKit does, judges each placed part
    with an LCSC number against JLCPCB's footprint, and prints one TSV row per
    part: its reference, the correction it would get, and jlcfootprint's status,
    fit and notes.  Red, unknown and conflicting parts keep their current value.
    """
    root = board.with_suffix(".kicad_sch") if schematic is None else schematic
    try:
        project = read_project(board, root, fields, corrections)
    except OSError as error:
        raise click.ClickException(f"{error.filename}: {error.strerror}")
    except (BoardError, SchematicError) as error:
        raise click.ClickException(str(error))
    _diagnose(project_lines(project))
    duplicates = duplicate_references(project)
    if duplicates:
        raise click.ClickException(
            f"references placed more than once: {', '.join(duplicates)}"
        )

    cache_path = default_cache_path() if cache is None else cache
    try:
        parts_cache = open_cache(cache_path)
    except (OSError, sqlite3.Error) as error:
        raise click.ClickException(f"cannot open the cache {cache_path}: {error}")
    progress = ProgressDisplay(sys.stderr, sys.stderr.isatty())
    resolution = resolve_project(
        project,
        parts_cache,
        offline=offline,
        fetch=partial(fetch_missing, progress=progress.update),
    )
    progress.finish()

    rows = report_rows(resolution)
    click.echo(format_tsv(rows, corrections), nl=False)
    _diagnose(conflict_lines(resolution) + summary_lines(rows))
    if resolution.fetch is not None and resolution.fetch.stopped is not None:
        raise click.ClickException(resolution.fetch.stopped)


def _diagnose(lines: List[str]) -> None:
    for line in lines:
        click.echo(line, err=True)
