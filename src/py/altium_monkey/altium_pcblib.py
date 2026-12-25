"""
Parse and round-trip Altium PcbLib footprint libraries.
"""

import copy
import json
import logging
import struct
import uuid
import weakref
import zlib
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    Collection,
    Iterable,
    Literal,
    Mapping,
    Protocol,
    Sequence,
    TypeVar,
    Unpack,
    cast,
)

from .altium_api_markers import public_api
from .altium_file_version_info import FileVersionInfo, decode_file_version_info
from .altium_embedded_assets import (
    EmbeddedAssetInventory,
    EmbeddedAssetReference,
    EmbeddedPcbFontSummary,
    EmbeddedPcbModelSummary,
    embedded_font_summary,
    embedded_model_payload,
    embedded_model_summary,
    live_embedded_model_entries_from_builder,
    opaque_pcblib_embedded_fonts_summary,
)
from .altium_extractable_assets import (
    AltiumAssetInventory,
    AltiumAssetRef,
    AltiumAssetSummary,
    AltiumExtractedAsset,
    PcbFootprintAssetDetails,
    embedded_inventory_asset_summaries,
    semantic_asset_key,
    selected_asset_index,
    source_instance_id_for,
)
from .altium_embedded_files import (
    EmbeddedFont,
    build_embedded_font_record,
    parse_pcblib_embedded_fonts,
    sanitize_embedded_asset_name,
)
from .altium_pcb_stream_helpers import (
    count_length_prefixed_records as _count_length_prefixed_records,
)
from .altium_pcblib_sections import (
    PcbLibComponentParamsToc,
    PcbLibLayerKindMapping,
    PcbLibSectionKeyEntry,
    PcbLibSectionKeys,
    file_header_cut_inside_field,
)
from .altium_pcb_embedded_model_compose import (
    collect_pcblib_embedded_model_entries,
    copy_footprint_with_models_into_builder,
    parse_model_records_from_bytes,
    resolve_footprint_body_model_entries,
)
from .altium_pcb_corner_radius_chamfer import (
    AltiumPcbCornerRadiusChamfer,
    attach_corner_radius_chamfer_to_pads,
    corner_radius_chamfer_records_for_pads,
    parse_corner_radius_chamfer_footprint_stream,
    serialize_corner_radius_chamfer_footprint_stream,
)
from .altium_pcb_custom_shapes import resolve_pcblib_custom_pad_shapes
from ._pcb_footprint_companions import rebase_library_companions
from .altium_pcb_extended_primitive_information import (
    AltiumPcbExtendedPrimitiveInformation,
    parse_extended_primitive_information_stream,
)
from .altium_ole import OLE_MAGIC, AltiumOleFile, AltiumOleWriter
from .altium_common_enums import ComponentKind
from .altium_pcb_component import parse_pcb_component_kind
from .altium_pcb_enums import (
    MechanicalLayerKind,
    PadHoleShape,
    PadShape,
    PcbBarcodeKind,
    PcbBarcodeRenderMode,
    PcbBodyProjection,
    PcbIpc4761ViaType,
    PcbRegionKind,
    PcbTextJustification,
    PcbTextKind,
)
from .altium_pcb_layer_kind_mapping import (
    coerce_layer_kind_mapping_layer_id,
)
from .altium_pcb_layer_ref import (
    PcbLayerFamily,
    PcbLayerLike,
    PcbLayerRef,
    PcbLayerResolutionError,
)
from .altium_pcbdoc_builder_text import (
    PCB_TEXT_BARCODE_MARGIN_MILS,
    PCB_TEXT_BARCODE_MIN_WIDTH_MILS,
)
from .altium_pcb_mask_expansion import (
    PcbMaskExpansionInput,
    PcbMaskExpansionModeInput,
)
from .altium_pcb_property_helpers import (
    _build_pcb_parameter_record,
    decode_dxp_parameter_value,
    parse_pcb_count_prefixed_property_records,
    parse_pcb_int_token,
    serialize_pcb_count_prefixed_property_records,
)
from .altium_pcb_pad_authoring import validate_pad_designator_number
from .altium_pcb_pad_bounds import pad_projection_bounds_mils
from .altium_pcb_step_bounds import compute_step_model_bounds_mils
from .altium_pcb_via_structure import (
    AltiumPcbViaStructure,
    AltiumPcbViaStructureFeature,
    AltiumPcbViaStructureLink,
    attach_via_structures_to_vias,
    build_via_structure_model_for_vias,
    parse_via_structure_links_stream,
    parse_via_structure_manager_stream,
    serialize_via_structure_links_stream,
    serialize_via_structure_manager_stream,
)
from .altium_record_types import PcbLayer, PcbRecordType
from .altium_record_pcb__model import AltiumPcbModel
from .altium_record_pcb__pad import AltiumPcbPad
from .altium_record_pcb__track import AltiumPcbTrack
from .altium_record_pcb__arc import AltiumPcbArc
from .altium_record_pcb__text import AltiumPcbText
from .altium_record_pcb__fill import AltiumPcbFill
from .altium_record_pcb__region import AltiumPcbRegion
from .altium_pcb_region_outline import OutlinePoint as PcbRegionOutlinePoint
from .altium_record_pcb__shapebased_region import AltiumPcbShapeBasedRegion
from .altium_record_pcb__via import AltiumPcbVia
from .altium_record_pcb__component_body import AltiumPcbComponentBody
from .altium_pcb_text_codec import (
    decode_pcb_ansi,
    decode_pcb_name_block,
    decode_pcb_code_unit_list,
    decode_pcb_record,
    encode_pcb_ansi,
    encode_pcb_code_unit_list,
    encode_pcb_record,
    encode_pcb_name_block,
    encode_pcb_text_record,
    is_pcb_ansi_text,
)

if TYPE_CHECKING:
    from .altium_pcb_layer_context import PcbLayerContext
    from .altium_pcblib_builder import (
        PcbLibBuilder,
        PcbLibBuildProfile,
        PcbLibLayerTable,
        PcbLibLegacyLayerEntry,
        PcbLibV7LayerEntry,
    )
    from .altium_pcbdoc import AltiumPcbDoc
    from .altium_pcbdoc_builder import PcbCustomPadLayerShapeSpec
    from .fab.fab import FootprintSvgOptions
    from .fab.output import FabOutput

log = logging.getLogger(__name__)

PcbPointMils = Sequence[float]
PcbBoundsMils = Sequence[float]
_PcbLibSvgLayerCacheEntry = tuple[int, str, bool]


class _BinaryRecord(Protocol):
    def parse_from_binary(self, data: bytes, offset: int = 0) -> int: ...


_RecordT = TypeVar("_RecordT", bound=_BinaryRecord)


def _pcblib_svg_layer_cache_entry_from_ref(
    ref: PcbLayerRef,
    *,
    name: str,
    mechanical_enabled: bool,
) -> _PcbLibSvgLayerCacheEntry | None:
    if ref.family != PcbLayerFamily.MECHANICAL or ref.v7_saved_layer_id is None:
        return None
    return ref.v7_saved_layer_id, name, mechanical_enabled


def _pcblib_svg_layer_cache_entry_from_legacy(
    entry: "PcbLibLegacyLayerEntry",
) -> _PcbLibSvgLayerCacheEntry | None:
    try:
        ref = PcbLayerRef.from_legacy(entry.layer_number)
    except PcbLayerResolutionError:
        return None
    return _pcblib_svg_layer_cache_entry_from_ref(
        ref,
        name=entry.name,
        mechanical_enabled=entry.mechanical_enabled,
    )


def _pcblib_svg_layer_cache_entry_from_v7(
    entry: "PcbLibV7LayerEntry",
) -> _PcbLibSvgLayerCacheEntry | None:
    try:
        ref = PcbLayerRef.from_v7_saved_layer_id(entry.layer_id)
    except PcbLayerResolutionError:
        return None
    return _pcblib_svg_layer_cache_entry_from_ref(
        ref,
        name=entry.name,
        mechanical_enabled=entry.mechanical_enabled,
    )


def _pcblib_svg_layer_cache_from_layer_table(
    layer_table: "PcbLibLayerTable",
) -> tuple[dict[int, str], tuple[int, ...]]:
    names_by_v7_id: dict[int, str] = {}
    enabled_mechanical_v7_ids: list[int] = []

    for entry in layer_table.legacy_layers:
        cache_entry = _pcblib_svg_layer_cache_entry_from_legacy(entry)
        if cache_entry is None:
            continue
        v7_layer_id, name, mechanical_enabled = cache_entry
        names_by_v7_id[v7_layer_id] = name
        if mechanical_enabled:
            enabled_mechanical_v7_ids.append(v7_layer_id)

    for entry in layer_table.v7_layers:
        cache_entry = _pcblib_svg_layer_cache_entry_from_v7(entry)
        if cache_entry is None:
            continue
        v7_layer_id, name, mechanical_enabled = cache_entry
        names_by_v7_id[v7_layer_id] = name
        if mechanical_enabled:
            enabled_mechanical_v7_ids.append(v7_layer_id)

    return names_by_v7_id, tuple(sorted(set(enabled_mechanical_v7_ids)))


def _pcblib_svg_board_record(
    names_by_v7_id: Mapping[int, str],
    enabled_mechanical_v7_ids: Sequence[int],
) -> dict[str, str]:
    enabled_ids = {int(layer_id) for layer_id in enabled_mechanical_v7_ids}
    record: dict[str, str] = {}
    for index, layer_id in enumerate(sorted(names_by_v7_id), start=1):
        prefix = f"V9_CACHE_LAYER{index}"
        record[f"{prefix}_LAYERID"] = str(int(layer_id))
        record[f"{prefix}_NAME"] = str(names_by_v7_id[layer_id])
        record[f"{prefix}_MECHENABLED"] = (
            "TRUE" if int(layer_id) in enabled_ids else "FALSE"
        )
    return record


def _attach_footprint_via_structures(
    footprint: "AltiumPcbFootprint", raw_manager: bytes, raw_links: bytes
) -> None:
    """Parse a footprint's via-structure streams and attach them to its vias."""
    structure_count, _structure_records = parse_pcb_count_prefixed_property_records(
        raw_manager
    )
    link_count, _link_records = parse_pcb_count_prefixed_property_records(raw_links)
    structures = parse_via_structure_manager_stream(raw_manager[4:])
    links = parse_via_structure_links_stream(raw_links[4:])
    if structure_count != len(structures) or link_count != len(links):
        log.debug(
            "PcbLib %s via-structure count mismatch: manager %d/%d, links %d/%d",
            footprint.name,
            structure_count,
            len(structures),
            link_count,
            len(links),
        )
    footprint.via_structures = list(structures)
    footprint.via_structure_links = list(links)
    attach_via_structures_to_vias(
        footprint.vias,
        structures,
        links,
        primitive_records=footprint._record_order,
    )
    footprint._via_structure_signature = _via_structure_signature(footprint)


@public_api
@dataclass
class AltiumPcbLibPrimitiveParameterGroup:
    """
    One group from a PcbLib footprint `PrimitiveParameters` stream.

    Altium uses this side stream for footprint/appurtenance user parameters.
    It is intentionally separate from `AltiumPcbFootprint.parameters`, which is
    the standard footprint `Parameters` stream containing pattern, height,
    description, and similar library metadata.
    """

    primitive_id: str
    appurtenance: str
    variant_guid: str
    parameters: dict[str, str]
    properties: dict[str, str]
    raw_header_payload: bytes | None = None
    raw_parameter_payloads: tuple[bytes, ...] = ()

    def to_payloads(self) -> tuple[bytes, ...]:
        """Serialize this group to raw property payloads."""
        props = dict(self.properties)
        props["PRIMITIVEID"] = self.primitive_id
        if self.appurtenance:
            props["APPURTENANCE"] = self.appurtenance
        else:
            props.pop("APPURTENANCE", None)
        props["VARIANTGUID"] = self.variant_guid
        props["COUNT"] = str(len(self.parameters))
        payloads = [encode_pcb_text_record(props, source=self.raw_header_payload)[4:]]
        sources = self.raw_parameter_payloads
        for index, (name, value) in enumerate(self.parameters.items()):
            record = _build_pcb_parameter_record(name, value, imported=None)
            source = sources[index] if index < len(sources) else None
            payloads.append(encode_pcb_text_record(record, source=source)[4:])
        return tuple(payloads)


def _coerce_point_mils(point: PcbPointMils, name: str) -> tuple[float, float]:
    """
    Normalize a public PCB point argument into an `(x_mils, y_mils)` tuple.
    """
    if len(point) != 2:
        raise ValueError(f"{name} must contain exactly two mil values")
    return float(point[0]), float(point[1])


def _coerce_bounds_mils(
    bounds: PcbBoundsMils, name: str
) -> tuple[float, float, float, float]:
    """
    Normalize public PCB rectangular bounds into `(left, bottom, right, top)`.
    """
    if len(bounds) != 4:
        raise ValueError(f"{name} must contain exactly four mil values")
    left_mils, bottom_mils, right_mils, top_mils = (
        float(bounds[0]),
        float(bounds[1]),
        float(bounds[2]),
        float(bounds[3]),
    )
    if right_mils <= left_mils or top_mils <= bottom_mils:
        raise ValueError(
            f"{name} must be ordered as left, bottom, right, top with positive size"
        )
    return left_mils, bottom_mils, right_mils, top_mils


# ============================================================================
# Footprint Container
# ============================================================================


