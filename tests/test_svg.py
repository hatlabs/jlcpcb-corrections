"""Tests for the review images: where JLC's pads land, the SVGs and the index."""

from dataclasses import replace
from html.parser import HTMLParser
from pathlib import Path
import re
from typing import Dict, List, Optional, Sequence, Tuple
import xml.etree.ElementTree as ET

import pytest

from jlcpcb_corrections._vendor.jlcfootprint.cache import Cache
from jlcpcb_corrections._vendor.jlcfootprint.fit import CENTRE_TOLERANCE
from jlcpcb_corrections._vendor.jlcfootprint.geometry import Pad, pad_geom
from jlcpcb_corrections.project import Project
from jlcpcb_corrections.report import Row
from jlcpcb_corrections.resolve import PartResolution, Resolution, resolve_project
from jlcpcb_corrections.svg import (
    Correction,
    Outline,
    Pair,
    image_name,
    image_pairs,
    jlc_pads,
    parse_correction,
    place,
    render_index,
    render_svg,
    write_images,
)

from .helpers import resolution_of, the_part
from .recorded_easyeda import RecordedEasyEda, fetcher

J115_OLD = "1.27;-11.43;270"  # HALSPA's value, set for released KiKit's bottom frame
SVG = "{http://www.w3.org/2000/svg}"
HEADER_2X10 = "HL_Connector_Pad_2.54mm:Pad_2x10_P2.54_1.7x1.7_4Rect_16Oct"
SOT23 = "Package_TO_SOT_SMD:SOT-23"
LED_0603 = "LED_SMD:LED_0603_1608Metric"
# The fixture's pairs that need a look: D8 is yellow, the other two change value.
ATTENTION = [
    (LED_0603, "C2286", ["D8"]),
    (SOT23, "C32677", ["D22", "D23"]),
    (HEADER_2X10, "C7430406", ["J115", "J119"]),
]
# The fixture's other pairs, green and unchanged.
UNCHANGED = [
    (LED_0603, "C84267", ["D7"]),
    ("Connector_IDC:IDC-Header_2x20_P2.54mm_Vertical", "C9138", ["J108"]),
    ("Resistor_SMD:R_0603_1608Metric", "C25804", ["R15"]),
    ("Package_SO:SOIC-8_3.9x4.9mm_P1.27mm", "C2922538", ["U41"]),
]


@pytest.fixture(scope="module")
def uncached(halspa: Project, tmp_path_factory: pytest.TempPathFactory) -> Resolution:
    cache = Cache(str(tmp_path_factory.mktemp("empty") / "jlcfootprint-cache.db"))
    return resolve_project(halspa, cache, offline=True)


def only(resolution: Resolution, references: Sequence[str]) -> Resolution:
    """The resolution restricted to some references and the groups placing them."""
    return Resolution(
        parts=[p for p in resolution.parts if p.part.reference in references],
        groups=[g for g in resolution.groups if set(g.references) <= set(references)],
        fetch=None,
    )


def pair_of(resolution: Resolution, footprint: str) -> Pair:
    [pair] = [
        p for p in image_pairs(resolution, everything=True) if p.footprint == footprint
    ]
    return pair


def keys(pairs: Sequence[Pair]) -> List[Tuple[str, str, List[str]]]:
    return [(p.footprint, p.lcsc, p.references) for p in pairs]


def drawing(pair: Pair) -> ET.Element:
    return ET.fromstring(render_svg(pair))


def layers(svg: ET.Element) -> Dict[str, int]:
    """Pad elements per layer: ``kicad``, or a JLC layer's role and value."""
    counts: Dict[str, int] = {}
    for group in svg.iter(f"{SVG}g"):
        layer = group.get("data-layer")
        if layer is None or layer == "marks":
            continue
        name = (
            layer
            if layer == "kicad"
            else f"{group.get('data-role')}={group.get('data-value')}"
        )
        counts[name] = sum(
            child.tag in (f"{SVG}rect", f"{SVG}ellipse") for child in group
        )
    return counts


def text(svg: ET.Element) -> str:
    return " ".join("".join(node.itertext()) for node in svg.iter(f"{SVG}text"))


