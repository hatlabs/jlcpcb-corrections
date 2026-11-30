"""Fixtures shared by the test modules: the fixture projects and their resolution.

They are built once per session: no test changes what they return, and a test
that needs a variant makes one with ``dataclasses.replace``.
"""

from pathlib import Path

import pytest

from jlcpcb_corrections._vendor.jlcfootprint.cache import Cache
from jlcpcb_corrections.project import Project, read_project
from jlcpcb_corrections.resolve import Resolution, resolve_project

from .recorded_easyeda import HALSPA, READER, RecordedEasyEda, fetcher


@pytest.fixture(scope="session")
def halspa() -> Project:
    return read_project(HALSPA / "halspa.kicad_pcb", HALSPA / "halspa.kicad_sch")


@pytest.fixture(scope="session")
def recorded_cache_file(
    halspa: Project, tmp_path_factory: pytest.TempPathFactory
) -> Path:
    """A cache file holding EasyEDA's recorded answers for the HALSPA fixture's parts."""
    path = tmp_path_factory.mktemp("cache") / "jlcfootprint-cache.db"
    fetcher(RecordedEasyEda())(Cache(str(path)), [p.lcsc for p in halspa.parts])
    return path


@pytest.fixture(scope="session")
def recorded_cache(recorded_cache_file: Path) -> Cache:
    return Cache(str(recorded_cache_file))


@pytest.fixture(scope="session")
def resolved(halspa: Project, recorded_cache: Cache) -> Resolution:
    return resolve_project(halspa, recorded_cache, offline=True)


@pytest.fixture(scope="session")
def reader() -> Project:
    return read_project(READER / "project.kicad_pcb", READER / "project.kicad_sch")
