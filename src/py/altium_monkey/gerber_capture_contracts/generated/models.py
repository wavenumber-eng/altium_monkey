"""Generated strict msgspec bindings. Do not edit."""

from __future__ import annotations

from typing import Annotated, ClassVar, Literal

from msgspec import UNSET, Meta, Struct, UnsetType

type AdoptedSettings = PendingSettings | UnknownSettings | ObservedSettings

type CaptureAuthorityScope = Literal["pcb_gerber_track_candidate", "pcb_gerber_arc_candidate", "pcb_gerber_board_film_candidate"]

type CaptureId = Annotated[str, Meta(pattern="^[A-Za-z0-9][A-Za-z0-9._-]{0,127}(?![\\s\\S])")]

type CaptureMode = Literal["routing", "native_save", "fresh_reopen", "export"]

type CapturePlotSavedLayer = Annotated[Literal[16777217, 16777218, 16777219, 16777220, 16777221, 16842751, 16973830, 16973831, 16973832, 16973833, 16973834, 16973835], Meta(description="Eight ordinary outer-surface targets and the four bounded Mid signal targets.")]

type CaptureSelector = TrackSelector | ArcSelector | LayerSelector

type DiagnosticCode = Literal["identity_mismatch", "ownership_mismatch", "track_selection_failed", "native_getter_failed", "settings_unavailable", "compile_failed", "dispatch_failed", "completion_unproven", "artifact_incomplete", "host_unverified", "restoration_unverified", "timeout", "dialog_observed"]

type DiagnosticText = Annotated[str, Meta(max_length=512)]

type GenerationStatus = Literal["reported_success", "reported_failure", "unknown"]

type GitCommitHex = Annotated[str, Meta(pattern="^[0-9a-f]{40}$", min_length=40, max_length=40)]

type MemberText = Annotated[str, Meta(min_length=1, max_length=256)]

type ModuleRole = Literal["x2", "plugin", "edp_interface", "advpcb", "workspace_manager", "gerber_exporter"]

type NativeFormat = Literal["rs274x", "x2"]

type NativeOrigin = Literal["absolute", "relative", "center"]

type NativeOutputKind = Literal["native_json", "native_pcb"]

type NativeUidText = Annotated[str, Meta(max_length=128)]

type NativeUnit = Literal["mm", "inch"]

type NullableArc = NativeArc | Literal[None]

type NullableFile = FileIdentity | Literal[None]

type NullableInputs = CaptureInputs | Literal[None]

type NullableInt32 = Annotated[int, Meta(ge=-2147483648, le=2147483647)] | Literal[None]

type NullableMember = MemberText | Literal[None]

type NullableOrigins = NativeOrigins | Literal[None]

type NullablePath = PathText | Literal[None]

type NullablePluginBuild = PluginBuild | Literal[None]

type NullableRequestedSettings = RequestedPlotSettings | Literal[None]

type NullableSelector = CaptureSelector | Literal[None]

type NullableTrack = NativeTrack | Literal[None]

type NullableUid = NativeUidText | Literal[None]

type NullableUInt32 = Annotated[int, Meta(ge=0, le=4294967295)] | Literal[None]

type NullableVersion = VersionText | Literal[None]

type ObservationStage = Literal["after_load", "after_native_save", "after_fresh_reopen", "post_compile_pre_dispatch", "post_export"]

type ObservationStatus = Literal["observed", "partial", "failed"]

type PathText = Annotated[str, Meta(min_length=1, max_length=2048)]

type PhaseStatus = Literal["pending", "not_requested", "succeeded", "failed", "unknown"]

type Sha256Hex = Annotated[str, Meta(pattern="^[0-9A-F]{64}$", min_length=64, max_length=64)]

type TerminalEvidence = PendingTerminal | UnknownTerminal | ObservedTerminal

type TimeoutSeconds = Annotated[int, Meta(ge=1, le=600)]

type VersionText = Annotated[str, Meta(min_length=1, max_length=128)]