def marks(svg: ET.Element, kind: str) -> List[ET.Element]:
    return [node for node in svg.iter() if node.get("data-mark") == kind]


def placed_by(part: PartResolution, value: str) -> List[Outline]:
    assert part.record is not None
    correction = parse_correction(value)
    assert correction is not None
    return place(jlc_pads(part.record), correction)


def lands_on(jlc: Outline, kicad: Sequence[Pad]) -> bool:
    """True when the JLC pad's centre sits inside the inner part of a KiCad pad of its number.

    The inner part is jlcfootprint's: CENTRE_TOLERANCE of the KiCad pad's half-size
    each way.
    """
    for pad in kicad:
        if pad.number != jlc.number:
            continue
        x, y, width, height = pad_geom(pad)
        if (
            abs(jlc.x - x) <= CENTRE_TOLERANCE * width / 2
            and abs(jlc.y - y) <= CENTRE_TOLERANCE * height / 2
        ):
            return True
    return False


# Where JLC's pads land under a correction


@pytest.mark.parametrize("reference", ["J108", "J115", "J119", "D22", "D23", "U41"])
def test_jlc_pads_land_on_kicad_pads_under_the_proposed_value(
    resolved: Resolution, reference: str
) -> None:
    part = resolution_of(resolved, reference)
    assert part.proposed, "an anchor part has a non-zero correction"

    placed = placed_by(part, part.proposed)

    assert placed
    missed = [p.number for p in placed if not lands_on(p, part.part.footprint.pads)]
    assert missed == []


def test_jlc_pads_miss_under_j115s_old_value(resolved: Resolution) -> None:
    part = resolution_of(resolved, "J115")

    placed = placed_by(part, J115_OLD)

    assert not any(lands_on(p, part.part.footprint.pads) for p in placed)


def test_the_old_value_puts_j115s_pads_two_header_lengths_along_it(
    resolved: Resolution,
) -> None:
    # The old value's Y has the wrong sign for the top side: JLC's pads shift by
    # twice 11.43 mm along the header and not at all across it.
    part = resolution_of(resolved, "J115")
    assert part.proposed is not None

    new = {p.number: p for p in placed_by(part, part.proposed)}
    old = {p.number: p for p in placed_by(part, J115_OLD)}

    assert old.keys() == new.keys()
    for number, pad in old.items():
        assert pad.x == pytest.approx(new[number].x, abs=1e-9)
        assert pad.y - new[number].y == pytest.approx(-22.86, abs=1e-9)


def test_place_turns_counter_clockwise_about_the_offset_origin() -> None:
    # KiCad's Y points down, so a counter-clockwise turn on screen carries +X to -Y.
    pad = Outline("1", 1.0, 0.0, 2.0, 1.0)

    [placed] = place([pad], Correction(10.0, 20.0, 90.0))

    assert (placed.x, placed.y) == pytest.approx((10.0, 19.0))
    assert (placed.width, placed.height, placed.angle) == (1.0, 2.0, 0.0)


def test_place_keeps_an_off_grid_turn_as_the_outlines_angle() -> None:
    [placed] = place([Outline("1", 0.0, 0.0, 2.0, 1.0)], Correction(0.0, 0.0, 30.0))

    assert (placed.width, placed.height) == (2.0, 1.0)
    assert placed.angle == pytest.approx(-30.0)


# Reading a correction as KiKit does


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("", Correction(0.0, 0.0, 0.0)),
        ("1.27;-11.43;270", Correction(1.27, -11.43, 270.0)),
        (" 0.5 ; 1 ;90", Correction(0.5, 1.0, 90.0)),
    ],
)
def test_a_correction_reads_as_kikit_reads_it(text: str, expected: Correction) -> None:
    assert parse_correction(text) == expected


@pytest.mark.parametrize("text", ["1;2", "1;2;3;4", "a;b;c", "1;nan;0", "1,2,90"])
def test_a_correction_kikit_would_refuse_reads_as_none(text: str) -> None:
    assert parse_correction(text) is None


# Reading JLC's pads from the cached record


