"""Typed data models for 3D Z-stack timing and via/pad stub reports."""

from __future__ import annotations

from dataclasses import dataclass, field

from ..altium_pcb_enums import VelocitySource, ViaTimingMode


@dataclass(frozen=True)
class TimingOptions:
    """Configuration options for `analyze_timing`."""

    via_mode: ViaTimingMode = ViaTimingMode.TRUE_Z
    velocity_source: VelocitySource = VelocitySource.AUTO
    xsignal_filter: str | None = None
    class_filter: str | None = None
    net_filter: str | None = None
    include_nets: bool = False
    stubs_only: bool = False
    board_label: str | None = None
    xsignals: tuple[str, ...] = ()
    classes: tuple[str, ...] = ()
    net_classes: tuple[str, ...] = ()
    nets: tuple[str, ...] = ()
    diff_pairs: tuple[str, ...] = ()


@dataclass(frozen=True)
class ViaTransitionTiming:
    """Physical Z-axis timing and backdrill-aware stub metrics for one plated barrel."""

    kind: str
    record_index: int
    x_mm: float
    y_mm: float
    net: str | None
    component: str | None
    pin: str | None
    substack_name: str
    span_top_layer: str
    span_bottom_layer: str
    provisional_span: bool
    ambiguous_span: bool
    entry_layer: str | None
    exit_layer: str | None
    connected_layers: tuple[str, ...]
    full_span_mm: float
    active_span_mm: float
    saved_propagation_delay_ps: float
    true_z_delay_ps: float
    altium_via_delay_ps: float
    top_stub_mm: float
    bottom_stub_mm: float
    residual_top_stub_mm: float
    residual_bottom_stub_mm: float
    backdrilled_top: bool
    backdrilled_bottom: bool
    cut_conflict: bool
    worst_stub_mm: float
    stub_er_eff: float
    stub_quarter_wave_ghz: float | None

    def to_dict(self) -> dict[str, object]:
        """Serialize to JSON-compatible dictionary matching Rust `timing.cli.a0`."""
        payload: dict[str, object] = {
            "kind": self.kind,
            "record_index": self.record_index,
            "x_mm": self.x_mm,
            "y_mm": self.y_mm,
            "net": self.net,
            "substack_name": self.substack_name,
            "span_top_layer": self.span_top_layer,
            "span_bottom_layer": self.span_bottom_layer,
            "provisional_span": self.provisional_span,
            "ambiguous_span": self.ambiguous_span,
            "entry_layer": self.entry_layer,
            "exit_layer": self.exit_layer,
            "connected_layers": list(self.connected_layers),
            "full_span_mm": self.full_span_mm,
            "active_span_mm": self.active_span_mm,
            "saved_propagation_delay_ps": self.saved_propagation_delay_ps,
            "true_z_delay_ps": self.true_z_delay_ps,
            "altium_via_delay_ps": self.altium_via_delay_ps,
            "top_stub_mm": self.top_stub_mm,
            "bottom_stub_mm": self.bottom_stub_mm,
            "residual_top_stub_mm": self.residual_top_stub_mm,
            "residual_bottom_stub_mm": self.residual_bottom_stub_mm,
            "backdrilled_top": self.backdrilled_top,
            "backdrilled_bottom": self.backdrilled_bottom,
            "cut_conflict": self.cut_conflict,
            "worst_stub_mm": self.worst_stub_mm,
            "stub_er_eff": self.stub_er_eff,
            "stub_quarter_wave_ghz": self.stub_quarter_wave_ghz,
        }
        if self.component is not None:
            payload["component"] = self.component
        if self.pin is not None:
            payload["pin"] = self.pin
        return payload


@dataclass(frozen=True)
class LayerSegmentSummary:
    """Aggregated planar copper length, delay, and velocity provenance on one layer."""

    layer: str
    length_mm: float
    delay_ps: float
    avg_slowness_ps_per_mm: float
    avg_er_eff: float
    velocity_provenance: str
    segment_count: int

    def to_dict(self) -> dict[str, object]:
        """Serialize to JSON-compatible dictionary."""
        return {
            "layer": self.layer,
            "length_mm": self.length_mm,
            "delay_ps": self.delay_ps,
            "avg_slowness_ps_per_mm": self.avg_slowness_ps_per_mm,
            "avg_er_eff": self.avg_er_eff,
            "velocity_provenance": self.velocity_provenance,
            "segment_count": self.segment_count,
        }


