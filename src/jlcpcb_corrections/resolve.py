"""Resolve each part with jlcfootprint and turn its verdict into a correction value.

EasyEDA's data comes from jlcfootprint's per-user cache; what the cache lacks is
fetched first through jlcfootprint's client and worker, drained on this thread.
Each part's KiCad pads are then judged against the cached record, and a green or
yellow verdict gives the ``JLCPCB_CORRECTION`` value ``x;y;rotation``.

KiKit places a part's CPL point at the footprint origin plus the correction's
offset turned by the footprint's rotation, with the offset in the footprint's
component-side frame on both board sides (KiKit's bottom-side frame fix).  JLC
puts its package origin on that point, so the offset is where JLC's origin sits
in the footprint frame: ``Verdict.origin``, which is in the same frame (KiCad's
Y down, a bottom-side footprint mirrored back).  The rotation is the verdict's
CPL rotation.  One value therefore holds for a part on either side.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import os
from pathlib import Path
import time
from typing import (
    Callable,
    Dict,
    Iterable,
    List,
    NamedTuple,
    Optional,
    Sequence,
    Set,
    Tuple,
)

from ._vendor.jlcfootprint import cache as cache_file
from ._vendor.jlcfootprint.cache import Cache
from ._vendor.jlcfootprint.easyeda_client import (
    FOOTPRINT,
    SYMBOL,
    Document,
    EasyEdaClient,
    Lookup,
)
from ._vendor.jlcfootprint.easyeda_parse import ComponentRecord, FootprintRecord
from ._vendor.jlcfootprint.resolver import APPLIED_STATUSES, Verdict
from ._vendor.jlcfootprint.resolving import resolve_record
from ._vendor.jlcfootprint.worker import MAX_CONSECUTIVE_FAILURES, FetchWorker
from .project import Part, Project
from .schematic import Schematic, SymbolNode

DECIMALS = 3  # millimetres to the micron, so pitch fractions such as 1.905 stay exact
# Offsets smaller than this are land-pattern noise below typical pick-and-place
# accuracy (about 0.025 to 0.05 mm); they are written as zero.
DEAD_BAND_MM = 0.05
CACHE_DIRECTORY = "jlcpcb-corrections"


class FetchProgress(NamedTuple):
    """What is still queued, reported after each answer and when a backoff starts."""

    lookups: int  # LCSC numbers waiting for the batch lookup
    footprints: int  # footprint documents waiting
    symbols: int  # symbol documents waiting
    requests: int  # requests made so far, retries included
    seconds: float  # a rough estimate of the time the queued requests take
    # The seconds a failed EasyEDA request makes the fetch wait before asking again; 0
    # when it is not waiting.
    backoff: float = 0.0


ProgressCallback = Callable[[FetchProgress], None]
# A stop-aware sleep: waits up to the seconds given, True when asked to stop.
Wait = Callable[[float], bool]


# What a part left unfetched comes out as, in both fetch-failure messages.
UNFETCHED = "unknown until the next run"


@dataclass
class FetchOutcome:
    """What one fetch did."""

    requests: int
    # Set when the worker's breaker tripped: what is still queued was not fetched.
    stopped: Optional[str] = None
    # Lookups and documents that failed, their parts left unknown; a part EasyEDA
    # has nothing for, or serves unreadable, is an answer and not counted.
    failed: int = 0
    last_error: str = ""  # the last failure's text; "" when none failed

    @property
    def error(self) -> Optional[str]:
        """Why parts were left unfetched, for the user; None when nothing failed."""
        if self.stopped is not None:
            return self.stopped
        if self.failed:
            return (
                f"EasyEDA requests failed: {self.failed} (last: {self.last_error}); "
                f"their parts are {UNFETCHED}"
            )
        return None


# fetch_missing's shape: fetch what the cache lacks for the LCSC numbers given.
Fetch = Callable[[Cache, Sequence[str]], FetchOutcome]


@dataclass
class PartResolution:
    """One part's verdict and the correction it gives."""

    part: Part
    # EasyEDA's data as cached, the JLC pads among it (raw, see
    # ``geometry.easyeda_pads_to_mm``); None when the cache lacks some of it.
    record: Optional[ComponentRecord]
    verdict: Verdict
    # The correction to write: "" when none is needed, None when the verdict
    # gives no value (red or unknown) and the field is left as it is.
    proposed: Optional[str]


