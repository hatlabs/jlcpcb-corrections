"""Tests that the vendored components load and work under this package."""

import importlib
from pathlib import Path
import pkgutil
import socket
import sys
from typing import TYPE_CHECKING, Dict, List, NoReturn, Union

import pytest

if TYPE_CHECKING:
    from jlcpcb_corrections._vendor.jlcfootprint.geometry import Pad

FIXTURES = Path(__file__).parent / "fixtures"
JLCFOOTPRINT = "jlcpcb_corrections._vendor.jlcfootprint"
# The modules later units call into; a re-vendored snapshot must still have them.
WIRED_MODULES = {"boardfile", "cache", "easyeda_client", "resolving", "worker"}
EASYEDA_UNIT_MM = 0.254


@pytest.fixture
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: object, **kwargs: object) -> NoReturn:
        raise AssertionError("network access attempted")

    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


@pytest.fixture
def fresh_jlcfootprint(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unload the vendored package so the test imports it anew; teardown restores it."""
    for name in list(sys.modules):
        if name == JLCFOOTPRINT or name.startswith(JLCFOOTPRINT + "."):
            monkeypatch.delitem(sys.modules, name)
    assert "pcbnew" not in sys.modules


def test_every_jlcfootprint_module_imports_without_pcbnew(
    fresh_jlcfootprint: None, no_network: None
) -> None:
    package = importlib.import_module(JLCFOOTPRINT)
    names = {info.name for info in pkgutil.iter_modules(package.__path__)}
    for name in sorted(names):
        importlib.import_module(f"{JLCFOOTPRINT}.{name}")

    assert WIRED_MODULES <= names
    assert "pcbnew" not in sys.modules
    assert "wx" not in sys.modules


def _chip_pads_mm() -> List["Pad"]:
    from jlcpcb_corrections._vendor.jlcfootprint.geometry import Pad

    return [
        Pad(number="1", x=-0.825, y=0.0, width=0.8, height=0.95),
        Pad(number="2", x=0.825, y=0.0, width=0.8, height=0.95),
    ]


def _raw_pad(number: str, x_mm: float) -> Dict[str, Union[str, float]]:
    """One pad in EasyEDA's raw canvas units (10 mil), as the cache stores it."""
    return {
        "number": number,
        "x": x_mm / EASYEDA_UNIT_MM,
        "y": 0.0,
        "w": 0.8 / EASYEDA_UNIT_MM,
        "h": 0.95 / EASYEDA_UNIT_MM,
        "rotation": 0.0,
        "shape": "RECT",
        "layer": "1",
        "hole": 0.0,
    }


def test_resolve_record_judges_a_matching_chip_offline(
    fresh_jlcfootprint: None, no_network: None
) -> None:
    from jlcpcb_corrections._vendor.jlcfootprint.easyeda_parse import ComponentRecord
    from jlcpcb_corrections._vendor.jlcfootprint.resolving import resolve_record

    record = ComponentRecord(
        lcsc="C0",
        status="ok",
        package_name="R0603",
        pads=[_raw_pad("1", -0.825), _raw_pad("2", 0.825)],
    )

    verdict = resolve_record(
        _chip_pads_mm(), "Resistor_SMD:R_0603_1608Metric", record
    )

    assert (verdict.status, verdict.rotation) == ("green", 0)
    assert verdict.origin == pytest.approx((0.0, 0.0), abs=1e-6)
    assert "pcbnew" not in sys.modules


def test_resolve_record_without_easyeda_data_is_unknown(
    fresh_jlcfootprint: None, no_network: None
) -> None:
    from jlcpcb_corrections._vendor.jlcfootprint.easyeda_parse import ComponentRecord
    from jlcpcb_corrections._vendor.jlcfootprint.resolving import resolve_record

    verdict = resolve_record(
        _chip_pads_mm(),
        "Resistor_SMD:R_0603_1608Metric",
        ComponentRecord(lcsc="C0", status="none"),
    )

    assert verdict.status == "unknown"
    assert verdict.rotation is None
    assert verdict.origin is None


def test_kikit_sexpr_round_trips_a_schematic_byte_for_byte() -> None:
    from jlcpcb_corrections._vendor.kikit_sexpr import parseSexprF

    path = FIXTURES / "kikit_bottom_sheet.kicad_sch"
    with path.open(encoding="utf-8", newline="") as source:
        tree = parseSexprF(source)

    assert str(tree).encode("utf-8") == path.read_bytes()


def test_kikit_sexpr_exposes_symbol_properties() -> None:
    from jlcpcb_corrections._vendor.kikit_sexpr import (
        Atom,
        SExpr,
        findNode,
        parseSexprF,
    )

    path = FIXTURES / "kikit_bottom_sheet.kicad_sch"
    with path.open(encoding="utf-8", newline="") as source:
        tree = parseSexprF(source)

    symbol = findNode(tree.items, "symbol")
    assert symbol is not None
    properties: Dict[str, str] = {}
    for node in symbol.items:
        if isinstance(node, SExpr) and node[0] == "property":
            name, value = node[1], node[2]
            assert isinstance(name, Atom) and isinstance(value, Atom)
            properties[name.value] = value.value

    assert properties["Reference"] == "R3"
    assert properties["LCSC"] == "LCSC_R3/R4"