@dataclass(frozen=True)
class SignalTimingEntry:
    """Complete timing breakdown for one xSignal or standalone net."""

    kind: str
    name: str
    classes: tuple[str, ...]
    nets: tuple[str, ...]
    pins: tuple[str, ...]
    hop_count: int
    series_passive_components: tuple[str, ...]
    complete_route: bool
    planar_length_mm: float
    planar_delay_ps: float
    true_via_length_mm: float
    true_via_delay_ps: float
    altium_via_length_mm: float
    altium_via_delay_ps: float
    pad_package_length_mm: float
    pad_package_delay_ps: float
    total_length_true_z_mm: float
    total_delay_true_z_ps: float
    total_length_altium_mm: float
    total_delay_altium_ps: float
    delta_delay_ps: float
    via_count: int
    max_stub_mm: float
    worst_stub_resonance_ghz: float | None
    layers: tuple[LayerSegmentSummary, ...] = ()
    vias: tuple[ViaTransitionTiming, ...] = ()
    diagnostics: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        """Serialize to JSON-compatible dictionary."""
        return {
            "kind": self.kind,
            "name": self.name,
            "classes": list(self.classes),
            "nets": list(self.nets),
            "pins": list(self.pins),
            "hop_count": self.hop_count,
            "series_passive_components": list(self.series_passive_components),
            "complete_route": self.complete_route,
            "planar_length_mm": self.planar_length_mm,
            "planar_delay_ps": self.planar_delay_ps,
            "true_via_length_mm": self.true_via_length_mm,
            "true_via_delay_ps": self.true_via_delay_ps,
            "altium_via_length_mm": self.altium_via_length_mm,
            "altium_via_delay_ps": self.altium_via_delay_ps,
            "pad_package_length_mm": self.pad_package_length_mm,
            "pad_package_delay_ps": self.pad_package_delay_ps,
            "total_length_true_z_mm": self.total_length_true_z_mm,
            "total_delay_true_z_ps": self.total_delay_true_z_ps,
            "total_length_altium_mm": self.total_length_altium_mm,
            "total_delay_altium_ps": self.total_delay_altium_ps,
            "delta_delay_ps": self.delta_delay_ps,
            "via_count": self.via_count,
            "max_stub_mm": self.max_stub_mm,
            "worst_stub_resonance_ghz": self.worst_stub_resonance_ghz,
            "layers": [item.to_dict() for item in self.layers],
            "vias": [item.to_dict() for item in self.vias],
            "diagnostics": list(self.diagnostics),
        }


@dataclass(frozen=True)
class ClassSkewSummary:
    """Intra-class delay and length skew across members of one xSignal or net class."""

    class_name: str
    member_count: int
    min_delay_true_z_ps: float
    max_delay_true_z_ps: float
    skew_true_z_ps: float
    min_delay_altium_ps: float
    max_delay_altium_ps: float
    skew_altium_ps: float
    min_length_true_z_mm: float
    max_length_true_z_mm: float
    length_delta_true_z_mm: float

    def to_dict(self) -> dict[str, object]:
        """Serialize to JSON-compatible dictionary."""
        return {
            "class_name": self.class_name,
            "member_count": self.member_count,
            "min_delay_true_z_ps": self.min_delay_true_z_ps,
            "max_delay_true_z_ps": self.max_delay_true_z_ps,
            "skew_true_z_ps": self.skew_true_z_ps,
            "min_delay_altium_ps": self.min_delay_altium_ps,
            "max_delay_altium_ps": self.max_delay_altium_ps,
            "skew_altium_ps": self.skew_altium_ps,
            "min_length_true_z_mm": self.min_length_true_z_mm,
            "max_length_true_z_mm": self.max_length_true_z_mm,
            "length_delta_true_z_mm": self.length_delta_true_z_mm,
        }


@dataclass(frozen=True)
class DiffPairSkewSummary:
    """Intra-pair P/N delay and length skew for one differential pair."""

    pair_name: str
    positive_net: str
    negative_net: str
    positive_delay_true_z_ps: float
    negative_delay_true_z_ps: float
    skew_true_z_ps: float
    positive_delay_altium_ps: float
    negative_delay_altium_ps: float
    skew_altium_ps: float
    positive_length_true_z_mm: float
    negative_length_true_z_mm: float
    length_delta_true_z_mm: float
    complete: bool

    def to_dict(self) -> dict[str, object]:
        """Serialize to JSON-compatible dictionary."""
        return {
            "pair_name": self.pair_name,
            "positive_net": self.positive_net,
            "negative_net": self.negative_net,
            "positive_delay_true_z_ps": self.positive_delay_true_z_ps,
            "negative_delay_true_z_ps": self.negative_delay_true_z_ps,
            "skew_true_z_ps": self.skew_true_z_ps,
            "positive_delay_altium_ps": self.positive_delay_altium_ps,
            "negative_delay_altium_ps": self.negative_delay_altium_ps,
            "skew_altium_ps": self.skew_altium_ps,
            "positive_length_true_z_mm": self.positive_length_true_z_mm,
            "negative_length_true_z_mm": self.negative_length_true_z_mm,
            "length_delta_true_z_mm": self.length_delta_true_z_mm,
            "complete": self.complete,
        }


