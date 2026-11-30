"""Tests for the review images: where JLC's pads land, the SVGs and the index."""

from typing import List, Sequence

import pytest

from jlcpcb_corrections._vendor.jlcfootprint.cache import Cache
from jlcpcb_corrections._vendor.jlcfootprint.fit import CENTRE_TOLERANCE
from jlcpcb_corrections._vendor.jlcfootprint.geometry import Pad, pad_geom
from jlcpcb_corrections.project import Project, read_project
from jlcpcb_corrections.resolve import PartResolution, Resolution, resolve_project
from jlcpcb_corrections.svg import Correction, Outline, jlc_pads, parse_correction, place

from .recorded_easyeda import HALSPA, RecordedEasyEda, fetcher

J115_OLD = "1.27;-11.43;270"  # HALSPA's value, set for released KiKit's bottom frame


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
