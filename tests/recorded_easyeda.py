"""EasyEDA answering from recorded responses, and the fixture paths, for the tests."""

from functools import partial
import json
from pathlib import Path
from typing import Dict, List, NoReturn, Optional, Sequence, Set, TypedDict, Union

import pytest

from jlcpcb_corrections._vendor.jlcfootprint.easyeda_client import (
    DEVICES_URL,
    DOCUMENT_URL,
    EasyEdaClient,
)
from jlcpcb_corrections.resolve import Fetch, FetchProgress, Wait, fetch_missing

FIXTURES = Path(__file__).parent / "fixtures"
EASYEDA = FIXTURES / "easyeda"
HALSPA = FIXTURES / "resolve"
READER = FIXTURES / "reader"
FINAL_HTTP_ERROR = 418  # a status the client neither retries nor backs off on
RATE_LIMITED = 429  # a status the client backs off on, then asks again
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
        refusals: int = 0,
        failing_lookup: Union[int, Exception, None] = None,
    ) -> None:
        recorded = json.loads((EASYEDA / "devices.json").read_text("utf-8"))
        self.devices: List[RecordedDevice] = recorded["body"]["result"]
        self.requests: List[str] = []
        # Document uuids answered with a final HTTP error ("*" for every one), that
        # EasyEDA lacks, or that it serves unreadable.
        self.failing: Set[str] = set(failing)
        self.absent: Set[str] = set(absent)
        self.unreadable: Set[str] = set(unreadable)
        self.refusals = refusals  # how many requests, from the first, get HTTP 429
        # The HTTP status every batch lookup is answered with, or what it raises.
        self.failing_lookup = failing_lookup

    def _refused(self) -> bool:
        if self.refusals:
            self.refusals -= 1
            return True
        return False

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
        if self._refused():
            return Response(RATE_LIMITED)
        if isinstance(self.failing_lookup, Exception):
            raise self.failing_lookup
        if self.failing_lookup is not None:
            return Response(self.failing_lookup)
        found = [d for d in self.devices if d["product_code"] in codes]
        return Response(body={"success": True, "code": 0, "result": found})

    def get(self, url: str, headers: Dict[str, str], timeout: float) -> Response:
        uuid = url.rsplit("/", 1)[1]
        assert url == DOCUMENT_URL.format(uuid=uuid)
        self.requests.append(f"document {uuid}")
        if self._refused():
            return Response(RATE_LIMITED)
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


def no_wait(seconds: float) -> bool:
    """A backoff that ends at once, never asked to stop."""
    return False


def fetcher(
    network: RecordedEasyEda,
    progress: Optional[List[FetchProgress]] = None,
    wait: Wait = no_wait,
) -> Fetch:
    """fetch_missing on the recorded network, paced by a clock that runs ahead."""
    return partial(
        fetch_missing,
        client=network.client(),
        progress=None if progress is None else progress.append,
        clock=RacingClock(),
        wait=wait,
    )
