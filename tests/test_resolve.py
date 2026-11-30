"""Tests for resolution: fetching into the cache, verdicts and correction values."""

from dataclasses import replace
from functools import partial
import json
import os
from pathlib import Path
from typing import (
    Dict,
    List,
    NoReturn,
    Optional,
    Sequence,
    Set,
    TypedDict,
    Union,
)

import pytest

from jlcpcb_corrections._vendor.jlcfootprint.cache import Cache
from jlcpcb_corrections._vendor.jlcfootprint.easyeda_client import (
    DEVICES_URL,
    DOCUMENT_URL,
    EasyEdaClient,
)
from jlcpcb_corrections._vendor.jlcfootprint.resolver import Verdict
from jlcpcb_corrections._vendor.kikit_sexpr import SExpr
from jlcpcb_corrections.project import Part, Project, read_project
from jlcpcb_corrections.resolve import (
    Fetch,
    FetchProgress,
    PartResolution,
    Resolution,
    SymbolGroup,
    default_cache_path,
    fetch_missing,
    format_correction,
    group_by_symbol,
    open_cache,
    resolve_project,
)
from jlcpcb_corrections.schematic import (
    Schematic,
    SchematicFile,
    SymbolInstance,
    SymbolNode,
)

FIXTURES = Path(__file__).parent / "fixtures"
EASYEDA = FIXTURES / "easyeda"
HALSPA = FIXTURES / "resolve"
READER = FIXTURES / "reader"
UNKNOWN_TO_EASYEDA = "C99999999"
# The recorded fixture parts: one lookup, then a footprint and a symbol for each of
# the seven LCSC numbers.
FIXTURE_CODES = 7
FIXTURE_REQUESTS = 1 + 2 * FIXTURE_CODES
FINAL_HTTP_ERROR = 418  # a status the client neither retries nor backs off on
# The EasyEDA answer to a uuid it has no document for.
NOT_FOUND = {"success": False, "code": 404, "message": "Component not found"}
# A document EasyEDA serves that holds neither pads nor pins: unreadable, final.
UNREADABLE = {
    "success": True,
    "code": 0,
    "result": {"title": "X", "dataStr": '["DOCTYPE","SYMBOL","1.1"]\n["HEAD",{}]'},
}


class Response:
    """What the client reads from an HTTP response."""

    def __init__(self, status_code: int = 200, body: object = None) -> None:
        self.status_code = status_code
        self.body = body
        self.headers: Dict[str, str] = {}

    def json(self) -> object:
        return self.body


class RecordedFootprint(TypedDict):
    uuid: str


class RecordedAttributes(TypedDict):
    Symbol: str


class RecordedDevice(TypedDict):
    """The fields of a recorded batch-lookup record these tests read."""

    product_code: str
    footprint: RecordedFootprint
    attributes: RecordedAttributes


class RecordedEasyEda:
    """EasyEDA's Pro host answering from the responses under ``fixtures/easyeda``."""

    def __init__(
        self,
        failing: Sequence[str] = (),
        absent: Sequence[str] = (),
        unreadable: Sequence[str] = (),
    ) -> None:
        recorded = json.loads((EASYEDA / "devices.json").read_text("utf-8"))
        self.devices: List[RecordedDevice] = recorded["body"]["result"]
        self.requests: List[str] = []
        # Document uuids answered with a final HTTP error ("*" for every one), that
        # EasyEDA lacks, or that it serves unreadable.
        self.failing: Set[str] = set(failing)
        self.absent: Set[str] = set(absent)
        self.unreadable: Set[str] = set(unreadable)

    def post(
        self,
        url: str,
        headers: Dict[str, str],
        json_body: Dict[str, Union[str, List[str]]],
        timeout: float,
    ) -> Response:
        assert url == DEVICES_URL
        codes = json_body["codes"]
        assert isinstance(codes, list)
        self.requests.append(f"lookup {' '.join(codes)}")
        found = [d for d in self.devices if d["product_code"] in codes]
        return Response(body={"success": True, "code": 0, "result": found})

    def get(self, url: str, headers: Dict[str, str], timeout: float) -> Response:
        uuid = url.rsplit("/", 1)[1]
        assert url == DOCUMENT_URL.format(uuid=uuid)
        self.requests.append(f"document {uuid}")
        if uuid in self.failing or "*" in self.failing:
            return Response(FINAL_HTTP_ERROR)
        path = EASYEDA / "components" / f"{uuid}.json"
        if uuid in self.absent or not path.exists():
            return Response(body=NOT_FOUND)
        if uuid in self.unreadable:
            return Response(body=UNREADABLE)
        return Response(body=json.loads(path.read_text("utf-8")))

    def client(self) -> EasyEdaClient:
        return EasyEdaClient(get=self.get, post=self.post)

    def device(self, lcsc: str) -> RecordedDevice:
        [device] = [d for d in self.devices if d["product_code"] == lcsc]
        return device

    def puuid(self, lcsc: str) -> str:
        return self.device(lcsc)["footprint"]["uuid"]

    def symbol_uuid(self, lcsc: str) -> str:
        return self.device(lcsc)["attributes"]["Symbol"]