def test_jlc_pads_are_millimetres_in_jlcs_frame(resolved: Resolution) -> None:
    # C2286's two pads, recorded in 10-mil canvas units: 2 at x -2.9528, 1 at +2.9532,
    # 3.1496 units square.
    record = resolution_of(resolved, "D8").record
    assert record is not None

    pads = {p.number: p for p in jlc_pads(record)}

    assert pads["1"].x == pytest.approx(2.9532 * 0.254)
    assert pads["2"].x == pytest.approx(-2.9528 * 0.254)
    assert pads["1"].width == pads["1"].height == pytest.approx(3.1496 * 0.254)


# Which pairs get an image, and in which order


def row(reference: str, status: str, current: str = "", new: str = "") -> Row:
    return Row(reference, new, status, "fits", "", current)


def test_the_pairs_needing_a_look_are_the_yellow_and_the_changed_ones(
    resolved: Resolution,
) -> None:
    assert keys(image_pairs(resolved)) == ATTENTION


def test_everything_adds_the_unchanged_green_pairs_after_them(
    resolved: Resolution,
) -> None:
    assert keys(image_pairs(resolved, everything=True)) == ATTENTION + UNCHANGED


def test_pairs_without_jlc_data_need_a_look(uncached: Resolution) -> None:
    pairs = image_pairs(uncached)

    assert {p.status for p in pairs} == {"unknown"}
    assert len(pairs) == len(ATTENTION + UNCHANGED)


def test_pairs_sort_red_unknown_conflict_yellow_changed_green_green() -> None:
    pairs = [
        Pair("F", "green", [], [row("R1", "green")]),
        Pair("F", "changed", [], [row("R2", "green", "", "1;0;0")]),
        Pair("F", "yellow", [], [row("R3", "yellow")]),
        Pair("F", "conflict", [], [row("R4", "conflict")]),
        Pair("F", "unknown", [], [row("R5", "unknown")]),
        Pair("F", "red", [], [row("R6", "green"), row("R7", "red")]),
    ]

    ordered = sorted(pairs, key=lambda pair: pair.rank)

    assert [p.lcsc for p in ordered] == [
        "red",
        "unknown",
        "conflict",
        "yellow",
        "changed",
        "green",
    ]
    assert ordered[0].status == "red", "a pair takes its worst part's status"


# File names


def test_image_names_are_safe_and_unique_for_every_pair() -> None:
    names = [
        image_name("Lib:Foo/Bar", "C1"),
        image_name("Lib:Foo/Bar", "C2"),
        image_name("Lib_Foo_Bar", "C1"),
        image_name("lib:foo/bar", "C1"),
        image_name("../..", "C1"),
    ]

    assert len({name.lower() for name in names}) == len(names)
    for name in names:
        assert re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*\.svg", name), name
    assert image_name("Lib:Foo/Bar", "C1") == names[0], "the same pair, the same name"


def test_a_long_footprint_name_gives_a_short_enough_file_name() -> None:
    assert len(image_name("Lib:" + "X" * 300, "C1")) <= 120


# The SVG


def test_an_svg_draws_kicads_pads_and_jlcs_under_both_values(
    resolved: Resolution,
) -> None:
    svg = drawing(pair_of(resolved, HEADER_2X10))

    assert layers(svg) == {
        "kicad": 20,
        "current=1.27;-11.43;270": 20,
        "new=1.27;11.43;270": 20,
    }
    assert svg.get("viewBox")


def test_the_title_names_the_pair_its_values_status_and_fit(
    resolved: Resolution,
) -> None:
    title = text(drawing(pair_of(resolved, HEADER_2X10)))

    for expected in (
        "J115, J119",
        "C7430406",
        HEADER_2X10,
        "1.27;-11.43;270",
        "1.27;11.43;270",
        "green",
        "fits",
    ):
        assert expected in title


def test_a_value_that_stays_is_drawn_once(resolved: Resolution) -> None:
    [d8] = [p for p in image_pairs(resolved) if p.lcsc == "C2286"]

    svg = drawing(d8)

    assert layers(svg) == {"kicad": 2, "current new=": 2}
    assert "yellow" in text(svg)
    assert "pin-1 marker" in text(svg), "the notes say why it is yellow"


