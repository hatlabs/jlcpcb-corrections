"""The report: one TSV row per checked part, and the lines that go to stderr.

A row's new value is the value the field holds after a ``--write``: the group's
value when its parts agree on one (green and yellow verdicts), otherwise the
current value, kept (red, unknown, conflicts).
"""

from __future__ import annotations

from collections import Counter
import re
import time
from typing import (
    Callable,
    Dict,
    Iterable,
    List,
    NamedTuple,
    Optional,
    TextIO,
    Tuple,
    Union,
)

from .project import Project
from .resolve import FetchProgress, PartResolution, Resolution, SymbolGroup
from .schematic import Exclusion

CONFLICT = "conflict"
STATUSES = ("green", "yellow", "red", "unknown", CONFLICT)
PROGRESS_INTERVAL_S = 15.0  # between progress lines when stderr is not a terminal
_LINE_BREAKS = re.compile(r"\s*[\t\r\n]\s*")
_NUMBERS = re.compile(r"(\d+)")


class Row(NamedTuple):
    """One part's report row; the first five fields are the TSV columns."""

    reference: str
    new: str  # the value after a write
    status: str  # jlcfootprint's status, or "conflict"
    fit: str
    notes: str
    current: str  # the value the field holds now


def natural_key(reference: str) -> Tuple[Union[str, int], ...]:
    """Sort key putting R2 before R10: numbers in a reference compare as numbers."""
    return tuple(
        int(chunk) if index % 2 else chunk
        for index, chunk in enumerate(_NUMBERS.split(reference))
    )


def _sorted(references: Iterable[str]) -> List[str]:
    """Each reference once, in natural order."""
    return sorted(dict.fromkeys(references), key=natural_key)


def flatten(text: str) -> str:
    """Replace tabs and line breaks, with the spaces around them, by one space."""
    return _LINE_BREAKS.sub(" ", text)


def report_rows(resolution: Resolution) -> List[Row]:
    """One row per checked part, in natural reference order."""
    group_of = {r: g for g in resolution.groups for r in g.references}
    rows = [_row(part, group_of[part.part.reference]) for part in resolution.parts]
    return sorted(rows, key=lambda row: natural_key(row.reference))


def _row(resolution: PartResolution, group: SymbolGroup) -> Row:
    reference, verdict = resolution.part.reference, resolution.verdict
    current = resolution.part.correction
    status = CONFLICT if group.conflict else verdict.status
    if group.proposed is not None:
        return Row(
            reference,
            group.proposed,
            status,
            verdict.fit,
            _notes(verdict.notes),
            current,
        )
    reason = f"kept: {status}"
    if group.conflict:
        others = [
            other
            for value, references in group.values.items()
            if value != resolution.proposed
            for other in references
            if other != reference
        ]
        if others:
            reason += " with " + ", ".join(_sorted(others))
    notes = _notes([reason] + verdict.notes)
    return Row(reference, current, status, verdict.fit, notes, current)


def _notes(notes: List[str]) -> str:
    return flatten("; ".join(notes))


def format_tsv(rows: List[Row], correction_field: str) -> str:
    """The header and one line per row; no cell breaks a line or adds a column."""
    header = ["Reference", correction_field, "Status", "Fit", "Notes"]
    lines = [header] + [list(row[: len(header)]) for row in rows]
    return "".join("\t".join(flatten(cell) for cell in line) + "\n" for line in lines)


def summary_lines(rows: List[Row]) -> List[str]:
    """Counts by status, and how many values a write would change."""
    counts = Counter(row.status for row in rows)
    by_status = ", ".join(f"{status} {counts[status]}" for status in STATUSES)
    changed = sum(row.new != row.current for row in rows)
    return [
        f"parts checked: {len(rows)} ({by_status})",
        f"values a write would change: {changed} of {len(rows)}",
    ]


def conflict_lines(resolution: Resolution) -> List[str]:
    """One line per group whose parts propose different values."""
    lines: List[str] = []
    for group in resolution.groups:
        if not group.conflict:
            continue
        proposals = "; ".join(
            f"{_value_label(value)} for {', '.join(_sorted(references))}"
            for value, references in group.values.items()
        )
        lines.append(f"{CONFLICT}, fields kept: {proposals}")
    return lines


def _value_label(value: Optional[str]) -> str:
    if value is None:
        return "no value"
    return value or "empty"


def project_lines(project: Project) -> List[str]:
    """What the reader left out, by reason, and references found on one side only."""
    lines: List[str] = []
    reasons = Counter(excluded.reason for excluded in project.excluded)
    if reasons:
        lines.append(
            "not checked: "
            + ", ".join(f"{r.value} ({reasons[r]})" for r in Exclusion if reasons[r])
        )
    listed: Dict[str, List[str]] = {
        "placed parts without an LCSC number": project.without_lcsc,
        "schematic references without a footprint": project.without_footprint,
        "footprints without a schematic reference": project.without_symbol,
    }
    for label, references in listed.items():
        if references:
            names = _sorted(references)
            lines.append(f"{label} ({len(names)}): {', '.join(names)}")
    return lines


def duplicate_references(project: Project) -> List[str]:
    """References placed more than once, checked or without an LCSC number."""
    counts = Counter(part.reference for part in project.parts)
    counts.update(project.without_lcsc)
    return _sorted(r for r, n in counts.items() if n > 1)


def format_progress(progress: FetchProgress) -> str:
    """One line for the fetch's state: what is queued and the time it may take.

    During a backoff the line names the wait instead.
    """
    if progress.backoff:
        wait = f"{progress.backoff:.0f} s"
        return f"EasyEDA request failed; waiting {wait} before retrying"
    if not _queued(progress):
        return f"EasyEDA: done, {progress.requests} requests"
    return (
        f"EasyEDA: {progress.lookups} parts to look up, {progress.footprints} "
        f"footprints and {progress.symbols} symbols to fetch; {progress.requests} "
        f"requests so far, about {progress.seconds:.0f} s left"
    )


def _queued(progress: FetchProgress) -> int:
    return progress.lookups + progress.footprints + progress.symbols


class ProgressDisplay:
    """Fetch progress: one line updated in place on a terminal, else sparse lines.

    Nothing is shown when there is nothing to fetch.  A backoff is printed at once,
    since nothing else is reported while it lasts.
    """

    def __init__(
        self,
        stream: TextIO,
        tty: bool,
        clock: Callable[[], float] = time.monotonic,
        interval: float = PROGRESS_INTERVAL_S,
    ) -> None:
        self.stream = stream
        self.tty = tty
        self.clock = clock
        self.interval = interval
        self.shown = False
        self.held: Optional[FetchProgress] = None  # the latest state not yet printed
        self.printed_at = 0.0

    def update(self, progress: FetchProgress) -> None:
        if not self.shown and not _queued(progress):
            return
        if self.tty:
            self._write(f"\r{format_progress(progress)}\x1b[K")
        elif (
            progress.backoff
            or not self.shown
            or self.clock() - self.printed_at >= self.interval
        ):
            self._print(progress)
        else:
            self.held = progress
        self.shown = True

    def finish(self) -> None:
        """End the display: close the terminal line, or print the state held back."""
        if self.tty and self.shown:
            self._write("\n")
        elif self.held is not None:
            self._print(self.held)

    def _print(self, progress: FetchProgress) -> None:
        self._write(format_progress(progress) + "\n")
        self.printed_at = self.clock()
        self.held = None

    def _write(self, text: str) -> None:
        self.stream.write(text)
        self.stream.flush()