def refuse_requests(*args: object, **kwargs: object) -> NoReturn:
    # pytest.fail raises a BaseException, which the client's own handler does not catch.
    pytest.fail("a request was made")


def unreachable_client() -> EasyEdaClient:
    return EasyEdaClient(get=refuse_requests, post=refuse_requests)


class RacingClock:
    """A clock that jumps ahead at every reading, so the worker never has to wait."""

    STEP_S = 10.0  # longer than any pause the worker's pacing asks for

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        self.now += self.STEP_S
        return self.now


def fetcher(
    network: RecordedEasyEda, progress: Optional[List[FetchProgress]] = None
) -> Fetch:
    """fetch_missing on the recorded network, paced by a clock that runs ahead."""
    return partial(
        fetch_missing,
        client=network.client(),
        progress=None if progress is None else progress.append,
        clock=RacingClock(),
    )


@pytest.fixture
def cache(tmp_path: Path) -> Cache:
    return Cache(str(tmp_path / "jlcfootprint-cache.db"))


@pytest.fixture(scope="module")
def halspa() -> Project:
    return read_project(HALSPA / "halspa.kicad_pcb", HALSPA / "halspa.kicad_sch")


@pytest.fixture(scope="module")
def resolved(halspa: Project, tmp_path_factory: pytest.TempPathFactory) -> Resolution:
    cache = Cache(str(tmp_path_factory.mktemp("cache") / "jlcfootprint-cache.db"))
    fetcher(RecordedEasyEda())(cache, [p.lcsc for p in halspa.parts])
    return resolve_project(halspa, cache, offline=True)


def resolution_of(resolution: Resolution, reference: str) -> PartResolution:
    [part] = [p for p in resolution.parts if p.part.reference == reference]
    return part


def proposed(resolution: Resolution, reference: str) -> Optional[str]:
    return resolution_of(resolution, reference).proposed


# Anchors: values JLC's placement viewer showed aligned on HALSPA.


def test_idc_header_correction_is_jlc_origin_in_the_footprint_frame(
    resolved: Resolution,
) -> None:
    # KiCad's IDC footprint has its origin at pad 1 with the pins running down +Y;
    # JLC's origin is the pad centroid, half a pitch across and 9.5 pitches down.
    assert proposed(resolved, "J108") == "1.27;24.13;270"


def test_header_value_is_the_same_on_top_and_bottom(resolved: Resolution) -> None:
    # With released KiKit, which applies a bottom-side offset in the mirrored
    # frame, JLC's viewer showed J119 (bottom) aligned under 1.27;-11.43;270 and
    # J115 (top) 22.86 mm off under the same value.  With the frame fix the
    # physical offset is one value on both sides.
    assert proposed(resolved, "J115") == "1.27;11.43;270"
    assert proposed(resolved, "J119") == "1.27;11.43;270"


def test_sot23_turns_180_with_its_origin_near_the_footprint_origin(
    resolved: Resolution,
) -> None:
    for reference in ("D22", "D23"):
        verdict = resolution_of(resolved, reference).verdict
        assert verdict.rotation == 180
        assert verdict.origin == pytest.approx((0.0, 0.0), abs=0.1)
    # The land patterns differ by about 0.055 mm along X.
    assert proposed(resolved, "D22") == proposed(resolved, "D23") == "0.055;0;180"


def test_soic8_with_a_bl_token_turns_270(resolved: Resolution) -> None:
    u41 = resolution_of(resolved, "U41")

    assert u41.record is not None
    assert u41.record.package_name.endswith("-BL")
    assert (u41.verdict.status, u41.verdict.rotation) == ("green", 270)
    assert u41.proposed == "0;0;270"


def test_centred_chip_resistor_that_matches_needs_no_correction(
    resolved: Resolution,
) -> None:
    r15 = resolution_of(resolved, "R15")

    assert (r15.verdict.status, r15.verdict.fit) == ("green", "fits")
    assert r15.proposed == ""