def test_pin_1_and_jlcs_plus_pad_are_marked(resolved: Resolution) -> None:
    [d8] = [p for p in image_pairs(resolved) if p.lcsc == "C2286"]
    header = drawing(pair_of(resolved, HEADER_2X10))
    led = drawing(d8)

    assert len(marks(header, "kicad-pin1")) == 1
    assert len(marks(header, "jlc-pin1")) == 2, "one per JLC layer"
    assert marks(header, "jlc-plus") == []
    assert len(marks(led, "jlc-pin1")) == 1
    assert len(marks(led, "jlc-plus")) == 1


def test_a_pair_without_jlc_data_draws_kicads_pads_and_the_reason(
    uncached: Resolution,
) -> None:
    svg = drawing(pair_of(uncached, HEADER_2X10))

    assert layers(svg) == {"kicad": 20}
    assert "No JLC data: EasyEDA data not in the cache" in text(svg)
    assert "unknown" in text(svg)


def test_a_part_easyeda_has_no_footprint_for_draws_kicads_pads_and_the_reason(
    halspa: Project, tmp_path: Path
) -> None:
    # EasyEDA lacks R15's footprint document, so the cache holds a miss for C25804.
    network = RecordedEasyEda(absent=[RecordedEasyEda().puuid("C25804")])
    cache = Cache(str(tmp_path / "jlcfootprint-cache.db"))
    project = replace(halspa, parts=[the_part(halspa, "R15")])
    resolution = resolve_project(project, cache, fetch=fetcher(network))

    svg = drawing(pair_of(resolution, "Resistor_SMD:R_0603_1608Metric"))

    assert layers(svg) == {"kicad": 2}
    assert "No JLC data: EasyEDA has no footprint (none)" in text(svg)
    assert "unknown" in text(svg)


def test_a_current_value_kikit_cannot_read_is_named_not_drawn(
    resolved: Resolution,
) -> None:
    u41 = resolution_of(resolved, "U41")
    broken = replace(u41, part=replace(u41.part, correction="0;0"))
    subset = only(resolved, ["U41"])
    subset.parts = [broken]

    svg = drawing(pair_of(subset, "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm"))

    assert layers(svg) == {"kicad": 8, "new=0;0;270": 8}
    assert "current value 0;0 cannot be read" in text(svg)


def test_every_svg_is_xml_with_readable_text_and_strokes(
    resolved: Resolution,
) -> None:
    for pair in image_pairs(resolved, everything=True):
        svg = drawing(pair)

        assert svg.tag == f"{SVG}svg"
        sizes = [float(n.get("font-size", "0")) for n in svg.iter(f"{SVG}text")]
        assert min(sizes) >= 9, pair.footprint
        strokes = [float(w) for n in svg.iter() if (w := n.get("stroke-width"))]
        assert min(strokes) >= 1, pair.footprint


# Writing the directory


class IndexReader(HTMLParser):
    """The index's table rows as cell texts, and the files it links."""

    def __init__(self) -> None:
        super().__init__()
        self.rows: List[List[str]] = []
        self.links: List[str] = []
        self.cell: Optional[List[str]] = None

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        if tag == "tr":
            self.rows.append([])
        elif tag == "td":
            self.cell = []
        elif tag == "a":
            self.links.extend(v for k, v in attrs if k == "href" and v)

    def handle_endtag(self, tag: str) -> None:
        if tag == "td" and self.cell is not None:
            self.rows[-1].append(" ".join("".join(self.cell).split()))
            self.cell = None

    def handle_data(self, data: str) -> None:
        if self.cell is not None:
            self.cell.append(data)


def read_index(directory: Path) -> IndexReader:
    reader = IndexReader()
    reader.feed((directory / "index.html").read_text("utf-8"))
    return reader