class AltiumPcbFootprint:
    """
    Single footprint within a PcbLib file.

    Contains all primitive types: pads, tracks, arcs, fills, text,
    vias, regions, and component bodies. Each primitive uses the same
    OOP record class as PcbDoc (e.g. AltiumPcbPad, AltiumPcbTrack).
    """

    def __init__(self, name: str = "") -> None:
        """
        Create an in-memory PCB footprint container.

        Use `AltiumPcbLib.add_footprint(...)` or
        `AltiumPcbLib.add_existing_footprint(...)` before calling public
        `add_*` primitive methods so ownership, ordering, and model streams can
        be managed by the parent library.

        Args:
            name: Footprint pattern name stored in the PcbLib.
        """
        self.name: str = name

        self.pads: list["AltiumPcbPad"] = []
        self.tracks: list["AltiumPcbTrack"] = []
        self.arcs: list["AltiumPcbArc"] = []
        self.fills: list["AltiumPcbFill"] = []
        self.texts: list["AltiumPcbText"] = []
        self.vias: list["AltiumPcbVia"] = []
        self.regions: list["AltiumPcbRegion | AltiumPcbShapeBasedRegion"] = []
        self.component_bodies: list["AltiumPcbComponentBody"] = []

        self.parameters: dict[str, str] = {}
        self.primitive_parameter_groups: list[AltiumPcbLibPrimitiveParameterGroup] = []
        self.footprint_primitive_parameters: dict[str, str] = {}

        # Ordered list of all primitives in parse order (for stream assembly)
        self._record_order: list = []

        # OLE storage name (may be truncated to 31 chars for long names)
        self._ole_storage_name: str = name
        self._source_storage_name: str = name

        # Raw binary data for round-trip
        self.raw_header: bytes | None = None
        self._had_header_stream: bool = True
        self.raw_data: bytes | None = None
        self.raw_parameters: bytes | None = None
        self.raw_primitive_parameters: bytes | None = None
        self.raw_widestrings: bytes | None = None
        self.raw_primitive_guids: bytes | None = None
        self.raw_primitive_guids_header: bytes | None = None
        self.raw_extended_primitive_info: bytes | None = None
        self.raw_extended_primitive_info_header: bytes | None = None
        self.extended_primitive_information: list[
            AltiumPcbExtendedPrimitiveInformation
        ] = []
        self.raw_uniqueid_info: bytes | None = None
        self.raw_uniqueid_info_header: bytes | None = None
        # Stream names match without case; a save keeps the source spelling.
        self._uniqueid_info_storage = _UNIQUEID_INFO_STORAGE
        self.raw_corner_radius_chamfer: bytes | None = None
        self.corner_radius_chamfer: list[AltiumPcbCornerRadiusChamfer] = []
        self.raw_via_structure_manager: bytes | None = None
        self.raw_via_structures: bytes | None = None
        self._mask_companion_streams: dict[str, bytes] = {}
        self._mask_companion_primitives: tuple[object, ...] = ()
        self.via_structures: list[AltiumPcbViaStructure] = []
        self.via_structure_links: list[AltiumPcbViaStructureLink] = []
        self._parameter_signature: tuple[tuple[str, str], ...] | None = None
        self._primitive_parameter_signature: tuple[tuple[str, str], ...] | None = None
        self._via_structure_signature: (
            tuple[tuple[int | None, int, int | None, bytes | None], ...] | None
        ) = None
        self._via_structure_parse_failed: bool = False
        self._authoring_builder: Any | None = None
        self._pcblib_svg_layer_names_by_v7_id: dict[int, str] = {}
        self._pcblib_svg_enabled_mechanical_v7_ids: tuple[int, ...] = ()
        # The library that holds this footprint, set when the library loads or
        # syncs its footprints.
        self._library: "weakref.ref[AltiumPcbLib] | None" = None

    @property
    def primitives(self) -> tuple[object, ...]:
        """
        Return footprint primitives in native PcbLib `Data` stream order.

        The typed lists such as `pads`, `vias`, and `tracks` are convenient for
        querying one object family. Use this aggregate view when native
        primitive order matters, for example when replaying a footprint whose
        via-structure side table indexes mixed primitive records.
        """
        return tuple(self._record_order)

    @public_api
    def remove_primitive(self, primitive: object) -> None:
        """
        Remove a single primitive from this footprint by object identity.

        Rebases footprint side tables (`PrimitiveGuids`,
        `UniqueIDPrimitiveInformation`, `ExtendedPrimitiveInformation`,
        `CornerRadiusChamfer`, `ViaStructures`, `SharedUnion`,
        `CustomMaskShapes`), compacts `WideStrings` when a text is removed,
        updates custom-pad `Region` `PADINDEX` links, updates library
        `ComponentParamsTOC` `Pad Count`, and prunes newly unreferenced 3D
        models across the owning library.

        Args:
            primitive: Live primitive instance belonging to this footprint.

        Raises:
            ValueError: If the primitive is not owned by this footprint or
                cannot be removed safely without breaking companion invariants.
        """
        self.remove_primitives((primitive,))

    @public_api
    def remove_primitives(self, primitives: Iterable[object]) -> None:
        """
        Atomically remove one or more primitives from this footprint by object identity.

        Pre-validates all targets and companion constraints before mutating
        the footprint or its owning library. Removing a custom-pad anchor
        `Pad` together with its linked `Region` records in the same batch is
        permitted; leaving a surviving `Region` pointing to a deleted `Pad`
        raises `ValueError`.

        Args:
            primitives: Iterable of distinct live primitive instances belonging
                to this footprint.

        Raises:
            ValueError: If any target is unknown, duplicated, or violates
                companion stream invariants.
        """
        from ._altium_pcblib_removal import remove_footprint_primitives

        remove_footprint_primitives(self, primitives)

    def primitive_guid(self, record_index: int) -> tuple[int, uuid.UUID] | None:
        """
        Return the `PrimitiveGuids/Data` row of the primitive at a Data index.

        `record_index` is the primitive's position in native `Data` stream
        order (see `primitives`). Rows are 24 bytes: a `uint32` row type, a
        `uint32` record index and the GUID in Windows little-endian field
        order. The footprint's own component row (type `0x55`) is never
        returned. Returns `None` when the stream is absent or not whole rows,
        or when no row or more than one row addresses the index.
        """
        data = self.raw_primitive_guids
        if data is None or len(data) % 24:
            return None
        found: tuple[int, uuid.UUID] | None = None
        for offset in range(0, len(data), 24):
            kind, index = struct.unpack_from("<II", data, offset)
            if kind == 0x55 or index != record_index:
                continue
            if found is not None:
                return None
            found = (kind, uuid.UUID(bytes_le=bytes(data[offset + 8 : offset + 24])))
        return found

    def __getstate__(self) -> dict[str, object]:
        state = dict(self.__dict__)
        state["_authoring_builder"] = None
        return state

    def set_footprint_primitive_parameter(self, name: str, value: str) -> None:
        """
        Set one footprint-level user parameter in the `PrimitiveParameters` stream.

        This does not modify `parameters`, which is the standard footprint
        `Parameters` stream used for pattern, height, description, and item ids.
        """
        key = str(name)
        if not key:
            raise ValueError("Footprint primitive-parameter name is required")
        self.footprint_primitive_parameters[key] = str(value)

    def set_parameter(self, name: str, value: str) -> None:
        """
        Set one footprint `Parameters` stream key.

        Use this for standard footprint metadata such as `HEIGHT`, `AREA`,
        `DESCRIPTION`, item identifiers, and other Altium-authored footprint
        parameter keys. This is intentionally separate from
        `set_footprint_primitive_parameter(...)`, which writes the
        `PrimitiveParameters` side stream.
        """
        key = str(name)
        if not key:
            raise ValueError("Footprint parameter name is required")
        self.parameters[key] = str(value)

    @property
    def component_kind(self) -> ComponentKind | int:
        """
        Footprint type from the `Parameters` stream; Standard when unset.

        Altium saves a Net Tie footprint as `COMPONENTKIND=3` (In BOM) or
        `COMPONENTKIND=4` (No BOM) and a Standard one with no field. The
        versioned fields decide as they do for a placed component. A value
        outside `ComponentKind` is kept as its integer. No field names which
        pads a Net Tie joins.
        """
        return parse_pcb_component_kind(self.parameters)

    @property
    def component_kind_raw(self) -> str | None:
        """Stored `COMPONENTKIND` text, or None when the footprint has none."""
        return self.parameters.get("COMPONENTKIND")

    def set_component_kind(self, kind: ComponentKind | int) -> None:
        """
        Set the footprint type in `Parameters`, in the forms Altium saves.

        Standard removes the field; Mechanical, Graphical and the Net Tie
        types write `COMPONENTKIND=<n>`; Standard (No BOM), Jumper and later
        types write `COMPONENTKIND=0` with the type in `COMPONENTKINDVERSION2`,
        as Altium saves a placed component's type.
        """
        value = int(kind)
        if not 0 <= value <= 255:
            raise ValueError(f"component kind must be a byte, got {value}")
        fields: dict[str, str] = {}
        if value >= ComponentKind.STANDARD_NO_BOM:
            fields = {"COMPONENTKIND": "0", "COMPONENTKINDVERSION2": str(value)}
        elif value != ComponentKind.STANDARD:
            fields = {"COMPONENTKIND": str(value)}
        # Present keys keep their place; new ones go last.
        for key in ("COMPONENTKIND", "COMPONENTKINDVERSION2", "COMPONENTKINDVERSION3"):
            if key in fields:
                self.parameters[key] = fields[key]
            else:
                self.parameters.pop(key, None)

    def _bind_authoring_builder(self, builder: Any) -> None:
        self._authoring_builder = builder

    def _bind_library(self, library: "AltiumPcbLib") -> None:
        self._library = weakref.ref(library)

    def layers(self) -> "PcbLayerContext":
        """
        Return the layer context this footprint is read in.

        The context of the library that holds the footprint, the same object
        `AltiumPcbLib.layers()` returns. A footprint no library holds, or one
        authored but not yet saved into it, gets a library context of its own:
        Altium's standard two-layer stack plus every layer it uses, with the
        library's layer names.

        Returns:
            The footprint's `PcbLayerContext`.
        """
        library = self._library() if self._library is not None else None
        if library is not None and any(item is self for item in library.footprints):
            return library.layers()
        from .altium_pcb_layer_context import build_footprint_layer_context

        return build_footprint_layer_context(self)

    def _bind_pcblib_svg_layer_cache(
        self,
        names_by_v7_id: Mapping[int, str],
        enabled_mechanical_v7_ids: Sequence[int],
    ) -> None:
        self._pcblib_svg_layer_names_by_v7_id = {
            int(layer_id): str(name)
            for layer_id, name in names_by_v7_id.items()
            if str(name)
        }
        self._pcblib_svg_enabled_mechanical_v7_ids = tuple(
            sorted({int(layer_id) for layer_id in enabled_mechanical_v7_ids})
        )

    def _pcblib_svg_layer_cache(self) -> tuple[dict[int, str], tuple[int, ...]]:
        profile = (
            getattr(self._authoring_builder, "profile", None)
            if self._authoring_builder is not None
            else None
        )
        library_data = getattr(profile, "library_data", None)
        if library_data is not None:
            return _pcblib_svg_layer_cache_from_layer_table(library_data.layer_table)
        return (
            dict(self._pcblib_svg_layer_names_by_v7_id),
            self._pcblib_svg_enabled_mechanical_v7_ids,
        )

    def _require_authoring_builder(self) -> Any:
        if self._authoring_builder is None:
            raise RuntimeError(
                "Footprint is not attached to an authoring PcbLib. "
                "Create or attach it with AltiumPcbLib.add_footprint(...) or "
                "AltiumPcbLib.add_existing_footprint(...) before adding primitives."
            )
        return self._authoring_builder

    def add_pad(
        self,
        *,
        designator: str,
        position_mils: PcbPointMils,
        width_mils: float,
        height_mils: float,
        layer: PcbLayerLike = PcbLayer.TOP,
        shape: int | str | PadShape = PadShape.RECTANGLE,
        rotation_degrees: float = 0.0,
        hole_size_mils: float = 0.0,
        plated: bool | None = None,
        corner_radius_percent: int | float | None = None,
        top_shape: int | str | PadShape | None = None,
        top_width_mils: float | None = None,
        top_height_mils: float | None = None,
        mid_shape: int | str | PadShape | None = None,
        mid_width_mils: float | None = None,
        mid_height_mils: float | None = None,
        bottom_shape: int | str | PadShape | None = None,
        bottom_width_mils: float | None = None,
        bottom_height_mils: float | None = None,
        pad_mode: int | None = None,
        slot_length_mils: float = 0.0,
        slot_rotation_degrees: float = 0.0,
        hole_shape: int | str | PadHoleShape = PadHoleShape.ROUND,
        solder_mask_expansion: PcbMaskExpansionInput = None,
        solder_mask_expansion_mode: PcbMaskExpansionModeInput | None = None,
        solder_mask_expansion_mils: float | None = None,
        paste_mask_expansion: PcbMaskExpansionInput = None,
        paste_mask_expansion_mode: PcbMaskExpansionModeInput | None = None,
        paste_mask_expansion_mils: float | None = None,
        hole_positive_tolerance_mils: float | None = None,
        hole_negative_tolerance_mils: float | None = None,
        is_test_fab_top: bool = False,
        is_test_fab_bottom: bool = False,
        is_assy_testpoint_top: bool = False,
        is_assy_testpoint_bottom: bool = False,
        solder_mask_expansion_bottom_mils: float | None = None,
        jumper_id: int = 0,
    ) -> AltiumPcbPad:
        """
        Add a pad to this footprint using public mil units.

        Args:
            designator: Pad designator text, for example `"1"`.
            position_mils: Pad center as `(x_mils, y_mils)`.
            width_mils: Pad width in mils.
            height_mils: Pad height in mils.
            layer: `PcbLayerRef`, semantic token, `PcbLayer`, or legacy/TV6
                layer integer id. Raw integers remain legacy-only.
            shape: Pad shape.
            rotation_degrees: Pad rotation in degrees.
            hole_size_mils: Drill hole size in mils. Use 0 for SMT pads.
            plated: Optional plated-through flag. When omitted, a pad with a
                hole is plated and one without is not.
            corner_radius_percent: Optional rounded-rectangle corner radius
                percentage. Fractional values (for example `18.181818`) are
                preserved exactly via the CornerRadiusChamfer lane for
                top/bottom pads.
            top_shape: Optional top-layer body shape for local-stack pads.
            top_width_mils: Optional top-layer body width in mils.
            top_height_mils: Optional top-layer body height in mils.
            mid_shape: Optional inner-layer body shape for local-stack pads.
            mid_width_mils: Optional inner-layer body width in mils.
            mid_height_mils: Optional inner-layer body height in mils.
            bottom_shape: Optional bottom-layer body shape for local-stack pads.
            bottom_width_mils: Optional bottom-layer body width in mils.
            bottom_height_mils: Optional bottom-layer body height in mils.
            pad_mode: Optional native pad mode. Use 1 for explicit local-stack
                body geometry.
            slot_length_mils: Optional total slotted-hole length in mils.
            slot_rotation_degrees: Optional slotted-hole rotation in degrees.
            hole_shape: Drill shape: `"round"`, `"square"`, or `"slot"`.
                Slots also require `slot_length_mils`.
            solder_mask_expansion: Optional `PcbMaskExpansion`, mode string, or
                native mode id for solder-mask expansion.
            solder_mask_expansion_mode: Optional solder-mask mode string/id:
                `"none"`, `"rule"`, or `"manual"`.
            solder_mask_expansion_mils: Signed manual solder-mask expansion in
                mils. Required when the solder mode is `"manual"`.
            paste_mask_expansion: Optional `PcbMaskExpansion`, mode string, or
                native mode id for paste-mask expansion.
            paste_mask_expansion_mode: Optional paste-mask mode string/id:
                `"none"`, `"rule"`, or `"manual"`.
            paste_mask_expansion_mils: Signed manual paste-mask expansion in
                mils. Required when the paste mode is `"manual"`.
            hole_positive_tolerance_mils: Optional upper drill-hole tolerance
                in mils.
            hole_negative_tolerance_mils: Optional lower drill-hole tolerance
                magnitude in mils.
            is_test_fab_top: Top-side fabrication testpoint flag.
            is_test_fab_bottom: Bottom-side fabrication testpoint flag.
            is_assy_testpoint_top: Top-side assembly testpoint flag.
            is_assy_testpoint_bottom: Bottom-side assembly testpoint flag.
            solder_mask_expansion_bottom_mils: Optional signed bottom-side
                solder-mask expansion in mils, saved separately from the top's
                as Altium saves one. When omitted, the bottom side takes the
                top's expansion.

        Returns:
            The authored `AltiumPcbPad` record.
        """
        # A PcbLib footprint pad follows the PcbDoc pad number rule: Altium
        # loses the pad and every later pad of the footprint once it is shown
        # or saved.
        validate_pad_designator_number(designator)
        x_mils, y_mils = _coerce_point_mils(position_mils, "position_mils")
        return self._require_authoring_builder().add_pad(
            self,
            designator=designator,
            x_mil=x_mils,
            y_mil=y_mils,
            width_mil=width_mils,
            height_mil=height_mils,
            layer=layer,
            shape=shape,
            rotation_degrees=rotation_degrees,
            hole_size_mil=hole_size_mils,
            plated=plated,
            corner_radius_percent=corner_radius_percent,
            top_shape=top_shape,
            top_width_mils=top_width_mils,
            top_height_mils=top_height_mils,
            mid_shape=mid_shape,
            mid_width_mils=mid_width_mils,
            mid_height_mils=mid_height_mils,
            bottom_shape=bottom_shape,
            bottom_width_mils=bottom_width_mils,
            bottom_height_mils=bottom_height_mils,
            pad_mode=pad_mode,
            slot_length_mil=slot_length_mils,
            slot_rotation_degrees=slot_rotation_degrees,
            hole_shape=hole_shape,
            solder_mask_expansion=solder_mask_expansion,
            solder_mask_expansion_mode=solder_mask_expansion_mode,
            solder_mask_expansion_mils=solder_mask_expansion_mils,
            paste_mask_expansion=paste_mask_expansion,
            paste_mask_expansion_mode=paste_mask_expansion_mode,
            paste_mask_expansion_mils=paste_mask_expansion_mils,
            hole_positive_tolerance_mil=hole_positive_tolerance_mils,
            hole_negative_tolerance_mil=hole_negative_tolerance_mils,
            is_test_fab_top=is_test_fab_top,
            is_test_fab_bottom=is_test_fab_bottom,
            is_assy_testpoint_top=is_assy_testpoint_top,
            is_assy_testpoint_bottom=is_assy_testpoint_bottom,
            solder_mask_expansion_bottom_mils=solder_mask_expansion_bottom_mils,
            jumper_id=jumper_id,
        )

    def add_custom_pad(
        self,
        *,
        designator: str,
        position_mils: PcbPointMils,
        outline_points_mils: list[tuple[float, float]],
        layer: int | PcbLayer = PcbLayer.TOP,
        offset_mils: PcbPointMils = (0.0, 0.0),
        anchor_diameter_mils: float = 1.0,
        anchor_width_mils: float | None = None,
        anchor_height_mils: float | None = None,
        anchor_rotation_degrees: float = 0.0,
        anchor_shape: int | str | PadShape = PadShape.CIRCLE,
        pad_index: int | None = None,
        hole_points_mils: list[list[tuple[float, float]]] | None = None,
        outline_points_are_local: bool = True,
        layer_shapes: Sequence["PcbCustomPadLayerShapeSpec"] | None = None,
        hole_size_mils: float = 0.0,
        plated: bool | None = None,
        slot_length_mils: float = 0.0,
        slot_rotation_degrees: float = 0.0,
        hole_shape: int | str | PadHoleShape = PadHoleShape.ROUND,
        hole_positive_tolerance_mils: float | None = None,
        hole_negative_tolerance_mils: float | None = None,
        anchor_mid_shape: int | str | PadShape | None = None,
        anchor_mid_width_mils: float | None = None,
        anchor_mid_height_mils: float | None = None,
        anchor_bottom_shape: int | str | PadShape | None = None,
        anchor_bottom_width_mils: float | None = None,
        anchor_bottom_height_mils: float | None = None,
        anchor_layer: int | PcbLayer | None = None,
        paste_rule_expansion: bool | None = None,
        solder_rule_expansion: bool | None = None,
        solder_mask_expansion: PcbMaskExpansionInput = None,
        solder_mask_expansion_mode: PcbMaskExpansionModeInput | None = None,
        solder_mask_expansion_mils: float | None = None,
        paste_mask_expansion: PcbMaskExpansionInput = None,
        paste_mask_expansion_mode: PcbMaskExpansionModeInput | None = None,
        paste_mask_expansion_mils: float | None = None,
    ) -> AltiumPcbPad:
        """
        Add a custom pad using mil units and local or absolute polygon points.

        Args:
            designator: Pad designator text.
            position_mils: Anchor pad center as `(x_mils, y_mils)`.
            outline_points_mils: Custom pad outline points in mils.
            layer: Target PCB layer.
            offset_mils: Offset from anchor center to custom shape center.
            anchor_diameter_mils: Diameter of the small anchor pad in mils.
            anchor_width_mils: Optional anchor pad width in mils. Defaults to
                `anchor_diameter_mils`.
            anchor_height_mils: Optional anchor pad height in mils. Defaults to
                `anchor_diameter_mils`.
            anchor_rotation_degrees: Anchor pad rotation in degrees.
            anchor_shape: Anchor pad shape.
            pad_index: Optional 1-based native PADINDEX override for advanced
                compatibility. Omit for the actual authored pad index.
            hole_points_mils: Optional cutout polygons in mils.
            outline_points_are_local: Treat outline points as shape-local offsets.
            paste_rule_expansion: Compatibility alias. `True` maps to
                `paste_mask_expansion_mode="rule"` and `False` maps to
                `"none"`.
            solder_rule_expansion: Compatibility alias. `True` maps to
                `solder_mask_expansion_mode="rule"` and `False` maps to
                `"none"`.
            solder_mask_expansion: Optional explicit solder-mask expansion
                dataclass/mode.
            solder_mask_expansion_mode: Optional solder-mask mode string/id:
                `"none"`, `"rule"`, or `"manual"`.
            solder_mask_expansion_mils: Signed manual solder-mask expansion in
                mils. Required when the solder mode is `"manual"`.
            paste_mask_expansion: Optional explicit paste-mask expansion
                dataclass/mode.
            paste_mask_expansion_mode: Optional paste-mask mode string/id:
                `"none"`, `"rule"`, or `"manual"`.
            paste_mask_expansion_mils: Signed manual paste-mask expansion in
                mils. Required when the paste mode is `"manual"`.

        Returns:
            The authored custom `AltiumPcbPad` record.
        """
        x_mils, y_mils = _coerce_point_mils(position_mils, "position_mils")
        offset_x_mils, offset_y_mils = _coerce_point_mils(offset_mils, "offset_mils")
        validate_pad_designator_number(designator)
        return self._require_authoring_builder().add_custom_pad(
            self,
            designator=designator,
            x_mil=x_mils,
            y_mil=y_mils,
            outline_points_mil=outline_points_mils,
            layer=layer,
            offset_x_mil=offset_x_mils,
            offset_y_mil=offset_y_mils,
            anchor_diameter_mil=anchor_diameter_mils,
            anchor_width_mil=anchor_width_mils,
            anchor_height_mil=anchor_height_mils,
            anchor_rotation_degrees=anchor_rotation_degrees,
            anchor_shape=anchor_shape,
            pad_index=pad_index,
            hole_points_mil=hole_points_mils,
            outline_points_are_local=outline_points_are_local,
            layer_shapes=layer_shapes,
            hole_size_mils=hole_size_mils,
            plated=plated,
            slot_length_mils=slot_length_mils,
            slot_rotation_degrees=slot_rotation_degrees,
            hole_shape=hole_shape,
            hole_positive_tolerance_mils=hole_positive_tolerance_mils,
            hole_negative_tolerance_mils=hole_negative_tolerance_mils,
            anchor_mid_shape=anchor_mid_shape,
            anchor_mid_width_mils=anchor_mid_width_mils,
            anchor_mid_height_mils=anchor_mid_height_mils,
            anchor_bottom_shape=anchor_bottom_shape,
            anchor_bottom_width_mils=anchor_bottom_width_mils,
            anchor_bottom_height_mils=anchor_bottom_height_mils,
            anchor_layer=anchor_layer,
            paste_rule_expansion=paste_rule_expansion,
            solder_rule_expansion=solder_rule_expansion,
            solder_mask_expansion=solder_mask_expansion,
            solder_mask_expansion_mode=solder_mask_expansion_mode,
            solder_mask_expansion_mils=solder_mask_expansion_mils,
            paste_mask_expansion=paste_mask_expansion,
            paste_mask_expansion_mode=paste_mask_expansion_mode,
            paste_mask_expansion_mils=paste_mask_expansion_mils,
        )

    def add_track(
        self,
        start_mils: PcbPointMils,
        end_mils: PcbPointMils,
        *,
        width_mils: float,
        layer: PcbLayerLike = PcbLayer.TOP_OVERLAY,
        v7_layer_id: int | None = None,
        solder_mask_expansion_mils: float | None = None,
        paste_mask_expansion_mils: float | None = None,
    ) -> AltiumPcbTrack:
        """
        Add a straight track segment to this footprint using mil units.

        Args:
            start_mils: Track start as `(x_mils, y_mils)`.
            end_mils: Track end as `(x_mils, y_mils)`.
            width_mils: Track width in mils.
            layer: `PcbLayerRef`, semantic token, `PcbLayer`, or legacy/TV6
                layer integer id. Raw integers remain legacy-only.
            v7_layer_id: Optional explicit serialized V7 saved layer id for
                compatibility with source libraries that store it separately.
            solder_mask_expansion_mils: Optional manual solder-mask expansion.
            paste_mask_expansion_mils: Optional manual paste-mask expansion.

        Returns:
            The authored `AltiumPcbTrack` record.
        """
        start_x_mils, start_y_mils = _coerce_point_mils(start_mils, "start_mils")
        end_x_mils, end_y_mils = _coerce_point_mils(end_mils, "end_mils")
        return self._require_authoring_builder().add_track(
            self,
            start_x_mil=start_x_mils,
            start_y_mil=start_y_mils,
            end_x_mil=end_x_mils,
            end_y_mil=end_y_mils,
            width_mil=width_mils,
            layer=layer,
            v7_layer_id=v7_layer_id,
            solder_mask_expansion_mil=solder_mask_expansion_mils,
            paste_mask_expansion_mil=paste_mask_expansion_mils,
        )

    def add_arc(
        self,
        *,
        center_mils: PcbPointMils,
        radius_mils: float,
        start_angle_degrees: float,
        end_angle_degrees: float,
        width_mils: float,
        layer: PcbLayerLike = PcbLayer.TOP_OVERLAY,
        v7_layer_id: int | None = None,
        solder_mask_expansion_mils: float | None = None,
        paste_mask_expansion_mils: float | None = None,
    ) -> AltiumPcbArc:
        """
        Add a circular arc to this footprint using mil units and degree angles.

        Args:
            center_mils: Arc center as `(x_mils, y_mils)`.
            radius_mils: Arc radius in mils.
            start_angle_degrees: Start angle in degrees.
            end_angle_degrees: End angle in degrees.
            width_mils: Arc stroke width in mils.
            layer: `PcbLayerRef`, semantic token, `PcbLayer`, or legacy/TV6
                layer integer id. Raw integers remain legacy-only.
            v7_layer_id: Optional explicit serialized V7 saved layer id.
            solder_mask_expansion_mils: Optional manual solder-mask expansion.
            paste_mask_expansion_mils: Optional manual paste-mask expansion.

        Returns:
            The authored `AltiumPcbArc` record.
        """
        center_x_mils, center_y_mils = _coerce_point_mils(center_mils, "center_mils")
        return self._require_authoring_builder().add_arc(
            self,
            center_x_mil=center_x_mils,
            center_y_mil=center_y_mils,
            radius_mil=radius_mils,
            start_angle_degrees=start_angle_degrees,
            end_angle_degrees=end_angle_degrees,
            width_mil=width_mils,
            layer=layer,
            v7_layer_id=v7_layer_id,
            solder_mask_expansion_mil=solder_mask_expansion_mils,
            paste_mask_expansion_mil=paste_mask_expansion_mils,
        )

    def add_fill(
        self,
        corner1_mils: PcbPointMils,
        corner2_mils: PcbPointMils,
        *,
        layer: PcbLayerLike = PcbLayer.TOP_OVERLAY,
        rotation_degrees: float = 0.0,
        v7_layer_id: int | None = None,
        solder_mask_expansion_mils: float | None = None,
        paste_mask_expansion_mils: float | None = None,
    ) -> AltiumPcbFill:
        """
        Add a rectangular fill to this footprint using opposite mil corners.

        Args:
            corner1_mils: First fill corner as `(x_mils, y_mils)`.
            corner2_mils: Opposite fill corner as `(x_mils, y_mils)`.
            layer: `PcbLayerRef`, semantic token, `PcbLayer`, or legacy/TV6
                layer integer id. Raw integers remain legacy-only.
            rotation_degrees: Fill rotation in degrees.
            v7_layer_id: Optional explicit serialized V7 saved layer id.
            solder_mask_expansion_mils: Optional manual solder-mask expansion.
            paste_mask_expansion_mils: Optional manual paste-mask expansion.

        Returns:
            The authored `AltiumPcbFill` record.
        """
        pos1_x_mils, pos1_y_mils = _coerce_point_mils(corner1_mils, "corner1_mils")
        pos2_x_mils, pos2_y_mils = _coerce_point_mils(corner2_mils, "corner2_mils")
        return self._require_authoring_builder().add_fill(
            self,
            pos1_x_mil=pos1_x_mils,
            pos1_y_mil=pos1_y_mils,
            pos2_x_mil=pos2_x_mils,
            pos2_y_mil=pos2_y_mils,
            layer=layer,
            rotation_degrees=rotation_degrees,
            v7_layer_id=v7_layer_id,
            solder_mask_expansion_mil=solder_mask_expansion_mils,
            paste_mask_expansion_mil=paste_mask_expansion_mils,
        )

    def add_via(
        self,
        *,
        position_mils: PcbPointMils,
        diameter_mils: float,
        hole_size_mils: float,
        layer_start: PcbLayerLike = PcbLayer.TOP,
        layer_end: PcbLayerLike = PcbLayer.BOTTOM,
        ipc4761_via_type: int | PcbIpc4761ViaType = PcbIpc4761ViaType.NONE,
        ipc4761_features: Sequence[AltiumPcbViaStructureFeature] | None = None,
        propagation_delay_ps: float | None = None,
        hole_positive_tolerance_mils: float | None = None,
        hole_negative_tolerance_mils: float | None = None,
        is_tent_top: bool | None = None,
        is_tent_bottom: bool | None = None,
        solder_mask_expansion_top_mils: float | None = None,
        solder_mask_expansion_bottom_mils: float | None = None,
        solder_mask_expansion: PcbMaskExpansionInput = None,
        is_test_fab_top: bool = False,
        is_test_fab_bottom: bool = False,
        is_assy_testpoint_top: bool = False,
        is_assy_testpoint_bottom: bool = False,
    ) -> AltiumPcbVia:
        """
        Add a via primitive to this footprint using mil units.

        Args:
            position_mils: Via center as `(x_mils, y_mils)`.
            diameter_mils: Via pad diameter in mils.
            hole_size_mils: Via drill diameter in mils.
            layer_start: Start signal layer as `PcbLayerRef`, semantic token,
                `PcbLayer`, or legacy/TV6 integer id. Raw integers remain
                legacy-only.
            layer_end: End signal layer as `PcbLayerRef`, semantic token,
                `PcbLayer`, or legacy/TV6 integer id. Raw integers remain
                legacy-only.
            ipc4761_via_type: Optional IPC-4761 via-protection type.
            ipc4761_features: Optional explicit IPC-4761 feature rows. Omit to
                use Altium's default rows for `ipc4761_via_type`.
            propagation_delay_ps: Optional via propagation delay in picoseconds.
            hole_positive_tolerance_mils: Optional upper drill-hole tolerance
                in mils.
            hole_negative_tolerance_mils: Optional lower drill-hole tolerance
                magnitude in mils.
            is_tent_top: Optional top-side tenting flag.
            is_tent_bottom: Optional bottom-side tenting flag.
            solder_mask_expansion_top_mils: Optional signed top/front manual
                solder-mask expansion in mils.
            solder_mask_expansion_bottom_mils: Optional signed bottom/back
                manual solder-mask expansion in mils. Without tenting, a side
                left out takes the other side's value; differing sides are
                saved as separate expansions.
            solder_mask_expansion: Optional solder-mask mode saved as given,
                whatever the tenting flags (`PcbMaskExpansion` or a mode
                name): Altium saves tent flags beside a Rule mode too and
                applies them where no rule saves tenting. Rule and None save
                cache state 0 (read as Rule); Manual saves its expansion.
            is_test_fab_top: Top-side fabrication testpoint flag.
            is_test_fab_bottom: Bottom-side fabrication testpoint flag.
            is_assy_testpoint_top: Top-side assembly testpoint flag.
            is_assy_testpoint_bottom: Bottom-side assembly testpoint flag.

        Returns:
            The authored `AltiumPcbVia` record.
        """
        x_mils, y_mils = _coerce_point_mils(position_mils, "position_mils")
        return self._require_authoring_builder().add_via(
            self,
            x_mil=x_mils,
            y_mil=y_mils,
            diameter_mil=diameter_mils,
            hole_size_mil=hole_size_mils,
            layer_start=layer_start,
            layer_end=layer_end,
            ipc4761_via_type=ipc4761_via_type,
            ipc4761_features=ipc4761_features,
            propagation_delay_ps=propagation_delay_ps,
            hole_positive_tolerance_mil=hole_positive_tolerance_mils,
            hole_negative_tolerance_mil=hole_negative_tolerance_mils,
            is_tent_top=is_tent_top,
            is_tent_bottom=is_tent_bottom,
            solder_mask_expansion_top_mil=solder_mask_expansion_top_mils,
            solder_mask_expansion_bottom_mil=solder_mask_expansion_bottom_mils,
            solder_mask_expansion=solder_mask_expansion,
            is_test_fab_top=is_test_fab_top,
            is_test_fab_bottom=is_test_fab_bottom,
            is_assy_testpoint_top=is_assy_testpoint_top,
            is_assy_testpoint_bottom=is_assy_testpoint_bottom,
        )

    def add_mask_record(
        self,
        primitive: AltiumPcbTrack | AltiumPcbArc | AltiumPcbFill | AltiumPcbRegion,
        *,
        solder_mask_expansion: PcbMaskExpansionInput = None,
        paste_mask_expansion: PcbMaskExpansionInput = None,
    ) -> "AltiumPcbExtendedPrimitiveInformation":
        """
        Save one of this footprint's primitives' own solder- and paste-mask modes.

        Altium saves them as the primitive's ExtendedPrimitiveInformation
        `Type=Mask` record in any mode: `None` (a side left out), `Rule`, or
        `Manual` with its expansion (`PcbMaskExpansion` or a mode name).

        Args:
            primitive: A Track, Arc, Fill or ordinary Region of this footprint
                with no Mask record yet.
            solder_mask_expansion: The solder side.
            paste_mask_expansion: The paste side.

        Returns:
            The record, as the footprint's ExtendedPrimitiveInformation keeps it.
        """
        return self._require_authoring_builder().add_mask_record(
            self,
            primitive,
            solder_mask_expansion=solder_mask_expansion,
            paste_mask_expansion=paste_mask_expansion,
        )

    def add_region(
        self,
        *,
        outline_points_mils: Sequence[PcbRegionOutlinePoint],
        layer: PcbLayerLike = PcbLayer.TOP,
        hole_points_mils: Sequence[Sequence[PcbRegionOutlinePoint]] | None = None,
        kind: int | PcbRegionKind = PcbRegionKind.COPPER,
        is_board_cutout: bool = False,
        is_shapebased: bool = False,
        is_keepout: bool = False,
        keepout_restrictions: int = 0,
        subpoly_index: int | None = None,
        cavity_height_mils: float = 0.0,
        v7_layer: str | None = None,
    ) -> AltiumPcbRegion:
        """
        Add a region to this footprint using mil-unit vertices.

        The outline is a list of `(x, y)` points or `PcbRegionOutlineVertex`
        items, which may carry a true arc to the next vertex. A straight
        outline writes an ordinary Region as before. An outline with arcs
        writes Altium's own PcbLib arc profile: the exact vertices in the
        Region's properties and the flattened contour Altium generates
        beside them, which callers never compute. Read it back with
        `region.exact_outline` (arcs) and `region.outline_vertices`
        (flattened).

        Args:
            outline_points_mils: Outer outline vertices in mils.
            layer: `PcbLayerRef`, semantic token, `PcbLayer`, or legacy/TV6
                layer integer id. Raw integers remain legacy-only.
            hole_points_mils: Optional hole outlines in mils. Hole arcs are
                flattened, because Altium stores Region holes as straight
                point contours.
            kind: Native region kind. Prefer `PcbRegionKind` values when
                authoring new public examples.
            is_board_cutout: Mark the region as a board cutout.
            is_shapebased: Write as shape-based region metadata where supported.
            is_keepout: Mark the region as a keepout.
            keepout_restrictions: Native keepout restriction bitmask.
            subpoly_index: Native sub-polygon index; by default 0 for a
                straight outline and -1 (no polygon) for one with arcs.
            cavity_height_mils: Cavity definition height in mils for
                `PcbRegionKind.CAVITY_DEFINITION` regions.
            v7_layer: Optional native `V7_LAYER` property override for legacy
                `PcbLayer`/integer layer inputs. Semantic layer refs and tokens
                should be supplied through `layer`.

        Returns:
            The authored `AltiumPcbRegion` record.
        """
        return self._require_authoring_builder().add_region(
            self,
            outline_points_mil=outline_points_mils,
            layer=layer,
            hole_points_mil=hole_points_mils,
            kind=kind,
            is_board_cutout=is_board_cutout,
            is_shapebased=is_shapebased,
            is_keepout=is_keepout,
            keepout_restrictions=keepout_restrictions,
            subpoly_index=subpoly_index,
            cavity_height_mil=cavity_height_mils,
            v7_layer=v7_layer,
        )

    def add_text(
        self,
        *,
        text: str,
        position_mils: PcbPointMils,
        height_mils: float,
        layer: PcbLayerLike = PcbLayer.TOP_OVERLAY,
        rotation_degrees: float = 0.0,
        stroke_width_mils: float = 10.0,
        font_kind: str | PcbTextKind = PcbTextKind.STROKE,
        stroke_font_type: int | str = "default",
        font_name: str = "Arial",
        bold: bool = False,
        italic: bool = False,
        barcode_kind: int | PcbBarcodeKind = PcbBarcodeKind.CODE_39,
        barcode_render_mode: int | PcbBarcodeRenderMode = (
            PcbBarcodeRenderMode.BY_FULL_WIDTH
        ),
        barcode_full_size_mils: tuple[float, float] | None = None,
        barcode_margin_mils: tuple[float, float] = (
            PCB_TEXT_BARCODE_MARGIN_MILS,
            PCB_TEXT_BARCODE_MARGIN_MILS,
        ),
        barcode_min_width_mils: float = PCB_TEXT_BARCODE_MIN_WIDTH_MILS,
        barcode_show_text: bool = True,
        barcode_inverted: bool = True,
        is_comment: bool = False,
        is_designator: bool = False,
        is_mirrored: bool = False,
        is_inverted: bool = False,
        inverted_margin_mils: float = 0.0,
        use_inverted_rectangle: bool = False,
        inverted_rectangle_size_mils: tuple[float, float] | None = None,
        is_frame: bool = False,
        frame_size_mils: tuple[float, float] | None = None,
        text_justification: int | PcbTextJustification | None = None,
    ) -> AltiumPcbText:
        """
        Add text to this footprint using mil units.

        `font_kind` accepts `"stroke"`, `"truetype"`, and `"barcode"`. Stroke
        text writes Altium stroke encoding (`font_type=0`). TrueType text
        writes `font_type=1`. Barcode text writes `font_type=2` and preserves
        the native barcode sizing/options block.

        Args:
            text: Text content.
            position_mils: Text position as `(x_mils, y_mils)`: X/Y, or for
                a single-line Text with `text_justification` the point the
                justification names on its text box (Altium's snap point,
                from which it derives X/Y). A frame's position is its
                lower-left corner.
            height_mils: Text height in mils.
            layer: `PcbLayerRef`, semantic token, `PcbLayer`, or legacy/TV6
                layer integer id. Raw integers remain legacy-only.
            rotation_degrees: Text rotation in degrees.
            stroke_width_mils: Stroke font line width in mils.
            font_kind: Text rendering mode, `"stroke"`, `"truetype"`, or
                `"barcode"`.
            stroke_font_type: Stroke font family label or native id. Accepted
                values are `"default"`/1, `"sans-serif"`/2, and `"serif"`/3.
            font_name: Native stroke/TrueType font name metadata.
            bold: Enable bold style for TrueType text.
            italic: Enable italic style for TrueType text.
            barcode_kind: `PcbBarcodeKind` symbology for barcode text.
            barcode_render_mode: `PcbBarcodeRenderMode` sizing mode.
            barcode_full_size_mils: Optional `(width_mils, height_mils)` for
                the native barcode full-size fields.
            barcode_margin_mils: `(x_mils, y_mils)` barcode quiet-zone margins.
            barcode_min_width_mils: Minimum barcode module width.
            barcode_show_text: Show human-readable text below the barcode.
            barcode_inverted: Enable native barcode inverted rendering.
            is_comment: Mark as component comment/value text.
            is_designator: Mark as component designator text.
            is_mirrored: Mirror text geometry.
            is_inverted: Enable inverted text rendering.
            inverted_margin_mils: Inverted text margin in mils.
            use_inverted_rectangle: Use an explicit inverted rectangle instead
                of deriving the box from text extents.
            inverted_rectangle_size_mils: Optional inverted rectangle
                `(width_mils, height_mils)`.
            is_frame: Create multiline text-frame text.
            frame_size_mils: Text-frame `(width_mils, height_mils)`.
            text_justification: Optional `PcbTextJustification`, saved as
                valid; it places a single-line Text by that point and aligns a
                frame's lines.

        Returns:
            The authored `AltiumPcbText` record.
        """
        x_mils, y_mils = _coerce_point_mils(position_mils, "position_mils")
        return self._require_authoring_builder().add_text(
            self,
            text=text,
            x_mil=x_mils,
            y_mil=y_mils,
            height_mil=height_mils,
            layer=layer,
            rotation_degrees=rotation_degrees,
            stroke_width_mil=stroke_width_mils,
            font_kind=font_kind,
            stroke_font_type=stroke_font_type,
            font_name=font_name,
            bold=bold,
            italic=italic,
            barcode_kind=barcode_kind,
            barcode_render_mode=barcode_render_mode,
            barcode_full_size_mils=barcode_full_size_mils,
            barcode_margin_mils=barcode_margin_mils,
            barcode_min_width_mils=barcode_min_width_mils,
            barcode_show_text=barcode_show_text,
            barcode_inverted=barcode_inverted,
            is_comment=is_comment,
            is_designator=is_designator,
            is_mirrored=is_mirrored,
            is_inverted=is_inverted,
            inverted_margin_mil=inverted_margin_mils,
            use_inverted_rectangle=use_inverted_rectangle,
            inverted_rectangle_size_mil=inverted_rectangle_size_mils,
            is_frame=is_frame,
            frame_size_mil=frame_size_mils,
            text_justification=None
            if text_justification is None
            else int(text_justification),
        )

    def add_component_body(
        self,
        *,
        outline_points_mils: list[tuple[float, float]],
        layer: PcbLayerLike = PcbLayer.MECHANICAL_1,
        overall_height_mils: float,
        standoff_height_mils: float = 0.5,
        cavity_height_mils: float = 0.0,
        body_projection: PcbBodyProjection = PcbBodyProjection.TOP,
        model: AltiumPcbModel | None = None,
        model_2d_mils: PcbPointMils = (0.0, 0.0),
        model_2d_rotation_degrees: float = 0.0,
        model_3d_rotx_degrees: float | None = None,
        model_3d_roty_degrees: float | None = None,
        model_3d_rotz_degrees: float | None = None,
        model_3d_dz_mils: float | None = None,
        model_checksum: int | None = None,
        identifier: str | None = None,
        name: str = " ",
        body_color_3d: int = 0x808080,
        body_opacity_3d: float = 1.0,
        model_type: int = 1,
        model_source: str | None = None,
    ) -> AltiumPcbComponentBody:
        """
        Add a component body outline using mil-unit vertices.

        This low-level helper maps directly to Altium's component-body record.
        Use `add_extruded_3d_body(...)` for a generic extruded solid and
        `add_embedded_3d_model(...)` for a STEP-backed model body.

        Args:
            outline_points_mils: Footprint-local 2D projection polygon vertices
                in mils.
            layer: `PcbLayerRef`, semantic token, `PcbLayer`, or legacy/TV6
                layer integer id that owns the projection. Raw integers remain
                legacy-only.
            overall_height_mils: Top Z height of the body in mils.
            standoff_height_mils: Bottom Z height of the body in mils.
            cavity_height_mils: Native cavity height field in mils.
            body_projection: `PcbBodyProjection` side/projection mode.
            model: Optional embedded or linked `AltiumPcbModel`.
            model_2d_mils: 2D model placement point as `(x_mils, y_mils)`.
            model_2d_rotation_degrees: 2D model placement rotation in degrees.
            model_3d_rotx_degrees: Optional 3D model X-axis rotation override.
            model_3d_roty_degrees: Optional 3D model Y-axis rotation override.
            model_3d_rotz_degrees: Optional 3D model Z-axis rotation override.
            model_3d_dz_mils: Optional 3D model Z offset override in mils.
            model_checksum: Optional native model checksum override.
            identifier: Optional native body identifier.
            name: Body name shown by Altium.
            body_color_3d: Native Win32 color integer for generic 3D bodies.
            body_opacity_3d: Body opacity from 0.0 to 1.0.
            model_type: Native model type. Use 0 for extruded bodies and 1 for
                STEP-backed bodies.
            model_source: Optional native model source string override.

        Returns:
            The authored `AltiumPcbComponentBody` record.
        """
        model_2d_x_mils, model_2d_y_mils = _coerce_point_mils(
            model_2d_mils, "model_2d_mils"
        )
        return self._require_authoring_builder().add_component_body(
            self,
            outline_points_mil=outline_points_mils,
            layer=layer,
            overall_height_mil=overall_height_mils,
            standoff_height_mil=standoff_height_mils,
            cavity_height_mil=cavity_height_mils,
            body_projection=body_projection,
            model=model,
            model_2d_x_mil=model_2d_x_mils,
            model_2d_y_mil=model_2d_y_mils,
            model_2d_rotation_degrees=model_2d_rotation_degrees,
            model_3d_rotx_degrees=model_3d_rotx_degrees,
            model_3d_roty_degrees=model_3d_roty_degrees,
            model_3d_rotz_degrees=model_3d_rotz_degrees,
            model_3d_dz_mil=model_3d_dz_mils,
            model_checksum=model_checksum,
            identifier=identifier,
            name=name,
            body_color_3d=body_color_3d,
            body_opacity_3d=body_opacity_3d,
            model_type=model_type,
            model_source=model_source,
        )

    def add_component_body_rectangle(
        self,
        *,
        left_mils: float,
        bottom_mils: float,
        right_mils: float,
        top_mils: float,
        **kwargs: object,
    ) -> AltiumPcbComponentBody:
        """
        Add a rectangular component body using mil-unit bounds.

        Args:
            left_mils: Left X coordinate of the projection rectangle in mils.
            bottom_mils: Bottom Y coordinate of the projection rectangle in mils.
            right_mils: Right X coordinate of the projection rectangle in mils.
            top_mils: Top Y coordinate of the projection rectangle in mils.
            **kwargs: Additional arguments accepted by `add_component_body(...)`,
                such as `overall_height_mils`, `standoff_height_mils`, `model`,
                `body_projection`, and model transform overrides.

        Returns:
            The authored `AltiumPcbComponentBody` record.
        """
        translated_kwargs = dict(kwargs)
        for public_name, builder_name in (
            ("overall_height_mils", "overall_height_mil"),
            ("standoff_height_mils", "standoff_height_mil"),
            ("cavity_height_mils", "cavity_height_mil"),
            ("model_3d_dz_mils", "model_3d_dz_mil"),
        ):
            if public_name in translated_kwargs:
                translated_kwargs[builder_name] = translated_kwargs.pop(public_name)
        if "model_2d_mils" in translated_kwargs:
            model_2d_raw = translated_kwargs.pop("model_2d_mils")
            if not isinstance(model_2d_raw, Sequence):
                raise TypeError("model_2d_mils must be a two-value sequence")
            model_2d_x_mils, model_2d_y_mils = _coerce_point_mils(
                model_2d_raw,
                "model_2d_mils",
            )
            translated_kwargs["model_2d_x_mil"] = model_2d_x_mils
            translated_kwargs["model_2d_y_mil"] = model_2d_y_mils

        return self._require_authoring_builder().add_component_body_rectangle(
            self,
            left_mil=left_mils,
            bottom_mil=bottom_mils,
            right_mil=right_mils,
            top_mil=top_mils,
            **translated_kwargs,
        )

    def add_extruded_3d_body(
        self,
        *,
        outline_points_mils: list[tuple[float, float]],
        layer: PcbLayerLike = PcbLayer.MECHANICAL_1,
        overall_height_mils: float,
        standoff_height_mils: float = 0.0,
        side: PcbBodyProjection = PcbBodyProjection.TOP,
        name: str = "Extruded 3D Body",
        identifier: str | None = None,
        body_color_3d: int = 0x808080,
        opacity: float = 1.0,
    ) -> AltiumPcbComponentBody:
        """
        Add a generic extruded 3D body to this footprint.

        Args:
            outline_points_mils: Footprint-local polygon vertices for the 2D
                projection in mils.
            layer: `PcbLayerRef`, semantic token, `PcbLayer`, or legacy/TV6
                layer integer id that owns the 3D body projection. Raw integers
                remain legacy-only.
            overall_height_mils: Top Z of the extruded body in mils.
            standoff_height_mils: Bottom Z of the extruded body in mils.
            side: `PcbBodyProjection` board side/projection for the body.
            name: Body name shown in Altium.
            identifier: Optional native identifier override.
            body_color_3d: Native Win32 color integer for the extruded body.
            opacity: 3D body opacity from 0.0 to 1.0.

        Returns:
            The authored `AltiumPcbComponentBody` record.
        """
        if not 0.0 <= float(opacity) <= 1.0:
            raise ValueError("opacity must be between 0.0 and 1.0")
        body = self.add_component_body(
            outline_points_mils=outline_points_mils,
            layer=layer,
            overall_height_mils=overall_height_mils,
            standoff_height_mils=standoff_height_mils,
            body_projection=side,
            identifier=identifier,
            name=name,
            body_color_3d=body_color_3d,
            body_opacity_3d=opacity,
            model_type=0,
        )
        body.model_extruded_min_z = int(round(float(standoff_height_mils) * 10000.0))
        body.model_extruded_max_z = int(round(float(overall_height_mils) * 10000.0))
        return body

    def _to_transient_pcbdoc_for_svg(self) -> "AltiumPcbDoc":
        """
        Adapt this footprint into the board-shaped object expected by the PCB SVG renderer.
        """
        from .altium_board import AltiumBoard
        from .altium_pcbdoc import AltiumPcbDoc

        pcbdoc = AltiumPcbDoc()
        names_by_v7_id, enabled_mechanical_v7_ids = self._pcblib_svg_layer_cache()
        if names_by_v7_id:
            pcbdoc.board = AltiumBoard(
                v9_layer_cache=dict(names_by_v7_id),
                raw_record=_pcblib_svg_board_record(
                    names_by_v7_id,
                    enabled_mechanical_v7_ids,
                ),
            )
        pcbdoc.pads = self.pads
        pcbdoc.vias = self.vias
        pcbdoc.tracks = self.tracks
        pcbdoc.arcs = self.arcs
        pcbdoc.texts = self.texts
        pcbdoc.fills = self.fills
        pcbdoc.regions = [
            region for region in self.regions if isinstance(region, AltiumPcbRegion)
        ]
        pcbdoc.shapebased_regions = [
            region
            for region in self.regions
            if isinstance(region, AltiumPcbShapeBasedRegion)
        ]
        pcbdoc.component_bodies = self.component_bodies
        return pcbdoc

    def to_svg(self, **options: "Unpack[FootprintSvgOptions]") -> "FabOutput":
        """
        This footprint as one SVG image, in memory.

        The image is drawn from the footprint's Fab view, as `Fab.to_svg`
        draws a board: in the footprint's own frame about its origin, a
        pad's Rule-mode solder mask and paste expansion drawn as zero, as
        the PcbLib editor shows it. A footprint has no board outline, so the
        image is framed by what it draws.

        Args:
            **options: The SVG options (`SvgOptions`: `layers`,
                `layer_colours`, `scale`, `mirror`, `clip_holes`, `metadata`,
                `annotations`, `hidden_component_texts`, `degenerate_strokes`)
                and `parameters`, the project parameters its Texts' special
                strings read. `annotations=[{"kind": "pad_labels"},
                {"kind": "origin_marker"}]` labels each pad and marks the
                origin.

        Returns:
            A `FabOutput` with one file, `board.svg`
            (`output["board.svg"].text`).

        Raises:
            TypeError: For an option it does not take.
            ValueError: For a value an option rejects.
        """
        from .fab.fab import footprint_output

        return footprint_output(self, "svg", options)

    def to_layer_svgs(self, **options: "Unpack[FootprintSvgOptions]") -> "FabOutput":
        """
        This footprint as one SVG image per layer key of its Fab view, in
        memory.

        Args:
            **options: The SVG options and `parameters`, as `to_svg` takes
                them.

        Returns:
            A `FabOutput` with one file per layer key (`<key>.svg`) and the
            holes (`DRILLS.svg`), every image in one frame.

        Raises:
            TypeError: For an option it does not take.
            ValueError: For a value an option rejects.
        """
        from .fab.fab import footprint_output

        return footprint_output(self, "layer_svgs", options)

    def add_embedded_3d_model(
        self,
        model: AltiumPcbModel,
        *,
        overall_height_mils: float | None = None,
        bounds_mils: PcbBoundsMils | None = None,
        projection_outline_mils: Sequence[PcbPointMils] | None = None,
        layer: PcbLayerLike = PcbLayer.MECHANICAL_1,
        side: PcbBodyProjection = PcbBodyProjection.TOP,
        location_mils: PcbPointMils = (0.0, 0.0),
        rotation_x_degrees: float | None = None,
        rotation_y_degrees: float | None = None,
        rotation_z_degrees: float | None = None,
        standoff_height_mils: float | None = None,
        identifier: str | None = None,
        name: str = " ",
        opacity: float = 1.0,
    ) -> AltiumPcbComponentBody:
        """
        Place an embedded PCB 3D model using Altium 3D Body dialog concepts.

        Altium stores STEP placement on a component-body record, so this method
        authors that record while keeping the public API focused on the same
        controls exposed by the 3D Body properties dialog. If neither
        `bounds_mils` nor `projection_outline_mils` is supplied, the rectangular
        projection is inferred from the embedded STEP payload through
        `wn-geometer`. If STEP bounds cannot be computed on the current host,
        the projection falls back to an axis-aligned rectangle around all SMD
        and through-hole pads in the footprint:

        - `bounds_mils`: `(left, bottom, right, top)` rectangular projection.
        - `projection_outline_mils`: footprint-local polygon vertices for a
          non-rectangular projection. The outline does not need to be square.

        `overall_height_mils` maps to Altium's stored Overall Height. If it is
        omitted, it is inferred from the STEP `zmax` bound, and the body
        standoff is inferred from STEP `zmin`. If STEP inference fails, omitted
        height falls back to the model Z offset or zero. Explicit
        `projection_outline_mils` can still be paired with inferred height.

        When projection geometry is inferred, `rotation_x_degrees`,
        `rotation_y_degrees`, and `rotation_z_degrees` are applied around the
        STEP origin in Altium order (X, then Y, then Z), `location_mils` is
        added to the inferred XY bounds, and `standoff_height_mils` is added to
        the inferred Z bounds. Leave these transform arguments as `None` to use
        defaults stored on the model metadata.

        Explicit `bounds_mils` and `projection_outline_mils` are already
        footprint-local projection geometry. They are written as supplied and
        are not auto-rotated or shifted by `location_mils`.

        Args:
            model: `AltiumPcbModel` returned by `AltiumPcbLib.add_embedded_model(...)`.
            overall_height_mils: Optional Overall Height in mils. When omitted,
                the height is inferred from STEP bounds, or falls back to the
                model Z offset/zero if STEP inference is unavailable.
            bounds_mils: Optional rectangular projection as `(left_mils,
                bottom_mils, right_mils, top_mils)`.
            projection_outline_mils: Optional non-rectangular projection polygon
                vertices in mils.
            layer: `PcbLayerRef`, semantic token, `PcbLayer`, or legacy/TV6
                layer integer id that owns the projection. Raw integers remain
                legacy-only.
            side: `PcbBodyProjection` side/projection mode.
            location_mils: Model XY placement point in mils.
            rotation_x_degrees: Optional X-axis rotation override in degrees.
            rotation_y_degrees: Optional Y-axis rotation override in degrees.
            rotation_z_degrees: Optional Z-axis rotation override in degrees.
            standoff_height_mils: Optional Z offset/standoff override in mils.
            identifier: Optional native body identifier.
            name: Body name shown by Altium.
            opacity: Body opacity from 0.0 to 1.0.

        Returns:
            The authored `AltiumPcbComponentBody` record.

        Raises:
            ValueError: If both `bounds_mils` and `projection_outline_mils` are
                supplied, if projection inference is requested without embedded
                STEP bytes, or if `opacity` is outside 0.0 through 1.0.
        """
        if not 0.0 <= float(opacity) <= 1.0:
            raise ValueError("opacity must be between 0.0 and 1.0")

        if bounds_mils is not None and projection_outline_mils is not None:
            raise ValueError(
                "Pass exactly one of bounds_mils or projection_outline_mils"
            )

        location_x_mils, location_y_mils = _coerce_point_mils(
            location_mils, "location_mils"
        )
        resolved_rotation_x_degrees = float(
            model.rotation_x if rotation_x_degrees is None else rotation_x_degrees
        )
        resolved_rotation_y_degrees = float(
            model.rotation_y if rotation_y_degrees is None else rotation_y_degrees
        )
        resolved_rotation_z_degrees = float(
            model.rotation_z if rotation_z_degrees is None else rotation_z_degrees
        )
        resolved_model_z_offset_mils = (
            float(model.z_offset) / 10000.0
            if standoff_height_mils is None
            else float(standoff_height_mils)
        )

        inferred_body_standoff_mils = 0.0
        needs_inferred_bounds = bounds_mils is None and projection_outline_mils is None
        needs_inferred_height = overall_height_mils is None
        if needs_inferred_bounds or needs_inferred_height:
            model_payload = getattr(model, "embedded_data", None)
            if not model_payload:
                raise ValueError(
                    "Cannot infer STEP model bounds/height because the model "
                    "does not carry uncompressed embedded STEP bytes. Pass "
                    "bounds_mils/projection_outline_mils and overall_height_mils "
                    "explicitly, or use a model returned by add_embedded_model(...)."
                )
            try:
                inferred = compute_step_model_bounds_mils(
                    bytes(model_payload),
                    filename_hint=str(getattr(model, "name", "") or "model.step"),
                    rotation_x_degrees=resolved_rotation_x_degrees,
                    rotation_y_degrees=resolved_rotation_y_degrees,
                    rotation_z_degrees=resolved_rotation_z_degrees,
                    location_mils=(location_x_mils, location_y_mils),
                    z_offset_mils=resolved_model_z_offset_mils,
                )
            except Exception as exc:
                if needs_inferred_bounds:
                    pad_bounds = pad_projection_bounds_mils(self.pads)
                    if pad_bounds is None:
                        raise ValueError(
                            "Cannot infer STEP model bounds and this footprint "
                            "has no SMD/through-hole pads for fallback bounds."
                        ) from exc
                    bounds_mils = pad_bounds
                    log.warning(
                        "Falling back to footprint pad bounds for %s after STEP "
                        "bounds inference failed: %s",
                        getattr(model, "name", "") or "model.step",
                        exc,
                    )
                if needs_inferred_height:
                    overall_height_mils = max(resolved_model_z_offset_mils, 0.0)
            else:
                if needs_inferred_bounds:
                    bounds_mils = inferred.bounds_mils
                if needs_inferred_height:
                    overall_height_mils = inferred.overall_height_mils
                inferred_body_standoff_mils = inferred.min_z_mils

        assert overall_height_mils is not None

        if bounds_mils is not None:
            left_mils, bottom_mils, right_mils, top_mils = _coerce_bounds_mils(
                bounds_mils, "bounds_mils"
            )
            outline_points_mils = [
                (left_mils, bottom_mils),
                (right_mils, bottom_mils),
                (right_mils, top_mils),
                (left_mils, top_mils),
            ]
        else:
            assert projection_outline_mils is not None
            outline_points_mils = [
                _coerce_point_mils(point, "projection_outline_mils vertex")
                for point in projection_outline_mils
            ]
            if len(outline_points_mils) < 3:
                raise ValueError("projection_outline_mils requires at least 3 points")

        return self.add_component_body(
            outline_points_mils=outline_points_mils,
            layer=layer,
            overall_height_mils=overall_height_mils,
            standoff_height_mils=inferred_body_standoff_mils,
            body_projection=side,
            model=model,
            model_2d_mils=(location_x_mils, location_y_mils),
            model_2d_rotation_degrees=0.0,
            model_3d_rotx_degrees=resolved_rotation_x_degrees,
            model_3d_roty_degrees=resolved_rotation_y_degrees,
            model_3d_rotz_degrees=resolved_rotation_z_degrees,
            model_3d_dz_mils=resolved_model_z_offset_mils,
            identifier=identifier,
            name=name,
            body_opacity_3d=opacity,
        )

    def parse_binary_data(self, data: bytes, debug: bool = False) -> None:
        """
        Parse footprint from binary Data stream.

        Args:
            data: Binary data from [FootprintName]/Data stream
            debug: Enable debug output
        """
        # Store raw data for round-trip
        self.raw_data = data

        offset = 0

        # Skip footprint name header: [uint32 length] [Pascal string]
        # Every PcbLib Data stream starts with this header before primitives
        if len(data) >= 4:
            header_len = struct.unpack("<I", data[0:4])[0]
            if header_len > 0 and 4 + header_len <= len(data):
                offset = 4 + header_len
                if debug:
                    log.debug(f"Skipped {offset}-byte footprint name header")

        # A record whose type Monkey does not know, or that does not decode,
        # ends the typed view with a diagnostic; the stream is kept as stored.
        # Resuming one byte later would guess at framing and could invent
        # records.
        while offset < len(data):
            try:
                consumed = self._parse_primitive_record(data, offset)
            except Exception as e:  # any record failure ends this typed view
                log.warning(
                    f"Footprint {self.name}: record at offset {offset} was not "
                    f"loaded, and the rest of its Data stream is kept as stored: {e}"
                )
                return
            if consumed is None:
                log.warning(
                    f"Footprint {self.name}: unknown record type "
                    f"0x{data[offset]:02X} at offset {offset}; the rest of its "
                    "Data stream is kept as stored"
                )
                return
            offset += consumed

    def _parse_primitive_record(self, data: bytes, offset: int) -> int | None:
        """Parse the record at ``offset``; its size, or None for an unknown type."""
        type_byte = data[offset]
        if type_byte == PcbRecordType.PAD:
            return self._add_parsed_record(self.pads, AltiumPcbPad(), data, offset)
        if type_byte == PcbRecordType.TRACK:
            return self._add_parsed_record(self.tracks, AltiumPcbTrack(), data, offset)
        if type_byte == PcbRecordType.ARC:
            return self._add_parsed_record(self.arcs, AltiumPcbArc(), data, offset)
        if type_byte == PcbRecordType.VIA:
            return self._add_parsed_record(self.vias, AltiumPcbVia(), data, offset)
        if type_byte == PcbRecordType.TEXT:
            return self._add_parsed_record(self.texts, AltiumPcbText(), data, offset)
        if type_byte == PcbRecordType.FILL:
            return self._add_parsed_record(self.fills, AltiumPcbFill(), data, offset)
        if type_byte == PcbRecordType.COMPONENT_BODY:
            body = AltiumPcbComponentBody()
            return self._add_parsed_record(self.component_bodies, body, data, offset)
        if type_byte == PcbRecordType.REGION:
            # Altium reads every footprint region record with the ordinary
            # 16-byte vertex layout, even one holding the 37-byte shape-based
            # layout.
            region = AltiumPcbRegion()
            consumed = self._add_parsed_record(self.regions, region, data, offset)
            if region.has_shape_based_vertex_layout:
                log.warning(
                    f"Footprint {self.name}: region at offset {offset} holds the "
                    "37-byte ShapeBasedRegion vertex layout, which Altium reads "
                    "with the ordinary 16-byte layout; its outline loads as "
                    "Altium loads it, not as written"
                )
            return consumed
        return None

    def _add_parsed_record(
        self, target: list[_RecordT], record: _RecordT, data: bytes, offset: int
    ) -> int:
        consumed = record.parse_from_binary(data, offset)
        target.append(record)
        self._record_order.append(record)
        return consumed

    def serialize_data_stream(self) -> bytes:
        """
        Assemble the footprint Data stream from OOP primitives.

        The stream contains the footprint header plus serialized primitives in
        parse/authoring order. `_record_order` must be populated, which happens
        during parsing and public authoring operations.

        Returns:
            Native binary bytes for the footprint `Data` stream.
        """
        # Footprint name header: [uint32 block_len] [byte name_len] [ANSI name]
        result = bytearray(encode_pcb_name_block(self.name))
        for prim in self._record_order:
            result.extend(prim.serialize_to_binary())

        return bytes(result)

    @classmethod
    def from_data_stream(
        cls, name: str, data: bytes, debug: bool = False
    ) -> "AltiumPcbFootprint":
        """
        Parse footprint from binary Data stream.

        Args:
            name: Footprint name.
            data: Binary data from the `[FootprintName]/Data` stream.
            debug: Enable parser debug logging.

        Returns:
            Parsed `AltiumPcbFootprint` instance.
        """
        footprint = cls(name)
        footprint.parse_binary_data(data, debug)
        resolve_pcblib_custom_pad_shapes(footprint)
        return footprint

    def get_summary(self) -> str:
        """
        Return a human-readable footprint primitive count summary.

        Returns:
            Multiline summary string containing the footprint name and primitive
            family counts.
        """
        return (
            f"Footprint: {self.name}\n"
            f"  Pads: {len(self.pads)}\n"
            f"  Tracks: {len(self.tracks)}\n"
            f"  Arcs: {len(self.arcs)}\n"
            f"  Fills: {len(self.fills)}\n"
            f"  Texts: {len(self.texts)}\n"
            f"  Vias: {len(self.vias)}\n"
            f"  Regions: {len(self.regions)}\n"
            f"  Bodies: {len(self.component_bodies)}"
        )

    def __repr__(self) -> str:
        return (
            f"AltiumPcbFootprint('{self.name}', {len(self.pads)} pads, "
            f"{len(self.tracks)} tracks, {len(self.arcs)} arcs, "
            f"{len(self.fills)} fills, {len(self.texts)} texts, "
            f"{len(self.vias)} vias, {len(self.regions)} regions, "
            f"{len(self.component_bodies)} bodies)"
        )


