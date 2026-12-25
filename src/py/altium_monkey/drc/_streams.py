"""Parsers for Altium DRC option and waived-violation OLE streams."""

from __future__ import annotations

import struct
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from altium_monkey.altium_pcbdoc import AltiumPcbDoc

# Rules6 rule-kind leader ordinals mapped to canonical Rules6 tokens.
_RULE_KIND_BY_ORDINAL: dict[int, str] = {
    0: "Clearance",
    1: "ParallelSegment",
    2: "Width",
    3: "Length",
    4: "MatchedLengths",
    5: "StubLength",
    6: "PlaneConnect",
    7: "RoutingTopology",
    8: "RoutingPriority",
    9: "RoutingLayers",
    10: "RoutingCorners",
    11: "RoutingVias",
    12: "PlaneClearance",
    13: "SolderMaskExpansion",
    14: "PasteMaskExpansion",
    15: "ShortCircuit",
    16: "UnRoutedNet",
    17: "ViasUnderSMD",
    18: "MaximumViaCount",
    19: "MinimumAnnularRing",
    20: "PolygonConnect",
    21: "AcuteAngle",
    22: "RoomDefinition",
    23: "SMDToCorner",
    24: "ComponentClearance",
    25: "ComponentOrientations",
    26: "PermittedLayers",
    27: "NetsToIgnore",
    28: "SignalStimulus",
    29: "OvershootFalling",
    30: "OvershootRising",
    31: "UndershootFalling",
    32: "UndershootRising",
    33: "MaxMinImpedance",
    34: "SignalTopValue",
    35: "SignalBaseValue",
    36: "FlightTimeRising",
    37: "FlightTimeFalling",
    38: "LayerStack",
    39: "SlopeRising",
    40: "SlopeFalling",
    41: "SupplyNets",
    42: "HoleSize",
    43: "FabricationTestpoint",
    44: "FabricationTestPointUsage",
    45: "UnConnectedPin",
    46: "SMDToPlane",
    47: "SMDNeckDown",
    48: "LayerPairs",
    49: "FanoutControl",
    50: "Height",
    51: "DiffPairsRouting",
    52: "HoleToHoleClearance",
    53: "MinimumSolderMaskSliver",
    54: "SilkToSolderMaskClearance",
    55: "SilkToSilkClearance",
    56: "NetAntennae",
    57: "AssemblyTestpoint",
    58: "AssemblyTestPointUsage",
    59: "SilkToBoardRegionClearance",
    60: "SMDEntry",
    62: "UnpouredPolygon",
    63: "BoardOutlineClearance",
    64: "BackDrilling",
    65: "Creepage",
    66: "ReturnPath",
    67: "RoutingNeckDown",
    68: "WireBonding",
    69: "ZAxisClearance",
}


@dataclass(frozen=True, slots=True)
class DrcBoardOptions:
    """Batch and online DRC settings parsed from `Design Rule Checker Options6`."""

    present: bool = False
    batch_rule_kinds: tuple[str, ...] = ()
    online_rule_kinds: tuple[str, ...] = ()
    max_violation_count: int | None = None
    verify_shorting_copper: bool = False
    internal_plane_warnings: bool = False

    def allows_batch_rule_kind(self, rule_kind: str) -> bool:
        if not self.present:
            return True
        folded = rule_kind.strip().casefold()
        return any(k.casefold() == folded for k in self.batch_rule_kinds)

    def to_dict(self) -> dict[str, object]:
        return {
            "present": self.present,
            "batch_rule_kinds": list(self.batch_rule_kinds),
            "online_rule_kinds": list(self.online_rule_kinds),
            "max_violation_count": self.max_violation_count,
            "verify_shorting_copper": self.verify_shorting_copper,
            "internal_plane_warnings": self.internal_plane_warnings,
        }


@dataclass(frozen=True, slots=True)
class WaivedViolationEntry:
    """One waived violation record parsed from `WaivedViolations/Data`."""

    rule_index: int | None
    prim1_kind: str
    prim1_index: int | None
    prim2_kind: str
    prim2_index: int | None
    created_at: str = ""
    author_title: str = ""
    comment: str = ""


def _iter_length_prefixed_pipe_records(raw: bytes) -> list[dict[str, str]]:
    """Decode u32-length-prefixed NUL-terminated pipe-delimited text records."""
    records: list[dict[str, str]] = []
    pos = 0
    total = len(raw)
    while pos + 4 <= total:
        (length,) = struct.unpack_from("<I", raw, pos)
        pos += 4
        if length == 0 or pos + length > total:
            break
        chunk = raw[pos : pos + length].rstrip(b"\x00")
        pos += length
        text = chunk.decode("cp1252", errors="replace")
        props: dict[str, str] = {}
        for part in text.split("|"):
            if "=" in part:
                key, value = part.split("=", 1)
                k = key.strip().upper()
                if k:
                    props[k] = value.strip()
        if props:
            records.append(props)
    return records