@dataclass
class SymbolGroup:
    """Symbol nodes that must carry one correction, and the references they place.

    A reference's correction may be read from any of its unit nodes, and a node
    shared by several references (a sheet placed more than once) is read for each
    of them, so the nodes linked through references form one group: either every
    node gets the same value or none is written.
    """

    nodes: List[SymbolNode]  # in schematic order
    references: List[str]  # every reference placed through the nodes, checked or not
    # Each value the checked references propose, None for no value (a red or
    # unknown verdict), with the references proposing it.
    values: Dict[Optional[str], List[str]]

    @property
    def conflict(self) -> bool:
        """Return True when the checked references do not all propose one value.

        A value beside no value is a conflict too: writing the value would correct
        a part whose own verdict gave none.
        """
        return len(self.values) > 1

    @property
    def proposed(self) -> Optional[str]:
        """Return the value to write, or None on a conflict or when there is none."""
        if self.conflict:
            return None
        [value] = self.values
        return value


@dataclass
class Resolution:
    """Every part's resolution, the symbol groups and what fetching did."""

    parts: List[PartResolution]
    groups: List[SymbolGroup]
    fetch: Optional[FetchOutcome]  # None when run offline


def format_correction(x: float, y: float, rotation: int) -> str:
    """Return ``x;y;rotation`` with millimetres to three decimals, or "" for zero.

    Each offset under :data:`DEAD_BAND_MM` is written as zero.
    """
    offsets = [_millimetres(0.0 if abs(v) < DEAD_BAND_MM else v) for v in (x, y)]
    if offsets == ["0", "0"] and rotation % 360 == 0:
        return ""
    return ";".join(offsets + [str(rotation % 360)])


def _millimetres(value: float) -> str:
    text = f"{round(value, DECIMALS):.{DECIMALS}f}".rstrip("0").rstrip(".")
    return "0" if text == "-0" else text


def default_cache_path() -> Path:
    """Return the per-user cache file: under ``$XDG_CACHE_HOME``, else ``~/.cache``."""
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / CACHE_DIRECTORY / cache_file.FILENAME


def open_cache(path: Path) -> Cache:
    """Open the cache file at ``path``, creating its directory."""
    path.parent.mkdir(parents=True, exist_ok=True)
    return Cache(str(path))


def correction_value(verdict: Verdict) -> Optional[str]:
    """Return the correction a verdict gives, or None when it gives none."""
    origin, rotation = verdict.origin, verdict.rotation
    if verdict.status not in APPLIED_STATUSES or origin is None or rotation is None:
        return None
    return format_correction(origin[0], origin[1], rotation)


def fetch_missing(
    cache: Cache,
    codes: Sequence[str],
    client: Optional[EasyEdaClient] = None,
    progress: Optional[ProgressCallback] = None,
    clock: Callable[[], float] = time.monotonic,
    wait: Optional[Wait] = None,
) -> FetchOutcome:
    """Fetch from EasyEDA what the cache lacks for ``codes``, on this thread.

    The lookup, footprint and symbol answers go into ``cache`` as they arrive.  A
    failed request stores nothing, so the part is asked for again next time; the
    outcome counts it.
    ``clock`` paces the requests; tests give one that runs ahead.  ``wait``, when
    given, sleeps through EasyEDA's backoffs in place of the worker; tests give one
    that returns at once.
    """
    return _Fetch(cache, client or EasyEdaClient(), progress, clock, wait).run(codes)