# ============================================================================
# WideStrings Resolution for PcbLib
# ============================================================================


def _parse_pcblib_widestrings_with_extras(
    data: bytes,
) -> tuple[dict[int, str], list[str]]:
    """Parse PcbLib WideStrings into (index -> text, preserved non-ENCODEDTEXT pairs)."""
    if not data or len(data) < 4:
        return {}, []

    length = struct.unpack("<I", data[0:4])[0]
    if length == 0 or 4 + length > len(data):
        return {}, []

    props_str = decode_pcb_ansi(data[4 : 4 + length]).rstrip("\x00")

    strings: dict[int, str] = {}
    extras: list[str] = []
    for pair in props_str.split("|"):
        if not pair:
            continue
        if "=" not in pair:
            extras.append(pair)
            continue
        key, val = pair.split("=", 1)
        if key.upper().startswith("ENCODEDTEXT"):
            try:
                index = int(key[len("ENCODEDTEXT") :])
            except ValueError:
                extras.append(pair)
                continue
            strings[index] = _pcblib_widestring_text(val)
        else:
            extras.append(pair)

    return strings, extras


def _parse_pcblib_widestrings(data: bytes) -> dict[int, str]:
    """
    Parse PcbLib WideStrings stream into a string lookup table.

    PcbLib format differs from PcbDoc WideStrings6/Data:
    - uint32 length prefix
    - Pipe-delimited property string: |ENCODEDTEXT{N}=b1,b2,...|
    - Each value is a decimal UTF-16 code unit

    Args:
        data: Raw bytes from [FootprintName]/WideStrings stream

    Returns:
        Dict mapping index -> decoded text string
    """
    strings, _ = _parse_pcblib_widestrings_with_extras(data)
    return strings


