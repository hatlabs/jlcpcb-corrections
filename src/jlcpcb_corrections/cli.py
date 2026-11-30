"""Command-line entry point for jlcpcb-corrections.

stdout carries only the TSV report, so it can be piped; progress, the summary
and errors go to stderr.
"""

from functools import partial
import logging
from pathlib import Path
import sqlite3
import sys
from typing import List, Optional, Tuple

import click

from jlcpcb_corrections import __version__

from ._vendor.jlcfootprint import worker as jlcfootprint_worker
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
from .resolve import (
    Resolution,
    default_cache_path,
    fetch_missing,
    open_cache,
    resolve_project,
)
from .schematic import (
    DEFAULT_CORRECTION_FIELD,
    DEFAULT_LCSC_FIELDS,
    SchematicError,
)
from .svg import INDEX, write_images
from .write import (
    WriteError,
    lock_files,
    lock_warning,
    result_lines,
    write_corrections,
)


def _field_names(
    context: click.Context, parameter: click.Parameter, values: Tuple[str, ...]
) -> Tuple[str, ...]:
    """Every name in the option's values, each a KiKit comma-separated list."""
    return tuple(
        name.strip() for value in values for name in value.split(",") if name.strip()
    )


def _single_field_name(
    context: click.Context, parameter: click.Parameter, value: str
) -> str:
    """Refuse a KiKit-style list: the correction field is written, so it is one."""
    if "," in value:
        raise click.BadParameter(
            f"one field name, not a comma-separated list: {value!r}"
        )
    return value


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
    callback=_field_names,
    help="Symbol field holding the LCSC number; give several as a comma-separated "
    "list, as in KiKit, or by repeating the option, to try them in order: the first "
    "non-empty one wins.",
)
@click.option(
    "--corrections",
    metavar="NAME",
    default=DEFAULT_CORRECTION_FIELD,
    show_default=True,
    callback=_single_field_name,
    help="Symbol field holding the correction; one name, not a list.",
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
@click.option(
    "--refresh",
    is_flag=True,
    help="Empty the whole cache file before fetching, so this run fetches every "
    "part again, and every other project sharing the cache fetches its parts again "
    "on its next run.",
)
@click.option(
    "--write",
    is_flag=True,
    help="Set the correction fields in the schematic files to the values printed.",
)
@click.option(
    "--images",
    metavar="DIR",
    type=click.Path(path_type=Path),
    help="Write an SVG of KiCad's and JLC's pads, under the current and the new "
    "value, for each footprint and LCSC part that needs a look (a value that "
    "changes, or yellow, red, unknown or conflicting), and an index.html, into DIR.",
)
@click.option(
    "--images-all",
    is_flag=True,
    help="With --images, draw every footprint and LCSC part.",
)
def main(
    board: Path,
    schematic: Optional[Path],
    fields: Tuple[str, ...],
    corrections: str,
    cache: Optional[Path],
    offline: bool,
    refresh: bool,
    write: bool,
    images: Optional[Path],
    images_all: bool,
) -> None:
    """Set KiKit's JLCPCB_CORRECTION fields from jlcfootprint's placement verdicts.

    Reads the KiCad BOARD and its schematic as KiKit does, judges each placed part
    with an LCSC number against JLCPCB's footprint, and prints one TSV row per
    part: its reference, the correction it would get, and jlcfootprint's status,
    fit and notes.  Red, unknown and conflicting parts keep their current value.
    With --write, the schematic files get the values printed.  With --images,
    an SVG per footprint and LCSC part shows where JLC puts its pads under the
    current and the new value.
    """
    if images_all and images is None:
        raise click.UsageError("--images-all needs --images DIR")
    if refresh and offline:
        raise click.UsageError("--refresh cannot be used with --offline")
    # The worker's breaker warning addresses the KiCad plugin; a stopped fetch is
    # reported below in the CLI's own words.
    jlcfootprint_worker.logger.setLevel(logging.ERROR)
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
        if refresh:
            parts_cache.clear()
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
    drawn = images is None or _images(images, resolution, images_all, board.name)
    complete = not write or _write(
        resolution, project.schematic.files[0].path.parent, corrections, fields
    )
    fetched = resolution.fetch
    if fetched is not None and fetched.error is not None:
        raise click.ClickException(fetched.error)
    if not complete:
        raise click.ClickException("not every field was written")
    if not drawn:
        raise click.exceptions.Exit(1)


def _images(
    directory: Path, resolution: Resolution, everything: bool, title: str
) -> bool:
    """Write the review images; on failure print one error line and return False.

    The line is printed at once, so a later error cannot hide it.
    """
    try:
        count = write_images(directory, resolution, everything, title)
    except OSError as error:
        reason = error.strerror or str(error)
        click.echo(f"Error: cannot write images to {directory}: {reason}", err=True)
        return False
    _diagnose([f"images written: {count}, see {directory / INDEX}"])
    return True


def _write(
    resolution: Resolution,
    project_directory: Path,
    corrections: str,
    fields: Tuple[str, ...],
) -> bool:
    """Write the values into the schematic files; return False if some are not."""
    locks = lock_files(project_directory)
    if locks:
        _diagnose([lock_warning(locks)])
    try:
        result = write_corrections(resolution.groups, corrections, fields)
    except WriteError as error:
        raise click.ClickException(str(error))
    _diagnose(result_lines(result, corrections))
    return result.complete


def _diagnose(lines: List[str]) -> None:
    for line in lines:
        click.echo(line, err=True)