def test_one_changed_pair_writes_one_svg_and_an_index_linking_it(
    resolved: Resolution, tmp_path: Path
) -> None:
    # J108 and U41 are green and keep their values; J115 and J119 change.
    subset = only(resolved, ["J108", "J115", "J119", "U41"])
    directory = tmp_path / "new" / "images"

    written = write_images(directory, subset, everything=False, title="halspa")

    name = image_name(HEADER_2X10, "C7430406")
    assert written == 1
    assert sorted(p.name for p in directory.iterdir()) == sorted([name, "index.html"])
    assert read_index(directory).links == [name]
    ET.parse(directory / name)


def test_everything_writes_one_svg_per_pair(
    resolved: Resolution, tmp_path: Path
) -> None:
    written = write_images(tmp_path, resolved, everything=True, title="halspa")

    names = {image_name(f, lcsc) for f, lcsc, _ in ATTENTION + UNCHANGED}
    assert written == len(names)
    assert {p.name for p in tmp_path.iterdir()} == names | {"index.html"}
    assert set(read_index(tmp_path).links) == names


def test_the_index_lists_each_pair_in_order_with_status_references_and_values(
    resolved: Resolution, tmp_path: Path
) -> None:
    write_images(tmp_path, resolved, everything=False, title="halspa")

    rows = [r for r in read_index(tmp_path).rows if r]

    assert [r[:2] for r in rows] == [
        ["yellow", "D8"],
        ["green", "D22, D23"],
        ["green", "J115, J119"],
    ]
    assert "1.27;-11.43;270 → 1.27;11.43;270" in rows[2]
    assert "none → 0.055;0;180" in rows[1]


def test_parts_holding_different_values_get_a_layer_and_a_listing_each(
    resolved: Resolution, tmp_path: Path
) -> None:
    # J119 made to hold another value than J115; both get the same new one.
    other = "0;0;90"
    j115, j119 = resolution_of(resolved, "J115"), resolution_of(resolved, "J119")
    subset = only(resolved, ["J115", "J119"])
    subset.parts = [j115, replace(j119, part=replace(j119.part, correction=other))]

    svg = drawing(pair_of(subset, HEADER_2X10))
    write_images(tmp_path, subset, everything=False, title="halspa")

    assert layers(svg) == {
        "kicad": 20,
        f"current={J115_OLD}": 20,
        f"current={other}": 20,
        "new=1.27;11.43;270": 20,
    }
    title = text(svg)
    assert f"current: {J115_OLD} (J115); {other} (J119)" in title
    assert f"JLC pads under the current value {J115_OLD} (J115)" in title
    assert f"JLC pads under the current value {other} (J119)" in title
    [row] = [r for r in read_index(tmp_path).rows if r]
    assert f"{J115_OLD} (J115); {other} (J119) → 1.27;11.43;270" in row


def test_a_pair_of_many_parts_names_six_and_counts_the_rest(
    resolved: Resolution,
) -> None:
    r15 = resolution_of(resolved, "R15")
    references = [f"R{n}" for n in range(1, 11)]
    pair = Pair(
        r15.part.footprint.name,
        r15.part.lcsc,
        [replace(r15, part=replace(r15.part, reference=r)) for r in references],
        [row(r, "green") for r in references],
    )
    index = IndexReader()
    index.feed(render_index([pair], "halspa"))

    named = "R1, R2, R3, R4, R5, R6 and 4 more"
    assert f"{named} · C25804" in text(drawing(pair))
    [cells] = [r for r in index.rows if r]
    assert cells[1] == named


def test_writing_overwrites_images_by_name_and_deletes_nothing_else(
    resolved: Resolution, tmp_path: Path
) -> None:
    name = image_name(HEADER_2X10, "C7430406")
    (tmp_path / "notes.txt").write_text("mine", "utf-8")
    (tmp_path / "old.svg").write_text("<svg/>", "utf-8")
    (tmp_path / name).write_text("stale", "utf-8")

    write_images(tmp_path, resolved, everything=False, title="halspa")

    assert (tmp_path / "notes.txt").read_text("utf-8") == "mine"
    assert (tmp_path / "old.svg").read_text("utf-8") == "<svg/>"
    assert ET.parse(tmp_path / name).getroot().tag == f"{SVG}svg"