class _Fetch:
    """One fetch: the worker and the handlers that feed the cache."""

    def __init__(
        self,
        cache: Cache,
        client: EasyEdaClient,
        progress: Optional[ProgressCallback],
        clock: Callable[[], float],
        wait: Optional[Wait],
    ) -> None:
        self.cache = cache
        self.client = client
        self.progress = progress
        # The LCSC numbers waiting on each footprint and each symbol document.
        self.footprint_parts: Dict[str, Set[str]] = defaultdict(set)
        self.symbol_parts: Dict[str, Set[str]] = defaultdict(set)
        self.failed = 0
        self.last_error = ""
        self.stopped: Optional[str] = None
        self.worker = FetchWorker(
            lookup=client.search_by_codes,
            fetch=self._fetch_document,
            on_lookup=self._on_lookup,
            on_document=self._on_document,
            on_tripped=self._on_tripped,
            clock=clock,
        )
        self.wait = wait or self.worker.wait_for
        client.acquire = self.worker.acquire
        client.wait = self._back_off

    def run(self, codes: Sequence[str]) -> FetchOutcome:
        requests_before = self.client.requests
        for code in dict.fromkeys(codes):
            needed = self.cache.needs(code)
            if "lookup" in needed:
                self.worker.enqueue_lookups([code])
            elif needed:
                cached = self.cache.part(code)
                assert cached is not None, "a part needing documents has a row"
                record = cached.record
                self._queue_documents(code, record.puuid, record.symbol_uuid, needed)
        self._report()
        self.worker.run_pending()
        return FetchOutcome(
            self.client.requests - requests_before,
            self.stopped,
            self.failed,
            self.last_error,
        )

    def _queue_documents(
        self, lcsc: str, puuid: str, symbol_uuid: str, needed: Set[str]
    ) -> None:
        if "footprint" in needed:
            self.footprint_parts[puuid].add(lcsc)
            self.worker.enqueue_documents([(FOOTPRINT, puuid)])
        if "symbol" in needed:
            self.symbol_parts[symbol_uuid].add(lcsc)
            self.worker.enqueue_documents([(SYMBOL, symbol_uuid)])

    def _fetch_document(self, kind: str, uuid: str) -> Document:
        if kind == FOOTPRINT:
            return self.client.fetch_footprint(uuid)
        return self.client.fetch_symbol(uuid)

    def _on_lookup(self, codes: List[str], lookup: Lookup) -> None:
        if lookup.failed:
            self._failure(lookup.error)
        else:
            for hit in lookup.devices.hits.values():
                self.cache.store_lookup(
                    hit.lcsc, hit.symbol_uuid, hit.puuid, package_name=hit.package_name
                )
                self._queue_documents(
                    hit.lcsc, hit.puuid, hit.symbol_uuid, self.cache.needs(hit.lcsc)
                )
            for code in lookup.devices.missing:
                self.cache.store_lookup_miss(code)
        self._report()

    def _on_document(self, kind: str, uuid: str, document: Document) -> None:
        record = document.record
        if isinstance(record, FootprintRecord):
            if record.status == "ok":
                self.cache.store_footprint(record)
            elif record.status == "none" or document.unreadable:
                # Nothing to align: the parts waiting on it are stored as EasyEDA
                # having nothing for them, asked again after the cache's 30 days.
                for lcsc in self.footprint_parts.pop(uuid, set()):
                    self.cache.store_lookup_miss(lcsc)
            else:
                self._failure(record.error)
        else:
            for lcsc in self.symbol_parts.pop(uuid, set()):
                self.cache.store_symbol(lcsc, record, unreadable=document.unreadable)
            if document.failed and not document.unreadable:
                self._failure(record.error)
        self._report()

    def _failure(self, error: str) -> None:
        self.failed += 1
        self.last_error = error

    def _on_tripped(self, message: str) -> None:
        self.stopped = (
            f"EasyEDA fetching stopped after {MAX_CONSECUTIVE_FAILURES} failed "
            f"requests in a row (last: {self.last_error}); parts not fetched are "
            f"{UNFETCHED}"
        )

    def _back_off(self, seconds: float) -> bool:
        """The client's wait after a failed request: reported, then slept through."""
        self._report(backoff=seconds)
        return self.wait(seconds)

    def _report(self, backoff: float = 0.0) -> None:
        if self.progress is None:
            return
        counts = self.worker.counts()
        self.progress(
            FetchProgress(
                lookups=counts["lookups"],
                footprints=counts["footprints"],
                symbols=counts["symbols"],
                requests=self.client.requests,
                seconds=self.worker.estimate_seconds(),
                backoff=backoff,
            )
        )