class ArcSelector(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True, tag="arc", tag_field="object_kind"):
    """Only the original single Top quarter-arc capture candidate."""
    object_kind: ClassVar[str] = "arc"
    saved_layer_id: Literal[16777217]
    selected_ordinal: Literal[0]
    required_selected_count: Literal[1]

class CaptureDiagnostic(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """A bounded typed failure explanation; never a carrier of geometry facts."""
    code: DiagnosticCode
    member: NullableMember
    message: DiagnosticText

class CaptureInputs(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """Named custody roles; the original and currently opened source may differ."""
    original: FileIdentity
    source: FileIdentity
    project: NullableFile
    outjob: NullableFile

class FileIdentity(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """Identity only: no file contents, board JSON, geometry or model references."""
    path: PathText
    size_bytes: Annotated[int, Meta(ge=0)]
    sha256: Sha256Hex

class GerberTrackCaptureRequestA0(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """One command invocation; it is not permission to deploy, run or promote."""
    __wn_schema_id__: ClassVar[str] = "altium_monkey.pcb.gerber_track_capture_request.a0"
    schema: Literal["altium_monkey.pcb.gerber_track_capture_request.a0"]
    capture_id: CaptureId
    mode: CaptureMode
    authority_scope: CaptureAuthorityScope
    command: Literal["PcbGerberTrackCapture"]
    output_root: PathText
    timeout_seconds: TimeoutSeconds
    expected_modules: Annotated[list[ModuleIdentity], Meta(max_length=6)]
    expected_plugin_build: PluginBuild
    inputs: NullableInputs
    selector: NullableSelector
    requested_settings: NullableRequestedSettings

class GerberTrackCaptureResultA0(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """Invocation receipt assembled from native observations and controller facts."""
    __wn_schema_id__: ClassVar[str] = "altium_monkey.pcb.gerber_track_capture_result.a0"
    schema: Literal["altium_monkey.pcb.gerber_track_capture_result.a0"]
    capture_id: CaptureId
    request: FileIdentity
    authority_scope: CaptureAuthorityScope
    loaded_modules: Annotated[list[ModuleIdentity], Meta(max_length=6)]
    loaded_plugin_build: NullablePluginBuild
    phases: PhaseOutcomes
    observations: Annotated[list[GerberTrackNativeObservationA0], Meta(max_length=5)]
    native_outputs: Annotated[list[NativeOutput], Meta(max_length=4)]
    source_after: NullableFile
    adopted_settings: AdoptedSettings
    terminal: TerminalEvidence
    child_pid: NullableUInt32
    child_exit_code: NullableInt32
    diagnostics: Annotated[list[CaptureDiagnostic], Meta(max_length=16)]

class GerberTrackNativeObservationA0(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """Direct one-source observations; absent groups are not zero-valued facts."""
    __wn_schema_id__: ClassVar[str] = "altium_monkey.pcb.gerber_track_native_observation.a0"
    schema: Literal["altium_monkey.pcb.gerber_track_native_observation.a0"]
    capture_id: CaptureId
    stage: ObservationStage
    status: ObservationStatus
    source: FileIdentity
    document_path: NullablePath
    native_board_path: NullablePath
    raw_unit: Literal["altium_coord"]
    selected_track_count: NullableUInt32
    track: NullableTrack
    selected_arc_count: NullableUInt32 | UnsetType = UNSET
    arc: NullableArc | UnsetType = UNSET
    origins: NullableOrigins
    diagnostics: Annotated[list[CaptureDiagnostic], Meta(max_length=16)]

class LayerSelector(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True, tag="layer", tag_field="object_kind"):
    """Bounded whole film from the exact saved Source; no primitive invariance claim."""
    object_kind: ClassVar[str] = "layer"
    saved_layer_id: CapturePlotSavedLayer

class ModuleIdentity(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """Expected or actually loaded module identity, never an admission decision."""
    role: ModuleRole
    file: FileIdentity
    product_version: NullableVersion
    file_version: NullableVersion

class NativeArc(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """Direct Arc getters; coordinates use altium_coord, angles retain raw doubles."""
    selected_ordinal: Annotated[int, Meta(ge=0, le=4294967295)]
    unique_id: NullableUid
    legacy_layer: Annotated[int, Meta(ge=-2147483648, le=2147483647)]
    runtime_tv7_id: Annotated[int, Meta(ge=0, le=4294967295)]
    saved_layer_id: NullableUInt32
    saved_layer_id_method: Literal["BuildPcbTv7LayerSnapshot"]
    center_x: Annotated[int, Meta(ge=-2147483648, le=2147483647)]
    center_y: Annotated[int, Meta(ge=-2147483648, le=2147483647)]
    radius: Annotated[int, Meta(ge=-2147483648, le=2147483647)]
    width: Annotated[int, Meta(ge=-2147483648, le=2147483647)]
    start_x: Annotated[int, Meta(ge=-2147483648, le=2147483647)]
    start_y: Annotated[int, Meta(ge=-2147483648, le=2147483647)]
    end_x: Annotated[int, Meta(ge=-2147483648, le=2147483647)]
    end_y: Annotated[int, Meta(ge=-2147483648, le=2147483647)]
    start_angle_raw: float
    end_angle_raw: float

class NativeOrigins(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """Direct normal/world origin getters, expressed in the same raw native unit."""
    x: Annotated[int, Meta(ge=-2147483648, le=2147483647)]
    y: Annotated[int, Meta(ge=-2147483648, le=2147483647)]
    world_x: Annotated[int, Meta(ge=-2147483648, le=2147483647)]
    world_y: Annotated[int, Meta(ge=-2147483648, le=2147483647)]

class NativeOutput(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """Native artifacts are identified and staged, never embedded in a receipt."""
    kind: NativeOutputKind
    stage: ObservationStage
    file: FileIdentity

class NativePlotSettings(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """Actual getter values preserve a known native mismatch instead of coercing it."""
    format: NativeFormat
    unit: NativeUnit
    fractional_digits: Annotated[int, Meta(ge=0, le=4294967295)]
    origin: NativeOrigin
    saved_layer_id: Annotated[int, Meta(ge=0, le=4294967295)]
    mirror: bool

class NativeTrack(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """Raw native integers. No conversion to a geometric model or nm is implied."""
    selected_ordinal: Annotated[int, Meta(description="Ordinal within the filtered eligible Top-track enumeration.", ge=0, le=4294967295)]
    unique_id: NullableUid
    legacy_layer: Annotated[int, Meta(ge=-2147483648, le=2147483647)]
    runtime_tv7_id: Annotated[int, Meta(ge=0, le=4294967295)]
    saved_layer_id: Annotated[NullableUInt32, Meta(description="Nullable output of the existing governed helper, not a raw runtime ID.")]
    saved_layer_id_method: Literal["BuildPcbTv7LayerSnapshot"]
    x1: Annotated[int, Meta(ge=-2147483648, le=2147483647)]
    y1: Annotated[int, Meta(ge=-2147483648, le=2147483647)]
    x2: Annotated[int, Meta(ge=-2147483648, le=2147483647)]
    y2: Annotated[int, Meta(ge=-2147483648, le=2147483647)]
    width: Annotated[int, Meta(ge=-2147483648, le=2147483647)]

class ObservedSettings(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True, tag="observed", tag_field="status"):
    status: ClassVar[str] = "observed"
    method: Literal["native_settings_getters"]
    value: NativePlotSettings

class ObservedTerminal(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True, tag="observed", tag_field="status"):
    """Observed artifacts may still report failure or leave native success unknown."""
    status: ClassVar[str] = "observed"
    report: FileIdentity
    gerber: FileIdentity
    report_finished: bool
    listed_gerber_path: NullablePath
    generation_status: GenerationStatus
    gerber_end_seen: bool
    final_hash_stable: bool

class PendingSettings(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True, tag="pending", tag_field="status"):
    status: ClassVar[str] = "pending"
    pass

class PendingTerminal(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True, tag="pending", tag_field="status"):
    status: ClassVar[str] = "pending"
    pass

class PhaseOutcomes(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """Independent lifecycle outcomes; none certifies physical-film equivalence."""
    routing: PhaseStatus
    source: PhaseStatus
    native_save: PhaseStatus
    fresh_reopen: PhaseStatus
    compile: PhaseStatus
    dispatch: PhaseStatus
    completion: PhaseStatus
    host: PhaseStatus
    restoration: PhaseStatus

class PluginBuild(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """The actual plugin's build stamp, distinct from its loaded file identity."""
    source_commit: GitCommitHex
    source_dirty: bool
    compiled_interface_sha256: Sha256Hex

class RequestedPlotSettings(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True):
    """Fixed walking-case settings; this is not a configurable manufacturing API."""
    format: Literal["rs274x"]
    unit: Literal["mm"]
    fractional_digits: Literal[6]
    origin: Literal["absolute"]
    saved_layer_id: CapturePlotSavedLayer
    mirror: bool

class TrackSelector(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True, tag="track", tag_field="object_kind"):
    """A source CAD selector, not a governed model identity or a model reference."""
    object_kind: ClassVar[str] = "track"
    saved_layer_id: Literal[16777217]
    selected_ordinal: Annotated[Literal[0], Meta(description="Ordinal within the filtered eligible Top tracks, never a Tracks6 frame ID.")]
    required_selected_count: Literal[1]

class UnknownSettings(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True, tag="unknown", tag_field="status"):
    status: ClassVar[str] = "unknown"
    pass

class UnknownTerminal(Struct, forbid_unknown_fields=True, frozen=True, kw_only=True, tag="unknown", tag_field="status"):
    status: ClassVar[str] = "unknown"
    pass

WN_MODEL_OPS: dict[str, tuple[object, ...]] = {
}

WN_SCHEMA_ROOTS: dict[object, str] = {
    GerberTrackCaptureRequestA0: "altium_monkey.pcb.gerber_track_capture_request.a0",
    GerberTrackCaptureResultA0: "altium_monkey.pcb.gerber_track_capture_result.a0",
    GerberTrackNativeObservationA0: "altium_monkey.pcb.gerber_track_native_observation.a0",
}

__all__ = ("AdoptedSettings", "ArcSelector", "CaptureAuthorityScope", "CaptureDiagnostic", "CaptureId", "CaptureInputs", "CaptureMode", "CapturePlotSavedLayer", "CaptureSelector", "DiagnosticCode", "DiagnosticText", "FileIdentity", "GenerationStatus", "GerberTrackCaptureRequestA0", "GerberTrackCaptureResultA0", "GerberTrackNativeObservationA0", "GitCommitHex", "LayerSelector", "MemberText", "ModuleIdentity", "ModuleRole", "NativeArc", "NativeFormat", "NativeOrigin", "NativeOrigins", "NativeOutput", "NativeOutputKind", "NativePlotSettings", "NativeTrack", "NativeUidText", "NativeUnit", "NullableArc", "NullableFile", "NullableInputs", "NullableInt32", "NullableMember", "NullableOrigins", "NullablePath", "NullablePluginBuild", "NullableRequestedSettings", "NullableSelector", "NullableTrack", "NullableUid", "NullableUInt32", "NullableVersion", "ObservationStage", "ObservationStatus", "ObservedSettings", "ObservedTerminal", "PathText", "PendingSettings", "PendingTerminal", "PhaseOutcomes", "PhaseStatus", "PluginBuild", "RequestedPlotSettings", "Sha256Hex", "TerminalEvidence", "TimeoutSeconds", "TrackSelector", "UnknownSettings", "UnknownTerminal", "VersionText", "WN_MODEL_OPS", "WN_SCHEMA_ROOTS",)