def test_leds_take_jlcfootprints_polarity_result(resolved: Resolution) -> None:
    # Both LEDs sit on KiCad's LED_0603 with its cathode on pad 1.  JLC's green LED
    # (C84267) numbers its cathode 1 too; the red one (C2286) numbers it 2 at the
    # same end, so it needs no turn either, but JLC's pin-1 marker sits on the
    # anode, which makes it yellow.
    green = resolution_of(resolved, "D7")
    red = resolution_of(resolved, "D8")

    assert (green.verdict.method, green.verdict.status) == ("polarity", "green")
    assert (red.verdict.method, red.verdict.status) == ("polarity", "yellow")
    assert green.verdict.rotation == red.verdict.rotation == 0
    assert any("pin-1 marker" in note for note in red.verdict.notes)
    assert green.proposed == red.proposed == ""


@pytest.mark.parametrize(
    "x, y, rotation, expected",
    [
        (1.27, 24.130000000000003, 270, "1.27;24.13;270"),
        (1.5, -2.25, 0, "1.5;-2.25;0"),
        (0.0546, 0.0, 180, "0.055;0;180"),
        (0.0, 0.0, 270, "0;0;270"),
        (-0.0004, 0.0004, 90, "0;0;90"),
        (0.0, -0.0, 0, ""),
        (0.0004, -0.0004, 0, ""),
        # Offsets under the dead band are below pick-and-place accuracy: zero.
        (0.001, 0.0, 0, ""),
        (0.003, 0.0, 180, "0;0;180"),
        (-0.049, 0.049, 90, "0;0;90"),
        (0.087, -0.003, 0, "0.087;0;0"),
        (0.05, -0.05, 0, "0.05;-0.05;0"),
        (1.905, 0.0, 0, "1.905;0;0"),
    ],
)
def test_correction_format(x: float, y: float, rotation: int, expected: str) -> None:
    assert format_correction(x, y, rotation) == expected


def the_part(project: Project, reference: str) -> Part:
    [part] = [p for p in project.parts if p.reference == reference]
    return part


def test_a_part_that_does_not_fit_gives_no_value(
    halspa: Project, cache: Cache
) -> None:
    # A 0603 resistor's two pads under JLC's 40-pin IDC header.
    misfit = replace(the_part(halspa, "R15"), lcsc="C9138")
    project = replace(halspa, parts=[misfit])

    [part] = resolve_project(project, cache, fetch=fetcher(RecordedEasyEda())).parts

    assert part.verdict.status == "red"
    assert part.proposed is None


def test_a_part_easyeda_does_not_know_is_unknown(
    halspa: Project, cache: Cache
) -> None:
    stranger = replace(the_part(halspa, "R15"), lcsc=UNKNOWN_TO_EASYEDA)
    project = replace(halspa, parts=[stranger])

    [part] = resolve_project(project, cache, fetch=fetcher(RecordedEasyEda())).parts

    assert (part.verdict.status, part.proposed) == ("unknown", None)
    assert cache.status(UNKNOWN_TO_EASYEDA) == "none"
    assert cache.needs(UNKNOWN_TO_EASYEDA) == set(), "not asked again for 30 days"


@pytest.mark.parametrize("answer", ["absent", "unreadable"])
def test_a_footprint_easyeda_lacks_leaves_its_parts_unknown_and_settled(
    halspa: Project, cache: Cache, answer: str
) -> None:
    puuid = RecordedEasyEda().puuid("C25804")
    network = (
        RecordedEasyEda(absent=[puuid])
        if answer == "absent"
        else RecordedEasyEda(unreadable=[puuid])
    )
    project = replace(halspa, parts=[the_part(halspa, "R15")])

    [part] = resolve_project(project, cache, fetch=fetcher(network)).parts

    assert (part.verdict.status, part.proposed) == ("unknown", None)
    assert cache.status("C25804") == "none"
    assert cache.needs("C25804") == set()


def test_a_symbol_served_unreadable_leaves_the_part_judged_by_its_pads(
    halspa: Project, cache: Cache
) -> None:
    network = RecordedEasyEda(unreadable=[RecordedEasyEda().symbol_uuid("C25804")])
    project = replace(halspa, parts=[the_part(halspa, "R15")])

    [part] = resolve_project(project, cache, fetch=fetcher(network)).parts

    assert cache.needs("C25804") == set(), "the same answer would come again"
    assert part.record is not None and part.record.symbol_pins == []
    assert (part.verdict.status, part.proposed) == ("green", "")