def _pcblib_widestring_text(value: str) -> str:
    """
    The text of one ``ENCODEDTEXT<n>`` value, as Altium reads it.

    Empty tokens are skipped (``72,,101`` is ``He``), a lone surrogate is kept,
    and a value that is not a list of code units up to 0xFFFF is the literal
    text (``70000`` is ``"70000"``).
    """
    tokens = [token.strip() for token in value.split(",") if token.strip()]
    if not tokens:
        return ""
    return decode_pcb_code_unit_list(",".join(tokens)) or value


def _resolve_pcblib_widestrings(footprint: "AltiumPcbFootprint") -> None:
    """
    Parse WideStrings and resolve text content on all text records.

    Args:
        footprint: Parsed footprint with raw_widestrings and texts
    """
    if not footprint.raw_widestrings or not footprint.texts:
        return

    string_table = _parse_pcblib_widestrings(footprint.raw_widestrings)
    if not string_table:
        return

    for text in footprint.texts:
        text.resolve_text_content(string_table)


def encode_pcblib_widestrings(
    strings: dict[int, str],
    *,
    extra_pairs: Sequence[str] = (),
) -> bytes:
    """
    The footprint `WideStrings` stream Altium writes for `strings`.

    A length prefix, then `|ENCODEDTEXT<index>=<UTF-16 code units>` per text
    in index order, any preserved non-`ENCODEDTEXT` pairs, and a closing NUL.
    """
    parts = [
        f"ENCODEDTEXT{index}={encode_pcb_code_unit_list(text)}"
        for index, text in sorted(strings.items())
    ]
    parts.extend(pair for pair in extra_pairs if pair)
    body = encode_pcb_ansi(("|" + "|".join(parts) if parts else "") + "\x00")
    return struct.pack("<I", len(body)) + body


def _sync_footprint_widestrings(footprint: "AltiumPcbFootprint") -> None:
    """Rewrite the footprint `WideStrings` when a text no longer matches it."""
    table, extras = _parse_pcblib_widestrings_with_extras(
        footprint.raw_widestrings or b""
    )
    stale = False
    for text in footprint.texts:
        if text.widestring_index is None:
            text.widestring_index = max(table) + 1 if table else 0
        content = text.text_content or ""
        if table.get(int(text.widestring_index), "") != content:
            table[int(text.widestring_index)] = content
            stale = True
    if stale:
        footprint.raw_widestrings = encode_pcblib_widestrings(table, extra_pairs=extras)


def _parse_length_prefixed_properties(data: bytes) -> dict[str, str]:
    """
    Parse a length-prefixed pipe-delimited property blob.

    Used by PcbLib footprint `Parameters` streams and similar text streams:
    [uint32 body_len][|KEY=VALUE|KEY2=VALUE2|...]
    """
    if not data or len(data) < 4:
        return {}

    length = struct.unpack("<I", data[:4])[0]
    if length <= 0 or 4 + length > len(data):
        return {}

    return {
        key: value
        for key, value in decode_pcb_record(data[4 : 4 + length]).items()
        if not key.startswith("UNHANDLED")
    }


def _serialize_footprint_parameters(
    parameters: dict[str, str], source: bytes | None = None
) -> bytes:
    """
    Serialize a PcbLib footprint `Parameters` stream.

    ``source`` is the stream the parameters were read from; unchanged values
    keep its bytes.
    """
    payload = None if source is None or len(source) < 4 else source[4:]
    body = encode_pcb_record(parameters, source=payload) + b"\x00"
    return struct.pack("<I", len(body)) + body


def _footprint_parameter_signature(
    footprint: "AltiumPcbFootprint",
) -> tuple[tuple[str, str], ...]:
    return tuple(footprint.parameters.items())


def _parse_pcblib_primitive_parameter_groups(
    data: bytes,
) -> list[AltiumPcbLibPrimitiveParameterGroup]:
    """
    Parse a PcbLib footprint `PrimitiveParameters` stream.

    The leading count is the number of parameter groups, not the total number
    of length-prefixed records. Each group header has `COUNT=N` and is followed
    by `N` `NAME` / `VALUE` records.
    """
    _declared_count, records = parse_pcb_count_prefixed_property_records(data)
    groups: list[AltiumPcbLibPrimitiveParameterGroup] = []
    index = 0
    while index < len(records):
        header_payload, header_props = records[index]
        index += 1
        group_count = parse_pcb_int_token(header_props.get("COUNT")) or 0
        parameters: dict[str, str] = {}
        parameter_payloads: list[bytes] = []
        for _ in range(group_count):
            if index >= len(records):
                break
            param_payload, param_props = records[index]
            index += 1
            parameter_payloads.append(param_payload)
            # The record reader already applied the UNICODE__ rule; the value
            # then carries the DXP separators. A parameter with an empty name
            # is kept: no Altium evidence drops it, and dropping it would
            # misalign the payloads.
            parameters[param_props.get("NAME", "")] = decode_dxp_parameter_value(
                param_props.get("VALUE", "")
            )

        groups.append(
            AltiumPcbLibPrimitiveParameterGroup(
                primitive_id=header_props.get("PRIMITIVEID", ""),
                appurtenance=header_props.get("APPURTENANCE", ""),
                variant_guid=header_props.get("VARIANTGUID", ""),
                parameters=parameters,
                properties=dict(header_props),
                raw_header_payload=header_payload,
                raw_parameter_payloads=tuple(parameter_payloads),
            )
        )
    return groups


def _serialize_pcblib_primitive_parameter_groups(
    groups: Sequence[AltiumPcbLibPrimitiveParameterGroup],
) -> bytes:
    payloads: list[bytes] = []
    for group in groups:
        payloads.extend(group.to_payloads())
    return serialize_pcb_count_prefixed_property_records(payloads, count=len(groups))


def _primitive_parameter_signature(
    footprint: "AltiumPcbFootprint",
) -> tuple[tuple[str, str], ...]:
    return tuple(sorted(footprint.footprint_primitive_parameters.items()))


def _via_structure_signature(
    footprint: "AltiumPcbFootprint",
) -> tuple[tuple[int | None, int, int | None, bytes | None], ...]:
    index_by_id = {id(obj): idx for idx, obj in enumerate(footprint._record_order)}
    signature: list[tuple[int | None, int, int | None, bytes | None]] = []
    for via in footprint.vias:
        via_structure = getattr(via, "via_structure", None)
        signature.append(
            (
                index_by_id.get(id(via)),
                int(getattr(via, "ipc4761_via_type", PcbIpc4761ViaType.NONE)),
                getattr(via, "via_structure_index", None),
                None if via_structure is None else via_structure.to_payload(),
            )
        )
    return tuple(signature)


def _is_footprint_primitive_parameter_group(
    group: AltiumPcbLibPrimitiveParameterGroup,
) -> bool:
    return group.appurtenance.strip().upper() == "FOOTPRINT"


def _groups_with_current_footprint_parameters(
    footprint: "AltiumPcbFootprint",
) -> list[AltiumPcbLibPrimitiveParameterGroup]:
    groups: list[AltiumPcbLibPrimitiveParameterGroup] = []
    found_footprint_group = False
    for group in footprint.primitive_parameter_groups:
        if not _is_footprint_primitive_parameter_group(group):
            groups.append(group)
            continue
        found_footprint_group = True
        groups.append(
            AltiumPcbLibPrimitiveParameterGroup(
                primitive_id=group.primitive_id or "NoObject#0",
                appurtenance=group.appurtenance or "Footprint",
                variant_guid=group.variant_guid or "Footprint",
                parameters=dict(footprint.footprint_primitive_parameters),
                properties=dict(group.properties),
                raw_header_payload=group.raw_header_payload,
                raw_parameter_payloads=group.raw_parameter_payloads,
            )
        )

    if footprint.footprint_primitive_parameters and not found_footprint_group:
        groups.insert(
            0,
            AltiumPcbLibPrimitiveParameterGroup(
                primitive_id="NoObject#0",
                appurtenance="Footprint",
                variant_guid="Footprint",
                parameters=dict(footprint.footprint_primitive_parameters),
                properties={
                    "PRIMITIVEID": "NoObject#0",
                    "APPURTENANCE": "Footprint",
                    "VARIANTGUID": "Footprint",
                    "COUNT": str(len(footprint.footprint_primitive_parameters)),
                },
            ),
        )
    return groups


def _sync_footprint_primitive_parameter_stream(
    footprint: "AltiumPcbFootprint",
) -> None:
    signature = _primitive_parameter_signature(footprint)
    if (
        footprint.raw_primitive_parameters is not None
        and footprint._primitive_parameter_signature == signature
    ):
        return

    groups = _groups_with_current_footprint_parameters(footprint)
    if not groups:
        footprint.raw_primitive_parameters = None
        footprint._primitive_parameter_signature = signature
        return

    footprint.primitive_parameter_groups = groups
    footprint.raw_primitive_parameters = _serialize_pcblib_primitive_parameter_groups(
        groups
    )
    footprint._primitive_parameter_signature = signature


def _sync_footprint_parameter_stream(footprint: "AltiumPcbFootprint") -> None:
    signature = _footprint_parameter_signature(footprint)
    if (
        footprint.raw_parameters is not None
        and footprint._parameter_signature == signature
    ):
        return

    if not footprint.parameters:
        footprint.raw_parameters = None
        footprint._parameter_signature = signature
        return

    footprint.raw_parameters = _serialize_footprint_parameters(
        footprint.parameters, footprint.raw_parameters
    )
    footprint._parameter_signature = signature


def _sync_footprint_via_structure_streams(footprint: "AltiumPcbFootprint") -> None:
    signature = _via_structure_signature(footprint)
    if (
        footprint.raw_via_structure_manager is not None
        and footprint.raw_via_structures is not None
        and footprint._via_structure_signature == signature
    ):
        return
    if footprint._via_structure_parse_failed:
        return

    has_via_model = bool(footprint.via_structures) or any(
        int(getattr(via, "ipc4761_via_type", PcbIpc4761ViaType.NONE))
        != int(PcbIpc4761ViaType.NONE)
        for via in footprint.vias
    )
    if not has_via_model:
        footprint.raw_via_structure_manager = None
        footprint.raw_via_structures = None
        footprint.via_structures = []
        footprint.via_structure_links = []
        footprint._via_structure_signature = signature
        return

    via_ids = {id(via): via_ordinal for via_ordinal, via in enumerate(footprint.vias)}
    via_primitive_index_by_ordinal: dict[int, int] = {}
    for primitive_index, primitive in enumerate(footprint._record_order):
        via_ordinal = via_ids.get(id(primitive))
        if via_ordinal is not None:
            via_primitive_index_by_ordinal[via_ordinal] = primitive_index
    if len(via_primitive_index_by_ordinal) != len(footprint.vias):
        if footprint._record_order:
            raise ValueError(
                f"PcbLib footprint {footprint.name!r} has {len(footprint.vias)} "
                "vias but its record order does not contain every via"
            )
        via_primitive_indexes = list(range(len(footprint.vias)))
    else:
        via_primitive_indexes = [
            via_primitive_index_by_ordinal[via_ordinal]
            for via_ordinal in range(len(footprint.vias))
        ]
    structures, links = build_via_structure_model_for_vias(
        footprint.vias,
        existing_structures=footprint.via_structures,
        primitive_indexes=via_primitive_indexes,
    )
    if not structures and not links:
        footprint.raw_via_structure_manager = None
        footprint.raw_via_structures = None
        footprint.via_structures = []
        footprint.via_structure_links = []
        footprint._via_structure_signature = signature
        return

    footprint.via_structures = list(structures)
    footprint.via_structure_links = list(links)
    footprint.raw_via_structure_manager = len(structures).to_bytes(
        4, byteorder="little"
    ) + serialize_via_structure_manager_stream(structures)
    footprint.raw_via_structures = len(links).to_bytes(
        4, byteorder="little"
    ) + serialize_via_structure_links_stream(links)
    footprint._via_structure_signature = _via_structure_signature(footprint)


def _parse_model_metadata_records(data: bytes | None) -> list[AltiumPcbModel]:
    return parse_model_records_from_bytes(data)


def _referenced_model_entries(
    lib: "AltiumPcbLib",
    footprint: AltiumPcbFootprint,
) -> list[tuple[AltiumPcbModel, bytes]]:
    model_entries = collect_pcblib_embedded_model_entries(
        lib.raw_models_data, lib.raw_models
    )
    return [
        (model, payload)
        for _body, model, payload in resolve_footprint_body_model_entries(
            footprint, model_entries
        )
    ]


_ALTIUM_STORAGE_NAME_REPLACED = '!"*/:<>?\\|'

# Altium renames a footprint storage whose name has this many characters or
# more (Altium's V6 section override, 26.10.1.6; the PcbLib overview notes).
_ALTIUM_STORAGE_NAME_LENGTH = 31


def _open_library_container(
    data: bytes, pcblib: "AltiumPcbLib"
) -> AltiumOleFile | None:
    """
    Open a PcbLib's OLE container, or None when it cannot be read.

    Altium's library loader opens a file whose binary load fails as a new
    library (the reader tolerance notes, "PCB"), as it opens a missing
    file, so a compound file whose sectors cannot be read (a sector chain
    that cycles, as in a library whose sectors are all zero) opens
    as a new blank library with a warning, its reason kept in
    `unreadable_source`. Bytes that are not a compound file at all are still
    refused: Altium reads those as an ASCII library, which Monkey does not.
    """
    try:
        return AltiumOleFile(data)
    except ValueError as exc:
        if data[:8] != OLE_MAGIC:
            raise
        pcblib.unreadable_source = str(exc)
        log.warning(
            f"PcbLib container could not be read ({exc}); it opens as a new "
            "blank library, as Altium opens it"
        )
        return None


def _sanitize_ole_name(name: str) -> str:
    """
    Replace each character Altium cannot keep in a storage name with ``_``.

    The set is ``! " * / : < > ? \\ |``: Altium replaces each of them before the
    name becomes a storage name (the PcbLib overview notes, "Storage Names
    Follow Altium's Save").
    """
    return "".join(
        "_" if character in _ALTIUM_STORAGE_NAME_REPLACED else character
        for character in name
    )


def _unique_output_stem(candidate: str, existing_names: set[str]) -> str:
    """
    Return a unique output stem on a case-insensitive filesystem basis.
    """
    candidate_lower = candidate.lower()
    if candidate_lower not in existing_names:
        existing_names.add(candidate_lower)
        return candidate

    suffix = 2
    while True:
        alt = f"{candidate}_{suffix}"
        alt_lower = alt.lower()
        if alt_lower not in existing_names:
            existing_names.add(alt_lower)
            return alt
        suffix += 1


def _unique_combined_footprint_name(
    name: str,
    existing_names: set[str],
    counters: dict[str, int],
) -> str:
    """
    Return a stable output footprint name, suffixing on collision.
    """
    folded_name = name.casefold()
    folded_existing = {candidate.casefold() for candidate in existing_names}
    if folded_name not in folded_existing:
        counters.setdefault(folded_name, 1)
        return name

    counter = max(2, counters.get(folded_name, 1) + 1)
    candidate = f"{name}_{counter}"
    while candidate.casefold() in folded_existing:
        counter += 1
        candidate = f"{name}_{counter}"
    counters[folded_name] = counter
    return candidate


def _altium_ole_truncate(
    name: str, max_key_length: int = 31, existing_keys: set[str] | None = None
) -> str:
    """
    Replicate Altium's OLE name truncation algorithm.

    Matches the legacy OLE key truncation behavior used by Altium:
    - Truncate to max_key_length chars
    - Avoid space at position 30 (index 30)
    - Append incrementing counter on collision

    Args:
        name: Full footprint name
        max_key_length: Maximum OLE directory name length (31)
        existing_keys: Set of OLE names already in use (for collision detection)

    Returns:
        Truncated OLE name (<= max_key_length chars)
    """
    if not name or len(name) < max_key_length:
        return name

    if existing_keys is None:
        existing_keys = set()

    base = name[:max_key_length]
    counter = 1
    candidate = base
    while candidate in existing_keys or (len(candidate) >= 30 and candidate[30] == " "):
        suffix = str(counter)
        if len(base) + len(suffix) > max_key_length:
            base = name[: max_key_length - len(suffix)]
        candidate = base + suffix
        counter += 1
    return candidate


_PCBLIB_RESERVED_STORAGE_NAMES = frozenset(
    {"fileheader", "fileversioninfo", "library", "sectionkeys"}
)


_UNIQUEID_INFO_STORAGE = "UniqueIDPrimitiveInformation"

# The footprint Altium's Save As writes into a new blank library.
_ALTIUM_NEW_LIBRARY_FOOTPRINT_NAME = "PCBComponent_1"

# Library-level streams the authoring builder writes as empty or default
# placeholders; an edited library keeps its own.
_BUILDER_UNAUTHORED_LIBRARY_STREAMS = (
    "raw_embedded_fonts",
    "raw_textures_header",
    "raw_textures_data",
    "raw_models_noembed_header",
    "raw_models_noembed_data",
    "raw_pad_via_library_header",
    "raw_pad_via_library_data",
    "raw_file_version_info_header",
    "raw_file_version_info",
)


_CHILD_SPELLINGS: "weakref.WeakKeyDictionary[AltiumOleFile, dict[tuple[str, str], str]]" = weakref.WeakKeyDictionary()
_MASK_COMPANION_PATHS: "weakref.WeakKeyDictionary[AltiumOleFile, dict[str, list[list[str]]]]" = weakref.WeakKeyDictionary()


def _footprint_mask_companion_paths(
    ole: AltiumOleFile, storage: str
) -> list[list[str]]:
    paths = _MASK_COMPANION_PATHS.get(ole)
    if paths is None:
        paths = {}
        for path in ole.listdir(streams=True, storages=False):
            if len(path) == 2 and path[1].casefold() in {
                "sharedunion",
                "custommaskshapes",
            }:
                paths.setdefault(path[0].casefold(), []).append(path)
        _MASK_COMPANION_PATHS[ole] = paths
    return paths.get(storage.casefold(), [])


def _stored_child_name(ole: AltiumOleFile, parent: str, name: str) -> str:
    """The spelling ``parent/name`` has in the file (names match without case).

    ``exists`` also matches without case, so it cannot tell the stored
    spelling; the directory listing can.
    """
    spellings = _CHILD_SPELLINGS.get(ole)
    if spellings is None:
        spellings = {
            (entry[0].casefold(), entry[1].casefold()): entry[1]
            for entry in ole.listdir(streams=True, storages=True)
            if len(entry) >= 2
        }
        _CHILD_SPELLINGS[ole] = spellings
    return spellings.get((parent.casefold(), name.casefold()), name)


_DATA_STORAGE_SPELLINGS: "weakref.WeakKeyDictionary[AltiumOleFile, dict[str, str]]" = (
    weakref.WeakKeyDictionary()
)


def _stored_footprint_storage(ole: AltiumOleFile, name: str) -> str | None:
    """
    The spelling of the top-level storage ``name`` that holds a Data stream.

    Compound-file names match without case (MS-CFB compares sibling names by
    their upper case), so a catalog name finds its storage in any case.
    """
    spellings = _DATA_STORAGE_SPELLINGS.get(ole)
    if spellings is None:
        spellings = {}
        for entry in ole.listdir(streams=True, storages=False):
            if len(entry) == 2 and entry[1].casefold() == "data":
                spellings.setdefault(entry[0].casefold(), entry[0])
        _DATA_STORAGE_SPELLINGS[ole] = spellings
    exact = [name, "Data"]
    if ole.exists(exact):
        return name
    return spellings.get(name.casefold())


def _library_model_numbers(ole: AltiumOleFile) -> list[int]:
    """The numbers of the ``Library/Models/<n>`` streams, in order."""
    numbers = {
        int(entry[2])
        for entry in ole.listdir(streams=True, storages=False)
        if len(entry) == 3
        and entry[0].casefold() == "library"
        and entry[1].casefold() == "models"
        and entry[2].isdigit()
    }
    return sorted(numbers)


def _footprint_data_name(ole: AltiumOleFile, storage: str) -> str:
    """The name block at the start of a footprint's Data stream, else ``storage``."""
    try:
        data = ole.openstream([storage, _stored_child_name(ole, storage, "Data")])
        name, _ = decode_pcb_name_block(data)
    except ValueError:
        return storage
    return name or storage


