"""Helpers shared by the test modules: finding parts, made-up resolutions, file state."""

from dataclasses import replace
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from jlcpcb_corrections._vendor.jlcfootprint.resolver import Verdict
from jlcpcb_corrections.project import Part, Project
from jlcpcb_corrections.resolve import PartResolution, Resolution, group_by_symbol

OLD_NS = 1_000_000_000_000_000_000  # an mtime any rewrite would move


def the_part(project: Project, reference: str) -> Part:
    [part] = [p for p in project.parts if p.reference == reference]
    return part


def resolution_of(resolution: Resolution, reference: str) -> PartResolution:
    [part] = [p for p in resolution.parts if p.part.reference == reference]
    return part


def parts_with_values(
    project: Project,
    values: Dict[str, Optional[str]],
    verdict: Optional[Verdict] = None,
) -> List[PartResolution]:
    """The parts named in ``values``, each proposing its value, without EasyEDA data."""
    return [
        PartResolution(
            part, None, replace(verdict or Verdict()), values[part.reference]
        )
        for part in project.parts
        if part.reference in values
    ]


def resolution_with_values(
    project: Project,
    values: Dict[str, Optional[str]],
    verdict: Optional[Verdict] = None,
) -> Resolution:
    """A resolution of :func:`parts_with_values`, grouped by symbol node."""
    parts = parts_with_values(project, values, verdict)
    return Resolution(parts, group_by_symbol(parts, project.schematic), None)


def state(directory: Path) -> Dict[str, Tuple[bytes, int]]:
    """Each file's bytes and mtime."""
    return {
        path.name: (path.read_bytes(), path.stat().st_mtime_ns)
        for path in sorted(directory.iterdir())
    }