def test_fetching_fills_the_cache_and_a_second_run_asks_nothing(
    halspa: Project, cache: Cache
) -> None:
    network = RecordedEasyEda()
    codes = [p.lcsc for p in halspa.parts]

    first = fetcher(network)(cache, codes)
    asked = list(network.requests)
    second = fetcher(network)(cache, codes)

    assert first.requests == len(asked) == FIXTURE_REQUESTS
    assert asked[0].startswith("lookup ")
    assert sorted(asked[0].split()[1:]) == sorted(set(codes))
    assert (first.stopped, second.requests) == (None, 0)
    assert network.requests == asked
    for code in set(codes):
        assert cache.needs(code) == set()
        cached = cache.part(code)
        assert cached is not None
        assert cache.has_package(cached.record.puuid), code
        assert cached.record.symbol_pins, code


def test_progress_reports_the_queue_as_it_drains(
    halspa: Project, cache: Cache
) -> None:
    reports: List[FetchProgress] = []

    fetcher(RecordedEasyEda(), reports)(cache, [p.lcsc for p in halspa.parts])

    first, last = reports[0], reports[-1]
    assert (first.lookups, first.footprints, first.symbols, first.requests) == (
        FIXTURE_CODES,
        0,
        0,
        0,
    )
    assert first.seconds > 0
    assert last == FetchProgress(0, 0, 0, FIXTURE_REQUESTS, 0.0)
    assert [r.requests for r in reports] == sorted(r.requests for r in reports)


def test_a_failed_request_is_asked_again_on_the_next_run(
    halspa: Project, cache: Cache
) -> None:
    project = replace(halspa, parts=[the_part(halspa, "R15")])
    broken = RecordedEasyEda(failing=[RecordedEasyEda().symbol_uuid("C25804")])

    [part] = resolve_project(project, cache, fetch=fetcher(broken)).parts

    assert (part.verdict.status, part.proposed) == ("unknown", None)
    assert part.verdict.notes == ["EasyEDA data not in the cache: symbol"]

    healthy = RecordedEasyEda()
    [part] = resolve_project(project, cache, fetch=fetcher(healthy)).parts

    assert healthy.requests == [f"document {healthy.symbol_uuid('C25804')}"]
    assert (part.verdict.status, part.proposed) == ("green", "")


def test_a_tripped_breaker_leaves_the_rest_unknown_with_one_message(
    halspa: Project, cache: Cache
) -> None:
    # R15's data is cached already; every document asked for in this run fails.
    fetcher(RecordedEasyEda())(cache, ["C25804"])
    network = RecordedEasyEda(failing=["*"])

    resolution = resolve_project(halspa, cache, fetch=fetcher(network))

    assert resolution.fetch is not None
    assert resolution.fetch.stopped is not None
    assert f"HTTP {FINAL_HTTP_ERROR}" in resolution.fetch.stopped
    documents = [r for r in network.requests if r.startswith("document ")]
    assert len(documents) == 3, "the breaker trips on the third failure in a row"
    statuses = {p.part.reference: p.verdict.status for p in resolution.parts}
    assert statuses.pop("R15") == "green"
    assert set(statuses.values()) == {"unknown"}
    assert len(resolution.parts) == len(halspa.parts)


def test_offline_with_an_empty_cache_resolves_nothing_and_asks_nothing(
    halspa: Project, cache: Cache
) -> None:
    unreachable = partial(fetch_missing, client=unreachable_client())

    resolution = resolve_project(halspa, cache, offline=True, fetch=unreachable)

    assert resolution.fetch is None
    assert {p.verdict.status for p in resolution.parts} == {"unknown"}
    assert {p.proposed for p in resolution.parts} == {None}


def test_the_cache_lives_under_the_xdg_cache_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))

    assert default_cache_path() == (
        tmp_path / "xdg" / "jlcpcb-corrections" / "jlcfootprint-cache.db"
    )


@pytest.mark.parametrize("xdg", [None, ""])
def test_the_cache_defaults_to_dot_cache_in_the_home_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, xdg: Optional[str]
) -> None:
    if xdg is None:
        monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
    else:
        monkeypatch.setenv("XDG_CACHE_HOME", xdg)
    monkeypatch.setenv("HOME", str(tmp_path))

    assert default_cache_path() == (
        tmp_path / ".cache" / "jlcpcb-corrections" / "jlcfootprint-cache.db"
    )


def test_opening_the_cache_creates_its_directory(tmp_path: Path) -> None:
    path = tmp_path / "a" / "b" / "jlcfootprint-cache.db"

    cache = open_cache(path)

    assert cache.counts() == {"parts": 0, "packages": 0}
    assert path.exists()
    assert os.path.samefile(cache.path, path)