def _altium_drops_footprint_on_save(name: str) -> bool:
    """
    Whether Altium drops a footprint named `name` when it saves its library.

    Altium loads a footprint whose name holds a pipe but drops it from every
    save, as a pipe splits the record.
    """
    return "|" in name


def _validate_pcblib_footprint_name(name: str) -> None:
    """
    Accept a name the PcbLib name block stores without loss.

    The block holds one ANSI byte per character (see the PCB text codec), so
    raw bytes from any code page (such as GBK) read back as the same name.
    """
    if not isinstance(name, str) or not name:
        raise ValueError("footprint name must be a non-empty string")
    if any(ord(char) < 0x20 or char == "\x7f" for char in name):
        raise ValueError("footprint name must not contain control characters")
    if _altium_drops_footprint_on_save(name):
        raise ValueError(
            "footprint name must not contain a pipe: Altium drops such a "
            "footprint from every save"
        )
    if not is_pcb_ansi_text(name):
        raise ValueError(
            "footprint name must contain only characters the PcbLib name block "
            "stores (one ANSI byte per character)"
        )
    if len(name) > 255:
        raise ValueError("footprint name exceeds the 255-byte PcbLib limit")


def _plan_pcblib_storage_names(
    names: Sequence[str],
    unavailable_storage_names: Sequence[str] = (),
) -> tuple[str, ...]:
    logical_names: set[str] = set()
    assigned = {name.casefold() for name in unavailable_storage_names}
    storage_names: list[str] = []
    for name in names:
        _validate_pcblib_footprint_name(name)
        folded_name = name.casefold()
        if folded_name in logical_names:
            raise ValueError("footprint names collide case-insensitively")
        logical_names.add(folded_name)

        sanitized = _sanitize_ole_name(name)
        # A name of exactly 31 characters is renamed too, so it takes a
        # numbered key when an earlier footprint's truncated name holds its
        # spelling, as Altium saves it.
        if len(sanitized) < _ALTIUM_STORAGE_NAME_LENGTH:
            storage_name = sanitized
            if storage_name.casefold() in assigned:
                raise ValueError("sanitized footprint storage names collide")
        else:
            base = sanitized[:31]
            storage_name = base
            counter = 1
            while storage_name.casefold() in assigned or (
                len(storage_name) >= 30 and storage_name[30] == " "
            ):
                suffix = str(counter)
                storage_name = sanitized[: 31 - len(suffix)] + suffix
                counter += 1
        folded_storage = storage_name.casefold()
        if folded_storage in _PCBLIB_RESERVED_STORAGE_NAMES:
            raise ValueError(
                f"footprint storage name {storage_name!r} is reserved by PcbLib"
            )
        assigned.add(folded_storage)
        storage_names.append(storage_name)
    return tuple(storage_names)


@dataclass(frozen=True)
class _PcbLibReadLimits:
    max_container_bytes: int = 256 * 1024 * 1024
    max_stream_bytes: int = 64 * 1024 * 1024
    max_streams: int = 65536
    max_directory_entries: int = 131072
    max_directory_depth: int = 16


# ============================================================================
# Library Container
# ============================================================================


