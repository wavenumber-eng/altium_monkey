"""PCB xSignal (pin-pair) and saved impedance propagation-slowness records."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field

from altium_monkey.altium_pcb_layer_ref import PcbLayerRef

_PINPAIR_KEY_PREFIXES: tuple[str, ...] = (
    "PINPAIROVERRIDECOLORFORDRAW",
    "PINPAIRPINUNIQUEIDS",
    "PINPAIRNAME",
    "PINPAIRPINS",
    "PINPAIRCOLOR",
    "PINPAIRGUID",
)


@dataclass
class AltiumPcbXSignal:
    """One xSignal (multi-hop pin-to-pin signal path) on a PCB."""

    name: str = ""
    pins: list[str] = field(default_factory=list)
    pin_unique_ids: list[str] = field(default_factory=list)
    color: int | None = None
    override_color_for_draw: bool = False
    guid: str | None = None


@dataclass(frozen=True)
class AltiumImpedancePropagationEntry:
    """One saved impedance-profile propagation slowness row from Board6/Data.

    Altium saves ``V9_TRACEIMPEDANCE<k>_PROPAGATION_SPEED`` as slowness in
    ``ns/inch`` (equivalently ``ps/mil``), not velocity.
    """

    index: int
    profile_id: str
    profile_name: str
    substack_id: str
    layer: PcbLayerRef
    enabled: bool
    is_differential: bool | None
    target_impedance_ohms: float | None
    calculated_impedance_ohms: float | None
    trace_width_mil: float | None
    diff_pair_gap_mil: float | None
    delay_ns_per_inch: float

    @property
    def delay_ps_per_mm(self) -> float:
        """Propagation slowness in picoseconds per millimeter (ps/mm)."""
        return self.delay_ns_per_inch * (1000.0 / 25.4)

    @property
    def delay_ps_per_mil(self) -> float:
        """Propagation slowness in picoseconds per mil (ps/mil)."""
        return self.delay_ns_per_inch


def _split_csv_trimmed(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [token.strip() for token in raw.split(",") if token.strip()]


def _parse_pinpair_key(upper_key: str) -> tuple[str, int] | None:
    for prefix in _PINPAIR_KEY_PREFIXES:
        if upper_key.startswith(prefix):
            rest = upper_key[len(prefix) :]
            if rest and rest.isascii() and rest.isdigit():
                return (prefix, int(rest))
    return None


def _parse_optional_bool(raw: str | None) -> bool | None:
    if raw is None:
        return None
    token = raw.strip().upper()
    if token == "TRUE":
        return True
    if token == "FALSE":
        return False
    return None


def _parse_mil_length(raw: str | None) -> float | None:
    if not raw:
        return None
    text = raw.strip().lower()
    if not text:
        return None
    scale = 1.0
    for suffix, factor in (
        ("mil", 1.0),
        ("mm", 1.0 / 0.0254),
        ("um", 1.0 / 25.4),
        ("m", 1000.0 / 0.0254),
    ):
        if text.endswith(suffix):
            text = text[: -len(suffix)].strip()
            scale = factor
            break
    try:
        value = float(text) * scale
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _parse_optional_u32(raw: str) -> int | None:
    text = raw.strip()
    if not text or not text.isascii() or not text.isdigit():
        return None
    value = int(text)
    if 0 <= value <= 0xFFFF_FFFF:
        return value
    return None


def _parse_finite_positive(raw: str) -> float | None:
    try:
        value = float(raw.strip())
    except ValueError:
        return None
    if math.isfinite(value) and value > 0.0:
        return value
    return None


def _split_indexed_v9_key(upper_key: str, prefix: str) -> tuple[int, str] | None:
    if not upper_key.startswith(prefix):
        return None
    rest = upper_key[len(prefix) :]
    sep = rest.find("_")
    if sep <= 0:
        return None
    idx_text = rest[:sep]
    if not (idx_text.isascii() and idx_text.isdigit()):
        return None
    return (int(idx_text), rest[sep + 1 :])


def _normalize_guid_key(value: str) -> str:
    return value.strip().strip("{}").upper()


def parse_board_xsignals(board_record: Mapping[str, object]) -> list[AltiumPcbXSignal]:
    """Parse xSignals from a decoded Board6 parameter dictionary."""
    rows: dict[int, dict[str, str]] = {}
    for key, value in board_record.items():
        parsed = _parse_pinpair_key(str(key).upper())
        if parsed is None:
            continue
        prefix, idx = parsed
        rows.setdefault(idx, {})[prefix] = str(value).strip()

    result: list[AltiumPcbXSignal] = []
    for idx in sorted(rows):
        row = rows[idx]
        name = row.get("PINPAIRNAME", "")
        pins = _split_csv_trimmed(row.get("PINPAIRPINS"))
        if not name and not pins:
            continue
        guid = row.get("PINPAIRGUID", "") or None
        color = _parse_optional_u32(row["PINPAIRCOLOR"]) if "PINPAIRCOLOR" in row else None
        override_raw = row.get("PINPAIROVERRIDECOLORFORDRAW")
        override = bool(_parse_optional_bool(override_raw))
        result.append(
            AltiumPcbXSignal(
                name=name,
                pins=pins,
                pin_unique_ids=_split_csv_trimmed(row.get("PINPAIRPINUNIQUEIDS")),
                color=color,
                override_color_for_draw=override,
                guid=guid,
            )
        )
    return result


def parse_pin_pair_record(record: Mapping[str, object]) -> AltiumPcbXSignal | None:
    """Parse one legacy PinPairsSection record into an AltiumPcbXSignal."""
    upper = {str(k).upper(): str(v).strip() for k, v in record.items()}
    name = upper.get("NAME", "")
    pins = _split_csv_trimmed(upper.get("PINS"))
    if not name and not pins:
        return None
    guid = upper.get("GUID") or upper.get("UNIQUEID") or None
    color = _parse_optional_u32(upper["COLOR"]) if "COLOR" in upper else None
    override_raw = upper.get("OVERRIDECOLORFORDRAW")
    override = bool(_parse_optional_bool(override_raw))
    return AltiumPcbXSignal(
        name=name,
        pins=pins,
        pin_unique_ids=_split_csv_trimmed(upper.get("PINUNIQUEIDS")),
        color=color,
        override_color_for_draw=override,
        guid=guid,
    )


def _build_impedance_entry(
    index: int,
    row: Mapping[str, str],
    profiles_by_id: Mapping[str, Mapping[str, str]],
) -> AltiumImpedancePropagationEntry | None:
    delay = _parse_finite_positive(row.get("PROPAGATION_SPEED", ""))
    if delay is None:
        return None
    layer_v7 = _parse_optional_u32(row.get("LAYER_V7ID", ""))
    if layer_v7 is None:
        return None
    layer = PcbLayerRef.from_v7_saved_layer_id(layer_v7)
    profile_id = row.get("PROFILE_ID", "")
    profile = profiles_by_id.get(_normalize_guid_key(profile_id))
    profile_name = ""
    is_diff: bool | None = None
    target_z: float | None = None
    if profile is not None:
        profile_name = profile.get("DISPLAY_NAME") or profile.get("NAME") or ""
        if "ISDIFFPAIR" in profile:
            is_diff = _parse_optional_bool(profile["ISDIFFPAIR"])
        target_z = _parse_finite_positive(profile.get("IMPEDANCE", ""))
    enabled = bool(_parse_optional_bool(row.get("ENABLED")))
    return AltiumImpedancePropagationEntry(
        index=index,
        profile_id=profile_id,
        profile_name=profile_name,
        substack_id=row.get("SUBSTACK_ID", ""),
        layer=layer,
        enabled=enabled,
        is_differential=is_diff,
        target_impedance_ohms=target_z,
        calculated_impedance_ohms=_parse_finite_positive(row.get("CALC_IMPEDANCE", "")),
        trace_width_mil=_parse_mil_length(row.get("TRACE_WIDTH")),
        diff_pair_gap_mil=_parse_mil_length(row.get("DIFF_PAIR_GAP")),
        delay_ns_per_inch=delay,
    )


def parse_board_impedance_propagation(
    board_record: Mapping[str, object],
) -> list[AltiumImpedancePropagationEntry]:
    """Parse saved V9_TRACEIMPEDANCE propagation slowness rows from Board6."""
    profiles: dict[int, dict[str, str]] = {}
    traces: dict[int, dict[str, str]] = {}
    for key, value in board_record.items():
        upper = str(key).upper()
        val = str(value).strip()
        prof = _split_indexed_v9_key(upper, "V9_IMPEDANCEPROFILE")
        if prof is not None:
            profiles.setdefault(prof[0], {})[prof[1]] = val
            continue
        trc = _split_indexed_v9_key(upper, "V9_TRACEIMPEDANCE")
        if trc is not None:
            traces.setdefault(trc[0], {})[trc[1]] = val

    profiles_by_id = {
        _normalize_guid_key(p["ID"]): p
        for p in profiles.values()
        if p.get("ID")
    }
    entries: list[AltiumImpedancePropagationEntry] = []
    for index in sorted(traces):
        entry = _build_impedance_entry(index, traces[index], profiles_by_id)
        if entry is not None:
            entries.append(entry)
    return entries


__all__ = (
    "AltiumImpedancePropagationEntry",
    "AltiumPcbXSignal",
    "parse_board_impedance_propagation",
    "parse_board_xsignals",
    "parse_pin_pair_record",
)