def resolve_parts(parts: Iterable[Part], cache: Cache) -> List[PartResolution]:
    """Judge each part against its cached EasyEDA record; never fetches."""
    records: Dict[str, Tuple[Optional[ComponentRecord], Set[str]]] = {}
    resolutions: List[PartResolution] = []
    for part in parts:
        if part.lcsc not in records:
            records[part.lcsc] = _cached_record(cache, part.lcsc)
        record, missing = records[part.lcsc]
        if record is None:
            verdict = Verdict().unresolved(
                "unknown",
                "no_data",
                f"EasyEDA data not in the cache: {', '.join(sorted(missing))}",
            )
        else:
            footprint = part.footprint
            verdict = resolve_record(
                footprint.pads, footprint.name, record, footprint.courtyard
            )
        resolutions.append(
            PartResolution(part, record, verdict, correction_value(verdict))
        )
    return resolutions


def _cached_record(
    cache: Cache, lcsc: str
) -> Tuple[Optional[ComponentRecord], Set[str]]:
    """The part's record when the cache holds all of it, else None and what is missing."""
    missing = cache.needs(lcsc)
    cached = None if missing else cache.part(lcsc)
    return (None if cached is None else cached.record), missing


def resolve_project(
    project: Project,
    cache: Cache,
    offline: bool = False,
    fetch: Fetch = fetch_missing,
) -> Resolution:
    """Fetch what the cache lacks, unless ``offline``, and resolve every part.

    ``fetch`` is :func:`fetch_missing` or the same with its options bound (a
    client, a progress callback).
    """
    fetched = None
    if not offline:
        fetched = fetch(cache, [part.lcsc for part in project.parts])
    parts = resolve_parts(project.parts, cache)
    return Resolution(
        parts=parts, groups=group_by_symbol(parts, project.schematic), fetch=fetched
    )


def group_by_symbol(
    parts: Iterable[PartResolution], schematic: Schematic
) -> List[SymbolGroup]:
    """Group the checked parts' symbol nodes and settle each group's value.

    Every node linked to a checked reference is in exactly one group, with every
    reference it places; references that are not checked propose nothing.
    """
    nodes_of: Dict[str, List[SymbolNode]] = defaultdict(list)
    references_of: Dict[SymbolNode, List[str]] = defaultdict(list)
    node_order: Dict[SymbolNode, int] = {}
    for instance in schematic.instances:
        node, reference = instance.symbol, instance.reference
        node_order.setdefault(node, len(node_order))
        if node not in nodes_of[reference]:
            nodes_of[reference].append(node)
        if reference not in references_of[node]:
            references_of[node].append(reference)
    proposals: Dict[str, List[Optional[str]]] = defaultdict(list)
    for part in parts:
        proposals[part.part.reference].append(part.proposed)

    groups: List[SymbolGroup] = []
    grouped: Set[SymbolNode] = set()
    for start in proposals:
        nodes = _linked_nodes(start, nodes_of, references_of, grouped)
        if not nodes:
            continue
        nodes.sort(key=node_order.__getitem__)
        references = list(dict.fromkeys(r for n in nodes for r in references_of[n]))
        values: Dict[Optional[str], List[str]] = defaultdict(list)
        for reference in references:
            for value in dict.fromkeys(proposals.get(reference, [])):
                values[value].append(reference)
        groups.append(SymbolGroup(nodes, references, dict(values)))
    return groups


def _linked_nodes(
    start: str,
    nodes_of: Dict[str, List[SymbolNode]],
    references_of: Dict[SymbolNode, List[str]],
    grouped: Set[SymbolNode],
) -> List[SymbolNode]:
    """The nodes reachable from reference ``start`` not yet grouped; marks them grouped."""
    found: List[SymbolNode] = []
    pending = [start]
    while pending:
        for node in nodes_of[pending.pop()]:
            if node not in grouped:
                grouped.add(node)
                found.append(node)
                pending.extend(references_of[node])
    return found