@public_api
class AltiumPcbLib:
    """
    Complete PcbLib file containing multiple footprints.

    Author new footprint libraries with `add_footprint(...)`, attach parsed or
    synthesized footprints with `add_existing_footprint(...)`, and write with
    `save(...)`. Public PCB geometry arguments use mils by default.

    Attributes:
        filepath: Path to PcbLib file.
        footprints: List of `AltiumPcbFootprint` instances in the library.
        models_3d: Dict of embedded STEP model payloads found during parsing.
    """

    def __init__(
        self,
        filepath: Path | str | None = None,
        *,
        debug: bool = False,
        display_unit: Literal["metric", "imperial", "mm", "mil"] | int | None = None,
    ) -> None:
        """
        Create an AltiumPcbLib.

        With no path, the constructor creates an empty in-memory library. An
        existing regular file is parsed immediately, matching `from_file(...)`.
        A nonexistent path is retained as destination metadata for compatible
        authoring workflows.

        Args:
            filepath: Optional existing source or nonexistent destination
                `.PcbLib` path. Omit it to create an empty library without an
                associated destination.
            debug: Enable parser debug logging for an existing source file.
            display_unit: Optional library display unit override (`"metric"` /
                `"mm"` / `0` for metric, `"imperial"` / `"mil"` / `1` for
                imperial). Defaults to imperial (`1`) for new libraries.
        """
        self.filepath: Path | None = Path(filepath) if filepath is not None else None
        self.footprints: list[AltiumPcbFootprint] = []
        self.models_3d: dict[str, bytes] = {}
        self.library_header: dict[str, str] = {}
        self._parsed_display_unit: str | None = None
        self._display_unit_override: int | None = None

        # Raw binary streams for round-trip
        self.raw_file_header: bytes | None = None
        self.raw_library_header: bytes | None = None
        self.raw_library_data: bytes | None = None
        self.raw_models_header: bytes | None = None
        self.raw_models_data: bytes | None = None
        self.raw_models: dict[int, bytes] = {}
        self.raw_pad_via_library_header: bytes | None = None
        self.raw_pad_via_library_data: bytes | None = None
        self.raw_layer_kind_mapping_header: bytes | None = None
        self.raw_layer_kind_mapping: bytes | None = None
        self._layer_kind_mapping_data = PcbLibLayerKindMapping.make_default()
        self.mechanical_layer_kinds: Mapping[int, MechanicalLayerKind] = (
            self._layer_kind_mapping_data.mapping
        )
        self.raw_embedded_fonts: bytes | None = None
        self.raw_textures_header: bytes | None = None
        self.raw_textures_data: bytes | None = None
        self.raw_models_noembed_header: bytes | None = None
        self.raw_models_noembed_data: bytes | None = None
        self.raw_component_params_toc_header: bytes | None = None
        self.raw_component_params_toc_data: bytes | None = None
        self.raw_file_version_info_header: bytes | None = None
        self.raw_file_version_info: bytes | None = None
        self.raw_section_keys: bytes | None = None
        self.combine_provenance: dict[str, object] | None = None
        # Why the source container could not be read, when it opened as a new
        # blank library the way Altium opens it.
        self.unreadable_source: str | None = None
        self._authoring_builder: Any | None = None
        self._source_streams: dict[str, bytes] = {}
        self._source_storages: tuple[str, ...] = ()
        self._source_footprint_keys: tuple[str, ...] = ()
        self._read_limits = _PcbLibReadLimits()
        # The library's one layer context, built on first use.
        self._layer_context: "PcbLayerContext | None" = None
        self._layer_context_key: tuple[object, ...] | None = None

        if self.filepath is not None:
            if self.filepath.is_dir():
                raise IsADirectoryError(self.filepath)
            # Altium opens a 0-byte PcbLib as a new blank library, so it reads
            # as one here.
            if self.filepath.is_file() and self.filepath.stat().st_size > 0:
                self._parse_existing_file(debug)
        if display_unit is not None:
            self.display_unit = display_unit

    @staticmethod
    def _normalize_display_unit_code(
        value: Literal["metric", "imperial", "mm", "mil"] | int | str,
    ) -> int:
        if isinstance(value, bool):
            raise TypeError(
                "display_unit must be 'metric', 'imperial', 'mm', 'mil', 0, or 1"
            )
        if isinstance(value, int):
            if value in (0, 1):
                return value
            raise ValueError("display_unit integer must be 0 (metric) or 1 (imperial)")
        if isinstance(value, str):
            token = value.strip().lower()
            if token in ("metric", "mm", "0"):
                return 0
            if token in ("imperial", "mil", "1"):
                return 1
            raise ValueError(
                "display_unit must be 'metric', 'imperial', 'mm', 'mil', 0, or 1"
            )
        raise TypeError(
            "display_unit must be 'metric', 'imperial', 'mm', 'mil', 0, or 1"
        )

    def _resolved_display_unit_override(self) -> int | None:
        header_val = self.library_header.get("DISPLAYUNIT")
        if self._display_unit_override is not None:
            if header_val is not None and header_val != str(
                self._display_unit_override
            ):
                return self._normalize_display_unit_code(header_val)
            return self._display_unit_override
        if header_val is not None and header_val != self._parsed_display_unit:
            return self._normalize_display_unit_code(header_val)
        return None

    @property
    def display_unit(self) -> Literal["metric", "imperial"]:
        """Return the library display unit (`"metric"` or `"imperial"`)."""
        header_val = self.library_header.get("DISPLAYUNIT")
        if header_val is not None:
            try:
                code = self._normalize_display_unit_code(header_val)
            except (TypeError, ValueError):
                code = (
                    self._display_unit_override
                    if self._display_unit_override is not None
                    else 1
                )
        elif self._display_unit_override is not None:
            code = self._display_unit_override
        else:
            code = 1
        return "metric" if code == 0 else "imperial"

    @display_unit.setter
    def display_unit(
        self,
        value: Literal["metric", "imperial", "mm", "mil"] | int,
    ) -> None:
        code = self._normalize_display_unit_code(value)
        self._display_unit_override = code
        self.library_header["DISPLAYUNIT"] = str(code)
        if self._authoring_builder is not None:
            self._apply_display_unit_to_builder(self._authoring_builder, code)

    @staticmethod
    def _apply_display_unit_to_builder(builder: Any, code: int) -> None:
        builder.profile = replace(
            builder.profile,
            library_data=builder.profile.library_data.with_display_unit(code),
        )

    def _apply_display_unit_to_raw_library_data(self, code: int) -> None:
        if not self.raw_library_data or len(self.raw_library_data) < 4:
            return
        header_len = struct.unpack("<I", self.raw_library_data[0:4])[0]
        if len(self.raw_library_data) < 4 + header_len:
            return
        from .altium_pcblib_builder import PcbLibLibraryData

        header_bytes = self.raw_library_data[4 : 4 + header_len]
        tail_bytes = self.raw_library_data[4 + header_len :]
        updated_lib_data = PcbLibLibraryData.from_bytes(header_bytes).with_display_unit(
            code
        )
        updated_header = updated_lib_data.serialize()
        self.raw_library_data = (
            struct.pack("<I", len(updated_header)) + updated_header + tail_bytes
        )
        self.library_header["DISPLAYUNIT"] = str(code)
        for seg in updated_lib_data.segments:
            if seg.key == "LIBGRIDSNGUIDE" and seg.value is not None:
                self.library_header["LIBGRIDSNGUIDE"] = seg.value
                break
        self._parsed_display_unit = str(code)

    def layers(self) -> "PcbLayerContext":
        """
        Return this library's one layer context.

        A library holds no board stack: the context is Altium's standard
        two-layer stack plus every layer a footprint uses. It is built on first
        use, cached, and rebuilt after the footprints or their primitives
        change.

        Returns:
            The library's `PcbLayerContext`.
        """
        key = self._layer_context_fingerprint()
        if self._layer_context is None or self._layer_context_key != key:
            from .altium_pcb_layer_context import build_pcblib_layer_context

            self._layer_context = build_pcblib_layer_context(self)
            self._layer_context_key = key
        return self._layer_context

    def _layer_context_fingerprint(self) -> tuple[object, ...]:
        return (
            id(self._layer_kind_mapping_data),
            tuple(
                (
                    id(footprint),
                    len(footprint.pads),
                    len(footprint.tracks),
                    len(footprint.arcs),
                    len(footprint.fills),
                    len(footprint.texts),
                    len(footprint.vias),
                    len(footprint.regions),
                    len(footprint.component_bodies),
                )
                for footprint in self.footprints
            ),
        )

    def _library_layer_cache(self) -> tuple[dict[int, str], tuple[int, ...]]:
        """The library layer table's names and enabled mechanical layers, by V7 id."""
        profile = (
            getattr(self._authoring_builder, "profile", None)
            if self._authoring_builder is not None
            else None
        )
        library_data = getattr(profile, "library_data", None)
        if library_data is not None:
            return _pcblib_svg_layer_cache_from_layer_table(library_data.layer_table)
        try:
            from .altium_pcblib_builder import PcbLibLibraryData

            library_data = PcbLibLibraryData.from_bytes(self._get_library_data_header())
            return _pcblib_svg_layer_cache_from_layer_table(library_data.layer_table)
        except Exception as exc:
            log.debug("Failed to sync PcbLib SVG layer metadata: %s", exc)
            return {}, ()

    def _sync_footprint_svg_layer_cache(self) -> None:
        names_by_v7_id, enabled_mechanical_v7_ids = self._library_layer_cache()
        for footprint in self.footprints:
            footprint._bind_pcblib_svg_layer_cache(
                names_by_v7_id,
                enabled_mechanical_v7_ids,
            )
            footprint._bind_library(self)

    def _profile_for_authoring_builder(self) -> "PcbLibBuildProfile":
        from .altium_pcblib_builder import PcbLibBuildProfile

        profile = PcbLibBuildProfile.from_library(self)
        unit_override = self._resolved_display_unit_override()
        if unit_override is not None:
            profile = replace(
                profile,
                library_data=profile.library_data.with_display_unit(unit_override),
            )
        return profile

    def _ensure_authoring_builder(self) -> Any:
        if self._authoring_builder is not None:
            return self._authoring_builder

        from .altium_pcblib_builder import PcbLibBuilder

        builder = PcbLibBuilder(profile=self._profile_for_authoring_builder())
        builder.layer_kind_mapping_data = self._layer_kind_mapping_data
        if self.footprints:
            model_entries = collect_pcblib_embedded_model_entries(
                self.raw_models_data,
                self.raw_models,
            )
            seen_model_signatures: set[tuple] = set()
            for footprint in self.footprints:
                if _altium_drops_footprint_on_save(footprint.name):
                    # A rewritten library is saved as Altium saves it, which
                    # leaves this footprint out.
                    log.warning(
                        "Footprint %r is dropped from the saved library: Altium "
                        "drops a footprint whose name holds a pipe from every "
                        "save",
                        footprint.name,
                    )
                    continue
                copy_footprint_with_models_into_builder(
                    builder,
                    footprint,
                    model_entries,
                    seen_model_signatures=seen_model_signatures,
                    height=footprint.parameters.get("HEIGHT", "0mil"),
                    description=footprint.parameters.get("DESCRIPTION", ""),
                    item_guid=footprint.parameters.get("ITEMGUID", ""),
                    revision_guid=footprint.parameters.get("REVISIONGUID", ""),
                    copy_footprint=False,
                )
        self._authoring_builder = builder
        return builder

    def _sync_from_authored_library(self, authored: "AltiumPcbLib") -> None:
        self.footprints = authored.footprints
        self.models_3d = authored.models_3d
        self.raw_file_header = authored.raw_file_header
        self.raw_library_header = authored.raw_library_header
        self.raw_library_data = authored.raw_library_data
        if authored.library_header:
            self.library_header = dict(authored.library_header)
        elif authored.raw_library_data and len(authored.raw_library_data) >= 4:
            hdr_len = struct.unpack("<I", authored.raw_library_data[0:4])[0]
            hdr_bytes = authored.raw_library_data[4 : 4 + hdr_len]
            self.library_header = {
                key: val
                for key, val in decode_pcb_record(hdr_bytes).items()
                if not key.startswith("UNHANDLED")
            }
        else:
            self.library_header = {}
        self._parsed_display_unit = self.library_header.get("DISPLAYUNIT")
        self.raw_models_header = authored.raw_models_header
        self.raw_models_data = authored.raw_models_data
        self.raw_models = authored.raw_models
        self.raw_pad_via_library_header = authored.raw_pad_via_library_header
        self.raw_pad_via_library_data = authored.raw_pad_via_library_data
        self.raw_layer_kind_mapping_header = authored.raw_layer_kind_mapping_header
        self.raw_layer_kind_mapping = authored.raw_layer_kind_mapping
        self._layer_kind_mapping_data = authored._layer_kind_mapping_data
        self.mechanical_layer_kinds = authored.mechanical_layer_kinds
        self.raw_embedded_fonts = authored.raw_embedded_fonts
        self.raw_textures_header = authored.raw_textures_header
        self.raw_textures_data = authored.raw_textures_data
        self.raw_models_noembed_header = authored.raw_models_noembed_header
        self.raw_models_noembed_data = authored.raw_models_noembed_data
        self.raw_component_params_toc_header = authored.raw_component_params_toc_header
        self.raw_component_params_toc_data = authored.raw_component_params_toc_data
        self.raw_file_version_info_header = authored.raw_file_version_info_header
        self.raw_file_version_info = authored.raw_file_version_info
        self.raw_section_keys = authored.raw_section_keys
        self._sync_footprint_svg_layer_cache()

    def _sync_live_footprints_from_builder(self) -> None:
        if self._authoring_builder is None:
            return
        self.footprints = [
            spec.footprint for spec in self._authoring_builder._footprints
        ]
        self._sync_footprint_svg_layer_cache()

    def add_footprint(
        self,
        name: str,
        *,
        height: str = "0mil",
        description: str = "",
        item_guid: str = "",
        revision_guid: str = "",
    ) -> AltiumPcbFootprint:
        """
        Create a footprint owned by this PcbLib.

        Args:
            name: Footprint pattern name.
            height: Altium footprint height string, for example `"0mil"`.
            description: Footprint description stored in library parameters.
            item_guid: Optional Altium item GUID field.
            revision_guid: Optional Altium revision GUID field.

        Returns:
            The new `AltiumPcbFootprint` owned by this library.
        """
        footprint = self._ensure_authoring_builder().add_footprint(
            name,
            height=height,
            description=description,
            item_guid=item_guid,
            revision_guid=revision_guid,
        )
        self._sync_live_footprints_from_builder()
        return footprint

    def rename_footprint(
        self,
        footprint_or_name: AltiumPcbFootprint | str,
        name: str,
    ) -> AltiumPcbFootprint:
        """Rename one footprint owned by this library."""
        if self._authoring_builder is None and any(
            _altium_drops_footprint_on_save(candidate.name)
            for candidate in self.footprints
        ):
            # The renamed library is rewritten, and a rewrite leaves out a
            # footprint Altium drops on save.
            self._ensure_authoring_builder()
        if self._authoring_builder is not None:
            return self._rename_authored_footprint(footprint_or_name, name)

        footprint = self._resolve_owned_footprint(footprint_or_name)
        if footprint.name == name:
            return footprint

        footprint_index = next(
            index
            for index, candidate in enumerate(self.footprints)
            if candidate is footprint
        )
        names = [
            name if candidate is footprint else candidate.name
            for candidate in self.footprints
        ]
        _plan_pcblib_storage_names(names, self._unavailable_source_roots())

        candidate = copy.copy(self)
        candidate.footprints = copy.deepcopy(self.footprints)
        candidate._source_streams = dict(self._source_streams)
        candidate._source_storages = tuple(self._source_storages)
        candidate._source_footprint_keys = tuple(self._source_footprint_keys)
        candidate._apply_parsed_footprint_rename(footprint_index, name)
        candidate._stage_pcblib_writer(preflight_container=True)
        candidate_footprint = candidate.footprints[footprint_index]

        footprint.name = candidate_footprint.name
        footprint.parameters["PATTERN"] = candidate_footprint.parameters["PATTERN"]
        footprint.raw_parameters = candidate_footprint.raw_parameters
        footprint._parameter_signature = candidate_footprint._parameter_signature
        for live, staged in zip(self.footprints, candidate.footprints, strict=True):
            live._ole_storage_name = staged._ole_storage_name
        self.raw_library_data = candidate.raw_library_data
        self.raw_component_params_toc_data = candidate.raw_component_params_toc_data
        self.raw_component_params_toc_header = candidate.raw_component_params_toc_header
        self.raw_section_keys = candidate.raw_section_keys
        return footprint

    def _rename_authored_footprint(
        self,
        footprint_or_name: AltiumPcbFootprint | str,
        name: str,
    ) -> AltiumPcbFootprint:
        builder = self._authoring_builder
        if builder is None:
            raise RuntimeError("PcbLib authoring builder is not initialized")
        footprint = builder._resolve_owned_footprint(footprint_or_name)
        if footprint.name == name:
            return footprint

        footprint_index = next(
            index
            for index, spec in enumerate(builder._footprints)
            if spec.footprint is footprint
        )
        candidate_builder = copy.deepcopy(builder)
        candidate_footprint = candidate_builder._footprints[footprint_index].footprint
        candidate_builder._apply_footprint_name(candidate_footprint, name)
        candidate_library = candidate_builder.build()
        self._apply_authored_source_storage_plan(candidate_library)
        candidate_owner = copy.copy(self)
        candidate_owner._sync_from_authored_library(candidate_library)
        candidate_owner._stage_pcblib_writer(preflight_container=True)

        builder._apply_footprint_name(footprint, name)
        return footprint

    def _resolve_owned_footprint(
        self,
        footprint_or_name: AltiumPcbFootprint | str,
    ) -> AltiumPcbFootprint:
        if isinstance(footprint_or_name, str):
            footprint = self.find_footprint(footprint_or_name)
            if footprint is None:
                raise ValueError(
                    f"footprint {footprint_or_name!r} is not owned by this library"
                )
            return footprint
        if not isinstance(footprint_or_name, AltiumPcbFootprint) or not any(
            candidate is footprint_or_name for candidate in self.footprints
        ):
            raise ValueError("footprint is not owned by this library")
        return footprint_or_name

    def _apply_parsed_footprint_rename(self, footprint_index: int, name: str) -> None:
        footprint = self.footprints[footprint_index]
        old_name = footprint.name
        footprint.name = name
        footprint.parameters["PATTERN"] = name
        names = [candidate.name for candidate in self.footprints]
        storage_names = _plan_pcblib_storage_names(names)
        for candidate, storage_name in zip(
            self.footprints,
            storage_names,
            strict=True,
        ):
            candidate._ole_storage_name = storage_name

        from .altium_pcblib_builder import PcbLibLibraryData

        library_data = PcbLibLibraryData.from_bytes(self._get_library_data_header())
        self.raw_library_data = library_data.build_stream(names)
        self.raw_component_params_toc_data = self._renamed_component_params_toc(
            footprint_index,
            old_name,
            name,
        )
        self.raw_section_keys = self._section_keys_for_storage_plan(
            names,
            storage_names,
        )

    def _unavailable_source_roots(self) -> tuple[str, ...]:
        source_footprint_roots = {
            name.casefold() for name in self._source_footprint_keys
        }
        roots = {
            path.split("/", 1)[0]
            for path in (*self._source_streams, *self._source_storages)
            if path.split("/", 1)[0].casefold() not in source_footprint_roots
        }
        return tuple(sorted(roots, key=str.casefold))

    def _apply_authored_source_storage_plan(
        self,
        authored: "AltiumPcbLib",
    ) -> None:
        names = [footprint.name for footprint in authored.footprints]
        storage_names = _plan_pcblib_storage_names(
            names,
            self._unavailable_source_roots(),
        )
        for footprint, storage_name in zip(
            authored.footprints,
            storage_names,
            strict=True,
        ):
            footprint._ole_storage_name = storage_name
        authored.raw_section_keys = self._section_keys_for_storage_plan(
            names,
            storage_names,
        )

    def _renamed_component_params_toc(
        self,
        footprint_index: int,
        old_name: str,
        name: str,
    ) -> bytes | None:
        """
        The ComponentParamsTOC data with one footprint renamed.

        The TOC is a cache of the catalog, read as stored: a Data stream
        without its Header (or the reverse) is renamed as it stands, and one
        whose entry count differs from the footprints renames the entries that
        carry the old name. Nothing here refuses the rename.
        """
        if self.raw_component_params_toc_data is None:
            return None
        toc = PcbLibComponentParamsToc.from_bytes(self.raw_component_params_toc_data)
        entries = list(toc.entries)
        if len(entries) == len(self.footprints):
            indices = [footprint_index]
        else:
            log.warning(
                "PcbLib ComponentParamsTOC holds %d entries for %d footprints; "
                "the entries named %r are renamed",
                len(entries),
                len(self.footprints),
                old_name,
            )
            folded = old_name.casefold()
            indices = [
                index
                for index, entry in enumerate(entries)
                if entry.name.casefold() == folded
            ]
        for index in indices:
            entries[index] = replace(entries[index], name=name)
        return PcbLibComponentParamsToc(entries=tuple(entries)).to_bytes()

    @staticmethod
    def _section_keys_for_storage_plan(
        names: Sequence[str],
        storage_names: Sequence[str],
    ) -> bytes | None:
        entries = tuple(
            PcbLibSectionKeyEntry(full_name=name, ole_key=storage_name)
            for name, storage_name in zip(names, storage_names, strict=True)
            if name != storage_name
        )
        return PcbLibSectionKeys(entries=entries).to_bytes() if entries else None

    @staticmethod
    def _builder_seen_model_signatures(builder: Any) -> set[tuple]:
        from .altium_pcb_embedded_model_compose import _pose_angle, _pose_offset

        seen: set[tuple] = set()
        for spec in getattr(builder, "_embedded_models", ()):
            model = spec.model
            seen.add(
                (
                    str(getattr(model, "id", "") or "").upper(),
                    _pose_angle(getattr(model, "rotation_x", 0.0)),
                    _pose_angle(getattr(model, "rotation_y", 0.0)),
                    _pose_angle(getattr(model, "rotation_z", 0.0)),
                    _pose_offset(getattr(model, "z_offset", 0.0)),
                    str(getattr(model, "name", "") or ""),
                    str(getattr(model, "model_source", "") or ""),
                    int(getattr(model, "checksum", 0)) & 0xFFFFFFFF,
                    bytes(spec.embedded_payload),
                )
            )
        return seen

    def add_existing_footprint(
        self,
        footprint: AltiumPcbFootprint,
        *,
        height: str | None = None,
        description: str | None = None,
        item_guid: str | None = None,
        revision_guid: str | None = None,
        copy_footprint: bool = True,
    ) -> AltiumPcbFootprint:
        """
        Attach an existing footprint to this PcbLib and return the owned instance.

        When the source footprint is bound to a source library, its referenced
        embedded 3D models and extended mechanical layer registrations are
        copied along with the footprint.

        Args:
            footprint: Source footprint to attach.
            height: Optional replacement height parameter.
            description: Optional replacement description parameter.
            item_guid: Optional replacement item GUID.
            revision_guid: Optional replacement revision GUID.
            copy_footprint: Deep-copy the source before attaching it.

        Returns:
            The `AltiumPcbFootprint` instance now owned by this library.
        """
        builder = self._ensure_authoring_builder()
        raw_source_library = getattr(footprint, "_library", None)
        source_library = (
            raw_source_library()
            if isinstance(raw_source_library, weakref.ReferenceType)
            else raw_source_library
        )
        if source_library is not None and source_library is not self:
            source_model_entries = self._live_model_entries(source_library)
            seen_model_signatures = self._builder_seen_model_signatures(builder)
            added = copy_footprint_with_models_into_builder(
                builder,
                footprint,
                source_model_entries,
                seen_model_signatures=seen_model_signatures,
                height=height,
                description=description,
                item_guid=item_guid,
                revision_guid=revision_guid,
                copy_footprint=copy_footprint,
            )
            builder.ensure_footprint_extended_mechanical_layers(
                added, source_library=source_library
            )
            builder.merge_embedded_fonts(self._live_embedded_fonts_raw(source_library))
        else:
            added = builder.add_existing_footprint(
                footprint,
                height=height,
                description=description,
                item_guid=item_guid,
                revision_guid=revision_guid,
                copy_footprint=copy_footprint,
            )
            builder.ensure_footprint_extended_mechanical_layers(added)
        self._sync_live_footprints_from_builder()
        return added

    @staticmethod
    def _live_model_entries(
        library: "AltiumPcbLib",
    ) -> list[tuple[AltiumPcbModel, bytes]]:
        builder = getattr(library, "_authoring_builder", None)
        if builder is not None:
            return [
                (cast(AltiumPcbModel, model), payload)
                for model, payload in live_embedded_model_entries_from_builder(builder)
            ]
        return collect_pcblib_embedded_model_entries(
            library.raw_models_data,
            library.raw_models,
        )

    @staticmethod
    def _live_embedded_fonts_raw(library: "AltiumPcbLib") -> bytes | None:
        builder = getattr(library, "_authoring_builder", None)
        if builder is not None:
            live_fonts = getattr(builder, "_embedded_fonts_raw", None)
            if live_fonts is not None:
                return live_fonts
        return library.raw_embedded_fonts

    @staticmethod
    def _prune_unreferenced_builder_models(
        builder: "PcbLibBuilder",
        *,
        exclude_indices: set[int] | None = None,
    ) -> None:
        excluded = exclude_indices or set()
        retained_ids: set[str] = set()
        for idx, spec in enumerate(builder._footprints):
            if idx in excluded:
                continue
            for body in getattr(spec.footprint, "component_bodies", ()):
                model_id = str(getattr(body, "model_id", "") or "").upper()
                if model_id:
                    retained_ids.add(model_id)
        builder._embedded_models = [
            spec
            for spec in builder._embedded_models
            if str(getattr(spec.model, "id", "") or "").upper() in retained_ids
        ]

    def add_footprints_from(
        self,
        source: "AltiumPcbLib | Path | str",
        *,
        names: Iterable[str] | None = None,
        on_conflict: Literal["error", "suffix", "skip", "replace"] = "error",
    ) -> list[AltiumPcbFootprint]:
        """
        Append footprints from another PcbLib while preserving this library's settings.

        Copies selected (or all) footprints along with their referenced embedded
        3D models (deduplicating identical models and remapping colliding GUIDs
        with distinct payloads), merges valid embedded fonts, and enables any
        Mechanical 17+ layers used by the copied footprints.

        Args:
            source: Source `AltiumPcbLib` instance or path to a `.PcbLib` file.
            names: Optional iterable of footprint names to copy in order. When
                omitted, every footprint in `source` is copied.
            on_conflict: Policy when a footprint name collides (case-insensitively)
                with an existing footprint in this library:
                - `"error"`: Raise `ValueError` (default).
                - `"suffix"`: Rename the incoming footprint with `_2`, `_3`, ...
                - `"skip"`: Leave the existing footprint untouched and skip the
                  incoming one.
                - `"replace"`: Replace the existing footprint in place.

        Returns:
            List of `AltiumPcbFootprint` objects added (or replaced) in this library.
        """
        if on_conflict not in {"error", "suffix", "skip", "replace"}:
            raise ValueError(
                f"Unsupported on_conflict policy {on_conflict!r}; "
                "expected 'error', 'suffix', 'skip', or 'replace'"
            )

        source_lib = (
            source if isinstance(source, AltiumPcbLib) else self.from_file(Path(source))
        )
        if names is not None:
            requested = list(names)
            source_by_name = {fp.name: fp for fp in source_lib.footprints}
            missing = [name for name in requested if name not in source_by_name]
            if missing:
                raise ValueError(
                    f"add_footprints_from() unknown footprint: {missing[0]!r}"
                )
            selected = [source_by_name[name] for name in requested]
        else:
            selected = list(source_lib.footprints)

        builder = self._ensure_authoring_builder()
        source_model_entries = self._live_model_entries(source_lib)
        used_names: set[str] = {spec.footprint.name for spec in builder._footprints}
        collision_counters: dict[str, int] = {}
        added: list[AltiumPcbFootprint] = []
        remapped_ids: dict[tuple[str, bytes], str] = {}

        # Pre-validate conflicts when on_conflict == "error" so failures are atomic.
        if on_conflict == "error":
            existing_folded = {name.casefold() for name in used_names}
            batch_folded: set[str] = set()
            for fp in selected:
                folded = fp.name.casefold()
                if folded in existing_folded or folded in batch_folded:
                    raise ValueError(
                        f"Footprint {fp.name!r} already exists in target PcbLib"
                    )
                batch_folded.add(folded)

        # When replacing existing footprints, prune embedded models owned solely
        # by footprints slated for replacement before adding replacements so
        # updated same-GUID models keep their GUID and old models are not orphaned.
        if on_conflict == "replace":
            incoming_folded = {fp.name.casefold() for fp in selected}
            replace_indices = {
                idx
                for idx, spec in enumerate(builder._footprints)
                if spec.footprint.name.casefold() in incoming_folded
            }
            if replace_indices:
                self._prune_unreferenced_builder_models(
                    builder, exclude_indices=replace_indices
                )

        seen_model_signatures = self._builder_seen_model_signatures(builder)

        for fp in selected:
            existing_index = next(
                (
                    idx
                    for idx, spec in enumerate(builder._footprints)
                    if spec.footprint.name.casefold() == fp.name.casefold()
                ),
                None,
            )
            if existing_index is not None:
                if on_conflict == "skip":
                    continue
                if on_conflict == "replace":
                    footprint_copy = copy.deepcopy(fp)
                    new_fp = copy_footprint_with_models_into_builder(
                        builder,
                        footprint_copy,
                        source_model_entries,
                        seen_model_signatures=seen_model_signatures,
                        remapped_ids=remapped_ids,
                        height=footprint_copy.parameters.get("HEIGHT", "0mil"),
                        description=footprint_copy.parameters.get("DESCRIPTION", ""),
                        item_guid=footprint_copy.parameters.get("ITEMGUID", ""),
                        revision_guid=footprint_copy.parameters.get("REVISIONGUID", ""),
                        copy_footprint=False,
                    )
                    replacement_spec = builder._footprints.pop()
                    builder._footprints[existing_index] = replacement_spec
                    builder.ensure_footprint_extended_mechanical_layers(
                        new_fp, source_library=source_lib
                    )
                    added.append(new_fp)
                    continue

            footprint_copy = copy.deepcopy(fp)
            output_name = (
                _unique_combined_footprint_name(
                    footprint_copy.name, used_names, collision_counters
                )
                if on_conflict == "suffix"
                else footprint_copy.name
            )
            if output_name != footprint_copy.name:
                footprint_copy.name = output_name
                footprint_copy._ole_storage_name = output_name
            used_names.add(output_name)
            new_fp = copy_footprint_with_models_into_builder(
                builder,
                footprint_copy,
                source_model_entries,
                seen_model_signatures=seen_model_signatures,
                remapped_ids=remapped_ids,
                height=footprint_copy.parameters.get("HEIGHT", "0mil"),
                description=footprint_copy.parameters.get("DESCRIPTION", ""),
                item_guid=footprint_copy.parameters.get("ITEMGUID", ""),
                revision_guid=footprint_copy.parameters.get("REVISIONGUID", ""),
                copy_footprint=False,
            )
            builder.ensure_footprint_extended_mechanical_layers(
                new_fp, source_library=source_lib
            )
            added.append(new_fp)

        if added:
            builder.merge_embedded_fonts(self._live_embedded_fonts_raw(source_lib))
            self._sync_live_footprints_from_builder()
        return added

    def set_mechanical_layer(
        self,
        layer: int | str | PcbLayer,
        *,
        name: str | None = None,
        enabled: bool = True,
        used_by_prims: bool | None = None,
    ) -> None:
        """
        Set a mechanical layer display name and enabled state.

        Args:
            layer: Mechanical layer token or number. Supported tokens include
                `"MECHANICAL17"` and `"MECHANICAL53"`;
                `PcbLayer.MECHANICAL_*` enum values cover
                Mechanical 1 through 16.
            name: Optional display name. If omitted, the existing layer-table
                label is preserved, falling back to `Mechanical N`.
            enabled: Whether the layer is enabled in the PcbLib layer registry.
            used_by_prims: Optional explicit ``USEDBYPRIMS`` override for
                ``V9_CACHE_LAYER`` and ``LAYER_V8_`` rows.
        """
        self._ensure_authoring_builder().set_mechanical_layer(
            layer,
            name=name,
            enabled=enabled,
            used_by_prims=used_by_prims,
        )

    def set_mechanical_layer_pair(
        self,
        layer_1: int | str | PcbLayer,
        layer_2: int | str | PcbLayer,
        *,
        pair_index: int | None = None,
    ) -> None:
        """
        Define a mechanical mirror pair used by component side flipping.

        Args:
            layer_1: First mechanical layer endpoint.
            layer_2: Second mechanical layer endpoint.
            pair_index: Optional native `MECHPAIR{N}` index. If omitted, an
                existing pair for the same two layers is reused (and duplicates
                pruned), or the first unused index is selected.
        """
        self._ensure_authoring_builder().set_mechanical_layer_pair(
            layer_1,
            layer_2,
            pair_index=pair_index,
        )

    def remove_mechanical_layer_pairs_for(
        self,
        layers: Collection[int | str | PcbLayer],
    ) -> None:
        """Remove all ``MECHPAIR*`` records referencing any layer in ``layers`` and compact indices."""
        self._ensure_authoring_builder().remove_mechanical_layer_pairs_for(layers)

    def get_mechanical_layer_kind(
        self,
        layer: int | str | PcbLayer,
    ) -> MechanicalLayerKind | None:
        """
        Return the semantic kind assigned to a mechanical layer, if present.

        Args:
            layer: Mechanical layer token, `PcbLayer`, LayerKindMapping/Data
                layer id, or mechanical layer number. Serialized V7 saved
                layer IDs are not accepted here.
        """
        return self.mechanical_layer_kinds.get(
            coerce_layer_kind_mapping_layer_id(layer)
        )

    def set_mechanical_layer_kind(
        self,
        layer: int | str | PcbLayer,
        kind: int | str | MechanicalLayerKind,
    ) -> None:
        """
        Set the semantic kind assigned to a mechanical layer.

        Args:
            layer: Mechanical layer token, `PcbLayer`, LayerKindMapping/Data
                layer id, or mechanical layer number. Serialized V7 saved
                layer IDs are not accepted here.
            kind: `MechanicalLayerKind`, enum name, or raw kind integer value.
        """
        builder = self._ensure_authoring_builder()
        builder.set_mechanical_layer_kind(layer, kind)
        self._layer_kind_mapping_data = builder.layer_kind_mapping_data
        self.mechanical_layer_kinds = self._layer_kind_mapping_data.mapping
        self.raw_layer_kind_mapping_header = b"\x01\x00\x00\x00"
        self.raw_layer_kind_mapping = self._layer_kind_mapping_data.to_bytes()

    def add_embedded_model(
        self,
        *,
        name: str,
        model_data: bytes,
        model_id: uuid.UUID | str | None = None,
        rotation_x_degrees: float = 0.0,
        rotation_y_degrees: float = 0.0,
        rotation_z_degrees: float = 0.0,
        z_offset_mils: float = 0.0,
        checksum: int | None = None,
        model_source: str = "Undefined",
        data_is_compressed: bool = False,
    ) -> AltiumPcbModel:
        """
        Add an embedded 3D model payload to this PcbLib.

        The returned model object can be passed to component-body creation APIs
        so body metadata references the embedded model ID and checksum. The
        returned model retains the uncompressed payload in memory so
        `AltiumPcbFootprint.add_embedded_3d_model(...)` can infer model bounds
        and height without the caller passing projection geometry explicitly.

        Args:
            name: Model filename stored in the library, commonly a `.step` or
                `.stp` filename.
            model_data: Model payload bytes. Pass uncompressed bytes by default.
                If `data_is_compressed=True`, pass the already zlib-compressed
                payload stream bytes.
            model_id: Optional model GUID. When omitted, a new GUID is generated
                for this model. Provide a deterministic GUID only when generated
                output must be stable across repeated runs.
            rotation_x_degrees: Default model X-axis rotation in degrees.
            rotation_y_degrees: Default model Y-axis rotation in degrees.
            rotation_z_degrees: Default model Z-axis rotation in degrees.
            z_offset_mils: Default model Z offset in mils. These rotation and
                Z-offset defaults are used by `add_embedded_3d_model(...)` when
                placement-specific overrides are omitted.
            checksum: Optional native model checksum to preserve from a source
                model record. If omitted, Altium's native byte-weighted model
                checksum is computed from the uncompressed model bytes.
            model_source: Altium model source string, usually `"Undefined"` for
                embedded STEP payloads authored by this API.
            data_is_compressed: Set true when `model_data` is already zlib-compressed.

        Returns:
            The authored embedded model metadata object.
        """
        return self._ensure_authoring_builder().add_embedded_model(
            name=name,
            model_data=model_data,
            model_id=model_id,
            rotation_x_degrees=rotation_x_degrees,
            rotation_y_degrees=rotation_y_degrees,
            rotation_z_degrees=rotation_z_degrees,
            z_offset_mil=z_offset_mils,
            checksum=checksum,
            model_source=model_source,
            data_is_compressed=data_is_compressed,
        )

    @staticmethod
    def _sanitize_embedded_asset_name(name: str, fallback: str) -> str:
        """
        Sanitize embedded asset names for stable filesystem extraction.
        """
        return sanitize_embedded_asset_name(name, fallback)

    def get_embedded_model_entries(self) -> list[tuple[AltiumPcbModel, bytes]]:
        """
        Return embedded model metadata plus compressed payload bytes.

        Returns:
            List of `(model, compressed_payload)` tuples. The payload is the
            zlib-compressed bytes stored in the native `Library/Models/<n>`
            streams.
        """
        live_entries = live_embedded_model_entries_from_builder(self._authoring_builder)
        if live_entries:
            return list(live_entries)  # type: ignore[return-value]
        return collect_pcblib_embedded_model_entries(
            self.raw_models_data,
            self.raw_models,
        )

    def _current_footprints_for_inventory(self) -> tuple[AltiumPcbFootprint, ...]:
        builder = self._authoring_builder
        specs = getattr(builder, "_footprints", None)
        if specs:
            return tuple(
                spec.footprint
                for spec in specs
                if getattr(spec, "footprint", None) is not None
            )
        return tuple(self.footprints)

    def _embedded_model_references(
        self, *, asset_index: int, asset_id: str
    ) -> tuple[EmbeddedAssetReference, ...]:
        normalized_asset_id = str(asset_id or "").upper()
        if not normalized_asset_id:
            return ()

        references: list[EmbeddedAssetReference] = []
        for footprint_index, footprint in enumerate(
            self._current_footprints_for_inventory()
        ):
            for body_index, body in enumerate(footprint.component_bodies):
                body_model_id = str(getattr(body, "model_id", "") or "").upper()
                if body_model_id != normalized_asset_id:
                    continue
                references.append(
                    EmbeddedAssetReference(
                        source_object_kind="footprint",
                        source_object_index=footprint_index,
                        asset_kind="model",
                        asset_index=asset_index,
                        asset_id=asset_id,
                        role=f"component_body:{body_index}:3d_model",
                    )
                )
        return tuple(references)

    def embedded_model_summaries(
        self, *, include_hashes: bool = False
    ) -> tuple[EmbeddedPcbModelSummary, ...]:
        """
        Return read-only embedded 3D model inventory summaries.
        """
        summaries: list[EmbeddedPcbModelSummary] = []
        for index, (model, compressed_payload) in enumerate(
            self.get_embedded_model_entries()
        ):
            model_id = str(getattr(model, "id", "") or "")
            summaries.append(
                embedded_model_summary(
                    index=index,
                    source_kind="pcblib",
                    source_path=self.filepath,
                    model=model,
                    compressed_payload=compressed_payload,
                    references=self._embedded_model_references(
                        asset_index=index,
                        asset_id=model_id,
                    ),
                    include_hashes=include_hashes,
                )
            )
        return tuple(summaries)

    @property
    def file_version_info(self) -> FileVersionInfo:
        """
        The `FileVersionInfo/Data` stream: the format changes the Altium that
        saved this library knew (its `format_generation`), and the newer
        features the library uses. Altium rebuilds it on every save and warns
        on open when it differs from its own; it never refuses. A missing or
        unreadable stream is reported in the result, never raised.
        """
        return decode_file_version_info(self.raw_file_version_info)

    @property
    def embedded_fonts(self) -> list[EmbeddedFont]:
        """
        The embedded TrueType fonts of `raw_embedded_fonts`.

        `Library/EmbeddedFonts` stores a font count, then records framed as a
        PcbDoc's `EmbeddedFonts6/Data` records. A record identical to an
        earlier one is the same font; a record that runs past the stream or has
        a corrupt zlib header ends the fonts. The aggregate inventories keep
        the stream as one opaque asset, the bytes that save preserves.
        """
        return parse_pcblib_embedded_fonts(self.raw_embedded_fonts)

    def embedded_font_summaries(
        self, *, include_hashes: bool = False
    ) -> tuple[EmbeddedPcbFontSummary, ...]:
        """
        Return typed summaries of `embedded_fonts`.
        """
        return tuple(
            embedded_font_summary(
                index=index,
                source_kind="pcblib",
                source_path=self.filepath,
                font=font,
                include_hashes=include_hashes,
            )
            for index, font in enumerate(self.embedded_fonts)
        )

    def add_embedded_font(
        self,
        *,
        name: str,
        font_data: bytes,
        style: str = "",
        data_is_compressed: bool = False,
        face_name: str | None = None,
        bold: bool | None = None,
        italic: bool | None = None,
    ) -> None:
        """
        Append one embedded TrueType font to `raw_embedded_fonts`.

        The record is framed as a PcbDoc stores it and the font count is
        raised by one; existing records are kept as they are.
        """
        compressed_data = (
            bytes(font_data) if data_is_compressed else zlib.compress(bytes(font_data))
        )
        record = build_embedded_font_record(
            name=str(name or "EmbeddedFont"),
            style=str(style or ""),
            compressed_data=compressed_data,
            face_name=face_name,
            bold=bold,
            italic=italic,
        )
        existing = bytes(self.raw_embedded_fonts or b"")
        count = int.from_bytes(existing[:4], "little") if len(existing) >= 4 else 0
        records = existing[4:] if len(existing) >= 4 else b""
        self.raw_embedded_fonts = (count + 1).to_bytes(4, "little") + records + record

    def get_embedded_model_payload(self, index: int) -> bytes:
        """
        Return one decompressed embedded model payload by inventory index.
        """
        entries = self.get_embedded_model_entries()
        if index < 0 or index >= len(entries):
            raise IndexError(f"embedded model index out of range: {index}")
        return embedded_model_payload(entries[index][1], index=index)

    def embedded_model_payloads(self) -> tuple[bytes, ...]:
        """
        Return decompressed embedded model payloads in summary order.
        """
        return tuple(
            embedded_model_payload(compressed_payload, index=index)
            for index, (_model, compressed_payload) in enumerate(
                self.get_embedded_model_entries()
            )
        )

    def embedded_asset_inventory(
        self, *, include_hashes: bool = False
    ) -> EmbeddedAssetInventory:
        """
        Return an aggregate read-only inventory for embedded PCB assets.
        """
        return EmbeddedAssetInventory(
            source_kind="pcblib",
            source_path=str(self.filepath) if self.filepath is not None else None,
            models=self.embedded_model_summaries(include_hashes=include_hashes),
            fonts=self.embedded_font_summaries(include_hashes=include_hashes),
            opaque_assets=opaque_pcblib_embedded_fonts_summary(
                raw_embedded_fonts=self.raw_embedded_fonts,
                source_path=self.filepath,
                include_hashes=include_hashes,
            ),
        )

    def _footprint_asset_summaries(self) -> tuple[AltiumAssetSummary, ...]:
        """
        Return extractable footprint summaries in library order.
        """
        source_path = str(self.filepath) if self.filepath is not None else None
        source_instance_id = source_instance_id_for(self, source_path)
        summaries: list[AltiumAssetSummary] = []
        for index, footprint in enumerate(self._current_footprints_for_inventory()):
            name = str(getattr(footprint, "name", "") or f"footprint_{index:03d}")
            kind = "pcb_footprint"
            filename_base = sanitize_embedded_asset_name(name, f"footprint_{index:03d}")
            summaries.append(
                AltiumAssetSummary(
                    ref=AltiumAssetRef(
                        source_kind="pcblib",
                        source_path=source_path,
                        kind=kind,
                        key=semantic_asset_key(kind, name, index + 1),
                        index=index,
                        name=name,
                        source_instance_id=source_instance_id,
                    ),
                    kind=kind,
                    name=name,
                    extraction_filename=f"{filename_base}.PcbLib",
                    native_extension="PcbLib",
                    can_extract=True,
                    payload_available=False,
                    details=PcbFootprintAssetDetails(
                        pattern=name,
                        occurrence=index + 1,
                        pad_count=len(getattr(footprint, "pads", []) or []),
                        primitive_count=len(
                            getattr(footprint, "_record_order", []) or []
                        ),
                    ),
                )
            )
        return tuple(summaries)

    def asset_inventory(self, *, include_hashes: bool = False) -> AltiumAssetInventory:
        """
        Return extractable asset inventory for this PcbLib.
        """
        source_path = str(self.filepath) if self.filepath is not None else None
        source_instance_id = source_instance_id_for(self, source_path)
        embedded_assets = embedded_inventory_asset_summaries(
            self.embedded_asset_inventory(include_hashes=include_hashes),
            source_instance_id=source_instance_id,
        )
        return AltiumAssetInventory(
            source_kind="pcblib",
            source_path=source_path,
            assets=embedded_assets + self._footprint_asset_summaries(),
        )

    def extract_footprint(self, ref_or_name_or_index: object) -> "AltiumPcbLib":
        """
        Extract one PcbLib footprint as a single-footprint PcbLib.
        """
        footprints = self._current_footprints_for_inventory()
        summaries = self._footprint_asset_summaries()
        index = selected_asset_index(
            ref_or_name_or_index,
            summaries=summaries,
            expected_source_kind="pcblib",
            expected_kind="pcb_footprint",
        )

        from .altium_pcblib_builder import PcbLibBuilder

        builder = PcbLibBuilder(profile=self._profile_for_authoring_builder())
        builder.layer_kind_mapping_data = self._layer_kind_mapping_data
        model_entries = self.get_embedded_model_entries()
        seen_model_signatures: set[tuple] = set()
        footprint = footprints[index]
        copy_footprint_with_models_into_builder(
            builder,
            footprint,
            model_entries,
            seen_model_signatures=seen_model_signatures,
            height=footprint.parameters.get("HEIGHT", "0mil"),
            description=footprint.parameters.get("DESCRIPTION", ""),
            item_guid=footprint.parameters.get("ITEMGUID", ""),
            revision_guid=footprint.parameters.get("REVISIONGUID", ""),
        )
        return builder.build()

    def extract_asset(self, ref: AltiumAssetRef) -> AltiumExtractedAsset:
        """
        Extract one asset selected from `asset_inventory()`.
        """
        if ref.source_kind != "pcblib":
            raise ValueError(
                f"asset reference source mismatch: expected pcblib, got {ref.source_kind}"
            )

        if ref.kind == "embedded_model":
            index = selected_asset_index(
                ref,
                summaries=self.asset_inventory().by_kind("embedded_model"),
                expected_source_kind="pcblib",
                expected_kind="embedded_model",
            )
            summary = self.embedded_model_summaries()[index]
            return AltiumExtractedAsset(
                ref=ref,
                filename=summary.extraction_filename,
                payload=self.get_embedded_model_payload(index),
            )

        if ref.kind == "opaque_embedded":
            summaries = self.asset_inventory().by_kind("opaque_embedded")
            index = selected_asset_index(
                ref,
                summaries=summaries,
                expected_source_kind="pcblib",
                expected_kind="opaque_embedded",
            )
            if self.raw_embedded_fonts is None:
                raise ValueError("opaque embedded payload is not available")
            return AltiumExtractedAsset(
                ref=ref,
                filename=summaries[index].extraction_filename
                or f"opaque_embedded_{index:03d}.bin",
                payload=self.raw_embedded_fonts,
            )

        if ref.kind == "pcb_footprint":
            summaries = self._footprint_asset_summaries()
            index = selected_asset_index(
                ref,
                summaries=summaries,
                expected_source_kind="pcblib",
                expected_kind="pcb_footprint",
            )
            return AltiumExtractedAsset(
                ref=ref,
                filename=summaries[index].extraction_filename
                or f"footprint_{index:03d}.PcbLib",
                pcblib=self.extract_footprint(ref),
            )

        raise ValueError(f"unsupported PcbLib extractable asset kind: {ref.kind}")

    def extract_embedded_models(
        self,
        output_dir: Path | str,
        verbose: bool = False,
    ) -> list[Path]:
        """
        Extract embedded 3D model payloads to `output_dir`.

        Files are written as `<index:03d>__<model filename>` after zlib
        decompression.

        Args:
            output_dir: Directory where extracted model payloads will be written.
            verbose: Enable progress logging and decompression warnings.

        Returns:
            Paths to the model files written.
        """
        output_path = Path(output_dir)
        output_path.mkdir(parents=True, exist_ok=True)

        written: list[Path] = []
        for index, (model, compressed_payload) in enumerate(
            self.get_embedded_model_entries()
        ):
            filename = self._sanitize_embedded_asset_name(
                str(getattr(model, "name", "") or ""),
                f"model_{index:03d}.bin",
            )
            model_path = output_path / f"{index:03d}__{filename}"
            try:
                payload = zlib.decompress(compressed_payload)
            except Exception:
                payload = b""
            if not payload:
                log.warning("Failed to decompress embedded model payload: %s", filename)
                continue
            model_path.write_bytes(payload)
            written.append(model_path)
            if verbose:
                log.info("Extracted embedded model: %s", model_path.name)
        return written

    @staticmethod
    def _load_optional_stream(
        ole: AltiumOleFile,
        owner: "AltiumPcbLib | AltiumPcbFootprint",
        attribute_name: str,
        stream_path: str | list[str],
    ) -> bytes | None:
        """
        Load an optional OLE stream onto an object attribute.
        """
        if not ole.exists(stream_path):
            return None
        stream_data = ole.openstream(stream_path)
        setattr(owner, attribute_name, stream_data)
        return stream_data

    @classmethod
    def _load_raw_library_streams(
        cls,
        ole: AltiumOleFile,
        pcblib: "AltiumPcbLib",
    ) -> None:
        """
        Load library-level raw streams preserved for round-trip save.
        """
        for attr_name, stream_path in (
            ("raw_file_header", "FileHeader"),
            ("raw_library_header", ["Library", "Header"]),
            ("raw_embedded_fonts", ["Library", "EmbeddedFonts"]),
            ("raw_models_header", ["Library", "Models", "Header"]),
            ("raw_models_data", ["Library", "Models", "Data"]),
            ("raw_models_noembed_header", ["Library", "ModelsNoEmbed", "Header"]),
            ("raw_models_noembed_data", ["Library", "ModelsNoEmbed", "Data"]),
            ("raw_textures_header", ["Library", "Textures", "Header"]),
            ("raw_textures_data", ["Library", "Textures", "Data"]),
            (
                "raw_component_params_toc_header",
                ["Library", "ComponentParamsTOC", "Header"],
            ),
            (
                "raw_component_params_toc_data",
                ["Library", "ComponentParamsTOC", "Data"],
            ),
            ("raw_pad_via_library_header", ["Library", "PadViaLibrary", "Header"]),
            ("raw_pad_via_library_data", ["Library", "PadViaLibrary", "Data"]),
            ("raw_layer_kind_mapping", ["Library", "LayerKindMapping", "Data"]),
            (
                "raw_layer_kind_mapping_header",
                ["Library", "LayerKindMapping", "Header"],
            ),
            ("raw_file_version_info", ["FileVersionInfo", "Data"]),
            ("raw_file_version_info_header", ["FileVersionInfo", "Header"]),
        ):
            cls._load_optional_stream(ole, pcblib, attr_name, stream_path)

        pcblib._sync_layer_kind_mapping_from_raw()

        # Altium loads every numbered model stream, also after a gap in the
        # numbering.
        for model_num in _library_model_numbers(ole):
            pcblib.raw_models[model_num] = ole.openstream(
                ["Library", "Models", str(model_num)]
            )

    def _sync_layer_kind_mapping_from_raw(self) -> None:
        data = self.raw_layer_kind_mapping
        self._layer_kind_mapping_data = PcbLibLayerKindMapping.make_default()
        if data is not None:
            # An unreadable optional mapping stream is reported and read as the
            # default, as Altium's loader isolates a failing section (the
            # reader tolerance notes). The stream is kept for an unchanged
            # save.
            try:
                self._layer_kind_mapping_data = PcbLibLayerKindMapping.from_bytes(data)
            except ValueError as exc:
                log.warning(f"Library/LayerKindMapping/Data was not loaded: {exc}")
        self.mechanical_layer_kinds = self._layer_kind_mapping_data.mapping

    @staticmethod
    def _load_section_key_map(
        ole: AltiumOleFile,
        pcblib: "AltiumPcbLib",
        debug: bool,
    ) -> dict[str, str]:
        """
        Parse the SectionKeys stream when present.
        """
        section_key_map: dict[str, str] = {}
        raw_section_keys = AltiumPcbLib._load_optional_stream(
            ole, pcblib, "raw_section_keys", "SectionKeys"
        )
        if raw_section_keys is None:
            return section_key_map

        section_key_map = PcbLibSectionKeys.from_bytes(raw_section_keys).to_mapping()
        if debug and section_key_map:
            log.info(f"  SectionKeys: {len(section_key_map)} truncated name(s)")
            for full, trunc in section_key_map.items():
                log.info(f"    {full!r} -> {trunc!r}")
        return section_key_map

    @staticmethod
    def _parse_library_data_header(pcblib: "AltiumPcbLib", lib_data: bytes) -> int:
        """
        Parse the Library/Data header and return the footprint count offset.
        """
        if len(lib_data) < 4:
            return 0

        header_len = struct.unpack("<I", lib_data[0:4])[0]
        if len(lib_data) < 4 + header_len:
            return 0

        for key, val in decode_pcb_record(lib_data[4 : 4 + header_len]).items():
            if not key.startswith("UNHANDLED"):
                pcblib.library_header[key] = val
        pcblib._parsed_display_unit = pcblib.library_header.get("DISPLAYUNIT")
        return 4 + header_len

    @staticmethod
    def _read_library_footprint_names(lib_data: bytes, offset: int) -> list[str]:
        """
        Read footprint names from the Library/Data stream.
        """
        if len(lib_data) < offset + 4:
            return []

        footprint_count = struct.unpack("<I", lib_data[offset : offset + 4])[0]
        log.info(f"  Found {footprint_count} footprint(s)")
        offset += 4
        footprint_names: list[str] = []

        for _ in range(footprint_count):
            if offset + 4 > len(lib_data):
                break
            subrecord_len = struct.unpack("<I", lib_data[offset : offset + 4])[0]
            offset += 4
            if offset + subrecord_len > len(lib_data):
                break

            subrecord_content = lib_data[offset : offset + subrecord_len]
            if subrecord_content:
                string_len = subrecord_content[0]
                if len(subrecord_content) >= 1 + string_len:
                    footprint_name = decode_pcb_ansi(
                        subrecord_content[1 : 1 + string_len]
                    )
                    footprint_names.append(footprint_name)
            offset += subrecord_len

        return footprint_names

    @classmethod
    def _load_library_data_and_footprint_names(
        cls,
        ole: AltiumOleFile,
        pcblib: "AltiumPcbLib",
    ) -> list[str]:
        """
        Load Library/Data and return the declared footprint names.
        """
        if not ole.exists("Library/Data"):
            # Altium reports the Library section and still loads every
            # footprint from its storage.
            log.warning(
                "PcbLib has no Library/Data stream; footprints load from storages"
            )
            return []

        lib_data = ole.openstream("Library/Data")
        pcblib.raw_library_data = lib_data
        offset = cls._parse_library_data_header(pcblib, lib_data)
        return cls._read_library_footprint_names(lib_data, offset)

    @staticmethod
    def _resolve_footprint_storage_name(
        ole: AltiumOleFile,
        footprint_name: str,
        section_key_map: dict[str, str],
    ) -> tuple[str, list[str], bool]:
        """
        Resolve the OLE storage name for a footprint.
        """
        # A SectionKeys entry names the storage first: an exactly
        # 31-character name can sit under a numbered key while another
        # footprint's truncated name holds its spelling.
        candidates = [
            *(
                [section_key_map[footprint_name]]
                if footprint_name in section_key_map
                else []
            ),
            footprint_name,
            _sanitize_ole_name(footprint_name),
        ]
        if len(footprint_name) >= _ALTIUM_STORAGE_NAME_LENGTH:
            candidates.append(
                _sanitize_ole_name(footprint_name[:_ALTIUM_STORAGE_NAME_LENGTH])
            )
        for candidate in candidates:
            stored = _stored_footprint_storage(ole, candidate)
            if stored is not None:
                return stored, [stored, _stored_child_name(ole, stored, "Data")], True
        ole_name = candidates[-1]
        return ole_name, [ole_name, "Data"], False

    @classmethod
    def _load_footprint_side_streams(
        cls,
        ole: AltiumOleFile,
        footprint: "AltiumPcbFootprint",
        ole_name: str,
    ) -> None:
        """
        Load auxiliary streams for a parsed footprint.

        Each side stream loads on its own: one that cannot be read or parsed is
        reported and the others still load, so every stream read is kept for
        save. Altium keeps a footprint whose side streams are damaged.
        """
        for step in (
            cls._load_footprint_header_and_masks,
            cls._load_footprint_parameters,
            cls._load_footprint_primitive_parameters,
            cls._load_footprint_widestrings,
            cls._load_footprint_primitive_guids,
            cls._load_footprint_extended_primitive_info,
            cls._load_footprint_corner_radius,
            cls._load_footprint_uniqueid_info,
            cls._load_footprint_via_structures,
        ):
            try:
                step(ole, footprint, ole_name)
            except Exception as error:  # one side stream never stops the others
                log.warning(
                    "Footprint %s: side stream not loaded (%s): %s",
                    footprint.name,
                    step.__name__.removeprefix("_load_footprint_"),
                    error,
                )
        footprint._ole_storage_name = ole_name
        footprint._source_storage_name = ole_name

    @classmethod
    def _load_footprint_header_and_masks(
        cls, ole: AltiumOleFile, footprint: "AltiumPcbFootprint", ole_name: str
    ) -> None:
        cls._load_optional_stream(ole, footprint, "raw_header", [ole_name, "Header"])
        footprint._had_header_stream = footprint.raw_header is not None
        for path in _footprint_mask_companion_paths(ole, ole_name):
            footprint._mask_companion_streams["/".join(path[1:])] = ole.openstream(path)
        footprint._mask_companion_primitives = tuple(footprint._record_order)

    @classmethod
    def _load_footprint_parameters(
        cls, ole: AltiumOleFile, footprint: "AltiumPcbFootprint", ole_name: str
    ) -> None:
        raw_parameters = cls._load_optional_stream(
            ole, footprint, "raw_parameters", [ole_name, "Parameters"]
        )
        if raw_parameters is None:
            return
        try:
            footprint.parameters.update(
                _parse_length_prefixed_properties(raw_parameters)
            )
        finally:
            # The stored stream is written back as read unless the parameters
            # change, also when it could not be parsed.
            footprint._parameter_signature = _footprint_parameter_signature(footprint)

    @classmethod
    def _load_footprint_primitive_parameters(
        cls, ole: AltiumOleFile, footprint: "AltiumPcbFootprint", ole_name: str
    ) -> None:
        raw_primitive_parameters = cls._load_optional_stream(
            ole,
            footprint,
            "raw_primitive_parameters",
            [ole_name, "PrimitiveParameters"],
        )
        if raw_primitive_parameters is None:
            return
        try:
            footprint.primitive_parameter_groups = (
                _parse_pcblib_primitive_parameter_groups(raw_primitive_parameters)
            )
            footprint.footprint_primitive_parameters = {}
            for group in footprint.primitive_parameter_groups:
                if _is_footprint_primitive_parameter_group(group):
                    footprint.footprint_primitive_parameters.update(group.parameters)
        finally:
            # The stored stream is written back as read unless the groups
            # change, also when it could not be parsed.
            footprint._primitive_parameter_signature = _primitive_parameter_signature(
                footprint
            )

    @classmethod
    def _load_footprint_widestrings(
        cls, ole: AltiumOleFile, footprint: "AltiumPcbFootprint", ole_name: str
    ) -> None:
        raw_widestrings = cls._load_optional_stream(
            ole, footprint, "raw_widestrings", [ole_name, "WideStrings"]
        )
        if raw_widestrings is not None:
            _resolve_pcblib_widestrings(footprint)

    @classmethod
    def _load_footprint_primitive_guids(
        cls, ole: AltiumOleFile, footprint: "AltiumPcbFootprint", ole_name: str
    ) -> None:
        cls._load_optional_stream(
            ole,
            footprint,
            "raw_primitive_guids_header",
            [ole_name, "PrimitiveGuids", "Header"],
        )
        cls._load_optional_stream(
            ole, footprint, "raw_primitive_guids", [ole_name, "PrimitiveGuids", "Data"]
        )

    @classmethod
    def _load_footprint_extended_primitive_info(
        cls, ole: AltiumOleFile, footprint: "AltiumPcbFootprint", ole_name: str
    ) -> None:
        cls._load_optional_stream(
            ole,
            footprint,
            "raw_extended_primitive_info_header",
            [ole_name, "ExtendedPrimitiveInformation", "Header"],
        )
        raw_extended = cls._load_optional_stream(
            ole,
            footprint,
            "raw_extended_primitive_info",
            [ole_name, "ExtendedPrimitiveInformation", "Data"],
        )
        if raw_extended is not None:
            footprint.extended_primitive_information = (
                parse_extended_primitive_information_stream(raw_extended)
            )

    @classmethod
    def _load_footprint_corner_radius(
        cls, ole: AltiumOleFile, footprint: "AltiumPcbFootprint", ole_name: str
    ) -> None:
        raw_corner_radius = cls._load_optional_stream(
            ole,
            footprint,
            "raw_corner_radius_chamfer",
            [ole_name, "CornerRadiusChamfer"],
        )
        if raw_corner_radius is not None:
            footprint.corner_radius_chamfer = (
                parse_corner_radius_chamfer_footprint_stream(raw_corner_radius)
            )
            attach_corner_radius_chamfer_to_pads(
                footprint.corner_radius_chamfer, footprint._record_order
            )

    @classmethod
    def _load_footprint_uniqueid_info(
        cls, ole: AltiumOleFile, footprint: "AltiumPcbFootprint", ole_name: str
    ) -> None:
        footprint._uniqueid_info_storage = _stored_child_name(
            ole, ole_name, _UNIQUEID_INFO_STORAGE
        )
        cls._load_optional_stream(
            ole,
            footprint,
            "raw_uniqueid_info",
            [ole_name, footprint._uniqueid_info_storage, "Data"],
        )
        cls._load_optional_stream(
            ole,
            footprint,
            "raw_uniqueid_info_header",
            [ole_name, footprint._uniqueid_info_storage, "Header"],
        )

    @classmethod
    def _load_footprint_via_structures(
        cls, ole: AltiumOleFile, footprint: "AltiumPcbFootprint", ole_name: str
    ) -> None:
        raw_via_structure_manager = cls._load_optional_stream(
            ole,
            footprint,
            "raw_via_structure_manager",
            [ole_name, "ViaStructureManager"],
        )
        raw_via_structures = cls._load_optional_stream(
            ole,
            footprint,
            "raw_via_structures",
            [ole_name, "ViaStructures"],
        )
        if raw_via_structure_manager is None or raw_via_structures is None:
            return
        try:
            _attach_footprint_via_structures(
                footprint, raw_via_structure_manager, raw_via_structures
            )
            footprint._via_structure_parse_failed = False
        except Exception as exc:
            footprint._via_structure_parse_failed = True
            log.debug(
                "Failed to parse PcbLib via-structure streams for %s: %s",
                footprint.name,
                exc,
            )

    @classmethod
    def _parse_footprints(
        cls,
        ole: AltiumOleFile,
        pcblib: "AltiumPcbLib",
        footprint_names: list[str],
        section_key_map: dict[str, str],
        debug: bool,
    ) -> None:
        """
        Parse all declared footprints from the library.
        """
        if debug:
            log.info("")
            log.info("  Available OLE streams:")
            for entry in ole.listdir():
                stream_path = "/".join(entry)
                log.info(f"    {stream_path}")
            log.info("")

        for footprint_name, ole_name in cls._footprint_storages(
            ole, footprint_names, section_key_map
        ):
            log.info(f"  Parsing footprint: {footprint_name}")
            footprint = cls._parse_one_footprint(ole, footprint_name, ole_name, debug)
            if footprint is not None:
                pcblib.footprints.append(footprint)

    @classmethod
    def _footprint_storages(
        cls,
        ole: AltiumOleFile,
        footprint_names: list[str],
        section_key_map: dict[str, str],
    ) -> list[tuple[str, str]]:
        """
        Each footprint to load, as (name, storage), catalog entries first.

        Altium loads a footprint from every top-level storage that holds a Data
        stream, whatever the catalog says: a storage the catalog does not name,
        or whose catalog record is damaged, loads under the name in its Data
        stream, and a library without Library/Data still loads every footprint.
        """
        storages: list[tuple[str, str]] = []
        claimed: set[str] = set()
        for footprint_name in footprint_names:
            ole_name, _entry, found = cls._resolve_footprint_storage_name(
                ole, footprint_name, section_key_map
            )
            if found and ole_name.casefold() not in claimed:
                claimed.add(ole_name.casefold())
                storages.append((footprint_name, ole_name))
        for entry in ole.listdir(streams=True, storages=False):
            if len(entry) != 2 or entry[1].casefold() != "data":
                continue
            storage = entry[0]
            folded = storage.casefold()
            if folded in claimed or folded in _PCBLIB_RESERVED_STORAGE_NAMES:
                continue
            claimed.add(folded)
            storages.append((_footprint_data_name(ole, storage), storage))
        return storages

    @classmethod
    def _parse_one_footprint(
        cls, ole: AltiumOleFile, footprint_name: str, ole_name: str, debug: bool
    ) -> "AltiumPcbFootprint | None":
        try:
            fp_data = ole.openstream(
                [ole_name, _stored_child_name(ole, ole_name, "Data")]
            )
            footprint = AltiumPcbFootprint.from_data_stream(
                footprint_name, fp_data, debug
            )
        except Exception as e:  # a failure inside the footprint's own records
            log.error(f"    Failed to parse footprint {footprint_name}: {e}")
            return None
        footprint._ole_storage_name = ole_name
        footprint._source_storage_name = ole_name
        # A side stream never drops the footprint, and one that fails never
        # stops the others; each is reported.
        cls._load_footprint_side_streams(ole, footprint, ole_name)
        log.info(
            f"    Parsed: {len(footprint.pads)} pads, "
            f"{len(footprint.tracks)} tracks, "
            f"{len(footprint.arcs)} arcs, "
            f"{len(footprint.fills)} fills, "
            f"{len(footprint.texts)} texts, "
            f"{len(footprint.vias)} vias, "
            f"{len(footprint.regions)} regions, "
            f"{len(footprint.component_bodies)} bodies"
        )
        return footprint

    @staticmethod
    def _load_3d_models(ole: AltiumOleFile, pcblib: "AltiumPcbLib") -> None:
        """
        Load embedded STEP model payloads from the library.
        """
        if ole.exists("Library/Models/Data"):
            ole.openstream("Library/Models/Data")

        for model_num in _library_model_numbers(ole):
            step_data = ole.openstream(f"Library/Models/{model_num}")
            pcblib.models_3d[f"model_{model_num}"] = step_data

        if pcblib.models_3d:
            log.info(f"  Found {len(pcblib.models_3d)} 3D model(s)")

    @classmethod
    def from_file(cls, filepath: Path, debug: bool = False) -> "AltiumPcbLib":
        """
        Parse a complete PcbLib file.

        Args:
            filepath: Path to a `.PcbLib` file.
            debug: Enable parser debug logging.

        Returns:
            Parsed `AltiumPcbLib` instance.
        """
        filepath = Path(filepath)
        if not filepath.exists():
            raise FileNotFoundError(f"PcbLib file not found: {filepath}")
        if not filepath.is_file():
            raise IsADirectoryError(filepath)
        return cls(filepath, debug=debug)

    @classmethod
    def from_bytes(
        cls,
        data: bytes,
        filename: Path | str = "embedded.PcbLib",
        debug: bool = False,
    ) -> "AltiumPcbLib":
        """
        Parse a complete PcbLib from OLE bytes.

        Args:
            data: Full `.PcbLib` OLE container bytes.
            filename: Display/source filename metadata for the parsed library.
            debug: Enable parser debug logging.

        Returns:
            Parsed `AltiumPcbLib` instance.
        """
        pcblib = cls()
        pcblib.filepath = Path(filename)
        if not data:
            # Altium opens a 0-byte PcbLib as a new blank library.
            return pcblib
        # No Altium evidence caps a library's size or entry count, so the
        # reader applies none.
        ole = _open_library_container(bytes(data), pcblib)
        if ole is None:
            return pcblib
        with ole:
            cls._load_open_library(ole, pcblib, debug)

        log.info(f"Parsed byte-backed PcbLib: {len(pcblib.footprints)} footprint(s)")
        return pcblib

    @classmethod
    def _load_open_library(
        cls, ole: AltiumOleFile, pcblib: "AltiumPcbLib", debug: bool
    ) -> None:
        """Load an opened library's streams, footprints, and models."""
        cls._load_raw_library_streams(ole, pcblib)
        if pcblib.raw_file_header is not None and file_header_cut_inside_field(
            pcblib.raw_file_header
        ):
            # Altium opens such a library with no footprints; every stream
            # is still kept for an unchanged save.
            log.warning("PcbLib FileHeader is cut short; no footprint is loaded")
        else:
            section_key_map = cls._load_section_key_map(ole, pcblib, debug)
            footprint_names = cls._load_library_data_and_footprint_names(ole, pcblib)
            cls._parse_footprints(ole, pcblib, footprint_names, section_key_map, debug)
            cls._load_3d_models(ole, pcblib)
        pcblib._sync_footprint_svg_layer_cache()
        pcblib._source_footprint_keys = tuple(
            footprint._source_storage_name for footprint in pcblib.footprints
        )
        pcblib._snapshot_source_container(ole)

    def _parse_existing_file(self, debug: bool) -> None:
        filepath = self.filepath
        if filepath is None:
            raise ValueError("PcbLib source path is required")

        log.info(f"Parsing PcbLib file: {filepath.name}")
        cls = type(self)
        ole = _open_library_container(filepath.read_bytes(), self)
        if ole is None:
            return
        with ole:
            cls._load_open_library(ole, self, debug)

        log.info(f"Parsed successfully: {len(self.footprints)} footprint(s)")

    def _snapshot_source_container(self, ole: AltiumOleFile) -> None:
        source_keys = {name.casefold() for name in self._source_footprint_keys}
        stream_paths = ole.listdir(streams=True, storages=False)
        storage_paths = ole.listdir(streams=False, storages=True)
        self._source_streams = {
            joined: ole.openstream(path)
            for path in stream_paths
            if not self._is_managed_source_path(
                joined := "/".join(path),
                source_keys,
                storage=False,
            )
        }
        self._source_storages = tuple(
            joined
            for path in storage_paths
            if not self._is_managed_source_path(
                joined := "/".join(path),
                source_keys,
                storage=True,
            )
        )

    def filename(self) -> str:
        """
        Return the source filename portion for this library.
        """
        return self.filepath.name if self.filepath is not None else ""

    def footprint_count(self) -> int:
        """
        Return the number of parsed or authored footprints in this library.
        """
        return len(self.footprints)

    def footprint_names(self) -> list[str]:
        """
        Return parsed or authored footprint names in library order.
        """
        return [footprint.name for footprint in self.footprints]

    def find_footprint(self, name: str) -> AltiumPcbFootprint | None:
        """
        Return the first footprint with `name`, or `None` if absent.
        """
        for footprint in self.footprints:
            if footprint.name == name:
                return footprint
        return None

    @staticmethod
    def get_footprint_names(filepath: Path) -> list[str]:
        """
        Get footprint names without full parse (fast storage scan).

        This is a lightweight method that only scans OLE storage directories
        to get footprint names, avoiding the overhead of parsing all footprint data.
        Useful for indexing large library collections.

        Args:
            filepath: Path to a `.PcbLib` file.

        Returns:
            Footprint names declared by the library storage.
        """
        ole = AltiumOleFile(str(filepath))
        try:
            names = [
                d[0]
                for d in ole.listdir(streams=False, storages=True)
                if d[0] not in ("FileHeader", "FileVersionInfo", "Library")
            ]
            # Dedupe preserving order
            return list(dict.fromkeys(names))
        finally:
            ole.close()

    def _write_pcblib(self, output_path: Path, debug: bool = False) -> None:
        """
        Write PcbLib file.

        Args:
            output_path: Path to output .PcbLib file
            debug: Enable debug output
        """
        writer = self._stage_pcblib_writer()
        writer.write(output_path)
        if output_path.stat().st_size > self._read_limits.max_container_bytes:
            raise ValueError("PcbLib output exceeds the configured byte limit")
        self._source_footprint_keys = tuple(
            footprint._ole_storage_name for footprint in self.footprints
        )
        source_keys = {name.casefold() for name in self._source_footprint_keys}
        self._source_streams = {
            path: payload
            for path, payload in writer._streams.items()
            if not self._is_managed_source_path(path, source_keys, storage=False)
        }
        self._source_storages = tuple(
            sorted(
                storage
                for storage in writer._storages
                if not self._is_managed_source_path(
                    storage,
                    source_keys,
                    storage=True,
                )
            )
        )
        for footprint in self.footprints:
            footprint._source_storage_name = footprint._ole_storage_name
        self.filepath = Path(output_path)

        if debug:
            log.info(f"Wrote PcbLib to {output_path}")

    def _stage_pcblib_writer(
        self,
        *,
        preflight_container: bool = False,
    ) -> AltiumOleWriter:
        writer = AltiumOleWriter()
        self._copy_source_container(writer)
        self._write_file_level_streams(writer)
        self._write_footprint_streams(writer)
        self._write_file_trailer_streams(writer)
        self._validate_staged_pcblib(writer)
        if (
            preflight_container
            and len(writer._to_bytes()) > self._read_limits.max_container_bytes
        ):
            raise ValueError("PcbLib output exceeds the configured byte limit")
        return writer

    def _copy_source_container(self, writer: AltiumOleWriter) -> None:
        source_keys = {name.casefold() for name in self._source_footprint_keys}
        storage_rebases = {
            footprint._source_storage_name.casefold(): footprint._ole_storage_name
            for footprint in self.footprints
            if footprint._source_storage_name.casefold() in source_keys
        }
        live_source_keys = set(storage_rebases)
        for storage in self._source_storages:
            if self._is_managed_source_path(storage, source_keys, storage=True):
                continue
            if self._pcblib_source_path_removed(
                storage,
                source_keys,
                live_source_keys,
            ):
                continue
            writer.addEntry(
                self._rebase_pcblib_source_path(storage, storage_rebases),
                storage=True,
            )
        for path, payload in self._source_streams.items():
            if self._is_managed_source_path(path, source_keys, storage=False):
                continue
            if self._pcblib_source_path_removed(path, source_keys, live_source_keys):
                continue
            writer.add_stream(
                self._rebase_pcblib_source_path(path, storage_rebases),
                payload,
            )

    def _is_managed_source_path(
        self,
        path: str,
        source_keys: set[str],
        *,
        storage: bool,
    ) -> bool:
        folded = path.casefold()
        if storage:
            managed_storages = {
                "fileheader",
                "sectionkeys",
                "library",
                "library/header",
                "library/data",
                "library/embeddedfonts",
                "library/models",
                "library/models/header",
                "library/models/data",
                "library/modelsnoembed",
                "library/modelsnoembed/header",
                "library/modelsnoembed/data",
                "library/textures",
                "library/textures/header",
                "library/textures/data",
                "library/componentparamstoc",
                "library/componentparamstoc/header",
                "library/componentparamstoc/data",
                "library/padvialibrary",
                "library/padvialibrary/header",
                "library/padvialibrary/data",
                "library/layerkindmapping",
                "library/layerkindmapping/header",
                "library/layerkindmapping/data",
                "fileversioninfo",
                "fileversioninfo/header",
                "fileversioninfo/data",
            }
            top, separator, relative = folded.partition("/")
            if top in source_keys and separator:
                managed_storages.update(
                    f"{top}/{name}"
                    for name in (
                        "data",
                        "header",
                        "parameters",
                        "primitiveparameters",
                        "widestrings",
                        "primitiveguids",
                        "primitiveguids/header",
                        "primitiveguids/data",
                        "extendedprimitiveinformation",
                        "extendedprimitiveinformation/header",
                        "extendedprimitiveinformation/data",
                        "uniqueidprimitiveinformation",
                        "uniqueidprimitiveinformation/header",
                        "uniqueidprimitiveinformation/data",
                        "cornerradiuschamfer",
                        "viastructuremanager",
                        "viastructures",
                    )
                )
            return folded in managed_storages

        managed_streams = {
            "fileheader",
            "library/header",
            "library/data",
            "library/embeddedfonts",
            "library/models/header",
            "library/models/data",
            "library/modelsnoembed/header",
            "library/modelsnoembed/data",
            "library/textures/header",
            "library/textures/data",
            "library/componentparamstoc/header",
            "library/componentparamstoc/data",
            "library/padvialibrary/header",
            "library/padvialibrary/data",
            "library/layerkindmapping/header",
            "library/layerkindmapping/data",
            "sectionkeys",
            "fileversioninfo/header",
            "fileversioninfo/data",
        }
        if (
            folded.startswith("library/models/")
            and folded[len("library/models/") :].isdigit()
        ):
            return True
        top, separator, relative = folded.partition("/")
        if top in source_keys and separator:
            managed_relative = {
                "data",
                "header",
                "parameters",
                "primitiveparameters",
                "widestrings",
                "primitiveguids/header",
                "primitiveguids/data",
                "extendedprimitiveinformation/header",
                "extendedprimitiveinformation/data",
                "uniqueidprimitiveinformation/header",
                "uniqueidprimitiveinformation/data",
                "cornerradiuschamfer",
                "viastructuremanager",
                "viastructures",
                "sharedunion",
                "custommaskshapes",
            }
            return relative in managed_relative
        return folded in managed_streams

    @staticmethod
    def _pcblib_source_path_removed(
        path: str,
        source_keys: set[str],
        live_source_keys: set[str],
    ) -> bool:
        top = path.split("/", 1)[0].casefold()
        return top in source_keys and top not in live_source_keys

    @staticmethod
    def _rebase_pcblib_source_path(
        path: str,
        storage_rebases: Mapping[str, str],
    ) -> str:
        top, separator, relative = path.partition("/")
        rebased_top = storage_rebases.get(top.casefold())
        if rebased_top is None:
            return path
        return f"{rebased_top}{separator}{relative}" if separator else rebased_top

    def _validate_staged_pcblib(self, writer: AltiumOleWriter) -> None:
        if len(writer._streams) > self._read_limits.max_streams:
            raise ValueError("PcbLib stream count exceeds the configured limit")
        if (
            len(writer._streams) + len(writer._storages)
            > self._read_limits.max_directory_entries
        ):
            raise ValueError(
                "PcbLib directory entry count exceeds the configured limit"
            )
        aggregate_bytes = 0
        entries_by_fold: dict[str, str] = {}
        for path, payload in writer._streams.items():
            folded = path.casefold()
            if folded in entries_by_fold:
                raise ValueError("PcbLib output paths collide case-insensitively")
            entries_by_fold[folded] = "stream"
            if len(path.split("/")) > self._read_limits.max_directory_depth:
                raise ValueError("PcbLib directory depth exceeds the configured limit")
            if len(payload) > self._read_limits.max_stream_bytes:
                raise ValueError("PcbLib stream exceeds the configured byte limit")
            aggregate_bytes += len(payload)
        for path in writer._storages:
            folded = path.casefold()
            if folded in entries_by_fold:
                raise ValueError("PcbLib output stream and storage paths collide")
            entries_by_fold[folded] = "storage"
        if aggregate_bytes > self._read_limits.max_container_bytes:
            raise ValueError("PcbLib aggregate streams exceed the configured limit")

    def _write_file_level_streams(self, writer: AltiumOleWriter) -> None:
        self._add_optional_stream(writer, "FileHeader", self.raw_file_header)
        self._add_optional_stream(writer, "Library/Header", self.raw_library_header)
        self._add_optional_stream(writer, "Library/Data", self.raw_library_data)
        self._add_optional_stream(
            writer, "Library/EmbeddedFonts", self.raw_embedded_fonts
        )
        self._add_optional_stream(
            writer, "Library/Models/Header", self.raw_models_header
        )
        self._add_optional_stream(writer, "Library/Models/Data", self.raw_models_data)

        for model_num, model_data in self.raw_models.items():
            writer.add_stream(f"Library/Models/{model_num}", model_data)

        self._add_optional_stream(
            writer,
            "Library/ModelsNoEmbed/Header",
            self.raw_models_noembed_header,
        )
        self._add_optional_stream(
            writer,
            "Library/ModelsNoEmbed/Data",
            self.raw_models_noembed_data,
        )
        self._add_optional_stream(
            writer, "Library/Textures/Header", self.raw_textures_header
        )
        self._add_optional_stream(
            writer, "Library/Textures/Data", self.raw_textures_data
        )
        self._add_optional_stream(
            writer,
            "Library/ComponentParamsTOC/Header",
            self.raw_component_params_toc_header,
        )
        self._add_optional_stream(
            writer,
            "Library/ComponentParamsTOC/Data",
            self.raw_component_params_toc_data,
        )
        self._add_optional_stream(
            writer,
            "Library/PadViaLibrary/Header",
            self.raw_pad_via_library_header,
        )
        self._add_optional_stream(
            writer,
            "Library/PadViaLibrary/Data",
            self.raw_pad_via_library_data,
        )

        if self.raw_layer_kind_mapping is not None:
            writer.add_stream(
                "Library/LayerKindMapping/Header",
                self.raw_layer_kind_mapping_header
                if self.raw_layer_kind_mapping_header is not None
                else b"\x00\x00\x00\x00",
            )
            writer.add_stream(
                "Library/LayerKindMapping/Data", self.raw_layer_kind_mapping
            )

    def _write_footprint_streams(self, writer: AltiumOleWriter) -> None:
        for footprint in self.footprints:
            storage_name = getattr(footprint, "_ole_storage_name", footprint.name)
            primitive_count = len(footprint._record_order)
            self._write_single_footprint_streams(
                writer,
                footprint,
                storage_name=storage_name,
                primitive_count=primitive_count,
            )

    def _write_single_footprint_streams(
        self,
        writer: AltiumOleWriter,
        footprint: AltiumPcbFootprint,
        *,
        storage_name: str,
        primitive_count: int,
    ) -> None:
        _sync_footprint_parameter_stream(footprint)
        _sync_footprint_primitive_parameter_stream(footprint)
        _sync_footprint_via_structure_streams(footprint)
        _sync_footprint_widestrings(footprint)

        if footprint._record_order:
            writer.add_stream(f"{storage_name}/Data", footprint.serialize_data_stream())
        elif footprint.raw_data is not None:
            writer.add_stream(f"{storage_name}/Data", footprint.raw_data)

        if footprint.raw_header is not None:
            writer.add_stream(f"{storage_name}/Header", footprint.raw_header)
        elif getattr(footprint, "_had_header_stream", True):
            writer.add_stream(
                f"{storage_name}/Header", struct.pack("<I", primitive_count)
            )

        self._add_optional_stream(
            writer, f"{storage_name}/Parameters", footprint.raw_parameters
        )
        self._add_optional_stream(
            writer,
            f"{storage_name}/PrimitiveParameters",
            footprint.raw_primitive_parameters,
        )
        self._add_optional_stream(
            writer, f"{storage_name}/WideStrings", footprint.raw_widestrings
        )

        self._write_counted_footprint_stream(
            writer,
            storage_name=storage_name,
            subdir="PrimitiveGuids",
            data=footprint.raw_primitive_guids,
            header=footprint.raw_primitive_guids_header,
            default_count=primitive_count + 1,
        )
        self._write_counted_footprint_stream(
            writer,
            storage_name=storage_name,
            subdir="ExtendedPrimitiveInformation",
            data=footprint.raw_extended_primitive_info,
            header=footprint.raw_extended_primitive_info_header,
            default_count=(
                _count_length_prefixed_records(footprint.raw_extended_primitive_info)
                if footprint.raw_extended_primitive_info is not None
                else None
            ),
        )
        self._write_counted_footprint_stream(
            writer,
            storage_name=storage_name,
            subdir=footprint._uniqueid_info_storage,
            data=footprint.raw_uniqueid_info,
            header=footprint.raw_uniqueid_info_header,
            default_count=(
                _count_length_prefixed_records(footprint.raw_uniqueid_info)
                if footprint.raw_uniqueid_info is not None
                else None
            ),
        )
        corner_records = corner_radius_chamfer_records_for_pads(
            footprint.corner_radius_chamfer, footprint._record_order
        )
        footprint.corner_radius_chamfer = corner_records
        if corner_records:
            writer.add_stream(
                f"{storage_name}/CornerRadiusChamfer",
                serialize_corner_radius_chamfer_footprint_stream(corner_records),
            )

        self._add_optional_stream(
            writer,
            f"{storage_name}/ViaStructureManager",
            footprint.raw_via_structure_manager,
        )
        self._add_optional_stream(
            writer, f"{storage_name}/ViaStructures", footprint.raw_via_structures
        )
        companions = rebase_library_companions(
            footprint._mask_companion_streams,
            footprint._mask_companion_primitives,
            footprint._record_order,
        )
        for path, payload in companions.items():
            writer.add_stream(f"{storage_name}/{path}", payload)

    def _write_counted_footprint_stream(
        self,
        writer: AltiumOleWriter,
        *,
        storage_name: str,
        subdir: str,
        data: bytes | None,
        header: bytes | None,
        default_count: int | None,
    ) -> None:
        if data is None:
            return
        if header is not None:
            header_data = header
        else:
            assert default_count is not None
            header_data = struct.pack("<I", default_count)
        writer.add_stream(f"{storage_name}/{subdir}/Header", header_data)
        writer.add_stream(f"{storage_name}/{subdir}/Data", data)

    def _write_file_trailer_streams(self, writer: AltiumOleWriter) -> None:
        self._add_optional_stream(writer, "SectionKeys", self.raw_section_keys)

        if self.raw_file_version_info is not None:
            writer.add_stream(
                "FileVersionInfo/Header",
                self.raw_file_version_info_header
                if self.raw_file_version_info_header is not None
                else b"\x00\x00\x00\x00",
            )
            writer.add_stream("FileVersionInfo/Data", self.raw_file_version_info)

    @staticmethod
    def _add_optional_stream(
        writer: AltiumOleWriter,
        path: str,
        data: bytes | None,
    ) -> None:
        if data is not None:
            writer.add_stream(path, data)

    def save(self, filepath: Path | str, debug: bool = False) -> None:
        """
        Save to binary PcbLib format.

        This is the canonical public write path for PcbLib files.

        Args:
            filepath: Destination `.PcbLib` path.
            debug: Enable serialization debug logging.
        """
        builder = self._authoring_builder
        if builder is None and self.raw_library_data is None and not self.footprints:
            # A blank library (new, or opened from a 0-byte file) has no
            # streams of its own to write.
            builder = self._ensure_authoring_builder()
        if builder is not None:
            unit_override = self._resolved_display_unit_override()
            if unit_override is not None:
                self._apply_display_unit_to_builder(builder, unit_override)
            if builder.footprint_count == 0:
                # Altium keeps at least one footprint in a library: saving a
                # 0-byte PcbLib writes one empty footprint named PCBComponent_1.
                builder.add_footprint(_ALTIUM_NEW_LIBRARY_FOOTPRINT_NAME)
            authored = builder.build()
            self._keep_source_side_streams(authored)
            self._apply_authored_source_storage_plan(authored)
            self._sync_from_authored_library(authored)
            self._parsed_display_unit = self.library_header.get("DISPLAYUNIT")
        else:
            unit_override = self._resolved_display_unit_override()
            if unit_override is not None:
                self._apply_display_unit_to_raw_library_data(unit_override)
        self._write_pcblib(output_path=Path(filepath), debug=debug)

    def _keep_source_side_streams(self, authored: "AltiumPcbLib") -> None:
        """
        Keep the library-level streams the builder does not author.

        The builder writes empty embedded fonts, textures, and ModelsNoEmbed
        streams and default PadViaLibrary and FileVersionInfo streams; an
        edited library keeps the ones it was read with, so its first edit and
        save does not drop them.
        """
        for attribute in _BUILDER_UNAUTHORED_LIBRARY_STREAMS:
            if (
                attribute == "raw_embedded_fonts"
                and self._authoring_builder is not None
                and self._authoring_builder._embedded_fonts_raw is not None
            ):
                continue
            source = getattr(self, attribute)
            if source is not None:
                setattr(authored, attribute, source)

    def save_subset(
        self,
        filepath: Path | str,
        footprint_names: Iterable[str],
        debug: bool = False,
    ) -> None:
        """
        Save a PcbLib containing only the named footprints.

        Args:
            filepath: Destination `.PcbLib` path.
            footprint_names: Footprint names to include, in output order.
            debug: Enable serialization debug logging.

        Raises:
            ValueError: If no names are provided or any requested footprint is
                not present in this library.
        """
        names = list(footprint_names)
        if not names:
            raise ValueError("save_subset() requires at least one footprint name")

        footprints_by_name = {
            footprint.name: footprint for footprint in self.footprints
        }
        missing = [name for name in names if name not in footprints_by_name]
        if missing:
            raise ValueError(f"save_subset() unknown footprint: {missing[0]!r}")

        from .altium_pcblib_builder import PcbLibBuilder

        builder = PcbLibBuilder(profile=self._profile_for_authoring_builder())
        builder.layer_kind_mapping_data = self._layer_kind_mapping_data
        model_entries = self._live_model_entries(self)
        seen_model_signatures: set[tuple] = set()

        for name in names:
            footprint = footprints_by_name[name]
            copy_footprint_with_models_into_builder(
                builder,
                footprint,
                model_entries,
                seen_model_signatures=seen_model_signatures,
                height=footprint.parameters.get("HEIGHT", "0mil"),
                description=footprint.parameters.get("DESCRIPTION", ""),
                item_guid=footprint.parameters.get("ITEMGUID", ""),
                revision_guid=footprint.parameters.get("REVISIONGUID", ""),
            )

        builder.build().save(filepath, debug=debug)

    @staticmethod
    def combine_provenance_path(filepath: Path) -> Path:
        """
        Default JSON sidecar path for a joined/combine provenance manifest.

        Args:
            filepath: Output `.PcbLib` path.

        Returns:
            Matching `.provenance.json` path.
        """
        return Path(filepath).with_suffix(".provenance.json")

    def write_combine_provenance(self, filepath: Path | None = None) -> Path:
        """
        Write a JSON sidecar describing how this library was produced by combine().

        Args:
            filepath: Optional destination JSON path. When omitted, the sidecar
                is written next to this library's current filepath.

        Returns:
            Path to the written provenance JSON file.

        Raises:
            ValueError: If this library was not produced by `combine(...)`, or
                if no output path can be inferred.
        """
        if self.combine_provenance is None:
            raise ValueError("No combine provenance is attached to this PcbLib")
        if filepath is None:
            if self.filepath is None:
                raise ValueError(
                    "filepath is required when the PcbLib has not been saved yet"
                )
            filepath = self.combine_provenance_path(self.filepath)
        path = Path(filepath)
        path.write_text(
            json.dumps(self.combine_provenance, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        return path

    @classmethod
    def combine(
        cls,
        inputs: Path | str | Iterable[Path | str],
        *,
        base: "Literal['first', 'default'] | AltiumPcbLib | Path | str" = "first",
        verbose: bool = False,
    ) -> "AltiumPcbLib":
        """
        Combine one or more PcbLib files into a single builder-authored library.

        `inputs` may be:
        - a directory containing `*.PcbLib`
        - a single `.PcbLib` file
        - any iterable of file paths

        The combine path reuses the clean `PcbLibBuilder` flow rather than
        concatenating raw OLE streams. Each input footprint is copied into the
        output library, and embedded model payloads are deduplicated only when
        the full semantic model metadata and payload bytes match.

        By default (`base="first"`), the output library preserves the first
        input library's `Library/Data` layer configuration, mechanical layer
        names/pairs, `LayerKindMapping/Data`, `PadViaLibrary`, `FileHeader`,
        and valid embedded fonts (merging valid fonts and enabling Mechanical
        17+ layers used by subsequent inputs). Pass `base="default"` to start
        from a clean default library profile, or pass an `AltiumPcbLib` or path
        to use an explicit template library.

        Name collisions are handled by keeping the first footprint name and
        suffixing later conflicts as `_2`, `_3`, ... in input order. The
        returned library carries a provenance manifest that can be written as a
        sidecar JSON file with `write_combine_provenance()`.

        Args:
            inputs: Directory, single `.PcbLib` path, or iterable of `.PcbLib`
                paths to combine.
            base: Library profile source (`"first"`, `"default"`, an
                `AltiumPcbLib` instance, or a template `.PcbLib` path).
            verbose: Enable progress logging.

        Returns:
            Combined `AltiumPcbLib` with provenance metadata attached.

        Raises:
            ValueError: If no input libraries are found.
        """
        from .altium_pcblib_builder import PcbLibBuilder, PcbLibBuildProfile

        if isinstance(inputs, (str, Path)):
            input_path = Path(inputs)
            if input_path.is_dir():
                paths = sorted(input_path.glob("*.PcbLib"))
            else:
                paths = [input_path]
        else:
            paths = [Path(path) for path in inputs]

        paths = [path.resolve() for path in paths]
        if not paths:
            raise ValueError("No PcbLib inputs provided for combine()")

        sources = [cls.from_file(path) for path in paths]
        if base == "first":
            profile = PcbLibBuildProfile.from_library(sources[0])
        elif base == "default":
            profile = PcbLibBuildProfile.default()
        elif isinstance(base, AltiumPcbLib):
            profile = PcbLibBuildProfile.from_library(base)
        elif isinstance(base, (str, Path)):
            profile = PcbLibBuildProfile.from_pcblib(Path(base))
        else:
            raise ValueError(
                f"Unsupported combine() base {base!r}; expected 'first', "
                "'default', an AltiumPcbLib, or a path"
            )

        builder = PcbLibBuilder(profile=profile)
        seen_model_signatures: set[tuple] = set()
        used_output_names: set[str] = set()
        collision_counters: dict[str, int] = {}
        provenance_footprints: list[dict[str, str]] = []
        provenance_renamed_conflicts: list[dict[str, str]] = []
        provenance: dict[str, object] = {
            "kind": "pcblib_combine",
            "join_policy": "suffix",
            "created_utc": datetime.now(timezone.utc)
            .replace(microsecond=0)
            .isoformat(),
            "inputs": [str(path) for path in paths],
            "footprints": provenance_footprints,
            "renamed_conflicts": provenance_renamed_conflicts,
        }

        remapped_ids: dict[tuple[str, bytes], str] = {}
        for path, source in zip(paths, sources, strict=True):
            source_model_entries = cls._live_model_entries(source)
            builder.merge_embedded_fonts(cls._live_embedded_fonts_raw(source))
            if verbose:
                log.info(
                    "Combining %s (%d footprint(s))", path.name, len(source.footprints)
                )

            for footprint in source.footprints:
                footprint_copy = copy.deepcopy(footprint)
                original_name = footprint_copy.name
                output_name = _unique_combined_footprint_name(
                    original_name,
                    used_output_names,
                    collision_counters,
                )
                renamed = output_name != original_name
                if renamed:
                    log.warning(
                        "combine(): renamed conflicting footprint %r from %s to %r",
                        original_name,
                        path.name,
                        output_name,
                    )
                    footprint_copy.name = output_name
                    footprint_copy._ole_storage_name = output_name
                used_output_names.add(output_name)

                added_fp = copy_footprint_with_models_into_builder(
                    builder,
                    footprint_copy,
                    source_model_entries,
                    seen_model_signatures=seen_model_signatures,
                    remapped_ids=remapped_ids,
                    height=footprint_copy.parameters.get("HEIGHT", "0mil"),
                    description=footprint_copy.parameters.get("DESCRIPTION", ""),
                    item_guid=footprint_copy.parameters.get("ITEMGUID", ""),
                    revision_guid=footprint_copy.parameters.get("REVISIONGUID", ""),
                    copy_footprint=False,
                )
                builder.ensure_footprint_extended_mechanical_layers(
                    added_fp, source_library=source
                )

                entry = {
                    "output_name": output_name,
                    "original_name": original_name,
                    "source_library": path.name,
                    "source_path": str(path),
                }
                if renamed:
                    entry["collision_group"] = original_name
                    provenance_renamed_conflicts.append(entry.copy())
                provenance_footprints.append(entry)

        combined = builder.build()
        combined.combine_provenance = provenance
        return combined

    def _get_library_data_header(self) -> bytes:
        """
        Extract the board config header from this library's Library/Data stream.

                The Library/Data stream is: [uint32 header_len][header_bytes][uint32 fp_count][fp names...]
                Returns the header_bytes portion (layer stack, grid, display config).
        """
        if not self.raw_library_data or len(self.raw_library_data) < 4:
            return b""
        header_len = struct.unpack("<I", self.raw_library_data[0:4])[0]
        if header_len == 0 or 4 + header_len > len(self.raw_library_data):
            return b""
        return self.raw_library_data[4 : 4 + header_len]

    def split(self, output_dir: Path, verbose: bool = False) -> dict[str, Path]:
        """
        Split this multi-footprint PcbLib into individual files.

        Each footprint becomes its own `.PcbLib` file in `output_dir`.
        File names are sanitized for filesystem safety.

        Args:
            output_dir: Directory to write individual `.PcbLib` files.
            verbose: Enable progress logging.

        Returns:
            Dict mapping source footprint names to output file paths.
        """
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)

        if verbose:
            log.info(f"Splitting PcbLib with {len(self.footprints)} footprints")

        results = {}
        used_output_names: set[str] = set()
        profile = self._profile_for_authoring_builder()
        model_entries = self._live_model_entries(self)
        for fp in self.footprints:
            safe_name = _sanitize_ole_name(fp.name)
            unique_name = _unique_output_stem(safe_name, used_output_names)
            out_path = output_dir / f"{unique_name}.PcbLib"
            from .altium_pcblib_builder import PcbLibBuilder

            builder = PcbLibBuilder(profile=profile)
            copy_footprint_with_models_into_builder(
                builder,
                fp,
                model_entries,
                height=fp.parameters.get("HEIGHT", "0mil"),
                description=fp.parameters.get("DESCRIPTION", ""),
                item_guid=fp.parameters.get("ITEMGUID", ""),
                revision_guid=fp.parameters.get("REVISIONGUID", ""),
                seen_model_signatures=set(),
            )
            builder.build().save(out_path)
            results[fp.name] = out_path

            if verbose:
                total = len(fp._record_order) if fp._record_order else 0
                log.info(f"  Wrote {out_path.name} ({total} primitives)")

        if verbose:
            log.info(f"Split {len(results)} footprints into {output_dir}")

        return results

    def __repr__(self) -> str:
        return f"<AltiumPcbLib '{self.filepath.name if self.filepath else 'Unknown'}': {len(self.footprints)} footprints>"