@dataclass(frozen=True)
class InventoryXSignal:
    """One xSignal entry in a zero-trace `TimingBoardInventory`."""

    name: str
    pin_count: int
    classes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        """Serialize to JSON-compatible dictionary."""
        return {
            "name": self.name,
            "pin_count": self.pin_count,
            "classes": list(self.classes),
        }


@dataclass(frozen=True)
class InventoryClass:
    """One xSignal class or net class entry in `TimingBoardInventory`."""

    name: str
    member_count: int

    def to_dict(self) -> dict[str, object]:
        """Serialize to JSON-compatible dictionary."""
        return {
            "name": self.name,
            "member_count": self.member_count,
        }


@dataclass(frozen=True)
class InventoryDiffPair:
    """One differential pair entry in `TimingBoardInventory`."""

    name: str
    positive_net: str
    negative_net: str

    def to_dict(self) -> dict[str, object]:
        """Serialize to JSON-compatible dictionary."""
        return {
            "name": self.name,
            "positive_net": self.positive_net,
            "negative_net": self.negative_net,
        }


@dataclass(frozen=True)
class TimingBoardInventory:
    """Zero-trace board inventory of xSignals, classes, and differential pairs."""

    board: str
    net_count: int
    via_count: int
    xsignals: tuple[InventoryXSignal, ...] = ()
    xsignal_classes: tuple[InventoryClass, ...] = ()
    net_classes: tuple[InventoryClass, ...] = ()
    diff_pairs: tuple[InventoryDiffPair, ...] = ()

    def to_dict(self) -> dict[str, object]:
        """Serialize to JSON-compatible dictionary matching Rust `timing.list.a0`."""
        return {
            "board": self.board,
            "net_count": self.net_count,
            "via_count": self.via_count,
            "xsignals": [item.to_dict() for item in self.xsignals],
            "xsignal_classes": [item.to_dict() for item in self.xsignal_classes],
            "net_classes": [item.to_dict() for item in self.net_classes],
            "diff_pairs": [item.to_dict() for item in self.diff_pairs],
        }


@dataclass(frozen=True)
class TimingReport:
    """Full timing and stub report for one PCB document."""

    board: str
    stackup_complete: bool
    board_thickness_mm: float
    velocity_source: VelocitySource
    via_mode: ViaTimingMode
    xsignal_count: int
    net_count: int
    barrel_count: int
    xsignals: tuple[SignalTimingEntry, ...] = field(default_factory=tuple)
    nets: tuple[SignalTimingEntry, ...] = field(default_factory=tuple)
    classes: tuple[ClassSkewSummary, ...] = field(default_factory=tuple)
    barrels: tuple[ViaTransitionTiming, ...] = field(default_factory=tuple)
    diagnostics: tuple[str, ...] = field(default_factory=tuple)
    net_classes: tuple[ClassSkewSummary, ...] = field(default_factory=tuple)
    diff_pairs: tuple[DiffPairSkewSummary, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, object]:
        """Serialize to JSON-compatible dictionary matching Rust `timing.cli.a0`."""
        return {
            "board": self.board,
            "stackup_complete": self.stackup_complete,
            "board_thickness_mm": self.board_thickness_mm,
            "velocity_source": self.velocity_source.value,
            "via_mode": self.via_mode.value,
            "xsignal_count": self.xsignal_count,
            "net_count": self.net_count,
            "barrel_count": self.barrel_count,
            "xsignals": [item.to_dict() for item in self.xsignals],
            "nets": [item.to_dict() for item in self.nets],
            "classes": [item.to_dict() for item in self.classes],
            "net_classes": [item.to_dict() for item in self.net_classes],
            "diff_pairs": [item.to_dict() for item in self.diff_pairs],
            "barrels": [item.to_dict() for item in self.barrels],
            "diagnostics": list(self.diagnostics),
        }