# Grouping by symbol node, on the reader fixture: R10 and R11 share one node, U1
# has two unit nodes.


@pytest.fixture(scope="module")
def reader() -> Project:
    return read_project(READER / "project.kicad_pcb", READER / "project.kicad_sch")


def with_values(
    project: Project, values: Dict[str, Optional[str]]
) -> List[PartResolution]:
    return [
        PartResolution(part, None, Verdict(), values[part.reference])
        for part in project.parts
        if part.reference in values
    ]


def group_of(groups: List[SymbolGroup], reference: str) -> SymbolGroup:
    [group] = [g for g in groups if reference in g.references]
    return group


def test_a_node_shared_by_references_with_one_value_gets_it(reader: Project) -> None:
    parts = with_values(reader, {"R10": "1;2;180", "R11": "1;2;180"})

    [group] = group_by_symbol(parts, reader.schematic)

    assert group.references == ["R10", "R11"]
    assert group.nodes == [the_part(reader, "R10").symbol]
    assert (group.conflict, group.proposed) == (False, "1;2;180")


def test_a_node_whose_references_differ_is_a_conflict_without_a_value(
    reader: Project,
) -> None:
    parts = with_values(reader, {"R10": "1;2;180", "R11": ""})

    [group] = group_by_symbol(parts, reader.schematic)

    assert (group.conflict, group.proposed) == (True, None)
    assert group.values == {"1;2;180": ["R10"], "": ["R11"]}


def test_a_value_and_no_value_on_one_node_is_a_conflict(reader: Project) -> None:
    parts = with_values(reader, {"R10": "1;2;180", "R11": None})

    [group] = group_by_symbol(parts, reader.schematic)

    assert (group.conflict, group.proposed) == (True, None)
    assert group.values == {"1;2;180": ["R10"], None: ["R11"]}


def test_references_without_a_value_leave_their_node_without_one(
    reader: Project,
) -> None:
    parts = with_values(reader, {"R10": None, "R11": None})

    [group] = group_by_symbol(parts, reader.schematic)

    assert (group.conflict, group.proposed) == (False, None)


def test_every_unit_node_of_a_reference_gets_its_value(reader: Project) -> None:
    parts = with_values(reader, {"U1": "0;0;270"})

    [group] = group_by_symbol(parts, reader.schematic)

    units = [i.symbol for i in reader.schematic.instances if i.reference == "U1"]
    assert len(units) == 2
    assert group.nodes == units
    assert (group.references, group.proposed) == (["U1"], "0;0;270")


def test_each_checked_reference_is_in_exactly_one_group(reader: Project) -> None:
    parts = with_values(reader, {p.reference: "" for p in reader.parts})

    groups = group_by_symbol(parts, reader.schematic)

    grouped = sorted(r for g in groups for r in g.references)
    assert grouped == sorted(p.reference for p in reader.parts)
    assert all(not g.conflict for g in groups)


def test_nodes_linked_through_a_shared_unit_node_form_one_group(
    reader: Project,
) -> None:
    # U1's unit 2 sits in a sheet placed twice, so its node is also U2's unit 2;
    # whichever unit KiKit reads, U1 and U2 must agree for any node to be written.
    sheet = SchematicFile(path=Path("sheet.kicad_sch"), tree=SExpr())
    unit_1, shared, other_unit_1 = (
        SymbolNode(file=sheet, node=SExpr(), correction_property=None)
        for _ in range(3)
    )
    schematic = Schematic(
        files=[sheet],
        instances=[
            SymbolInstance("U1", 1, "C1", "", unit_1, None),
            SymbolInstance("U1", 2, "C1", "", shared, None),
            SymbolInstance("U2", 2, "C1", "", shared, None),
            SymbolInstance("U2", 1, "C1", "", other_unit_1, None),
        ],
    )
    template = reader.parts[0]
    parts = [
        PartResolution(replace(template, reference="U1"), None, Verdict(), "0;0;90"),
        PartResolution(replace(template, reference="U2"), None, Verdict(), "0;0;270"),
    ]

    [group] = group_by_symbol(parts, schematic)

    assert group.nodes == [unit_1, shared, other_unit_1]
    assert group.references == ["U1", "U2"]
    assert (group.conflict, group.proposed) == (True, None)


def test_a_resolution_carries_its_groups(resolved: Resolution) -> None:
    j115 = group_of(resolved.groups, "J115")

    assert (j115.references, j115.proposed) == (["J115"], "1.27;11.43;270")
    assert len(resolved.groups) == len(resolved.parts)