def _parse_rule_ordinals(raw: str) -> tuple[str, ...]:
    out: list[str] = []
    seen: set[str] = set()
    for token in raw.split(","):
        t = token.strip()
        if not t:
            continue
        try:
            ord_val = int(t)
        except ValueError:
            continue
        name = _RULE_KIND_BY_ORDINAL.get(ord_val)
        if name is not None and name not in seen:
            seen.add(name)
            out.append(name)
    return tuple(out)


def _parse_opt_int(raw: str | None) -> int | None:
    if raw is None or not raw.strip():
        return None
    try:
        return int(raw.strip())
    except ValueError:
        return None


def _parse_bool(raw: str | None) -> bool:
    return (raw or "").strip().upper() == "TRUE"


def _lookup_stream_caseless(raw_streams: Mapping[str, bytes], target: str) -> bytes:
    exact = raw_streams.get(target)
    if exact is not None:
        return exact
    folded = target.casefold()
    for key, val in raw_streams.items():
        if key.casefold() == folded:
            return val
    return b""


def parse_drc_board_options(pcbdoc: AltiumPcbDoc) -> DrcBoardOptions:
    """Parse `Design Rule Checker Options6/Data` (reading even if `Header == 0`)."""
    raw_streams: Mapping[str, bytes] = getattr(pcbdoc, "_raw_streams", {})
    data = _lookup_stream_caseless(raw_streams, "Design Rule Checker Options6/Data")
    if not data:
        return DrcBoardOptions(present=False)
    records = _iter_length_prefixed_pipe_records(data)
    if not records:
        return DrcBoardOptions(present=False)
    props = records[0]
    return DrcBoardOptions(
        present=True,
        batch_rule_kinds=_parse_rule_ordinals(props.get("RULESETTOCHECK", "")),
        online_rule_kinds=_parse_rule_ordinals(props.get("ONLINERULESETTOCHECK", "")),
        max_violation_count=_parse_opt_int(props.get("MAXVIOLATIONCOUNT")),
        verify_shorting_copper=_parse_bool(props.get("VERIFYSHORTINGCOPPER")),
        internal_plane_warnings=_parse_bool(props.get("INTERNALPLANEWARNINGS")),
    )


def parse_waived_violations(pcbdoc: AltiumPcbDoc) -> tuple[WaivedViolationEntry, ...]:
    """Parse `WaivedViolations/Data` records."""
    raw_streams: Mapping[str, bytes] = getattr(pcbdoc, "_raw_streams", {})
    data = _lookup_stream_caseless(raw_streams, "WaivedViolations/Data")
    if not data:
        return ()
    entries: list[WaivedViolationEntry] = []
    for props in _iter_length_prefixed_pipe_records(data):
        entries.append(
            WaivedViolationEntry(
                rule_index=_parse_opt_int(props.get("RULEINDEX")),
                prim1_kind=props.get("PRIM1KIND", "").strip(),
                prim1_index=_parse_opt_int(props.get("PRIM1INDEX")),
                prim2_kind=props.get("PRIM2KIND", "").strip(),
                prim2_index=_parse_opt_int(props.get("PRIM2INDEX")),
                created_at=props.get("CREATEDAT", ""),
                author_title=props.get("AUTHORTITLE", ""),
                comment=props.get("COMMENT", ""),
            )
        )
    return tuple(entries)


_KIND_NORMALIZE: dict[str, str] = {
    "track": "track",
    "arc": "arc",
    "pad": "pad",
    "smdpad": "pad",
    "thpad": "pad",
    "via": "via",
    "fill": "fill",
    "region": "region",
    "polyregion": "region",
    "shapebased_region": "region",
    "poly": "polygon",
    "polygon": "polygon",
    "text": "text",
    "board": "board",
    "outlineedge": "board",
    "cutoutedge": "board",
}


def normalize_waiver_kind(kind: str) -> str:
    return _KIND_NORMALIZE.get(kind.strip().casefold(), kind.strip().casefold())


def waiver_matches(
    entry: WaivedViolationEntry,
    rule_index: int | None,
    prim1_kind: str,
    prim1_index: int | None,
    prim2_kind: str,
    prim2_index: int | None,
) -> bool:
    """Return True if a saved `WaivedViolationEntry` matches a DRC violation."""
    if entry.rule_index is not None and rule_index is not None and entry.rule_index != rule_index:
        return False
    a1 = (normalize_waiver_kind(entry.prim1_kind), entry.prim1_index)
    a2 = (normalize_waiver_kind(entry.prim2_kind), entry.prim2_index)
    b1 = (normalize_waiver_kind(prim1_kind), prim1_index)
    b2 = (normalize_waiver_kind(prim2_kind), prim2_index)
    return (a1 == b1 and a2 == b2) or (a1 == b2 and a2 == b1)
