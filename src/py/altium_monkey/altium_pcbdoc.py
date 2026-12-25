"""
Parse and round-trip Altium PcbDoc board documents.
"""

import copy
import itertools
import logging
import math
import struct
import uuid
import zlib
from dataclasses import dataclass, replace
from types import MappingProxyType
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    Collection,
    Literal,
    Mapping,
    Protocol,
    Required,
    Sequence,
    TypedDict,
    Unpack,
    cast,
)

from ._pcb_component_body_pairs import (
    PcbComponentBodyCompanionError as PcbComponentBodyCompanionError,
)
from ._pcb_component_body_pairs import (
    _BodyCompanionSource,
)
from ._pcb_footprint_companions import (
    extract_companions,
    index_document_companions,
)
from .altium_api_markers import public_api
from .altium_board import AltiumBoard, AltiumBoardOutline
from .altium_file_version_info import FileVersionInfo, decode_file_version_info
from .altium_embedded_assets import (
    EmbeddedAssetInventory,
    EmbeddedAssetReference,
    EmbeddedPcbFontSummary,
    EmbeddedPcbModelSummary,
    embedded_font_payload,
    embedded_font_summary,
    embedded_model_payload,
    embedded_model_summary,
    live_embedded_model_entries_from_builder,
)
from .altium_embedded_files import (
    EmbeddedFont,
    EmbeddedFontsEnd,
    EmbeddedModel,
    embedded_fonts_end,
    parse_embedded_fonts_section,
    sanitize_embedded_asset_name,
)
from .altium_extractable_assets import (
    AltiumAssetInventory,
    AltiumAssetRef,
    AltiumAssetSummary,
    AltiumExtractedAsset,
    PcbFootprintAssetDetails,
    embedded_inventory_asset_summaries,
    selected_asset_index,
    semantic_asset_key,
    source_instance_id_for,
)
from .altium_layer_stack_document import (
    PcbBoardStackDeclarationEvidence,
    PcbBoardStackSourceEvidence,
    _board_stack_declaration_rows,
    _unresolved_board_stack_source_evidence,
)
from .altium_ole import AltiumOleFile, AltiumOleWriter
from .altium_pcb_component import (
    AltiumPcbComponent,
    parse_pcb_component_kind,
    parse_pcb_record_int,
)
from .altium_pcb_component_body_authoring import build_authored_component_body
from .altium_pcb_corner_radius_chamfer import (
    AltiumPcbCornerRadiusChamfer,
    attach_corner_radius_chamfer_to_pads,
    corner_radius_chamfer_records_for_pads,
    parse_corner_radius_chamfer_records,
    serialize_corner_radius_chamfer_records,
)
from .altium_pcb_custom_mask_shapes import (
    PcbCustomMaskShape,
    PcbMaskLayerShape,
    PcbMaskShapeLayer,
    decode_pcb_custom_mask_shapes_from_streams,
)
from .altium_pcb_custom_shapes import (
    AltiumPcbCustomPadLayerShape,
    AltiumPcbCustomShapeRecord,
    attach_custom_pad_shape,
    build_pcblib_custom_pad_extended_info,
    build_pcblib_custom_pad_region_properties,
    find_best_pad_region,
    parse_custom_shapes_stream,
    PcbUnlinkedCustomPadBody,
    custom_pads_without_body,
    resolve_pcbdoc_custom_pad_shapes,
    unlinked_custom_pad_bodies,
    serialize_custom_shapes_stream,
)
from .altium_pcb_dimension import AltiumPcbDimension, parse_dimensions6_stream
from .altium_pcb_dimension_authoring import PcbDimensionSpec
from .altium_pcb_embedded_board import (
    AltiumPcbEmbeddedBoard,
    PcbEmbeddedBoardDiagnostic,
    PcbEmbeddedBoardOriginMode,
    PcbEmbeddedBoardSource,
    interpret_embedded_board,
    parse_embedded_boards6_stream,
    read_embedded_boards6_section,
)
from .altium_pcb_embedded_model_compose import (
    collect_pcbdoc_embedded_model_entries,
    copy_footprint_with_models_into_builder,
)
from .altium_pcb_enums import (
    MechanicalLayerKind,
    PadHoleShape,
    PadShape,
    PcbBarcodeKind,
    PcbGuidType,
    PcbBarcodeRenderMode,
    PcbBodyProjection,
    PcbIpc4761ViaType,
    PcbLibIdentifierKind,
    PcbNetClassKind,
    PcbRegionKind,
    PcbTextAutoposition,
    PcbTextJustification,
    PcbTextKind,
)
from .altium_pcb_extended_primitive_information import (
    AltiumPcbExtendedPrimitiveInformation,
    parse_extended_primitive_information_stream,
)
from .altium_pcb_layer_kind_mapping import (
    PcbLayerKindMapping,
    coerce_layer_kind_mapping_layer_id,
)
from .altium_pcb_layer_context import PcbDrillPairKind
from .altium_pcb_layer_ref import PcbLayerLike
from .altium_pcb_mask_shape_authoring import PcbPadMaskShapeSlot
from .altium_pcb_mask_expansion import (
    PcbMaskExpansionInput,
    PcbMaskExpansionModeInput,
)
from .altium_pcb_pad_bounds import pad_projection_bounds_mils
from .altium_pcb_property_helpers import (
    decode_dxp_parameter_value,
    parse_pcb_property_payload,
)
from .altium_pcb_rule import AltiumPcbRule
from .altium_pcb_stream_helpers import altium_read_mils_to_internal_units
from .altium_pcb_step_bounds import compute_step_model_bounds_mils
from .altium_pcb_text_codec import (
    decode_pcb_text_records,
    encode_pcb_ansi,
    encode_pcb_code_unit_list,
    encode_pcb_record,
    encode_pcb_text_record,
    encode_pcb_utf16,
)
from .altium_pcb_via_structure import (
    VIA_STRUCTURE_STREAM_NAMES,
    AltiumPcbViaStructure,
    AltiumPcbViaStructureFeature,
    AltiumPcbViaStructureLink,
    attach_via_structures_to_vias,
    build_via_structure_model_for_vias,
    parse_via_structure_links_stream,
    parse_via_structure_manager_stream,
    serialize_via_structure_links_stream,
    serialize_via_structure_manager_stream,
    via_model_owns_structure_streams,
    via_structure_header_count,
)
from .altium_pcbdoc_builder_components import build_component_stream
from .altium_pcbdoc_builder_text import PCB_TEXT_BARCODE_MARGIN_MILS, parse_widestrings6
from .altium_pcbdoc_layers import (
    _clamp_i32,
    _clear_raw_cache,
    _flip_layer,
    _sync_pad_saved_layer_state,
    _sync_saved_layer_id,
)
from .altium_pcbdoc_text import parse_texts6_designators
from .altium_pcb_region_outline import PcbRegionNativeVertex
from .altium_pcb_via_authoring import mil_to_internal_units
from .altium_pcb_via_pattern_unions import (
    PcbSmartUnionHeader,
    PcbSmartUnionTemplateVia,
    PcbViaShieldingOptions,
    PcbViaShieldingUnion,
    PcbViaStitchingOptions,
    PcbViaStitchingUnion,
    encode_pcb_smart_union_payload,
    next_pcb_via_pattern_union_index,
)
from .altium_pcbdoc_unions import (
    PCB_USER_UNION_MEMBER_COLLECTIONS,
    PcbSmartUnionKind,
    PcbSmartUnionRecord,
    PcbUnbackedViaPatternUnion,
    PcbUnionMemberRef,
    PcbUnionNameRecord,
    PcbUserUnion,
    build_pcb_unbacked_via_pattern_unions,
    build_pcb_user_unions,
    decode_pcb_smart_union_records_from_streams,
    decode_pcb_union_name_records_from_streams,
    encode_pcb_smart_union_records,
    encode_pcb_union_name_records,
    pcb_packed_mask_user_union_index,
    pcb_pad_user_union_index,
    pcb_union_name_byte_count,
)
from .altium_pnp_position import (
    PNP_POSITION_MODE_ALTIUM_PICK_PLACE,
    PNP_POSITION_MODE_COMPONENT_ORIGIN,
    PnpPositionMode,
    normalize_pnp_position_mode,
)
from .altium_record_pcb__arc import AltiumPcbArc
from .altium_record_pcb__board_region import AltiumPcbBoardRegion
from .altium_record_pcb__component_body import AltiumPcbComponentBody
from .altium_record_pcb__differential_pair import (
    AltiumPcbDifferentialPair,
    build_differential_pair_stream,
)
from .altium_record_pcb__fill import AltiumPcbFill, moved_fill_corners
from .altium_record_pcb__model import AltiumPcbModel
from .altium_pcbdoc_model_storage import read_pcbdoc_model_catalog
from .altium_record_pcb__net import AltiumPcbNet
from .altium_pcbdoc_placement_occurrences import (
    PcbMemberOccurrence,
    PcbPadOccurrence,
    PcbPlacedComponent,
)
from .altium_record_pcb__netclass import AltiumPcbNetClass
from .altium_record_pcb__pad import AltiumPcbPad
from .altium_record_pcb__polygon import AltiumPcbPolygon
from .altium_record_pcb__region import AltiumPcbRegion
from .altium_record_pcb__shapebased_region import (
    AltiumPcbShapeBasedRegion,
    PcbExtendedVertex,
)
from .altium_record_pcb__text import AltiumPcbText
from .altium_record_pcb__track import AltiumPcbTrack
from .altium_record_pcb__via import AltiumPcbVia, _removed_land_copper_indexes
from .altium_record_pcb__xsignal import (
    AltiumImpedancePropagationEntry,
    AltiumPcbXSignal,
    parse_board_impedance_propagation,
    parse_board_xsignals,
    parse_pin_pair_record,
)
from .altium_record_types import PCB_UNLINKED_INDEX, PcbLayer, PcbRecordType

log = logging.getLogger(__name__)

_ASCII_PCBDOC_PREFIX = b"|RECORD=Board|"


def _refuse_ascii_pcbdoc(prefix: bytes, filename: Path | str | None) -> None:
    """
    Altium can also save a board as ASCII text, one `|RECORD=...` line per
    object. Altium Monkey does not read ASCII PcbDoc files; they are refused
    clearly instead of as a compound-file error.
    """
    if not prefix.startswith(_ASCII_PCBDOC_PREFIX):
        return
    # The Board record repeats KIND (the file kind, then outline vertex kinds),
    # so the first value of each key describes the file.
    fields: dict[bytes, bytes] = {}
    for item in prefix.split(b"\n")[0].split(b"|"):
        key, separator, value = item.partition(b"=")
        if separator:
            fields.setdefault(key, value)
    kind = fields.get(b"KIND", b"").decode("latin-1").strip()
    version = fields.get(b"VERSION", b"").decode("latin-1").strip()
    described = " ".join(part for part in (kind, version) if part) or "board record"
    name = Path(filename).name if filename is not None else "PcbDoc bytes"
    raise ValueError(f"ASCII PcbDoc is not supported: {described} ({name})")


if TYPE_CHECKING:
    from .altium_board import BoardOutlineVertex
    from .fab.fab import (
        BoardBomOptions,
        BoardGerberOptions,
        BoardIpc2581Options,
        BoardNcDrillOptions,
        BoardOdbppOptions,
        BoardPnpOptions,
        BoardSvgOptions,
        Fab,
    )
    from .fab.output import FabOutput
    from .fab_view_contracts.generated import ContextOptions
    from .altium_layer_stack_document import AltiumLayerStackDocument
    from .altium_pcb_layer_context import PcbLayerContext
    from .altium_pcbdoc_builder import (
        PcbCustomPadLayerShapeSpec,
        PcbDocBuildProfile,
    )
    from .altium_pcblib import AltiumPcbFootprint, AltiumPcbLib

PcbDocPointMils = Sequence[float]
PcbDocBoundsMils = Sequence[float]


class _ComponentBodyRectangleKwargs(TypedDict, total=False):
    layer: PcbLayerLike
    overall_height_mils: Required[float]
    standoff_height_mils: float
    cavity_height_mils: float
    body_projection: PcbBodyProjection
    model: AltiumPcbModel | None
    model_2d_mils: PcbDocPointMils
    model_2d_rotation_degrees: float
    model_3d_rotx_degrees: float | None
    model_3d_roty_degrees: float | None
    model_3d_rotz_degrees: float | None
    model_3d_dz_mils: float | None
    model_checksum: int | None
    identifier: str | None
    name: str
    body_color_3d: int
    body_opacity_3d: float
    model_type: int
    model_source: str | None


def _coerce_pcbdoc_point_mils(
    point: PcbDocPointMils,
    name: str,
) -> tuple[float, float]:
    """
    Normalize a public PCB point argument into an `(x_mils, y_mils)` tuple.
    """
    if len(point) != 2:
        raise ValueError(f"{name} must contain exactly two mil values")
    return float(point[0]), float(point[1])


def _coerce_pcbdoc_bounds_mils(
    bounds: PcbDocBoundsMils, name: str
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


def _mils_text_to_internal(text: object) -> int:
    """
    The internal units Altium reads for a saved mil coordinate such as
    "160.1751mil": rounded on its grid (`altium_read_mils_to_internal_units`);
    0 for text that is not a finite number, as Altium reads one.
    """
    try:
        value = float(str(text).strip().removesuffix("mil"))
    except ValueError:
        return 0
    if not math.isfinite(value):
        return 0
    return altium_read_mils_to_internal_units(value)


from .altium_pcb_stream_helpers import mil_to_internal_units as _pcbdoc_mils_to_internal


def _embedded_board_document_path(
    child: object, child_doc: "AltiumPcbDoc | None", document_path: str | None
) -> str:
    """The child path an embedded board stores: given, else the file's name."""
    if document_path is not None:
        return document_path
    if isinstance(child, (str, Path)):
        return Path(child).name
    if child_doc is not None and child_doc.filepath is not None:
        return Path(child_doc.filepath).name
    raise ValueError("document_path is required for a child with no file")


def _pcbdoc_ascii_identifier(text: str) -> str:
    return ",".join(str(ord(ch)) for ch in str(text))


# Footprint Extraction Helpers: PcbDoc -> PcbLib coordinate transform


# Angles within this many degrees are the same angle: a smaller difference
# is rounding in a saved rotation, so angles are never compared exactly.
_ANGLE_TOLERANCE_DEGREES = 0.001


def _cardinal_quarter_turns(degrees: float) -> int | None:
    """
    The quarter turns (0 to 3) an angle is, within 0.001 degree; None for an
    angle that is not cardinal or not finite. 359.9995 is 0.
    """
    if not math.isfinite(degrees):
        return None
    turns = (degrees % 360.0) / 90.0
    nearest = round(turns)
    if abs(turns - nearest) * 90.0 > _ANGLE_TOLERANCE_DEGREES:
        return None
    return int(nearest) % 4


def _reverse_transform_point(
    bx: float,
    by: float,
    cx: float,
    cy: float,
    rotation_deg: float,
    flipped: bool,
) -> tuple[float, float]:
    """
    Convert board-absolute coordinate to footprint-local coordinate.

    Reverses Altium's placement chain: local -> mirror_Y (if flip) -> rotate ->
    translate. PcbLib stores footprints in top-side orientation; bottom-side
    placement mirrors Y. A rotation within 0.001 degree of a quarter turn uses
    exact arithmetic: the difference is rounding in the saved text, and trig
    would move the point by an internal unit.
    """
    dx = bx - cx
    dy = by - cy

    angle = rotation_deg % 360
    quarter_turns = _cardinal_quarter_turns(angle)
    if quarter_turns == 0:
        lx, ly = dx, dy
    elif quarter_turns == 1:
        lx, ly = dy, -dx
    elif quarter_turns == 2:
        lx, ly = -dx, -dy
    elif quarter_turns == 3:
        lx, ly = -dy, dx
    else:
        rad = math.radians(angle)
        cos_r = math.cos(rad)
        sin_r = math.sin(rad)
        lx = dx * cos_r + dy * sin_r
        ly = -dx * sin_r + dy * cos_r

    if flipped:
        ly = -ly

    return lx, ly


def _reverse_transform_angle(
    board_angle: float,
    rotation_deg: float,
    flipped: bool,
) -> float:
    """
    Convert board-absolute angle to footprint-local angle (degrees).

    Non-flipped: local = board - comp_rotation
    Flipped (mirror_Y): local = -(board - comp_rotation)  (Y-mirror negates angle)
    """
    local = board_angle - rotation_deg
    if flipped:
        local = -local
    return local % 360.0


def _reverse_transform_angle_preserve_identity(
    board_angle: float,
    rotation_deg: float,
    flipped: bool,
) -> float:
    """
    Reverse-transform a 2D angle while preserving identity as 360.0.
    """
    local = _reverse_transform_angle(board_angle, rotation_deg, flipped)
    return _normalize_rotation_degrees(local, preserve_identity_360=True)


def _reverse_transform_angle_rad(
    board_angle_rad: float,
    rotation_deg: float,
    flipped: bool,
) -> float:
    """
    Same as _reverse_transform_angle but for angles in radians.
    """
    rot_rad = math.radians(rotation_deg)
    local = board_angle_rad - rot_rad
    if flipped:
        local = -local
    return local % (2 * math.pi)


def _normalize_rotation_degrees(
    angle: float, *, preserve_identity_360: bool = False
) -> float:
    """
    Normalize a degree rotation into [0, 360], snapping near-integers.
    """
    normalized = float(angle) % 360.0
    nearest_int = round(normalized)
    if math.isclose(normalized, nearest_int, abs_tol=1e-6):
        normalized = float(nearest_int % 360)
    if math.isclose(normalized, 0.0, abs_tol=1e-6):
        return 360.0 if preserve_identity_360 else 0.0
    return normalized


def _reverse_transform_model_z_rotation(
    board_angle: float,
    rotation_deg: float,
    flipped: bool,
    *,
    preserve_identity_360: bool,
) -> float:
    """
    Convert board-space 3D model Z rotation to footprint-local library space.

        Altium does not mirror STEP/body Z rotation like a 2D primitive angle when a
        component is placed on the bottom side. Empirically, the library-local model
        Z rotation is:
          - top placement:    board_model_z - component_rotation
          - bottom placement: board_model_z + component_rotation
    """
    local = board_angle + rotation_deg if flipped else board_angle - rotation_deg
    return _normalize_rotation_degrees(
        local, preserve_identity_360=preserve_identity_360
    )


def _source_angle_uses_identity_360(angle: float) -> bool:
    """
    True when a source angle encodes identity as 360 rather than 0.
    """
    normalized = float(angle) % 360.0
    return math.isclose(normalized, 0.0, abs_tol=1e-6) and not math.isclose(
        float(angle), 0.0, abs_tol=1e-6
    )


def _normalize_component_body_model_z_rotation(
    board_angle: float, rotation_deg: float, flipped: bool
) -> float:
    """
    Normalize a component-body model Z rotation into footprint-local space.
    """
    local = (
        float(board_angle) + float(rotation_deg)
        if flipped
        else float(board_angle) - float(rotation_deg)
    )
    preserve_identity_360 = math.isclose(local % 360.0, 0.0, abs_tol=1e-6) and (
        flipped
        or not math.isclose(float(board_angle), 0.0, abs_tol=1e-6)
        or not math.isclose(float(rotation_deg), 0.0, abs_tol=1e-6)
    )
    return _reverse_transform_model_z_rotation(
        board_angle,
        rotation_deg,
        flipped,
        preserve_identity_360=preserve_identity_360,
    )


def _normalize_generic_texture_rotation(
    board_angle: float, rotation_deg: float, flipped: bool
) -> float:
    """
    Normalize generic/extruded-body texture rotation into footprint-local space.

        Observed Altium behavior differs from STEP-backed model rotation:
          - generic body texture rotation generally normalizes via
            `board_texture_rotation - component_rotation`
          - when a bottom-side source already encodes identity as 360, Altium
            preserves that identity instead of remapping it through the mirror
          - when that normalization resolves to identity, Altium prefers 360
            if either the source texture rotation or the component placement was
            non-zero
    """
    if flipped and _source_angle_uses_identity_360(board_angle):
        return _normalize_rotation_degrees(
            board_angle,
            preserve_identity_360=True,
        )

    local = float(board_angle) - float(rotation_deg)
    preserve_identity_360 = math.isclose(local % 360.0, 0.0, abs_tol=1e-6) and (
        not math.isclose(float(board_angle), 0.0, abs_tol=1e-6)
        or not math.isclose(float(rotation_deg), 0.0, abs_tol=1e-6)
    )
    return _normalize_rotation_degrees(
        local, preserve_identity_360=preserve_identity_360
    )


def _saved_model_source(body: AltiumPcbComponentBody) -> str:
    """
    The body's saved MODEL.MODELSOURCE, empty when the record omits it.

    An omitted source reads as Altium's "Undefined" default, so generic-body checks look
    at what was saved. A body without parsed properties uses its model_source attribute.
    """
    properties = getattr(body, "properties", None) or {}
    if properties:
        saved = properties.get("MODEL.MODELSOURCE", "")
    else:
        saved = getattr(body, "model_source", "")
    return str(saved or "").replace("\x00", "").strip()


def _component_body_uses_model_placement(body: AltiumPcbComponentBody) -> bool:
    """
    True when the body references an embedded/STEP-style model placement.

        Generic/extruded 3D bodies (MODELTYPE=0 with no model name/source) behave
        differently from STEP-backed bodies during Altium's board -> PcbLib
        extraction. In particular, their MODELID / MODEL.CHECKSUM values appear to
        be regenerated cache-like fields rather than stable semantic identifiers, so
        we should key generic-body equivalence off the normalized body geometry and
        presentation fields instead of those IDs.
    """
    model_id = str(getattr(body, "model_id", "") or "").strip()
    if not model_id:
        return False
    model_type = int(getattr(body, "model_type", 0) or 0)
    model_name = str(getattr(body, "model_name", "") or "").replace("\x00", "").strip()
    return (
        model_type in {1, 2, 3} or bool(model_name) or bool(_saved_model_source(body))
    )


def _extract_transform_track(
    track: Any,
    cx: float,
    cy: float,
    rot: float,
    flipped: bool,
    layer_flip_map: dict[int, int] | None = None,
    v7_layer_flip_map: dict[int, int] | None = None,
) -> None:
    """
    Reverse-transform a Track from board-absolute to footprint-local.
    """
    sx, sy = _reverse_transform_point(
        track.start_x, track.start_y, cx, cy, rot, flipped
    )
    ex, ey = _reverse_transform_point(track.end_x, track.end_y, cx, cy, rot, flipped)
    track.start_x = _clamp_i32(sx)
    track.start_y = _clamp_i32(sy)
    track.end_x = _clamp_i32(ex)
    track.end_y = _clamp_i32(ey)
    if flipped:
        track.layer = _flip_layer(track.layer, layer_flip_map)
    _sync_saved_layer_id(
        track, "v7_layer_id", flipped=flipped, v7_layer_flip_map=v7_layer_flip_map
    )
    track.component_index = None
    track.net_index = PCB_UNLINKED_INDEX
    _clear_raw_cache(track)


def _extract_transform_pad(
    pad: Any,
    cx: float,
    cy: float,
    rot: float,
    flipped: bool,
    layer_flip_map: dict[int, int] | None = None,
    v7_layer_flip_map: dict[int, int] | None = None,
) -> None:
    """
    Reverse-transform a Pad from board-absolute to footprint-local.
    """
    px, py = _reverse_transform_point(pad.x, pad.y, cx, cy, rot, flipped)
    pad.x = _clamp_i32(px)
    pad.y = _clamp_i32(py)
    pad.rotation = _reverse_transform_angle(pad.rotation, rot, flipped)
    if flipped:
        pad.layer = _flip_layer(pad.layer, layer_flip_map)
    _sync_pad_saved_layer_state(
        pad, flipped=flipped, v7_layer_flip_map=v7_layer_flip_map
    )
    pad.component_index = None
    pad.net_index = PCB_UNLINKED_INDEX
    _clear_raw_cache(pad)


def _extract_transform_arc(
    arc: Any,
    cx: float,
    cy: float,
    rot: float,
    flipped: bool,
    layer_flip_map: dict[int, int] | None = None,
    v7_layer_flip_map: dict[int, int] | None = None,
) -> None:
    """
    Reverse-transform an Arc from board-absolute to footprint-local.
    """
    cx2, cy2 = _reverse_transform_point(
        arc.center_x, arc.center_y, cx, cy, rot, flipped
    )
    arc.center_x = _clamp_i32(cx2)
    arc.center_y = _clamp_i32(cy2)
    arc.start_angle = _reverse_transform_angle(arc.start_angle, rot, flipped)
    arc.end_angle = _reverse_transform_angle(arc.end_angle, rot, flipped)
    if flipped:
        # Mirroring reverses arc direction - swap start/end
        arc.start_angle, arc.end_angle = arc.end_angle, arc.start_angle
        arc.layer = _flip_layer(arc.layer, layer_flip_map)
    _sync_saved_layer_id(
        arc, "v7_layer_id", flipped=flipped, v7_layer_flip_map=v7_layer_flip_map
    )
    arc.component_index = None
    arc.net_index = PCB_UNLINKED_INDEX
    _clear_raw_cache(arc)


def _extract_transform_via(
    via: Any,
    cx: float,
    cy: float,
    rot: float,
    flipped: bool,
    layer_flip_map: dict[int, int] | None = None,
    v7_layer_flip_map: dict[int, int] | None = None,
) -> None:
    """
    Reverse-transform a Via from board-absolute to footprint-local.
    """
    vx, vy = _reverse_transform_point(via.x, via.y, cx, cy, rot, flipped)
    via.x = _clamp_i32(vx)
    via.y = _clamp_i32(vy)
    via.component_index = None
    via.net_index = PCB_UNLINKED_INDEX
    _clear_raw_cache(via)


def _extract_transform_text(
    text: Any,
    cx: float,
    cy: float,
    rot: float,
    flipped: bool,
    layer_flip_map: dict[int, int] | None = None,
    v7_layer_flip_map: dict[int, int] | None = None,
) -> None:
    """
    Reverse-transform a Text from board-absolute to footprint-local.
    """
    tx, ty = _reverse_transform_point(text.x, text.y, cx, cy, rot, flipped)
    text.x = _clamp_i32(tx)
    text.y = _clamp_i32(ty)
    text.rotation = _reverse_transform_angle(text.rotation, rot, flipped)
    if flipped:
        text.layer = _flip_layer(text.layer, layer_flip_map)
    _sync_saved_layer_id(
        text, "barcode_layer_v7", flipped=flipped, v7_layer_flip_map=v7_layer_flip_map
    )
    text.component_index = None
    if hasattr(text, "net_index"):
        text.net_index = PCB_UNLINKED_INDEX
    _clear_raw_cache(text)


def _extract_transform_fill(
    fill: Any,
    cx: float,
    cy: float,
    rot: float,
    flipped: bool,
    layer_flip_map: dict[int, int] | None = None,
    v7_layer_flip_map: dict[int, int] | None = None,
) -> None:
    """
    Reverse-transform a Fill from board-absolute to footprint-local.
    """
    # The centre moves back and both corners move by its offset, as Altium
    # saves a placed Fill.
    first, opposite = moved_fill_corners(
        (fill.pos1_x, fill.pos1_y),
        (fill.pos2_x, fill.pos2_y),
        lambda x, y: _reverse_transform_point(x, y, cx, cy, rot, flipped),
    )
    fill.pos1_x = _clamp_i32(first[0])
    fill.pos1_y = _clamp_i32(first[1])
    fill.pos2_x = _clamp_i32(opposite[0])
    fill.pos2_y = _clamp_i32(opposite[1])
    fill.rotation = _reverse_transform_angle(fill.rotation, rot, flipped)
    if flipped:
        fill.layer = _flip_layer(fill.layer, layer_flip_map)
    _sync_saved_layer_id(
        fill, "v7_layer_id", flipped=flipped, v7_layer_flip_map=v7_layer_flip_map
    )
    fill.component_index = None
    fill.net_index = PCB_UNLINKED_INDEX
    _clear_raw_cache(fill)


def _extract_transform_region(
    region: Any,
    cx: float,
    cy: float,
    rot: float,
    flipped: bool,
    layer_flip_map: dict[int, int] | None = None,
    v7_layer_flip_map: dict[int, int] | None = None,
) -> None:
    """
    Reverse-transform a Region (outline + hole vertices) to footprint-local.
    """
    if hasattr(region, "outline_vertices") and region.outline_vertices:
        for v in region.outline_vertices:
            vx, vy = _reverse_transform_point(v.x_raw, v.y_raw, cx, cy, rot, flipped)
            v.x_raw = float(vx)
            v.y_raw = float(vy)
    if hasattr(region, "hole_vertices") and region.hole_vertices:
        for hole in region.hole_vertices:
            for v in hole:
                vx, vy = _reverse_transform_point(
                    v.x_raw, v.y_raw, cx, cy, rot, flipped
                )
                v.x_raw = float(vx)
                v.y_raw = float(vy)
    if flipped:
        region.layer = _flip_layer(region.layer, layer_flip_map)
    region.component_index = None
    if hasattr(region, "net_index"):
        region.net_index = PCB_UNLINKED_INDEX
    _clear_raw_cache(region)


def _extract_transform_shapebased(
    sbr: Any,
    cx: float,
    cy: float,
    rot: float,
    flipped: bool,
    layer_flip_map: dict[int, int] | None = None,
) -> None:
    """
    Reverse-transform a ShapeBasedRegion or ComponentBody to footprint-local.
    """
    if hasattr(sbr, "outline") and sbr.outline:
        for v in sbr.outline:
            vx, vy = _reverse_transform_point(v.x, v.y, cx, cy, rot, flipped)
            v.x = _clamp_i32(vx)
            v.y = _clamp_i32(vy)
            if v.is_round:
                cvx, cvy = _reverse_transform_point(
                    v.center_x, v.center_y, cx, cy, rot, flipped
                )
                v.center_x = _clamp_i32(cvx)
                v.center_y = _clamp_i32(cvy)
                # ShapeBasedRegion contour angles are stored in degrees, not radians.
                v.start_angle = _reverse_transform_angle(v.start_angle, rot, flipped)
                v.end_angle = _reverse_transform_angle(v.end_angle, rot, flipped)
                if flipped:
                    v.start_angle, v.end_angle = v.end_angle, v.start_angle
    if hasattr(sbr, "holes") and sbr.holes:
        for hole in sbr.holes:
            for v in hole:
                vx, vy = _reverse_transform_point(v.x, v.y, cx, cy, rot, flipped)
                v.x = float(vx)
                v.y = float(vy)
    if flipped:
        sbr.layer = _flip_layer(sbr.layer, layer_flip_map)
    sbr.component_index = None
    _clear_raw_cache(sbr)


def _extract_transform_component_body(
    body: Any,
    cx: float,
    cy: float,
    rot: float,
    flipped: bool,
    layer_flip_map: dict[int, int] | None = None,
) -> None:
    """
    Reverse-transform a ComponentBody (inherits from ShapeBasedRegion).
    """
    _extract_transform_shapebased(body, cx, cy, rot, flipped, layer_flip_map)
    if (
        hasattr(body, "body_projection")
        and body.body_projection == PcbBodyProjection.BOTTOM
    ):
        body.body_projection = PcbBodyProjection.TOP
    # Also transform 2D model placement offset
    if hasattr(body, "model_2d_x") and hasattr(body, "model_2d_y"):
        mx, my = _reverse_transform_point(
            body.model_2d_x, body.model_2d_y, cx, cy, rot, flipped
        )
        body.model_2d_x = _clamp_i32(mx)
        body.model_2d_y = _clamp_i32(my)
    # The body-local 2D/3D model rotations in the extracted footprint should be
    # library-space, not board-placement-space. Altium normalizes 2D identity
    # rotation to 0.0 (not 360.0) in extracted PcbLib bodies, while 3D Z
    # rotation follows the footprint-local normalization rules below.
    if hasattr(body, "model_2d_rotation"):
        body.model_2d_rotation = _normalize_rotation_degrees(
            float(body.model_2d_rotation),
            preserve_identity_360=False,
        )
    if getattr(body, "model_id", "") and hasattr(body, "model_3d_rotz"):
        source_model_3d_rotz = float(body.model_3d_rotz)
        if _component_body_uses_model_placement(body):
            normalized_model_3d_rotz = _normalize_component_body_model_z_rotation(
                source_model_3d_rotz,
                rot,
                flipped,
            )
            if (
                flipped
                and math.isclose(float(rot) % 360.0, 180.0, abs_tol=1e-6)
                and math.isclose(
                    float(getattr(body, "model_3d_rotx", 0.0)) % 360.0,
                    90.0,
                    abs_tol=1e-6,
                )
                and math.isclose(source_model_3d_rotz % 360.0, 180.0, abs_tol=1e-6)
                and math.isclose(normalized_model_3d_rotz % 360.0, 0.0, abs_tol=1e-6)
            ):
                normalized_model_3d_rotz = 0.0
            body.model_3d_rotz = normalized_model_3d_rotz
        else:
            body.model_3d_rotz = source_model_3d_rotz
    if hasattr(body, "model_checksum"):
        body.model_checksum = int(body.model_checksum) & 0xFFFFFFFF
    model_name = str(getattr(body, "model_name", "") or "").replace("\x00", "").strip()
    model_source = _saved_model_source(body)
    if hasattr(body, "texture_rotation") and (not model_name and not model_source):
        body.model_name = ""
        body.model_source = ""
        body.texture_rotation = _normalize_generic_texture_rotation(
            float(body.texture_rotation),
            rot,
            flipped,
        )


_CUSTOM_PAD_LOCAL_LAYERS = frozenset(
    {
        PcbLayer.TOP.value,
        PcbLayer.BOTTOM.value,
        PcbLayer.TOP_PASTE.value,
        PcbLayer.BOTTOM_PASTE.value,
        PcbLayer.TOP_SOLDER.value,
        PcbLayer.BOTTOM_SOLDER.value,
    }
)


def _resolve_local_custom_pad_region(
    footprint: object,
    source_region: object,
    local_pad: object,
    *,
    local_layer_id: int,
    cx: float,
    cy: float,
    rot: float,
    flipped: bool,
    layer_flip_map: dict[int, int] | None,
    emitted_copies: Mapping[int, object] | None,
) -> AltiumPcbRegion | None:
    local_region = (emitted_copies or {}).get(id(source_region))
    if local_region is None:
        local_region = find_best_pad_region(
            list(getattr(footprint, "regions", []) or []),
            local_pad,
            target_layer=local_layer_id,
        )
    if local_region is None:
        import copy

        local_region = copy.deepcopy(source_region)
        _extract_transform_region(local_region, cx, cy, rot, flipped, layer_flip_map)
        getattr(footprint, "regions").append(local_region)
        getattr(footprint, "_record_order").append(local_region)
    return local_region if isinstance(local_region, AltiumPcbRegion) else None


def _populate_custom_pad_region_properties(
    footprint: object,
    local_pad: object,
    local_region: AltiumPcbRegion,
    local_shape_region: object,
    *,
    local_layer_id: int,
    include_pad_index: bool,
) -> None:
    from .altium_pcb_custom_shapes import pcblib_native_pad_index

    should_emit_contour = False
    if local_shape_region is not None:
        should_emit_contour = include_pad_index or any(
            bool(getattr(vertex, "is_round", False))
            for vertex in (getattr(local_shape_region, "outline", None) or [])
        )
    native_pad_index = pcblib_native_pad_index(footprint, local_pad)
    if local_shape_region is not None and should_emit_contour:
        local_region.properties = build_pcblib_custom_pad_region_properties(
            region=local_region,
            shape_region=local_shape_region,
            pad_index=native_pad_index,
            include_pad_index=include_pad_index,
        )
    else:
        local_region.properties = {
            str(key): str(value).replace("\x00", "")
            for key, value in (getattr(local_region, "properties", {}) or {}).items()
        }
        if include_pad_index:
            local_region.properties["PADINDEX"] = str(native_pad_index)
    try:
        local_region.properties["V7_LAYER"] = PcbLayer(
            int(getattr(local_region, "layer", local_layer_id) or local_layer_id)
        ).to_json_name()
    except (TypeError, ValueError):
        pass
    local_region.is_shapebased = True
    _clear_raw_cache(local_region)


def _localize_custom_pad_contract(
    footprint: Any,
    source_pad: Any,
    local_pad: Any,
    *,
    local_pad_index: int,
    cx: float,
    cy: float,
    rot: float,
    flipped: bool,
    layer_flip_map: dict[int, int] | None = None,
    emitted_copies: Mapping[int, object] | None = None,
    film_regions: Sequence[AltiumPcbCustomPadLayerShape] = (),
) -> list[tuple[object, object]]:
    """
    Promote a PcbDoc custom pad into the footprint-local PcbLib contract.

    ``emitted_copies`` maps ``id`` of a source region to the copy the
    component primitive pass already put in ``footprint``; that copy is reused
    so the region is not emitted twice. ``film_regions`` are the component's
    paste and solder Regions on the pad (``_pad_film_regions``), written
    beside the pad's bodies as Altium's extracted library writes them.
    """
    source_custom = getattr(source_pad, "custom_shape", None)
    if source_custom is None:
        return []

    localized: list[tuple[object, object]] = []
    layer_shapes = [*source_custom.iter_layer_shapes(), *film_regions]
    has_explicit_paste_region = any(
        getattr(layer_shape, "region", None) is not None
        and getattr(layer_shape, "layer", None)
        in {PcbLayer.TOP_PASTE.value, PcbLayer.BOTTOM_PASTE.value}
        for layer_shape in layer_shapes
    )
    for source_layer_shape in layer_shapes:
        source_region = getattr(source_layer_shape, "region", None)
        if source_region is None:
            continue

        source_layer_id = int(
            getattr(source_layer_shape, "layer", getattr(source_region, "layer", 0))
            or 0
        )
        local_layer_id = (
            _flip_layer(source_layer_id, layer_flip_map) if flipped else source_layer_id
        )
        if local_layer_id not in _CUSTOM_PAD_LOCAL_LAYERS:
            continue
        local_region = _resolve_local_custom_pad_region(
            footprint,
            source_region,
            local_pad,
            local_layer_id=local_layer_id,
            cx=cx,
            cy=cy,
            rot=rot,
            flipped=flipped,
            layer_flip_map=layer_flip_map,
            emitted_copies=emitted_copies,
        )
        if local_region is None:
            continue
        localized.append((source_region, local_region))

        source_shape_region = getattr(source_layer_shape, "shape_region", None)
        local_shape_region = None
        if source_shape_region is not None:
            import copy

            local_shape_region = copy.deepcopy(source_shape_region)
            _extract_transform_shapebased(
                local_shape_region, cx, cy, rot, flipped, layer_flip_map
            )

        include_pad_index = local_layer_id in {
            PcbLayer.TOP.value,
            PcbLayer.BOTTOM.value,
        }
        _populate_custom_pad_region_properties(
            footprint,
            local_pad,
            local_region,
            local_shape_region,
            local_layer_id=local_layer_id,
            include_pad_index=include_pad_index,
        )
        resolved_layer = int(
            getattr(local_region, "layer", local_layer_id) or local_layer_id
        )
        attach_custom_pad_shape(
            local_pad,
            source="pcbdoc_stream",
            region=local_region,
            shape_region=local_shape_region,
            record=getattr(source_layer_shape, "source_record", None),
            pad_index=local_pad_index,
            shape_kind=getattr(source_layer_shape, "shape_kind", 10),
            layer=resolved_layer,
        )
        if include_pad_index:
            primitive_index = footprint._record_order.index(local_region)
            footprint.extended_primitive_information.append(
                build_pcblib_custom_pad_extended_info(
                    primitive_index=primitive_index,
                    pad=local_pad,
                    layer=resolved_layer,
                    has_explicit_paste_region=has_explicit_paste_region,
                )
            )
    return localized


def _pad_film_regions(
    regions: Sequence[Any],
    shape_regions: Sequence[Any],
    pad: Any,
) -> list[AltiumPcbCustomPadLayerShape]:
    """
    The paste and solder Regions of a custom pad's side that lie on the pad.

    A board links them to no pad, but Altium's extracted library writes such a Region
    beside the pad's body in the custom-pad Region profile and saves the body's paste
    mode None, so footprint extraction keeps them with the pad.
    """
    custom = getattr(pad, "custom_shape", None)
    if custom is None:
        return []
    layer = int(getattr(pad, "layer", 0) or 0)
    candidates = {
        PcbLayer.TOP.value: (PcbLayer.TOP_PASTE.value, PcbLayer.TOP_SOLDER.value),
        PcbLayer.BOTTOM.value: (
            PcbLayer.BOTTOM_PASTE.value,
            PcbLayer.BOTTOM_SOLDER.value,
        ),
        PcbLayer.MULTI_LAYER.value: (
            PcbLayer.TOP_PASTE.value,
            PcbLayer.BOTTOM_PASTE.value,
            PcbLayer.TOP_SOLDER.value,
            PcbLayer.BOTTOM_SOLDER.value,
        ),
    }.get(layer, ())
    unlinked = [
        region for region in regions if _region_pad_index_zero_based(region) is None
    ]
    found: list[AltiumPcbCustomPadLayerShape] = []
    for film in candidates:
        if custom.get_layer_shape(film) is not None:
            continue
        region = find_best_pad_region(unlinked, pad, target_layer=film)
        if region is None:
            continue
        found.append(
            AltiumPcbCustomPadLayerShape(
                layer=film,
                shape_kind=10,
                region=region,
                shape_region=find_best_pad_region(
                    list(shape_regions), pad, target_layer=film
                ),
            )
        )
    return found


def _region_pad_index_zero_based(region: Any) -> int | None:
    props = getattr(region, "properties", {}) or {}
    pad_index = props.get("PADINDEX")
    if pad_index is None:
        return None
    try:
        parsed = int(float(str(pad_index).replace("\x00", "").strip()))
    except (TypeError, ValueError, OverflowError):
        return None
    if parsed <= 0:
        return None
    return parsed - 1


def _should_skip_custom_pad_region_copy(
    region: Any,
    pads: list[Any],
    component_index: int,
) -> bool:
    pad_index = _region_pad_index_zero_based(region)
    if pad_index is None or not (0 <= pad_index < len(pads)):
        return False

    source_pad = pads[pad_index]
    if getattr(source_pad, "component_index", None) != component_index:
        return False

    custom_shape = getattr(source_pad, "custom_shape", None)
    if custom_shape is None:
        return False

    desired_layers = {
        int(layer_shape.layer)
        for layer_shape in custom_shape.iter_layer_shapes()
        if getattr(layer_shape, "region", None) is not None
        and getattr(layer_shape, "layer", None) is not None
        and int(layer_shape.layer)
        in {
            PcbLayer.TOP.value,
            PcbLayer.BOTTOM.value,
            PcbLayer.TOP_PASTE.value,
            PcbLayer.BOTTOM_PASTE.value,
            PcbLayer.TOP_SOLDER.value,
            PcbLayer.BOTTOM_SOLDER.value,
        }
    }
    if not desired_layers:
        return False
    return int(getattr(region, "layer", 0) or 0) not in desired_layers


def _build_pcblib_widestrings(texts: list[Any], pcbdoc_table: dict[int, str]) -> bytes:
    """
    Build PcbLib WideStrings stream from text primitives.

    Format: [uint32 length][pipe-delimited |ENCODEDTEXT{N}=b1,b2,...|]
    """
    entries = []
    for text in texts:
        idx = getattr(text, "widestring_index", None)
        content = getattr(text, "text_content", None)
        if content is None and idx is not None:
            content = pcbdoc_table.get(idx, "")
        if content and idx is not None:
            entries.append(f"ENCODEDTEXT{idx}={encode_pcb_code_unit_list(content)}")

    if not entries:
        return struct.pack("<I", 0)

    props_bytes = encode_pcb_ansi("|" + "|".join(entries) + "|")
    return struct.pack("<I", len(props_bytes)) + props_bytes


def _build_footprint_parameters(name: str) -> bytes:
    """
    Build minimal PcbLib Parameters stream for a footprint.
    """
    props_bytes = encode_pcb_record({"PATTERN": name}) + b"|"
    return struct.pack("<I", len(props_bytes)) + props_bytes


def _read_pcb_text_records(
    ole: AltiumOleFile, section: str
) -> tuple[list[dict[str, object]], list[bytes]]:
    """Decode one PcbDoc text-record stream with the PCB text codec."""
    return decode_pcb_text_records(ole.openstream(section), section)


def _load_pcb_text_section(
    ole: AltiumOleFile, section: str
) -> tuple[list[dict[str, object]], list[bytes]]:
    """
    Decode one text-record section, or report it and read it as empty.

    Altium's PCB loader catches an exception from one storage section, logs
    it, and loads the next section (the reader tolerance notes), so a section
    whose framing runs past its stream does not refuse the board.
    """
    try:
        return _read_pcb_text_records(ole, section)
    except ValueError as exc:
        log.warning(f"{section} was not loaded: {exc}")
        return [], []


class _PcbBinaryRecord(Protocol):
    def parse_from_binary(self, data: bytes, offset: int = 0) -> int: ...


def _component_body(extended_vertices: bool) -> AltiumPcbComponentBody:
    body = AltiumPcbComponentBody()
    body._force_extended_vertices = extended_vertices
    return body


_RecordFactory = tuple[Callable[[], _PcbBinaryRecord], str]

# Process-wide, so a document reloaded in place never reuses an older token.
_MODIFICATION_TOKENS = itertools.count(1)

# The binary primitive sections, in the order they are read.
_PRIMITIVE_SECTIONS = (
    "Tracks6/Data",
    "Arcs6/Data",
    "Pads6/Data",
    "Vias6/Data",
    "Texts6/Data",
    "Fills6/Data",
    "Regions6/Data",
    "BoardRegions/Data",
    "ShapeBasedRegions6/Data",
    "ComponentBodies6/Data",
    "ShapeBasedComponentBodies6/Data",
)

# A record's type byte decides its kind in any primitive section.
_RECORD_FACTORIES: dict[int, _RecordFactory] = {
    0x01: (AltiumPcbArc, "arcs"),
    0x02: (AltiumPcbPad, "pads"),
    0x03: (AltiumPcbVia, "vias"),
    0x04: (AltiumPcbTrack, "tracks"),
    0x05: (AltiumPcbText, "texts"),
    0x06: (AltiumPcbFill, "fills"),
}

# Region and body records share a type byte; their section gives the layout.
_SECTION_RECORD_FACTORIES: dict[tuple[str, int], _RecordFactory] = {
    ("Regions6/Data", 0x0B): (AltiumPcbRegion, "regions"),
    ("BoardRegions/Data", 0x0B): (AltiumPcbBoardRegion, "board_regions"),
    ("ShapeBasedRegions6/Data", 0x0B): (
        AltiumPcbShapeBasedRegion,
        "shapebased_regions",
    ),
    ("ComponentBodies6/Data", 0x0C): (
        lambda: _component_body(False),
        "component_bodies",
    ),
    ("ShapeBasedComponentBodies6/Data", 0x0C): (
        lambda: _component_body(True),
        "shapebased_component_bodies",
    ),
}


def _section_header_count(ole: AltiumOleFile, data_section: str) -> int | None:
    """A section's Header record count, or None when it has no Header."""
    header = data_section.rpartition("/")[0] + "/Header"
    if not ole.exists(header.split("/")):
        return None
    raw = ole.openstream(header)[:4]
    return int.from_bytes(raw + bytes(4 - len(raw)), "little")


def _empty_text_record_indexes(data: bytes) -> frozenset[int]:
    """The indexes of the length-0 records in a length-prefixed stream."""
    indexes: set[int] = set()
    pos = 0
    index = 0
    while pos + 4 <= len(data):
        length = int.from_bytes(data[pos : pos + 3], "little")
        if length == 0:
            indexes.add(index)
        pos += 4 + length
        index += 1
    return frozenset(indexes)


# What decoding malformed or truncated section bytes raises; `_read_section`
# catches these and nothing else.
_SECTION_DECODE_ERRORS = (struct.error, UnicodeDecodeError, IndexError, OverflowError)


from .altium_pcbdoc_builder_component_parameters import (
    parameter_context_key as _parameter_context_key,
)


def _parameter_row(record: Mapping[str, object]) -> tuple[str, str] | None:
    """
    One parameter row's name and value, or None for a record with no NAME.

    A row with no VALUE is a parameter with an empty value: Altium keeps it and
    saves it back with ``VALUE=``. The record reader already applied the
    UNICODE__ rule; the name and value then carry the DXP separators.
    """
    name = record.get("NAME")
    if name is None:
        return None
    value = record.get("VALUE")
    return (
        decode_dxp_parameter_value(name),
        decode_dxp_parameter_value("" if value is None else value),
    )


_RoutingContextSection = Literal[
    "Nets6/Data", "Classes6/Data", "DifferentialPairs6/Data", "Rules6/Data"
]


@dataclass(frozen=True, slots=True)
class PcbRoutingContextParseFailure:
    """One original failure swallowed by a routing-context section's tolerant load."""

    section: _RoutingContextSection
    error: Exception


@dataclass(frozen=True)
class _BoardStackDeclarationSource:
    board: AltiumBoard
    fields: tuple[tuple[str, str], ...]
    declarations: tuple[PcbBoardStackDeclarationEvidence, ...]
    accounted: bool
    original_record: bool


def _strip_board_segment_breaks(record: dict[str, object]) -> None:
    """
    Read each Board6 value without its segment's carriage return.

    `Board6/Data` is one text record of carriage-return-separated
    `|RECORD=Board|` segments (`PcbDocBoardData`), so the value that ends a
    segment carries that `\\r`: it ends the segment, not the value, as
    the Rust reader reads it (`PcbProperties::board`). The record is changed in
    place, so it stays the source record.
    """
    for key, value in list(record.items()):
        if isinstance(value, str):
            stripped = value.strip("\r\n")
            if stripped != value:
                record[key] = stripped


def _board_source_scalar_fields(
    record: Mapping[str, object],
) -> tuple[tuple[str, str], ...] | None:
    pairs: list[tuple[str, str]] = []
    for key, value in record.items():
        if not isinstance(key, str) or not isinstance(value, str):
            return None
        pairs.append((key, value))
    return tuple(sorted(pairs))


def _board_source_text_accounted(data: bytes, record_count: int) -> bool:
    if record_count != 1 or len(data) < 4 or data[3] != 0:
        return False
    length = int.from_bytes(data[:3], "little")
    return length > 0 and len(data) == length + 4


def _index_of(records: Sequence[object], record: object) -> int | None:
    """The index of `record` itself (not an equal one) in `records`."""
    return next((index for index, held in enumerate(records) if held is record), None)


@dataclass(frozen=True)
class _PickPlaceIndex:
    """The components' comment Texts and pick-and-place centres, by component
    index: each one's last comment Text, and the centre of the box of its
    pads' anchors in mils (the board origin where it has no pads), as
    ``AltiumPcbDoc.get_component_pick_place_center_mils`` computes it."""

    comments: Mapping[int, str]
    centres: Mapping[int, tuple[float, float]]
    origin: tuple[float, float]

    def centre_mils(self, component_index: int) -> tuple[float, float]:
        return self.centres.get(component_index, self.origin)


def _box_centre_mils(values: Sequence[int]) -> float:
    """The middle of internal-unit coordinates' extent, in mils: their box's
    ends summed in whole internal units and divided once, so a centre on a
    half unit converts exactly."""

    return (min(values) + max(values)) / 20000.0


@public_api
class AltiumPcbDoc:
    """
    Altium PcbDoc file parser.

    Parses complete PcbDoc files including both text-based component placement
    and binary primitive geometry (pads, tracks, arcs, texts).

    Attributes:
        filepath: Path to .PcbDoc file

        # Text-based data (Components6, Nets6, Board6, Classes6, Polygons6)
        components: List of AltiumPcbComponent (component placements)
        board: AltiumBoard (board origin and metadata)
        nets: List of AltiumPcbNet (net definitions with properties)
        net_classes: List of AltiumPcbNetClass (net class groupings)
        differential_pairs: List of AltiumPcbDifferentialPair records
        polygons: List of AltiumPcbPolygon (polygon pour definitions)

        # Binary primitive geometry (Pads6, Tracks6, Arcs6, Texts6)
        pads: List of AltiumPcbPad records
        tracks: List of AltiumPcbTrack records
        arcs: List of AltiumPcbArc records
        texts: List of AltiumPcbText records
        fills: List of AltiumPcbFill records
        regions: List of AltiumPcbRegion records
        shapebased_regions: List of AltiumPcbShapeBasedRegion (rendered polygon geometry)
        models: List of AltiumPcbModel records

        # Embedded files
        embedded_fonts: List of EmbeddedFont (embedded TrueType fonts)
        embedded_models: List of EmbeddedModel (embedded 3D models)

        # Raw streams for passthrough
        _raw_streams: Dict of stream_name -> bytes

        # Access components
        for comp in pcbdoc.components:
            print(f"{comp.designator}: {comp.footprint}")

        # Access geometry
        for pad in pcbdoc.pads:
            print(f"Pad {pad.designator}")

        # Round-trip
        pcbdoc.save("output.PcbDoc")

    """

    def __init__(self, filepath: Path | str | None = None) -> None:
        """
        Create an AltiumPcbDoc.

        The constructor creates an empty in-memory object and stores `filepath`
        metadata only. Use `AltiumPcbDoc.from_file(...)` to parse an existing
        binary document.

        Args:
            filepath: Optional source or destination `.PcbDoc` path metadata.
                If omitted, creates an empty PcbDoc with no associated path.
        """
        self.filepath: Path | None = Path(filepath) if filepath is not None else None
        self._routing_context_failures: tuple[PcbRoutingContextParseFailure, ...] = ()

        # Text-based data
        self.components: list[AltiumPcbComponent] = []
        self.board: AltiumBoard | None = None
        self.nets: list[
            AltiumPcbNet
        ] = []  # Changed from list[str] to list[AltiumPcbNet]
        self.net_classes: list[AltiumPcbNetClass] = []
        self.xsignal_classes: list[AltiumPcbNetClass] = []
        self.xnet_classes: list[AltiumPcbNetClass] = []
        self.xsignals: list[AltiumPcbXSignal] = []
        self._xsignals_dirty: bool = False
        self._xsignal_classes_dirty: bool = False
        self._dirty_xsignal_class_names: set[str] = set()
        self.impedance_propagation_entries: list[AltiumImpedancePropagationEntry] = []
        self._pad_unique_ids: dict[str, int] = {}
        self.embedded_boards: tuple[AltiumPcbEmbeddedBoard, ...] = ()
        # Section-level notes: stored records the Header count leaves unread,
        # and boards it counts beyond them.
        self.embedded_board_section_diagnostics: tuple[
            PcbEmbeddedBoardDiagnostic, ...
        ] = ()
        self._embedded_board_parse_error: str | None = None
        self.differential_pairs: list[AltiumPcbDifferentialPair] = []
        self.polygons: list[AltiumPcbPolygon] = []
        self.rules: list[AltiumPcbRule] = []
        self.dimensions: list[AltiumPcbDimension] = []
        self.extended_primitive_information: list[
            AltiumPcbExtendedPrimitiveInformation
        ] = []
        self.corner_radius_chamfer: list[AltiumPcbCornerRadiusChamfer] = []
        self.custom_shapes: list[AltiumPcbCustomShapeRecord] = []
        self.via_structures: list[AltiumPcbViaStructure] = []
        self.via_structure_links: list[AltiumPcbViaStructureLink] = []
        self.via_structure_manager_count: int = 0
        self.via_structure_link_count: int = 0
        self._via_structure_parse_failed: bool = False

        # Binary primitive geometry
        self.pads: list[AltiumPcbPad] = []
        self.vias: list[AltiumPcbVia] = []
        self.tracks: list[AltiumPcbTrack] = []
        self.arcs: list[AltiumPcbArc] = []
        self.texts: list[AltiumPcbText] = []
        self.fills: list[AltiumPcbFill] = []
        self.regions: list[AltiumPcbRegion] = []
        self.board_regions: list[AltiumPcbBoardRegion] = []
        self.shapebased_regions: list[AltiumPcbShapeBasedRegion] = []
        self.component_bodies: list[AltiumPcbComponentBody] = []
        self._body_companion_source = _BodyCompanionSource(self)
        self.shapebased_component_bodies: list[AltiumPcbComponentBody] = []
        self.models: list[AltiumPcbModel] = []
        self._models_stream_source: str | None = None
        self.widestrings_table: dict[int, str] = {}

        # Embedded files
        self.embedded_fonts: list[EmbeddedFont] = []
        self._embedded_fonts_walk_end: EmbeddedFontsEnd | None = None
        self.embedded_models: list[EmbeddedModel] = []

        # Raw streams for passthrough
        # CRITICAL: Stores raw binary for ALL streams (both parsed and unparsed)
        # to ensure complete round-trip preservation
        self._raw_streams: dict[str, bytes] = {}
        # Streams whose sector chain could not be followed to its end, with
        # the reason; their readable bytes are kept in `_raw_streams`.
        self._unreadable_streams: list[tuple[str, str]] = []
        # Sections whose read failed on open, with the reason.
        self._section_read_failures: list[tuple[str, str]] = []
        self.union_name_records: tuple[PcbUnionNameRecord, ...] = ()
        self.smart_unions: tuple[PcbSmartUnionRecord, ...] = ()
        # CustomMaskShapes/Data: each pad's own shapes on its paste and
        # solder mask layers, read only.
        self.custom_mask_shapes: tuple[PcbCustomMaskShape, ...] = ()
        self._union_authoring_dirty: bool = False
        self._smart_union_authoring_dirty: bool = False
        self._modification_token: int = next(_MODIFICATION_TOKENS)
        # The bytes the board was read from and its token once read
        # (``from_bytes``): a Fab view binds an unmodified board's revision to
        # them and reads its records' states from them only after the board
        # is marked modified (``bind_source_revision``).
        self._source_bytes: bytes | None = None
        self._source_bytes_token: int | None = None
        self._source_bytes_sha256: str | None = None
        self.raw_custom_shapes_header: bytes | None = None
        self.raw_custom_shapes_data: bytes | None = None
        self._layer_kind_mapping_data = PcbLayerKindMapping.make_default()
        self.mechanical_layer_kinds: Mapping[int, MechanicalLayerKind] = (
            self._layer_kind_mapping_data.mapping
        )
        self._authoring_builder: Any | None = None
        # The document's one layer context, built on first use.
        self._layer_context: "PcbLayerContext | None" = None
        self._layer_context_key: int | None = None
        # The components' comment Texts and pad anchors, indexed once per
        # modification token (``_pick_place_index``).
        self._pick_place_index_cache: tuple[int, _PickPlaceIndex] | None = None
        self._source_counted_section_counts: dict[str, int] = {}
        self._source_counted_sections_needing_repair: set[str] = set()
        self._source_shapebased_regions_rewrite_safe: bool = True
        self._board_region_source_negative_evidence: (
            Literal["absent", "empty"] | None
        ) = None
        self._board_stack_declaration_source: _BoardStackDeclarationSource | None = None
        self._board_stack_declaration_source_complete = False

    def component_body_companion_index(self, ordinary_index: int) -> int | None:
        """Return the current analytic collection index for an unchanged Source body.

        Both indexes address current typed collections, not physical stream rows.
        No match returns None. Unproved, edited or ambiguous original context raises
        PcbComponentBodyCompanionError; invalid caller indexes raise TypeError or
        IndexError. This read query does not mutate or serialize the document.
        """
        return self._body_companion_source.companion_index(
            self,
            self.component_bodies,
            self.shapebased_component_bodies,
            ordinary_index,
        )

    def routing_context_parse_failures(
        self,
    ) -> tuple[PcbRoutingContextParseFailure, ...]:
        """Read original tolerated Nets/Classes/DifferentialPairs/Rules failures.

        Absent sections and tolerated tails remain admitted. An empty tuple means
        none of these four catches fired, not exhaustive validation of PCB bytes.
        Reading this evidence neither resets it nor changes the parsed objects.
        """
        return self._routing_context_failures

    @property
    def file_version_info(self) -> FileVersionInfo:
        """
        The `FileVersionInfo/Data` stream: the format changes the Altium that
        saved this board knew (its `format_generation`), and the newer
        features the board uses. Altium rebuilds it on every save and warns
        on open when it differs from its own; it never refuses. A missing or
        unreadable stream is reported in the result, never raised.
        """
        return decode_file_version_info(self._raw_streams.get("FileVersionInfo/Data"))

    def unreadable_streams(self) -> tuple[tuple[str, str], ...]:
        """
        Streams whose sector chain could not be followed to its end.

        Each is the stream path and the reason. The bytes the chain holds
        before the damage are kept and written back on save, so the stream is
        never left out.
        """
        return tuple(self._unreadable_streams)

    def board_region_source_presence(
        self,
    ) -> Literal["absent", "empty", "present", "unresolved"]:
        """Read current BoardRegions presence without serializing or reopening.

        An active authoring builder is unresolved because its BoardRegions owner
        is not mirrored into the typed list. Otherwise current typed records are
        present. Absent/empty require original live-OLE evidence of both missing
        companion entries or an exact four-byte zero Header and empty Data.
        Every other state is unresolved, including deletion from nonempty original
        source. Presence does not certify geometry or regional applicability.
        """
        if self._authoring_builder is not None:
            return "unresolved"
        if self.board_regions:
            return "present"
        return self._board_region_source_negative_evidence or "unresolved"

    def board_stack_declaration_evidence(self) -> PcbBoardStackSourceEvidence:
        """Read original Board6 declaration observations and their current binding.

        Negative rows require current, accounted original text. Authored, changed
        or projected board state remains unresolved. The query does not decode
        embedded data, reopen, serialize, or certify rigid/Fab applicability.
        """
        source = self._board_stack_declaration_source
        rows = source.declarations if source is not None else ()
        if self._authoring_builder is not None:
            return _unresolved_board_stack_source_evidence("authored_source", rows)
        if not self._board_stack_declaration_source_complete:
            return _unresolved_board_stack_source_evidence("unretained_source", rows)
        if source is None or not source.accounted:
            return _unresolved_board_stack_source_evidence(
                "board_text_unaccounted", rows
            )
        if not source.original_record:
            return _unresolved_board_stack_source_evidence("projected_board", rows)
        if (
            self.board is not source.board
            or _board_source_scalar_fields(source.board.raw_record) != source.fields
        ):
            return _unresolved_board_stack_source_evidence("changed_board", rows)
        return PcbBoardStackSourceEvidence("current", rows, None)

    def _profile_for_authoring_builder(self) -> "PcbDocBuildProfile":
        from .altium_pcbdoc_builder import PcbDocBuildProfile

        if self.filepath is not None and self.filepath.exists():
            return PcbDocBuildProfile.from_pcbdoc(self.filepath)
        if self._raw_streams:
            return PcbDocBuildProfile.from_raw_streams(self._raw_streams)
        return PcbDocBuildProfile.default()

    def _ensure_authoring_builder(self) -> Any:
        if self._authoring_builder is None:
            from .altium_pcbdoc_builder import PcbDocBuilder

            builder = PcbDocBuilder(profile=self._profile_for_authoring_builder())
            self._authoring_builder = builder
            self._share_rules_with_authoring_builder()
            # The builder writes this document's records, not its own parse
            # of the source, so unsaved edits to them are kept.
            builder._adopt_document_records(self)
        self._mirror_authoring_builder_state()
        return self._authoring_builder

    def _share_rules_with_authoring_builder(self) -> None:
        """Let the builder write this document's rule objects, so edits to them persist.

        The builder parses its own copy of the source rules. It also keeps the
        zero-length records this document skips, so the document's rules take
        the builder's nonempty slots in order.
        """
        from .altium_pcbdoc_builder import PcbDocRulesData

        builder = self._authoring_builder
        if builder is None:
            return
        records = list(builder.rules_data.records)
        slots = [index for index, rule in enumerate(records) if rule.raw_record_payload]
        if len(slots) != len(self.rules):
            return
        for slot, rule in zip(slots, self.rules):
            records[slot] = rule
        builder.rules_data = PcbDocRulesData(records=tuple(records))

    def mark_modified(self) -> None:
        """
        Record that this document's source records changed.

        The add, set, translate and union methods call this themselves. Call it
        after editing loaded records directly. An open `FabView` checks its
        bound source revision again on its next query only after this, and the
        SVG renderer's per-board caches are reused until it is called, by new
        views of this document as well as open ones.
        """
        self._modification_token = next(_MODIFICATION_TOKENS)

    def _mirror_authoring_builder_state(self) -> None:
        builder = self._authoring_builder
        if builder is None:
            return
        self.mark_modified()
        # An authoring edit can change the stack, a mechanical layer or the
        # layers primitives use; the layer context is rebuilt on next use.
        self._layer_context = None
        self.components = builder.components
        self.nets = builder.nets
        self.differential_pairs = builder.differential_pairs
        self.arcs = builder.arcs
        self.tracks = builder.tracks
        self.fills = builder.fills
        self.polygons = builder.polygons
        self.texts = builder.texts
        self.pads = builder.pads
        self.regions = builder.regions
        self.shapebased_regions = builder.shapebased_regions
        self.vias = builder.vias
        self.custom_shapes = builder.custom_shapes
        self.via_structures = list(getattr(builder, "via_structures", []))
        self.via_structure_links = list(getattr(builder, "via_structure_links", []))
        self.via_structure_manager_count = len(self.via_structures)
        self.via_structure_link_count = len(self.via_structure_links)
        self.extended_primitive_information = list(
            getattr(builder, "extended_primitive_information", [])
        )
        self.dimensions = builder.dimensions
        self.models = builder.models
        self.component_bodies = builder.component_bodies
        self.shapebased_component_bodies = builder.shapebased_component_bodies
        self.board = builder.board_data.board
        self.xsignals = parse_board_xsignals(builder.board_data.as_record_dict())
        self.xsignal_classes = [
            AltiumPcbNetClass.from_record(
                {
                    entry.key.upper(): entry.value
                    for entry in seg.entries
                    if entry.key is not None and entry.value is not None
                }
            )
            for seg in builder.signal_classes_data.records
        ]
        self._layer_kind_mapping_data = builder.layer_kind_mapping_data
        self.mechanical_layer_kinds = builder.mechanical_layer_kinds

    def _sync_from_saved_authoring_file(
        self,
        filepath: Path,
        *,
        verbose: bool,
    ) -> None:
        builder = self._authoring_builder
        parsed = self.from_file(filepath, verbose=verbose)
        self.__dict__.update(parsed.__dict__)
        self._authoring_builder = builder
        self._share_rules_with_authoring_builder()
        self._mirror_authoring_builder_state()

    def set_outline_vertices_mils(
        self,
        vertices_mils: Sequence[tuple[float, float]],
    ) -> None:
        """
        Replace the board outline with explicit polygon vertices in mils.

        Args:
            vertices_mils: Ordered board-outline vertices as `(x_mils, y_mils)`
                tuples. The outline is closed automatically when written.
        """
        self._ensure_authoring_builder().set_outline_vertices_mils(vertices_mils)
        self._mirror_authoring_builder_state()

    def set_board_outline(self, outline: AltiumBoardOutline) -> None:
        """
        Replace the board outline with line/arc outline geometry in mils.

        Args:
            outline: `AltiumBoardOutline` instance containing ordered outline
                vertices and optional cutouts.
        """
        self._ensure_authoring_builder().set_board_outline(outline)
        self._mirror_authoring_builder_state()

    def set_outline_rectangle_mils(
        self,
        left_mils: float,
        bottom_mils: float,
        right_mils: float,
        top_mils: float,
    ) -> None:
        """
        Set the board outline to an axis-aligned rectangle in mils.

        Args:
            left_mils: Left X coordinate in mils.
            bottom_mils: Bottom Y coordinate in mils.
            right_mils: Right X coordinate in mils.
            top_mils: Top Y coordinate in mils.
        """
        self._ensure_authoring_builder().set_outline_rectangle_mils(
            left_mils,
            bottom_mils,
            right_mils,
            top_mils,
        )
        self._mirror_authoring_builder_state()

    def set_outline_circle_mils(
        self,
        *,
        center_mils: PcbDocPointMils,
        diameter_mils: float,
        vertex_count: int = 64,
    ) -> None:
        """
        Approximate a circular board outline with a polygon in mils.

        Args:
            center_mils: Circle center as `(x_mils, y_mils)`.
            diameter_mils: Circle diameter in mils.
            vertex_count: Number of polygon vertices used for the approximation.
        """
        center = _coerce_pcbdoc_point_mils(center_mils, "center_mils")
        self._ensure_authoring_builder().set_outline_circle_mils(
            center_mils=center,
            diameter_mils=diameter_mils,
            vertex_count=vertex_count,
        )
        self._mirror_authoring_builder_state()

    def set_origin_mils(self, x_mils: float, y_mils: float) -> None:
        """
        Set the board origin in mils.

        Args:
            x_mils: Board origin X coordinate in mils.
            y_mils: Board origin Y coordinate in mils.
        """
        self._ensure_authoring_builder().set_origin_mils(x_mils, y_mils)
        self._mirror_authoring_builder_state()

    def set_origin_to_outline_lower_left(self) -> None:
        """
        Set the board origin to the lower-left bounds of the current outline.

        Raises:
            ValueError: If the board has no outline to anchor against.
        """
        self._ensure_authoring_builder().set_origin_to_outline_lower_left()
        self._mirror_authoring_builder_state()

    # The resolved-stack shims read the context of documents that own one.
    _is_layer_context_owner = True

    def layers(self) -> "PcbLayerContext":
        """
        Return this board's one layer context.

        The context resolves every layer, substack, board region and drill
        pair once; layer lookups, faces, mounts and via spans read from it.
        It is built on first use and cached for the document's modification
        token. Layer-stack, mechanical-layer and other authoring edits, and
        `mark_modified()` after a direct edit, rebuild it on next use.

        Returns:
            The board's `PcbLayerContext`.
        """
        key = self._modification_token
        if self._layer_context is None or self._layer_context_key != key:
            from .altium_pcb_layer_context import build_pcbdoc_layer_context

            self._layer_context = build_pcbdoc_layer_context(self)
            self._layer_context_key = key
        return self._layer_context

    def set_layer_stack_template(self, template: object) -> None:
        """
        Apply a named or explicit layer-stack template to this board.

        Args:
            template: Layer-stack template object or supported template name for
                the underlying PCB authoring builder.
        """
        self._ensure_authoring_builder().set_layer_stack_template(template)
        self._mirror_authoring_builder_state()

    def set_layer_stack_document(
        self,
        document: "AltiumLayerStackDocument",
    ) -> None:
        """
        Apply a typed layer-stack document to this board.

        Args:
            document: Source-aware layer-stack document for the underlying PCB
                authoring builder.
        """
        self._ensure_authoring_builder().set_layer_stack_document(document)
        self._mirror_authoring_builder_state()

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
            name: Optional display name. If omitted, Altium's default
                `Mechanical N` label is used.
            enabled: Whether the layer is enabled in the Board6 registry.
            used_by_prims: Optional explicit ``USEDBYPRIMS`` override for
                ``V9_CACHE_LAYER`` and ``LAYER_V8_`` rows.
        """
        self._ensure_authoring_builder().set_mechanical_layer(
            layer,
            name=name,
            enabled=enabled,
            used_by_prims=used_by_prims,
        )
        self._mirror_authoring_builder_state()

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
        self._mirror_authoring_builder_state()

    def remove_mechanical_layer_pairs_for(
        self,
        layers: Collection[int | str | PcbLayer],
    ) -> None:
        """Remove all ``MECHPAIR*`` records referencing any layer in ``layers`` and compact indices."""
        self._ensure_authoring_builder().remove_mechanical_layer_pairs_for(layers)
        self._mirror_authoring_builder_state()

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
        self._ensure_authoring_builder().set_mechanical_layer_kind(layer, kind)
        self._mirror_authoring_builder_state()

    def add_net(
        self,
        name: str,
        *,
        preferred_width_mils: float = 10.0,
        guid: uuid.UUID | None = None,
        unique_id: str | None = None,
    ) -> AltiumPcbNet:
        """
        Add or return a net by name.

        The returned record names the net to every `net=` argument, so a
        misspelled name cannot make a second net. An existing net keeps its
        spelling, width and identity.

        Args:
            name: Net name. Matching is case-insensitive after trimming.
            preferred_width_mils: Preferred routing width stored for new nets in
                mils.
            guid: Optional `PrimitiveGuids` GUID of a new net (type 0x0208,
                one row per net as Altium saves them); derived when omitted
                or zero.
            unique_id: Optional Nets6 `UNIQUEID` of a new net, kept as given;
                derived when omitted or empty.

        Returns:
            The existing or newly authored `AltiumPcbNet` record.
        """
        builder = self._ensure_authoring_builder()
        builder.add_net(
            name,
            preferred_width_mils=preferred_width_mils,
            guid=guid,
            unique_id=unique_id,
        )
        self._mirror_authoring_builder_state()
        normalized = name.strip().upper()
        for net in self.nets:
            if net.name.strip().upper() == normalized:
                return net
        raise RuntimeError(f"Failed to add net: {name}")

    def add_differential_pair(
        self,
        *,
        name: str,
        positive_net_name: str,
        negative_net_name: str,
        gather_control: bool = False,
        create_missing_nets: bool = True,
        unique_id: str | None = None,
    ) -> AltiumPcbDifferentialPair:
        """
        Add or update a PCB differential-pair object.

        Args:
            name: Pair object name, such as `USB_D` or `TX0`.
            positive_net_name: Positive member net name.
            negative_net_name: Negative member net name.
            gather_control: Raw Altium gather-control flag for uncoupled
                differential-pair fanout handling.
            create_missing_nets: When true, missing referenced nets are added
                to `Nets6/Data` before the pair is authored.
            unique_id: Optional DifferentialPairs6 `UNIQUEID` of a new pair,
                kept as given; derived when omitted or empty. A pair the board
                already holds keeps its own, and a different one given for it
                is named in a `UserWarning`.

        Returns:
            The authored or updated `AltiumPcbDifferentialPair`.
        """
        builder = self._ensure_authoring_builder()
        builder.add_differential_pair(
            name=name,
            positive_net_name=positive_net_name,
            negative_net_name=negative_net_name,
            gather_control=gather_control,
            create_missing_nets=create_missing_nets,
            unique_id=unique_id,
        )
        self._mirror_authoring_builder_state()
        pair = self.get_differential_pair(name)
        if pair is None:
            raise RuntimeError(f"Failed to add differential pair: {name}")
        return pair

    def add_embedded_model(
        self,
        *,
        name: str,
        model_data: bytes,
        model_id: str | None = None,
        rotation_x_degrees: float = 0.0,
        rotation_y_degrees: float = 0.0,
        rotation_z_degrees: float = 0.0,
        z_offset_mils: float = 0.0,
        checksum: int | None = None,
        model_source: str = "Undefined",
        data_is_compressed: bool = False,
    ) -> AltiumPcbModel:
        """
        Add an embedded 3D model payload to this board.

        When `checksum` is omitted, the checksum is computed with Altium's
        native byte-weighted model checksum algorithm. Pass `checksum` only
        when preserving source metadata exactly during a copy workflow.

        Args:
            name: Model filename stored in `Models/Data`, commonly `.step` or
                `.stp`.
            model_data: Model payload bytes. Pass uncompressed bytes by default,
                or zlib-compressed `Models/<n>` payload bytes when
                `data_is_compressed=True`.
            model_id: Optional model GUID. A new GUID is generated when omitted.
            rotation_x_degrees: Default model X-axis rotation in degrees.
            rotation_y_degrees: Default model Y-axis rotation in degrees.
            rotation_z_degrees: Default model Z-axis rotation in degrees.
            z_offset_mils: Default model Z offset in mils.
            checksum: Optional native checksum override.
            model_source: Altium model source string.
            data_is_compressed: True when `model_data` is already compressed.

        Returns:
            The authored embedded model metadata object.
        """
        builder = self._ensure_authoring_builder()
        model = builder.add_embedded_model(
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
        self._mirror_authoring_builder_state()
        return model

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
        model_2d_mils: PcbDocPointMils = (0.0, 0.0),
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
        guid: uuid.UUID | None = None,
    ) -> AltiumPcbComponentBody:
        """
        Add a free board-level 3D component body using mil-unit geometry.

        `guid` is the body's `PrimitiveGuids` GUID, shared by its two
        records; derived when omitted or zero.

        This low-level public helper maps directly to Altium's component-body
        record. Use `add_extruded_3d_body(...)` for a generic extruded solid and
        `add_embedded_3d_model(...)` for a STEP-backed body.

        Args:
            outline_points_mils: Board-local 2D projection polygon vertices in
                mils.
            layer: `PcbLayerRef`, semantic token, `PcbLayer`, or legacy/TV6
                layer integer id. Raw integers remain legacy-only.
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
        model_2d_x_mils, model_2d_y_mils = _coerce_pcbdoc_point_mils(
            model_2d_mils, "model_2d_mils"
        )
        body = build_authored_component_body(
            outline_points_mils=outline_points_mils,
            layer=layer,
            overall_height_mils=overall_height_mils,
            standoff_height_mils=standoff_height_mils,
            cavity_height_mils=cavity_height_mils,
            body_projection=body_projection,
            model=model,
            model_2d_mils=(model_2d_x_mils, model_2d_y_mils),
            model_2d_rotation_degrees=model_2d_rotation_degrees,
            model_3d_rotx_degrees=model_3d_rotx_degrees,
            model_3d_roty_degrees=model_3d_roty_degrees,
            model_3d_rotz_degrees=model_3d_rotz_degrees,
            model_3d_dz_mils=model_3d_dz_mils,
            model_checksum=model_checksum,
            identifier=identifier or _pcbdoc_ascii_identifier(name),
            name=name,
            body_color_3d=body_color_3d,
            body_opacity_3d=body_opacity_3d,
            model_type=model_type,
            model_source=model_source,
            model_free_model_type=model_type,
        )

        builder = self._ensure_authoring_builder()
        builder.add_component_body(body, guid=guid)
        self._mirror_authoring_builder_state()
        return self.component_bodies[-1]

    def add_component_body_rectangle(
        self,
        *,
        left_mils: float,
        bottom_mils: float,
        right_mils: float,
        top_mils: float,
        **kwargs: Unpack[_ComponentBodyRectangleKwargs],
    ) -> AltiumPcbComponentBody:
        """
        Add a rectangular free 3D component body using mil-unit bounds.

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
        return self.add_component_body(
            outline_points_mils=[
                (left_mils, bottom_mils),
                (right_mils, bottom_mils),
                (right_mils, top_mils),
                (left_mils, top_mils),
            ],
            **kwargs,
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
        Add a free generic extruded 3D body to this board.

        Args:
            outline_points_mils: Polygon vertices for the 2D projection in mils.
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
        body.model_extruded_min_z = _pcbdoc_mils_to_internal(standoff_height_mils)
        body.model_extruded_max_z = _pcbdoc_mils_to_internal(overall_height_mils)
        self._ensure_authoring_builder().component_bodies[
            -1
        ].model_extruded_min_z = body.model_extruded_min_z
        self._ensure_authoring_builder().component_bodies[
            -1
        ].model_extruded_max_z = body.model_extruded_max_z
        self._ensure_authoring_builder().shapebased_component_bodies[
            -1
        ].model_extruded_min_z = body.model_extruded_min_z
        self._ensure_authoring_builder().shapebased_component_bodies[
            -1
        ].model_extruded_max_z = body.model_extruded_max_z
        self._mirror_authoring_builder_state()
        return self.component_bodies[-1]

    def add_embedded_3d_model(
        self,
        model: AltiumPcbModel,
        *,
        overall_height_mils: float | None = None,
        bounds_mils: PcbDocBoundsMils | None = None,
        projection_outline_mils: Sequence[PcbDocPointMils] | None = None,
        layer: PcbLayerLike = PcbLayer.MECHANICAL_1,
        side: PcbBodyProjection = PcbBodyProjection.TOP,
        location_mils: PcbDocPointMils = (0.0, 0.0),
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

        If neither `bounds_mils` nor `projection_outline_mils` is supplied, the
        rectangular projection is inferred from the embedded STEP payload
        through `wn-geometer`. `location_mils` and rotation arguments are
        applied to inferred projection geometry. Explicit projection geometry is
        written as supplied. If STEP bounds cannot be computed on the current
        host, the projection falls back to an axis-aligned rectangle around all
        SMD and through-hole pads on the board.

        Args:
            model: `AltiumPcbModel` returned by `add_embedded_model(...)`.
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

        location_x_mils, location_y_mils = _coerce_pcbdoc_point_mils(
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
                            "Cannot infer STEP model bounds and this board "
                            "has no SMD/through-hole pads for fallback bounds."
                        ) from exc
                    bounds_mils = pad_bounds
                    log.warning(
                        "Falling back to board pad bounds for %s after STEP "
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
            left_mils, bottom_mils, right_mils, top_mils = _coerce_pcbdoc_bounds_mils(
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
                _coerce_pcbdoc_point_mils(point, "projection_outline_mils vertex")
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

    def add_component(
        self,
        *,
        designator: str,
        footprint: str,
        position_mils: PcbDocPointMils,
        layer: str | PcbLayer | int = "TOP",
        rotation_degrees: float = 0.0,
        source_footprint_library: str | Path = "",
        name_on: bool = True,
        comment_on: bool = False,
        name_auto_position: PcbTextAutoposition | None = None,
        comment_auto_position: PcbTextAutoposition | None = None,
        description: str = "",
        parameters: dict[str, str] | None = None,
        unique_id: str | None = None,
        channel_offset: int | None = None,
        source_designator: str | None = None,
        source_unique_id: str = "",
        source_hierarchical_path: str = "",
        source_component_library: str = "",
        source_component_library_identifier_kind: PcbLibIdentifierKind | None = None,
        source_component_library_identifier: str = "",
        source_lib_reference: str = "",
        footprint_description: str = "",
        lock_strings: bool | None = None,
        enable_pin_swapping: bool | None = None,
        enable_part_swapping: bool | None = None,
        jumpers_visible: bool | None = True,
        guid: uuid.UUID | None = None,
        locked: bool = False,
    ) -> AltiumPcbComponent:
        """
        Add a component placement record without placing footprint primitives.

        Use `add_component_from_pcblib(...)` for the common workflow where the
        footprint pads, tracks, text, and models should be placed with the
        component.

        Args:
            designator: Component designator, for example `"U1"` or `"R10"`.
            footprint: Footprint pattern name stored on the component.
            position_mils: Component origin as `(x_mils, y_mils)`.
            layer: Placement layer/side, commonly `PcbLayer.TOP`,
                `PcbLayer.BOTTOM`, `"TOP"`, or `"BOTTOM"`.
            rotation_degrees: Component rotation in degrees.
            source_footprint_library: Optional source PcbLib path/name metadata.
            name_on: Whether the designator text is visible.
            comment_on: Whether the comment/value text is visible.
            name_auto_position: Optional designator `PcbTextAutoposition`.
            comment_auto_position: Optional comment `PcbTextAutoposition`.
            description: Optional component description.
            parameters: Optional component parameter dictionary.
            unique_id: Optional native component unique ID. Generated when
                omitted by the underlying authoring flow.
            channel_offset: Optional hierarchical/repeated-channel instance id.
            source_designator: Optional original schematic designator. Defaults
                to `designator` when omitted.
            source_unique_id: Optional schematic source unique-id path.
            source_hierarchical_path: Optional schematic hierarchy/channel path.
            source_component_library: Optional source component library name.
            source_component_library_identifier_kind: Optional Altium source
                component-library identifier kind.
            source_component_library_identifier: Optional source component
                library identifier.
            source_lib_reference: Optional source component library reference.
            footprint_description: Optional source footprint description.
            lock_strings: Optional component string-lock flag.
            enable_pin_swapping: Optional component pin-swapping flag.
            enable_part_swapping: Optional component part-swapping flag.
            jumpers_visible: Optional component jumper-visibility flag.
            guid: Optional `PrimitiveGuids` GUID (type 0x0309); derived when
                omitted or zero.
            locked: Whether the component is locked, saved as `LOCKED`.

        Returns:
            The authored `AltiumPcbComponent` placement record.
        """
        builder = self._ensure_authoring_builder()
        component_index = builder.add_component(
            designator=designator,
            footprint=footprint,
            position_mils=_coerce_pcbdoc_point_mils(position_mils, "position_mils"),
            layer=layer,
            rotation_degrees=rotation_degrees,
            source_footprint_library=str(source_footprint_library),
            name_on=name_on,
            comment_on=comment_on,
            name_auto_position=name_auto_position,
            comment_auto_position=comment_auto_position,
            description=description,
            parameters=parameters,
            unique_id=unique_id,
            channel_offset=channel_offset,
            source_designator=source_designator,
            source_unique_id=source_unique_id,
            source_hierarchical_path=source_hierarchical_path,
            source_component_library=source_component_library,
            source_component_library_identifier_kind=source_component_library_identifier_kind,
            source_component_library_identifier=source_component_library_identifier,
            source_lib_reference=source_lib_reference,
            footprint_description=footprint_description,
            lock_strings=lock_strings,
            enable_pin_swapping=enable_pin_swapping,
            enable_part_swapping=enable_part_swapping,
            jumpers_visible=jumpers_visible,
            guid=guid,
            locked=locked,
        )
        self._mirror_authoring_builder_state()
        return self.components[component_index]

    def add_component_from_pcblib(
        self,
        footprint: object,
        *,
        designator: str,
        position_mils: PcbDocPointMils,
        layer: str | PcbLayer | int = "TOP",
        rotation_degrees: float = 0.0,
        source_footprint_library: str | Path = "",
        comment_text: str | None = None,
        comment_visible: bool = False,
        component_parameters: dict[str, str] | None = None,
        pad_nets: dict[str, str] | None = None,
        source_pcblib: object | None = None,
    ) -> AltiumPcbComponent:
        """
        Place a PcbLib footprint and return the live component record.

        Args:
            footprint: `AltiumPcbFootprint` to place.
            designator: Component designator.
            position_mils: Component origin as `(x_mils, y_mils)`.
            layer: Placement side/layer, commonly `"TOP"` or `"BOTTOM"`.
            rotation_degrees: Component rotation in degrees.
            source_footprint_library: Optional source library path string.
            comment_text: Optional comment/value text to place.
            comment_visible: Whether the placed comment text is visible.
            component_parameters: Optional component parameter dictionary.
            pad_nets: Optional mapping from pad designator to net name.
            source_pcblib: Optional source library object for embedded model copy.

        Returns:
            The authored `AltiumPcbComponent` placement record.
        """
        if not source_footprint_library and source_pcblib is not None:
            library_path = getattr(source_pcblib, "filepath", None)
            if library_path:
                source_footprint_library = str(library_path)

        builder = self._ensure_authoring_builder()
        component_index = builder.place_footprint(
            footprint,
            designator=designator,
            position_mils=_coerce_pcbdoc_point_mils(position_mils, "position_mils"),
            layer=layer,
            rotation_degrees=rotation_degrees,
            source_footprint_library=str(source_footprint_library),
            comment_text=comment_text,
            comment_visible=comment_visible,
            component_parameters=component_parameters,
            pad_nets=pad_nets,
            source_pcblib=source_pcblib,
        )
        self._mirror_authoring_builder_state()
        return self.components[component_index]

    def place_component(
        self,
        footprint: "AltiumPcbFootprint",
        *,
        designator: str,
        position_mils: PcbDocPointMils,
        layer: str | PcbLayer | int = "TOP",
        rotation_degrees: float = 0.0,
        source_footprint_library: str | Path = "",
        comment_text: str | None = None,
        comment_visible: bool = False,
        component_parameters: dict[str, str] | None = None,
        source_pcblib: "AltiumPcbLib | None" = None,
        guid: uuid.UUID | None = None,
        unique_id: str | None = None,
        pads: Sequence[PcbPadOccurrence | None] = (),
        members: Sequence[PcbMemberOccurrence] = (),
        pad_nets: Mapping[str, AltiumPcbNet | str] | None = None,
        locked_vias: Sequence[int] = (),
    ) -> PcbPlacedComponent:
        """
        Place a PcbLib footprint, each member with its own net and identity.

        The footprint is placed as `add_component_from_pcblib` places it. Each
        pad takes its `PcbPadOccurrence` at the footprint's pad index (its net,
        GUID, unique ID and custom-body GUIDs), and each other member its
        `PcbMemberOccurrence` (its GUID, and its net for copper). A pad whose
        occurrence gives no net takes `pad_nets`' net for its number if it is
        a copper pad: Altium saves one component's copper pads of one number
        on one net, and netless paste and solder pads beside them; a pad's
        occurrence net overrides it. A net given by name that the board does
        not hold is added, as `add_pad(net=)` adds one. A custom pad's
        `body_guids` go with its bodies in the footprint's body order. The
        component always saves a designator and a comment
        Text, as Altium adds both to a component that has neither (and names
        it after the designator Text it adds); `comment_text` defaults to
        Altium's `Comment`. Every net and occurrence is checked before
        anything is added.

        Args:
            footprint: `AltiumPcbFootprint` to place.
            designator: Component designator.
            position_mils: Component origin as `(x_mils, y_mils)`.
            layer: Placement side, commonly `"TOP"` or `"BOTTOM"`.
            rotation_degrees: Component rotation in degrees.
            source_footprint_library: Optional source library path string.
            comment_text: The comment Text's content; `Comment` when omitted.
            comment_visible: Whether the comment Text is shown.
            component_parameters: Optional component parameter dictionary.
            source_pcblib: Optional source library for embedded model copy.
            guid: The component's `PrimitiveGuids` GUID; derived when omitted.
            unique_id: The component's `UNIQUEID`; derived when omitted.
            pads: Pad occurrences at the footprint's pad indexes; `None` or a
                missing entry takes none.
            members: Occurrences of other members by kind and index.
            pad_nets: Nets by pad number, for every copper pad of the
                number without an occurrence net.
            locked_vias: The footprint's vias, by index, placed locked; every
                other is placed unlocked.

        Returns:
            A `PcbPlacedComponent` of live records at the footprint's indexes.
        """
        if not source_footprint_library and source_pcblib is not None:
            library_path = getattr(source_pcblib, "filepath", None)
            if library_path:
                source_footprint_library = str(library_path)
        builder = self._ensure_authoring_builder()
        placed = builder.place_component(
            footprint,
            designator=designator,
            position_mils=_coerce_pcbdoc_point_mils(position_mils, "position_mils"),
            layer=layer,
            rotation_degrees=rotation_degrees,
            source_footprint_library=str(source_footprint_library),
            comment_text=comment_text,
            comment_visible=comment_visible,
            component_parameters=component_parameters,
            source_pcblib=source_pcblib,
            guid=guid,
            unique_id=unique_id,
            pads=pads,
            members=members,
            pad_nets=pad_nets,
            locked_vias=locked_vias,
        )
        self._mirror_authoring_builder_state()
        return placed

    def add_track(
        self,
        start_mils: PcbDocPointMils,
        end_mils: PcbDocPointMils,
        *,
        width_mils: float,
        layer: PcbLayerLike = "Top Layer",
        net: str | AltiumPcbNet | None = None,
        component_index: int | None = None,
        solder_mask_expansion_mils: float | None = None,
        paste_mask_expansion_mils: float | None = None,
        guid: uuid.UUID | None = None,
    ) -> AltiumPcbTrack:
        """
        Add a track segment using mil-unit endpoints and width.

        Args:
            start_mils: Track start as `(x_mils, y_mils)`.
            end_mils: Track end as `(x_mils, y_mils)`.
            width_mils: Track width in mils.
            layer: `PcbLayerRef`, semantic token, `PcbLayer`, or legacy/TV6
                layer integer id. Raw integers remain legacy-only.
            net: Optional net: an `AltiumPcbNet` of this board, or a name,
                created if needed.
            component_index: Optional owning component index into `components`.
            solder_mask_expansion_mils: Legacy compatibility value in mils;
                not a verified manual solder-mask policy writer.
            paste_mask_expansion_mils: Legacy compatibility value in mils;
                not a verified manual paste-mask policy writer.
            guid: Optional `PrimitiveGuids` GUID; derived when omitted or
                zero. A GUID another record holds is kept, as Altium keeps
                it, with a `UserWarning`.

        Returns:
            The authored `AltiumPcbTrack` record.
        """
        builder = self._ensure_authoring_builder()
        builder.add_track(
            _coerce_pcbdoc_point_mils(start_mils, "start_mils"),
            _coerce_pcbdoc_point_mils(end_mils, "end_mils"),
            width_mils=width_mils,
            layer=layer,
            net=net,
            component_index=component_index,
            solder_mask_expansion_mils=solder_mask_expansion_mils,
            paste_mask_expansion_mils=paste_mask_expansion_mils,
            guid=guid,
        )
        self._mirror_authoring_builder_state()
        return self.tracks[-1]

    def add_arc(
        self,
        *,
        center_mils: PcbDocPointMils,
        radius_mils: float,
        start_angle_degrees: float,
        end_angle_degrees: float,
        width_mils: float,
        layer: PcbLayerLike = "Top Layer",
        net: str | AltiumPcbNet | None = None,
        component_index: int | None = None,
        solder_mask_expansion_mils: float | None = None,
        paste_mask_expansion_mils: float | None = None,
        guid: uuid.UUID | None = None,
    ) -> AltiumPcbArc:
        """
        Add a circular arc using mil units and degree angles.

        Args:
            center_mils: Arc center as `(x_mils, y_mils)`.
            radius_mils: Arc radius in mils.
            start_angle_degrees: Start angle in degrees.
            end_angle_degrees: End angle in degrees.
            width_mils: Arc stroke width in mils.
            layer: `PcbLayerRef`, semantic token, `PcbLayer`, or legacy/TV6
                layer integer id. Raw integers remain legacy-only.
            net: Optional net: an `AltiumPcbNet` of this board, or a name,
                created if needed.
            component_index: Optional owning component index into `components`.
            solder_mask_expansion_mils: Legacy compatibility value in mils;
                not a verified manual solder-mask policy writer.
            paste_mask_expansion_mils: Legacy compatibility value in mils;
                not a verified manual paste-mask policy writer.
            guid: Optional `PrimitiveGuids` GUID; derived when omitted or
                zero. A GUID another record holds is kept, as Altium keeps
                it, with a `UserWarning`.

        Returns:
            The authored `AltiumPcbArc` record.
        """
        builder = self._ensure_authoring_builder()
        builder.add_arc(
            center_mils=_coerce_pcbdoc_point_mils(center_mils, "center_mils"),
            radius_mils=radius_mils,
            start_angle=start_angle_degrees,
            end_angle=end_angle_degrees,
            width_mils=width_mils,
            layer=layer,
            net=net,
            component_index=component_index,
            solder_mask_expansion_mils=solder_mask_expansion_mils,
            paste_mask_expansion_mils=paste_mask_expansion_mils,
            guid=guid,
        )
        self._mirror_authoring_builder_state()
        return self.arcs[-1]

    def add_fill(
        self,
        corner1_mils: PcbDocPointMils,
        corner2_mils: PcbDocPointMils,
        *,
        rotation_degrees: float = 0.0,
        layer: PcbLayerLike = "Top Layer",
        net: str | AltiumPcbNet | None = None,
        solder_mask_expansion_mils: float | None = None,
        paste_mask_expansion_mils: float | None = None,
        guid: uuid.UUID | None = None,
    ) -> AltiumPcbFill:
        """
        Add a rectangular fill using opposite mil-unit corners.

        Args:
            corner1_mils: First fill corner as `(x_mils, y_mils)`.
            corner2_mils: Opposite fill corner as `(x_mils, y_mils)`.
            rotation_degrees: Fill rotation in degrees.
            layer: `PcbLayerRef`, semantic token, `PcbLayer`, or legacy/TV6
                layer integer id. Raw integers remain legacy-only.
            net: Optional net: an `AltiumPcbNet` of this board, or a name,
                created if needed.
            solder_mask_expansion_mils: Legacy compatibility value in mils;
                not a verified manual solder-mask policy writer.
            paste_mask_expansion_mils: Legacy compatibility value in mils;
                not a verified manual paste-mask policy writer.
            guid: Optional `PrimitiveGuids` GUID; derived when omitted or
                zero. A GUID another record holds is kept, as Altium keeps
                it, with a `UserWarning`.

        Returns:
            The authored `AltiumPcbFill` record.
        """
        builder = self._ensure_authoring_builder()
        builder.add_fill(
            _coerce_pcbdoc_point_mils(corner1_mils, "corner1_mils"),
            _coerce_pcbdoc_point_mils(corner2_mils, "corner2_mils"),
            rotation_degrees=rotation_degrees,
            layer=layer,
            net=net,
            solder_mask_expansion_mils=solder_mask_expansion_mils,
            paste_mask_expansion_mils=paste_mask_expansion_mils,
            guid=guid,
        )
        self._mirror_authoring_builder_state()
        return self.fills[-1]

    def add_text(
        self,
        *,
        text: str,
        position_mils: PcbDocPointMils,
        height_mils: float,
        layer: PcbLayerLike = PcbLayer.TOP_OVERLAY,
        rotation_degrees: float = 0.0,
        stroke_width_mils: float = 10.0,
        font_kind: str | PcbTextKind = PcbTextKind.STROKE,
        stroke_font_type: int | str = "default",
        font_name: str = "Arial",
        bold: bool = False,
        italic: bool = False,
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
        barcode_kind: int | PcbBarcodeKind = PcbBarcodeKind.CODE_39,
        barcode_render_mode: int | PcbBarcodeRenderMode = (
            PcbBarcodeRenderMode.BY_FULL_WIDTH
        ),
        barcode_full_size_mils: tuple[float, float] | None = None,
        barcode_margin_mils: tuple[float, float] = (
            PCB_TEXT_BARCODE_MARGIN_MILS,
            PCB_TEXT_BARCODE_MARGIN_MILS,
        ),
        barcode_min_width_mils: float = 0.0,
        barcode_show_text: bool = True,
        barcode_inverted: bool = True,
        component_index: int | None = None,
        guid: uuid.UUID | None = None,
    ) -> AltiumPcbText:
        """
        Add PCB text using mil units.

        `font_kind` accepts `"stroke"`, `"truetype"`, or `"barcode"`.
        Barcode sizing and inverted-text margins are also in mils.
        `is_frame=True` creates Altium multiline text and requires
        `frame_size_mils=(width_mils, height_mils)`.

        Args:
            text: Text content. Use CRLF (`\\r\\n`) line breaks for text
                frames.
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
            font_kind: `PcbTextKind` or equivalent string.
            stroke_font_type: Stroke font family label or native id. Accepted
                values are `"default"`/1, `"sans-serif"`/2, and `"serif"`/3.
            font_name: TrueType or stroke font family name.
            bold: Enable bold style for TrueType text.
            italic: Enable italic style for TrueType text.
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
            barcode_kind: `PcbBarcodeKind` symbology for barcode text.
            barcode_render_mode: `PcbBarcodeRenderMode` sizing mode.
            barcode_full_size_mils: Barcode full `(width_mils, height_mils)`.
            barcode_margin_mils: Barcode margin `(x_mils, y_mils)`.
            barcode_min_width_mils: Minimum barcode bar width in mils.
            barcode_show_text: Show human-readable barcode text.
            barcode_inverted: Render inverted barcode foreground/background.
            guid: Optional `PrimitiveGuids` GUID; derived when omitted or
                zero. A GUID another record holds is kept, as Altium keeps
                it, with a `UserWarning`.

        Returns:
            The authored `AltiumPcbText` record.
        """
        builder = self._ensure_authoring_builder()
        builder.add_text(
            text=text,
            position_mils=_coerce_pcbdoc_point_mils(position_mils, "position_mils"),
            height_mils=height_mils,
            layer=layer,
            rotation_degrees=rotation_degrees,
            stroke_width_mils=stroke_width_mils,
            font_kind=font_kind,
            stroke_font_type=stroke_font_type,
            font_name=font_name,
            bold=bold,
            italic=italic,
            is_comment=is_comment,
            is_designator=is_designator,
            is_mirrored=is_mirrored,
            is_inverted=is_inverted,
            inverted_margin_mils=inverted_margin_mils,
            use_inverted_rectangle=use_inverted_rectangle,
            inverted_rectangle_size_mils=inverted_rectangle_size_mils,
            is_frame=is_frame,
            frame_size_mils=frame_size_mils,
            text_justification=text_justification,
            barcode_kind=barcode_kind,
            barcode_render_mode=barcode_render_mode,
            barcode_full_size_mils=barcode_full_size_mils,
            barcode_margin_mils=barcode_margin_mils,
            barcode_min_width_mils=barcode_min_width_mils,
            barcode_show_text=barcode_show_text,
            barcode_inverted=barcode_inverted,
            component_index=component_index,
            guid=guid,
        )
        self._mirror_authoring_builder_state()
        return self.texts[-1]

    def add_pad(
        self,
        *,
        designator: str,
        position_mils: PcbDocPointMils,
        width_mils: float,
        height_mils: float,
        layer: PcbLayerLike = PcbLayer.TOP,
        shape: int | str | PadShape = PadShape.RECTANGLE,
        rotation_degrees: float = 0.0,
        hole_size_mils: float = 0.0,
        plated: bool | None = None,
        net: str | AltiumPcbNet | None = None,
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
        pin_package_length_mils: float | None = None,
        propagation_delay_ps: float | None = None,
        guid: uuid.UUID | None = None,
        unique_id: str | None = None,
        is_locked: bool = False,
    ) -> AltiumPcbPad:
        """
        Add a pad using mil-unit center and size.

        `shape=PadShape.ROUNDED_RECTANGLE` writes Altium's native
        alternate-shape encoding; use `corner_radius_percent` to override the
        default 50% corner radius. `slot_length_mils` creates a slotted hole
        and requires `hole_size_mils`.

        `solder_mask_expansion_mils` and `paste_mask_expansion_mils` set manual
        mask expansion values when provided. Pass `0.0` for explicit zero
        expansion.

        Supplying any `top_*`, `mid_*`, or `bottom_*` pad-body override writes
        native local-stack mode (`pad_mode=1`). Omitted local-stack values
        inherit the base `shape`, `width_mils`, and `height_mils`.

        Args:
            designator: Pad designator text, for example `"1"`.
            position_mils: Pad center as `(x_mils, y_mils)`.
            width_mils: Pad X size in mils.
            height_mils: Pad Y size in mils.
            layer: `PcbLayerRef`, semantic token, `PcbLayer`, or legacy/TV6
                layer integer id. Raw integers remain legacy-only. Use
                `PcbLayer.MULTI_LAYER` for through-hole pads.
            shape: `PadShape` or native pad shape id.
            rotation_degrees: Pad rotation in degrees.
            hole_size_mils: Drill diameter in mils. Use 0 for SMT pads.
            plated: Optional plated-through flag. When omitted, a pad with a
                hole is plated and one without is not.
            net: Optional net: an `AltiumPcbNet` of this board, or a name,
                created if needed.
            corner_radius_percent: Rounded-rectangle corner radius percentage.
                Fractional values (for example `18.181818`) are preserved
                exactly via the CornerRadiusChamfer lane for top/bottom pads.
            top_shape: Optional top-layer pad body shape override.
            top_width_mils: Optional top-layer pad body X size in mils.
            top_height_mils: Optional top-layer pad body Y size in mils.
            mid_shape: Optional internal-layer pad body shape override.
            mid_width_mils: Optional internal-layer pad body X size in mils.
            mid_height_mils: Optional internal-layer pad body Y size in mils.
            bottom_shape: Optional bottom-layer pad body shape override.
            bottom_width_mils: Optional bottom-layer pad body X size in mils.
            bottom_height_mils: Optional bottom-layer pad body Y size in mils.
            pad_mode: Optional native pad mode. Use `1` for local-stack pads.
            slot_length_mils: Optional total slot length in mils.
            slot_rotation_degrees: Slot rotation in degrees.
            hole_shape: Drill shape: `"round"`, `"square"`, or `"slot"`.
                Slots also require `slot_length_mils`.
            solder_mask_expansion: Optional `PcbMaskExpansion`, mode string, or
                native mode id for solder-mask expansion.
            solder_mask_expansion_mode: Optional solder-mask mode string/id:
                `"none"`, `"rule"`, or `"manual"`.
            solder_mask_expansion_mils: Optional manual solder-mask expansion
                in mils.
            paste_mask_expansion: Optional `PcbMaskExpansion`, mode string, or
                native mode id for paste-mask expansion.
            paste_mask_expansion_mode: Optional paste-mask mode string/id:
                `"none"`, `"rule"`, or `"manual"`.
            paste_mask_expansion_mils: Optional manual paste-mask expansion in
                mils.
            hole_positive_tolerance_mils: Optional upper drill-hole tolerance
                in mils. If either tolerance is supplied, an omitted side is
                written as 0 mil.
            hole_negative_tolerance_mils: Optional lower drill-hole tolerance
                magnitude in mils. If either tolerance is supplied, an omitted
                side is written as 0 mil.
            is_test_fab_top: Top-side fabrication testpoint flag.
            is_test_fab_bottom: Bottom-side fabrication testpoint flag.
            is_assy_testpoint_top: Top-side assembly testpoint flag.
            is_assy_testpoint_bottom: Bottom-side assembly testpoint flag.
            solder_mask_expansion_bottom_mils: Optional signed bottom-side
                solder-mask expansion in mils, saved separately from the top's
                as Altium saves one. When omitted, the bottom side takes the
                top's expansion.
            guid: Optional `PrimitiveGuids` GUID; derived when omitted or
                zero. A GUID another record holds is kept, as Altium keeps
                it, with a `UserWarning`.
            unique_id: Optional `UniqueIDPrimitiveInformation` ID, kept as
                given (any length, case or character but a pipe or NUL);
                derived when omitted or empty.
            is_locked: Save the pad locked.

        Returns:
            The authored `AltiumPcbPad` record.
        """
        builder = self._ensure_authoring_builder()
        builder.add_pad(
            designator=designator,
            position_mils=_coerce_pcbdoc_point_mils(position_mils, "position_mils"),
            width_mils=width_mils,
            height_mils=height_mils,
            layer=layer,
            shape=shape,
            rotation_degrees=rotation_degrees,
            hole_size_mils=hole_size_mils,
            plated=plated,
            net=net,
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
            slot_length_mils=slot_length_mils,
            slot_rotation_degrees=slot_rotation_degrees,
            hole_shape=hole_shape,
            solder_mask_expansion=solder_mask_expansion,
            solder_mask_expansion_mode=solder_mask_expansion_mode,
            solder_mask_expansion_mils=solder_mask_expansion_mils,
            paste_mask_expansion=paste_mask_expansion,
            paste_mask_expansion_mode=paste_mask_expansion_mode,
            paste_mask_expansion_mils=paste_mask_expansion_mils,
            hole_positive_tolerance_mils=hole_positive_tolerance_mils,
            hole_negative_tolerance_mils=hole_negative_tolerance_mils,
            is_test_fab_top=is_test_fab_top,
            is_test_fab_bottom=is_test_fab_bottom,
            is_assy_testpoint_top=is_assy_testpoint_top,
            is_assy_testpoint_bottom=is_assy_testpoint_bottom,
            solder_mask_expansion_bottom_mils=solder_mask_expansion_bottom_mils,
            jumper_id=jumper_id,
            pin_package_length_mils=pin_package_length_mils,
            propagation_delay_ps=propagation_delay_ps,
            guid=guid,
            unique_id=unique_id,
        )
        self._mirror_authoring_builder_state()
        pad = self.pads[-1]
        pad.is_locked = is_locked
        return pad

    def add_xsignal(
        self,
        name: str,
        pins: Sequence[str],
        *,
        pin_unique_ids: Sequence[str] = (),
        color: int | None = None,
        override_color_for_draw: bool = False,
        guid: str | None = None,
    ) -> AltiumPcbXSignal:
        """Add or replace an xSignal (`Board6/Data` `PINPAIR*` entry)."""
        from .altium_pcbdoc_builder import _validate_and_build_xsignal

        xs = _validate_and_build_xsignal(
            name=name,
            pins=pins,
            pin_unique_ids=pin_unique_ids,
            color=color,
            override_color_for_draw=override_color_for_draw,
            guid=guid,
        )
        if self._authoring_builder is not None:
            self._authoring_builder.add_xsignal(
                name=xs.name,
                pins=xs.pins,
                pin_unique_ids=xs.pin_unique_ids,
                color=xs.color,
                override_color_for_draw=xs.override_color_for_draw,
                guid=xs.guid,
            )
            self._mirror_authoring_builder_state()
            return xs
        target = xs.name.strip().upper()
        for idx, existing in enumerate(self.xsignals):
            if existing.name.strip().upper() == target:
                self.xsignals[idx] = xs
                self._xsignals_dirty = True
                self.mark_modified()
                return xs
        self.xsignals.append(xs)
        self._xsignals_dirty = True
        self.mark_modified()
        return xs

    def remove_xsignal(self, name: str) -> bool:
        """Remove an xSignal by case-insensitive name."""
        if self._authoring_builder is not None:
            removed = self._authoring_builder.remove_xsignal(name)
            if removed:
                self._mirror_authoring_builder_state()
            return removed
        target = name.strip().upper()
        before = len(self.xsignals)
        self.xsignals = [
            xs for xs in self.xsignals if xs.name.strip().upper() != target
        ]
        if len(self.xsignals) != before:
            self._xsignals_dirty = True
            self.mark_modified()
            return True
        return False

    def add_xsignal_class(
        self,
        name: str,
        members: Sequence[str],
        *,
        unique_id: str | None = None,
    ) -> AltiumPcbNetClass:
        """Add or replace an xSignal class (`SignalClasses/Data`, `KIND=10`)."""
        from .altium_pcbdoc_builder import _build_signal_class_segment

        seg = _build_signal_class_segment(name, members, unique_id=unique_id)
        if self._authoring_builder is not None:
            self._authoring_builder.add_xsignal_class(
                name, members, unique_id=unique_id
            )
            self._mirror_authoring_builder_state()
            target = name.strip().upper()
            for existing in self.xsignal_classes:
                if not existing.super_class and existing.name.strip().upper() == target:
                    return existing
            return self.xsignal_classes[-1]
        cls_obj = AltiumPcbNetClass.from_record(
            {
                entry.key.upper(): entry.value
                for entry in seg.entries
                if entry.key is not None and entry.value is not None
            }
        )
        target = cls_obj.name.strip().upper()
        self._dirty_xsignal_class_names.add(target)
        for idx, existing in enumerate(self.xsignal_classes):
            if not existing.super_class and existing.name.strip().upper() == target:
                self.xsignal_classes[idx] = cls_obj
                self._xsignal_classes_dirty = True
                self.mark_modified()
                return cls_obj
        self.xsignal_classes.append(cls_obj)
        self._xsignal_classes_dirty = True
        self.mark_modified()
        return cls_obj

    def add_embedded_board_array(
        self,
        child: "AltiumPcbDoc | Path | str | None",
        *,
        position_mils: PcbDocPointMils,
        document_path: str | None = None,
        rotation_degrees: float = 0.0,
        mirror: bool = False,
        rows: int = 1,
        columns: int = 1,
        row_pitch_mils: float = 0.0,
        column_pitch_mils: float = 0.0,
        origin_mode: PcbEmbeddedBoardOriginMode | int = (
            PcbEmbeddedBoardOriginMode.BOTTOM_LEFT
        ),
        layer: PcbLayerLike = PcbLayer.TOP,
        untransmitted_layers: Sequence[PcbLayerLike] = (),
        untransmitted_parameters: Sequence[str] = (),
        transmit_drill_table: bool = True,
        transmit_board_shape: bool = True,
        transmit_dimensions: bool = True,
        transmit_layer_stack_table: bool = True,
    ) -> PcbEmbeddedBoardSource:
        """
        Add an embedded board array placing copies of a child PcbDoc.

        The record is written as Altium saves one, with the X1..Y2 rectangle
        Altium caches computed from the child outline; with no child the
        cache is X, Y. Altium places the copies from the child's current
        outline either way. Altium finds the child by `document_path`, beside
        this document when it is relative.

        Args:
            child: The child PcbDoc, its file path, or None to write the
                array from its arguments alone (then `document_path` is
                required).
            position_mils: X, Y in mils, where the origin-mode anchor of the
                first copy lands.
            document_path: The path text to store; defaults to the child
                file's name.
            rotation_degrees: Array rotation about X, Y, in degrees.
            mirror: True places the copies flipped.
            rows: Row count.
            columns: Column count.
            row_pitch_mils: Row spacing in mils.
            column_pitch_mils: Column spacing in mils.
            origin_mode: 0 anchors the child board origin on X, Y; 1 the
                lower-left of the child outline's bounding rectangle.
            layer: The array's own placement layer.
            untransmitted_layers: Child layers left out of the panel.
            transmit_drill_table: False leaves the child drill table out.
            transmit_board_shape: False leaves the child board shape out.
            transmit_dimensions: False leaves the child dimensions out.
            transmit_layer_stack_table: False leaves the child layer stack
                table out. Altium saves only False flags.

        Returns:
            The new record read back as a `PcbEmbeddedBoardSource`.

        Raises:
            ValueError: If no document path is given for an unsaved child,
                or a layer cannot be stored on an embedded board.
        """
        from .altium_pcb_embedded_board_authoring import (
            PcbEmbeddedBoardArraySpec,
            embedded_board_array_payload,
            frame_embedded_boards6,
            placement_layer_tokens,
            v7_layer_ids,
        )

        child_doc = (
            None
            if child is None
            else child
            if isinstance(child, AltiumPcbDoc)
            else self.from_file(Path(child))
        )
        stored_path = _embedded_board_document_path(child, child_doc, document_path)
        layer_token, layer_v7_token = placement_layer_tokens(layer)
        x_mils, y_mils = _coerce_pcbdoc_point_mils(position_mils, "position_mils")
        spec = PcbEmbeddedBoardArraySpec(
            document_path=stored_path,
            x=_pcbdoc_mils_to_internal(x_mils),
            y=_pcbdoc_mils_to_internal(y_mils),
            rotation_degrees=float(rotation_degrees),
            mirror=bool(mirror),
            rows=int(rows),
            columns=int(columns),
            row_pitch=_pcbdoc_mils_to_internal(row_pitch_mils),
            column_pitch=_pcbdoc_mils_to_internal(column_pitch_mils),
            origin_mode=int(origin_mode),
            layer_token=layer_token,
            layer_v7_token=layer_v7_token,
            untransmitted_layers=v7_layer_ids(untransmitted_layers),
            untransmitted_parameters=tuple(
                cleaned
                for raw in untransmitted_parameters
                if (cleaned := str(raw).strip(" \t\r\n").lstrip("."))
            ),
            transmit_drill_table=transmit_drill_table,
            transmit_board_shape=transmit_board_shape,
            transmit_dimensions=transmit_dimensions,
            transmit_layer_stack_table=transmit_layer_stack_table,
        )
        # Altium saves every board it holds in full: a repeated or default
        # board as the values it read.
        payloads = [
            record.read_payload if record.read_payload is not None else record.payload
            for record in self.embedded_boards
        ]
        payloads.append(
            embedded_board_array_payload(
                spec, child_doc.board if child_doc is not None else None
            )
        )
        header, data = frame_embedded_boards6(payloads)
        builder = self._ensure_authoring_builder()
        builder.set_stream("EmbeddedBoards6/Header", header)
        builder.set_stream("EmbeddedBoards6/Data", data)
        self._mirror_authoring_builder_state()
        self.embedded_boards = parse_embedded_boards6_stream(data)
        return interpret_embedded_board(
            self.embedded_boards[-1], len(self.embedded_boards) - 1
        )

    def add_dimension_record(
        self,
        *,
        record_type: int,
        record_payload: bytes | bytearray | memoryview,
        record_leader: int = 0,
    ) -> AltiumPcbDimension:
        """
        Add a raw Dimensions6 record to the authored PcbDoc.

        This preserves existing native dimension payloads while keeping room for
        a later semantic dimension-authoring API.
        """
        builder = self._ensure_authoring_builder()
        dimension = builder.add_dimension_record(
            record_type=record_type,
            record_payload=record_payload,
            record_leader=record_leader,
        )
        self._mirror_authoring_builder_state()
        return dimension

    def add_dimension(
        self,
        spec: PcbDimensionSpec,
        *,
        targets: Mapping[int, object] | Sequence[tuple[int, object]] | None = None,
    ) -> AltiumPcbDimension:
        """
        Add a typed Dimensions6 record to the authored PcbDoc.

        Reference targets may be bound with `spec.with_target(ref_index, record)`,
        on `PcbDimensionReferenceSpec(target=record)`, or via `targets`. A Region
        target is written at its written stream position, even when custom-pad
        body Regions are ordered after ordinary Regions.
        """
        builder = self._ensure_authoring_builder()
        dimension = builder.add_dimension(spec, targets=targets)
        self._mirror_authoring_builder_state()
        return dimension

    def add_custom_pad(
        self,
        *,
        designator: str,
        position_mils: PcbDocPointMils,
        outline_points_mils: Sequence[PcbDocPointMils],
        layer: int | PcbLayer = PcbLayer.TOP,
        offset_mils: PcbDocPointMils = (0.0, 0.0),
        anchor_diameter_mils: float = 1.0,
        anchor_width_mils: float | None = None,
        anchor_height_mils: float | None = None,
        anchor_rotation_degrees: float = 0.0,
        anchor_shape: int | str | PadShape = PadShape.CIRCLE,
        pad_index: int | None = None,
        hole_points_mils: Sequence[Sequence[PcbDocPointMils]] | None = None,
        outline_vertices: Sequence[PcbExtendedVertex] | None = None,
        outline_points_are_local: bool = True,
        layer_shapes: Sequence["PcbCustomPadLayerShapeSpec"] | None = None,
        net: str | AltiumPcbNet | None = None,
        hole_size_mils: float = 0.0,
        plated: bool | None = None,
        slot_length_mils: float = 0.0,
        slot_rotation_degrees: float = 0.0,
        hole_shape: int | str | PadHoleShape = PadHoleShape.ROUND,
        hole_positive_tolerance_mils: float | None = None,
        hole_negative_tolerance_mils: float | None = None,
        solder_mask_expansion: PcbMaskExpansionInput = None,
        solder_mask_expansion_mode: PcbMaskExpansionModeInput | None = None,
        solder_mask_expansion_mils: float | None = None,
        paste_mask_expansion: PcbMaskExpansionInput = None,
        paste_mask_expansion_mode: PcbMaskExpansionModeInput | None = None,
        paste_mask_expansion_mils: float | None = None,
        guid: uuid.UUID | None = None,
        unique_id: str | None = None,
        body_guid: uuid.UUID | None = None,
        anchor_layer: int | PcbLayer | None = None,
    ) -> AltiumPcbPad:
        """
        Add a board custom pad using an anchor pad and custom outline region.

        Point arguments are in mils. With the default
        `outline_points_are_local=True`, outline and hole points are relative
        to `position_mils + offset_mils`. Pass `False` for absolute board
        coordinates. `outline_vertices` can preserve arc-bearing outlines when
        paired with matching outline points. `layer_shapes` adds the bodies of
        the pad's other copper layers; a paste or solder mask body is not
        written, with a `UserWarning`, because Altium would take it as the
        pad's one shape (`PcbDocBuilder.add_custom_pad`). Drill fields apply
        to the anchor pad. The authored PcbDoc also emits
        `CustomShapes/Data` so the shape reattaches to the pad on readback.

        `net` is an `AltiumPcbNet` of this board or a name; the pad's bodies
        save its net on both twins, as Altium saves them. `guid` and
        `unique_id` are the pad's identity and `body_guid` the primary
        body's GUID; each `layer_shapes` body carries its own `guid`. Each is
        derived when omitted. Every body is checked before the pad is added,
        so a refused custom pad leaves the board as it was. `anchor_layer`
        puts a drilled anchor on the Multi-Layer with its bodies on its Top
        and Bottom copper, as `PcbDocBuilder.add_custom_pad` takes it.
        """
        builder = self._ensure_authoring_builder()
        builder.add_custom_pad(
            designator=designator,
            position_mils=_coerce_pcbdoc_point_mils(position_mils, "position_mils"),
            outline_points_mils=[
                _coerce_pcbdoc_point_mils(point, "outline_points_mils vertex")
                for point in outline_points_mils
            ],
            layer=layer,
            offset_mils=_coerce_pcbdoc_point_mils(offset_mils, "offset_mils"),
            anchor_diameter_mils=anchor_diameter_mils,
            anchor_width_mils=anchor_width_mils,
            anchor_height_mils=anchor_height_mils,
            anchor_rotation_degrees=anchor_rotation_degrees,
            anchor_shape=anchor_shape,
            pad_index=pad_index,
            hole_points_mils=[
                [
                    _coerce_pcbdoc_point_mils(point, "hole_points_mils vertex")
                    for point in hole
                ]
                for hole in (hole_points_mils or [])
            ],
            outline_vertices=outline_vertices,
            outline_points_are_local=outline_points_are_local,
            layer_shapes=layer_shapes,
            net=net,
            hole_size_mils=hole_size_mils,
            plated=plated,
            slot_length_mils=slot_length_mils,
            slot_rotation_degrees=slot_rotation_degrees,
            hole_shape=hole_shape,
            hole_positive_tolerance_mils=hole_positive_tolerance_mils,
            hole_negative_tolerance_mils=hole_negative_tolerance_mils,
            solder_mask_expansion=solder_mask_expansion,
            solder_mask_expansion_mode=solder_mask_expansion_mode,
            solder_mask_expansion_mils=solder_mask_expansion_mils,
            paste_mask_expansion=paste_mask_expansion,
            paste_mask_expansion_mode=paste_mask_expansion_mode,
            paste_mask_expansion_mils=paste_mask_expansion_mils,
            guid=guid,
            unique_id=unique_id,
            body_guid=body_guid,
            anchor_layer=anchor_layer,
        )
        self._mirror_authoring_builder_state()
        return self.pads[-1]

    def add_via(
        self,
        *,
        position_mils: PcbDocPointMils,
        diameter_mils: float,
        hole_size_mils: float,
        layer_start: PcbLayerLike = PcbLayer.TOP,
        layer_end: PcbLayerLike = PcbLayer.BOTTOM,
        net: str | AltiumPcbNet | None = None,
        ipc4761_via_type: int | PcbIpc4761ViaType = PcbIpc4761ViaType.NONE,
        ipc4761_features: Sequence[AltiumPcbViaStructureFeature] | None = None,
        propagation_delay_ps: float | None = None,
        hole_positive_tolerance_mils: float | None = None,
        hole_negative_tolerance_mils: float | None = None,
        is_tent_top: bool = False,
        is_tent_bottom: bool = False,
        solder_mask_expansion_top_mils: float | None = None,
        solder_mask_expansion_bottom_mils: float | None = None,
        solder_mask_expansion: PcbMaskExpansionInput = None,
        is_test_fab_top: bool = False,
        is_test_fab_bottom: bool = False,
        is_assy_testpoint_top: bool = False,
        is_assy_testpoint_bottom: bool = False,
        guid: uuid.UUID | None = None,
        is_locked: bool = False,
        removed_copper_lands: Sequence[PcbLayerLike] = (),
        drill_layer_pair_type: int | PcbDrillPairKind = PcbDrillPairKind.REGULAR,
        tents_by_rule: bool = True,
    ) -> AltiumPcbVia:
        """
        Add a via using mil-unit center, diameter, and hole size.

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
            net: Optional net: an `AltiumPcbNet` of this board, or a name,
                created if needed.
            ipc4761_via_type: Optional IPC-4761 via-protection type.
            ipc4761_features: Optional explicit IPC-4761 feature rows. Omit to
                use Altium's default rows for `ipc4761_via_type`.
            propagation_delay_ps: Optional via propagation delay in picoseconds.
            hole_positive_tolerance_mils: Optional upper drill-hole tolerance
                in mils. If either tolerance is supplied, an omitted side is
                written as 0 mil.
            hole_negative_tolerance_mils: Optional lower drill-hole tolerance
                magnitude in mils. If either tolerance is supplied, an omitted
                side is written as 0 mil.
            is_tent_top: Top-side solder-mask tenting flag. Authored vias with
                tenting use the default manual solder-mask expansion.
            is_tent_bottom: Bottom-side solder-mask tenting flag. Authored vias
                with tenting use the default manual solder-mask expansion.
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
            guid: Optional `PrimitiveGuids` GUID; derived when omitted or
                zero. A GUID another record holds is kept, as Altium keeps
                it, with a `UserWarning`.
            is_locked: Save the via locked.
            removed_copper_lands: Copper layers whose land the via removes,
                as Altium saves one byte per legacy copper layer. A layer that is no
                legacy copper layer has no byte to save it in and is refused before the
                via is added.
            drill_layer_pair_type: The via's own drill pair type
                (`PcbDrillPairKind`), saved as Altium saves the type of the
                via's span's board drill pair.
            tents_by_rule: Whether the via's tenting follows the mask rule
                (`AltiumPcbVia.tents_by_rule`); False keeps a Rule-mode via's
                own tent flags where no mask rule applies.

        Returns:
            The authored `AltiumPcbVia` record.
        """
        # Refused before the via is added.
        _removed_land_copper_indexes(removed_copper_lands)
        builder = self._ensure_authoring_builder()
        builder.add_via(
            position_mils=_coerce_pcbdoc_point_mils(position_mils, "position_mils"),
            diameter_mils=diameter_mils,
            hole_size_mils=hole_size_mils,
            layer_start=layer_start,
            layer_end=layer_end,
            net=net,
            ipc4761_via_type=ipc4761_via_type,
            ipc4761_features=ipc4761_features,
            propagation_delay_ps=propagation_delay_ps,
            hole_positive_tolerance_mils=hole_positive_tolerance_mils,
            hole_negative_tolerance_mils=hole_negative_tolerance_mils,
            is_tent_top=is_tent_top,
            is_tent_bottom=is_tent_bottom,
            solder_mask_expansion_top_mils=solder_mask_expansion_top_mils,
            solder_mask_expansion_bottom_mils=solder_mask_expansion_bottom_mils,
            solder_mask_expansion=solder_mask_expansion,
            is_test_fab_top=is_test_fab_top,
            is_test_fab_bottom=is_test_fab_bottom,
            is_assy_testpoint_top=is_assy_testpoint_top,
            is_assy_testpoint_bottom=is_assy_testpoint_bottom,
            drill_layer_pair_type=drill_layer_pair_type,
            tents_by_rule=tents_by_rule,
            guid=guid,
        )
        self._mirror_authoring_builder_state()
        via = self.vias[-1]
        via.is_locked = is_locked
        if removed_copper_lands:
            via.remove_copper_lands(removed_copper_lands)
        return via

    def primitive_guid(self, record: object) -> uuid.UUID | None:
        """
        The `PrimitiveGuids` GUID this board saves for `record`, a net (type
        0x0208), a component (0x0309) or a primitive of this board, by its
        family and its index among the board's records of that family.

        Returns:
            The GUID, or `None` for a record of another board or one the
            board saves no GUID for.
        """
        families: tuple[tuple[PcbGuidType, Sequence[object]], ...] = (
            (PcbGuidType.NET, self.nets),
            (PcbGuidType.COMPONENT, self.components),
            (PcbGuidType.ARC, self.arcs),
            (PcbGuidType.PAD, self.pads),
            (PcbGuidType.VIA, self.vias),
            (PcbGuidType.TRACK, self.tracks),
            (PcbGuidType.TEXT, self.texts),
            (PcbGuidType.FILL, self.fills),
            (PcbGuidType.REGION, self.regions),
            (PcbGuidType.SHAPEBASED_REGION, self.shapebased_regions),
            (PcbGuidType.COMPONENT_BODY, self.component_bodies),
        )
        for type_id, records in families:
            for index, held in enumerate(records):
                if held is record:
                    return self._saved_primitive_guids().get((int(type_id), index))
        return None

    def _saved_primitive_guids(self) -> dict[tuple[int, int], uuid.UUID]:
        """The board's `PrimitiveGuids` rows by (type, index)."""
        from .altium_pcbdoc_builder import PcbDocPrimitiveGuidsData

        if self._authoring_builder is not None:
            table = self._authoring_builder._build_primitive_guids_data()
        else:
            table = PcbDocPrimitiveGuidsData.from_bytes(
                self._raw_streams.get("PrimitiveGuids/Data", b"")
            )
        return {(row.type_id, row.index): row.guid for row in table.records}

    def remove_text(self, text: AltiumPcbText) -> None:
        """
        Remove one Text record, and its full string from `WideStrings6`.

        The other Texts keep their records and string indexes.

        Args:
            text: A Text of this document (`texts`), matched by identity.

        Raises:
            ValueError: If the Text is not one of this document's.
        """
        index = next((i for i, t in enumerate(self.texts) if t is text), None)
        if index is None:
            raise ValueError("the Text is not one of this document's")
        if self._authoring_builder is not None:
            # The Text's own PrimitiveGuids row goes with it.
            self._authoring_builder._drop_record_guid_rows(
                (PcbGuidType.TEXT,), index, len(self.texts)
            )
        del self.texts[index]
        string_index = text.widestring_index
        if string_index is not None:
            self.widestrings_table.pop(int(string_index), None)
        builder = self._authoring_builder
        if builder is not None:
            # An authoring builder shares this list and writes Texts6 itself.
            from .altium_pcbdoc_builder_text import PcbDocWideStringsData

            table = builder.widestrings_data.to_mapping()
            if string_index is not None:
                table.pop(int(string_index), None)
            builder.widestrings_data = PcbDocWideStringsData.from_mapping(table)
            builder._texts_dirty = True
        self.mark_modified()

    def translate_region(self, index: int, *, dx_mils: float, dy_mils: float) -> None:
        """Translate one retained placed copper Region and its same-GUID companion.

        The index selects physical Regions6 order. Displacements use mils rounded
        to internal units. Only complete straight contours without unsupported
        ownership, flags or opaque tails are admitted. Both representations are
        staged before either changes; failure leaves the document unchanged.
        """
        from .altium_pcb_region_mutation import _translate_region

        _translate_region(self, index, dx_mils=dx_mils, dy_mils=dy_mils)
        self.mark_modified()

    def add_mask_record(
        self,
        primitive_object_id: str,
        index: int,
        *,
        solder_mask_expansion: PcbMaskExpansionInput = None,
        paste_mask_expansion: PcbMaskExpansionInput = None,
    ) -> None:
        """
        Save one authored primitive's own solder- and paste-mask modes.

        Altium saves them as the primitive's ExtendedPrimitiveInformation
        `Type=Mask` record in any mode: `None` (a side left out), `Rule`, or
        `Manual` with its expansion (`PcbMaskExpansion` or a mode name).

        Args:
            primitive_object_id: `Track`, `Arc`, `Fill`, `Region` or `Polygon`.
            index: The primitive's zero-based index in its section.
            solder_mask_expansion: The solder side.
            paste_mask_expansion: The paste side.
        """
        self._ensure_authoring_builder().add_mask_record(
            primitive_object_id,
            index,
            solder_mask_expansion=solder_mask_expansion,
            paste_mask_expansion=paste_mask_expansion,
        )
        self.mark_modified()

    def add_region(
        self,
        *,
        outline_points_mils: list[tuple[float, float]],
        layer: PcbLayerLike = PcbLayer.TOP,
        hole_points_mils: list[list[tuple[float, float]]] | None = None,
        outline_vertices: Sequence[PcbExtendedVertex] | None = None,
        kind: int | PcbRegionKind = PcbRegionKind.COPPER,
        is_board_cutout: bool = False,
        is_shapebased: bool = False,
        is_keepout: bool = False,
        keepout_restrictions: int = 0,
        subpoly_index: int = -1,
        net: str | AltiumPcbNet | None = None,
        component_index: int | None = None,
        cavity_height_mils: float = 0.0,
        v7_layer: str | None = None,
        guid: uuid.UUID | None = None,
    ) -> AltiumPcbRegion:
        """
        Add a region polygon using mil-unit vertices.

        Args:
            outline_points_mils: Outer polygon vertices in mils.
            layer: `PcbLayerRef`, semantic token, `PcbLayer`, or legacy/TV6
                layer integer id. Raw integers remain legacy-only.
            hole_points_mils: Optional list of hole polygons in mils.
            outline_vertices: Optional native shape-based-region outline
                vertices. Use this when line/arc segment semantics should be
                preserved.
            kind: Native region kind. Prefer `PcbRegionKind` values when
                authoring new public examples.
            is_board_cutout: Mark the region as a board cutout.
            is_shapebased: Write shape-based region metadata where supported.
            is_keepout: Mark the region as a keepout.
            keepout_restrictions: Native keepout restriction bitmask.
            subpoly_index: Native sub-polygon index.
            net: Optional net: an `AltiumPcbNet` of this board, or a name,
                created if needed.
            cavity_height_mils: Cavity definition height in mils for
                `PcbRegionKind.CAVITY_DEFINITION` regions.
            v7_layer: Optional native `V7_LAYER` property override for legacy
                `PcbLayer`/integer layer inputs. Semantic layer refs and tokens
                should be supplied through `layer`.
            guid: Optional `PrimitiveGuids` GUID of the Region and its
                ShapeBasedRegion twin; derived when omitted or zero.

        Returns:
            The authored `AltiumPcbRegion` record.
        """
        builder = self._ensure_authoring_builder()
        builder.add_region(
            outline_points_mils=outline_points_mils,
            layer=layer,
            hole_points_mils=hole_points_mils,
            outline_vertices=outline_vertices,
            region_kind=kind,
            is_board_cutout=is_board_cutout,
            is_shapebased=is_shapebased,
            is_keepout=is_keepout,
            keepout_restrictions=keepout_restrictions,
            subpoly_index=subpoly_index,
            net=net,
            component_index=component_index,
            cavity_height_mils=cavity_height_mils,
            v7_layer=v7_layer,
            guid=guid,
        )
        self._mirror_authoring_builder_state()
        return self.regions[-1]

    def written_index(self, record: object) -> int:
        """
        Where one of this board's records is written in its stream: its
        record index in `Regions6` (or `ShapeBasedRegions6`) for a Region,
        in `Pads6` for a pad, and so on. Every family is written in the
        order its records were added but Regions, whose custom-pad bodies
        are written after the others.

        Raises:
            ValueError: If the record is not one of this board's.
        """
        families: tuple[tuple[Sequence[object], int], ...] = (
            (self.regions, 0),
            (self.shapebased_regions, 1),
        )
        builder = self._authoring_builder
        orders = None if builder is None else builder._region_write_orders()
        for records, order in families:
            index = _index_of(records, record)
            if index is not None:
                return index if orders is None else orders[order].index(index)
        for records in (
            self.tracks,
            self.arcs,
            self.fills,
            self.texts,
            self.pads,
            self.vias,
            self.component_bodies,
            self.components,
            self.nets,
        ):
            index = _index_of(records, record)
            if index is not None:
                return index
        raise ValueError("the record is not one of this board's")

    def add_component_pad_mask_shape(
        self,
        component_index: int,
        designator: str,
        *,
        outline_points_mils: list[tuple[float, float]],
        layer: PcbLayerLike,
        occurrence: int = 0,
        hole_points_mils: list[list[tuple[float, float]]] | None = None,
        outline_vertices: Sequence[PcbExtendedVertex] | None = None,
        slot: PcbPadMaskShapeSlot | None = None,
    ) -> AltiumPcbRegion:
        """
        Give a placed component's pad its own shape on a paste or solder mask
        layer, as Altium saves one.

        The outline is written as a Region of the component on that layer, and
        the pad's `CustomMaskShapes` record saves `slot` for the layer.
        Altium's films draw the Region only on that layer, not the pad's own
        opening, whatever the slot.

        Args:
            component_index: The component's index in `components`.
            designator: The pad's designator.
            outline_points_mils: The shape's outline in board mils, under the
                pad.
            layer: Top or Bottom Paste or Solder, as for `add_region`.
            occurrence: Which of the component's pads with this designator, in
                placement order, from zero.
            hole_points_mils: Optional hole polygons in mils.
            outline_vertices: Optional shape-based outline vertices, as for
                `add_region`.
            slot: The pad's slot for the layer; `PcbPadMaskShapeSlot.editor()`
                (`ROUND` at 0 by 0) when omitted. A second call for the same
                pad and layer adds its Region and must name the same slot.

        Returns:
            The authored `AltiumPcbRegion` record.
        """
        builder = self._ensure_authoring_builder()
        builder.add_component_pad_mask_shape(
            component_index,
            designator,
            outline_points_mils=outline_points_mils,
            layer=layer,
            occurrence=occurrence,
            hole_points_mils=hole_points_mils,
            outline_vertices=outline_vertices,
            slot=slot,
        )
        self._mirror_authoring_builder_state()
        self.custom_mask_shapes = builder.custom_mask_shapes
        return self.regions[-1]

    def add_mask_slot(
        self,
        pad: AltiumPcbPad,
        layer: PcbLayerLike,
        slot: PcbPadMaskShapeSlot | None = None,
    ) -> PcbCustomMaskShape:
        """
        Save a slot-only ``CustomMaskShapes`` entry for ``pad`` on ``layer``.

        ``pad`` must belong to this board and ``layer`` must be Top or Bottom
        Paste or Solder. No Region is written beside the slot.
        """
        builder = self._ensure_authoring_builder()
        builder.add_mask_slot(pad, layer, slot)
        self._mirror_authoring_builder_state()
        self.custom_mask_shapes = builder.custom_mask_shapes
        pad_index = _index_of(self.pads, pad)
        for record in self.custom_mask_shapes:
            if record.pad == pad_index:
                return record
        raise ValueError("CustomMaskShapes record for pad was not stored")

    @classmethod
    def from_file(
        cls, filepath: Path, verbose: bool = False, parse_geometry: bool = True
    ) -> "AltiumPcbDoc":
        """
        Parse a PcbDoc file.

        Args:
            filepath: Path to .PcbDoc file
            verbose: If True, print detailed parsing info
            parse_geometry: Reserved compatibility flag. Geometry parsing is
                currently always enabled.

        Returns:
            AltiumPcbDoc instance

        Raises:
            FileNotFoundError: If file doesn't exist
            Exception: If parsing fails
        """
        filepath = Path(filepath).resolve()

        if not filepath.exists():
            raise FileNotFoundError(f"PcbDoc file not found: {filepath}")

        if verbose:
            log.info(f"Parsing PcbDoc: {filepath.name}")

        source_bytes = filepath.read_bytes()
        pcbdoc = cls.from_bytes(source_bytes, filename=filepath, verbose=verbose)
        pcbdoc.filepath = filepath

        if verbose:
            log.info(
                f"Parsed {len(pcbdoc.components)} components, {len(pcbdoc.nets)} nets"
            )

        return pcbdoc

    @classmethod
    def from_bytes(
        cls,
        data: bytes,
        filename: Path | str | None = "embedded.PcbDoc",
        verbose: bool = False,
        parse_geometry: bool = True,
    ) -> "AltiumPcbDoc":
        """
        Parse a PcbDoc from OLE bytes.

        Args:
            data: Full `.PcbDoc` OLE container bytes.
            filename: Display/source filename metadata for the parsed document.
                Explicit None leaves filepath unset, so later stack queries use
                retained input streams instead of reopening a named file. The
                default remains "embedded.PcbDoc"; explicit paths retain their
                existing path-based behavior.
            verbose: If True, print detailed parsing info.
            parse_geometry: Reserved compatibility flag. Geometry parsing is
                currently always enabled.

        Returns:
            AltiumPcbDoc instance.
        """
        del parse_geometry
        _refuse_ascii_pcbdoc(bytes(data[:512]), filename)
        pcbdoc = cls(filename)
        source = bytes(data)
        with AltiumOleFile(source) as ole:
            pcbdoc._parse_open_ole(ole, verbose=verbose)
        pcbdoc._source_bytes = source
        pcbdoc._source_bytes_token = pcbdoc._modification_token
        return pcbdoc

    def _parse(self, verbose: bool = False) -> None:
        """
        Parse PcbDoc file streams.

        Args:
            verbose: If True, print parsing progress
        """
        self._board_region_source_negative_evidence = None
        self._board_stack_declaration_source = None
        self._board_stack_declaration_source_complete = False
        ole = AltiumOleFile(str(self.filepath))

        try:
            self._parse_open_ole(ole, verbose=verbose)
        finally:
            ole.close()

    def _parse_open_ole(self, ole: AltiumOleFile, *, verbose: bool) -> None:
        """
        Parse an already-open PcbDoc OLE container.
        """
        self._board_region_source_negative_evidence = None
        self._board_stack_declaration_source = None
        self._board_stack_declaration_source_complete = False
        self._routing_context_failures = ()
        self._section_read_failures = []
        guard = self._read_section
        string_table, designator_map = guard(
            "WideStrings6",
            lambda: self._parse_text_lookup_tables(ole, verbose=verbose),
            ({}, {}),
        )
        guard("Board6", lambda: self._parse_board_metadata(ole, verbose=verbose), None)
        if not self.xsignals and ole.exists(["PinPairsSection", "Data"]):
            guard(
                "PinPairsSection",
                lambda: self._parse_legacy_pin_pairs_section(ole),
                None,
            )
        if ole.exists(["UniqueIDPrimitiveInformation", "Data"]):
            guard(
                "UniqueIDPrimitiveInformation",
                lambda: self._parse_pad_unique_ids_section(ole),
                None,
            )
        parameter_map = guard(
            "PrimitiveParameters",
            lambda: self._parse_component_parameter_map(ole, verbose=verbose),
            {},
        )
        guard(
            "Components6",
            lambda: self._parse_component_and_text_record_streams(
                ole,
                designator_map=designator_map,
                parameter_map=parameter_map,
                verbose=verbose,
            ),
            None,
        )
        guard(
            "EmbeddedBoards6",
            lambda: self._parse_embedded_boards_stream(ole, verbose=verbose),
            None,
        )
        self._parse_additional_metadata_streams(ole, verbose=verbose)
        self._parse_binary_primitive_streams(
            ole, string_table=string_table, verbose=verbose
        )
        # CornerRadiusChamfer PRIMITIVEINDEX addresses the Pads6 record list,
        # which only exists after the binary primitive streams are parsed.
        guard(
            "CornerRadiusChamfer",
            lambda: attach_corner_radius_chamfer_to_pads(
                self.corner_radius_chamfer, self.pads
            ),
            None,
        )
        self._parse_via_structure_streams(ole, verbose=verbose)
        guard(
            "Board6 outline",
            lambda: self._finalize_parsed_board_geometry(verbose=verbose),
            None,
        )

        guard("CustomShapes", lambda: resolve_pcbdoc_custom_pad_shapes(self), None)
        if verbose:
            log.info("  Storing unparsed streams for passthrough...")
        board_region_source_streams = self._store_raw_streams(ole, verbose=verbose)
        guard("LayerKindMapping", self._parse_layer_kind_mapping, None)
        guard("SmartUnions", lambda: self._parse_union_streams(verbose=verbose), None)
        guard("CustomMaskShapes", self._parse_custom_mask_shapes, None)
        self._capture_source_counted_section_state()
        self._body_companion_source.seal(self._raw_streams)
        self._capture_board_region_source_negative_evidence(
            ole, *board_region_source_streams
        )
        self._board_stack_declaration_source_complete = True

    def _read_section[T](self, section: str, read: Callable[[], T], default: T) -> T:
        """
        Run one section's read; a section whose bytes fail to decode costs
        only itself.

        Altium loads each storage section inside its own exception handler and
        goes on to the next, as Altium's loader does, so a decode failure is
        logged, listed in `section_read_failures()`, and the section keeps what
        it read before the failure. Only what malformed or truncated bytes
        raise is caught: a runtime, I/O or programming failure (RuntimeError,
        OSError, a ValueError outside a decode call) propagates, and a parser
        that needs to tolerate a ValueError catches it around its own decode
        call.
        """
        try:
            return read()
        except _SECTION_DECODE_ERRORS as error:
            reason = f"{type(error).__name__}: {error}"
            self._section_read_failures.append((section, reason))
            log.warning("PcbDoc section %s could not be read: %s", section, reason)
            return default

    def section_read_failures(self) -> tuple[tuple[str, str], ...]:
        """
        Sections whose read failed on open, each with the reason.

        The board still opens: each such section keeps the records read before
        the failure, and its stored streams save back unchanged.
        """
        return tuple(self._section_read_failures)

    def _parse_text_lookup_tables(
        self,
        ole: AltiumOleFile,
        *,
        verbose: bool,
    ) -> tuple[dict[int, str], dict[int, str]]:
        """
        Parse lookup tables used by binary text/designator streams.
        """
        if verbose:
            log.info("  Parsing WideStrings6/Data...")
        string_table = parse_widestrings6(ole)
        self.widestrings_table = dict(string_table)
        if verbose:
            log.info(f"    Loaded {len(string_table)} strings")

        if verbose:
            log.info("  Parsing Texts6/Data...")
        designator_map = parse_texts6_designators(ole, string_table)
        if verbose:
            log.info(f"    Found designators for {len(designator_map)} components")
        return dict(string_table), designator_map

    def _parse_board_metadata(self, ole: AltiumOleFile, *, verbose: bool) -> None:
        """
        Parse board-level metadata from Board6/Data.
        """
        if not ole.exists(["Board6", "Data"]):
            return
        if verbose:
            log.info("  Parsing Board6/Data...")
        try:
            data = ole.openstream("Board6/Data")
            board_records, _ = decode_pcb_text_records(data, "Board6/Data")
        except ValueError as exc:
            log.warning(f"Board6/Data was not loaded: {exc}")
            return
        if not board_records:
            return
        _strip_board_segment_breaks(board_records[0])
        self.board = AltiumBoard.from_record(board_records[0])
        self.xsignals = parse_board_xsignals(board_records[0])
        self.impedance_propagation_entries = parse_board_impedance_propagation(
            board_records[0]
        )
        fields = _board_source_scalar_fields(board_records[0])
        self._board_stack_declaration_source = _BoardStackDeclarationSource(
            board=self.board,
            fields=fields or (),
            declarations=_board_stack_declaration_rows(fields)
            if fields is not None
            else (),
            accounted=bool(fields)
            and _board_source_text_accounted(data, len(board_records)),
            original_record=self.board.raw_record is board_records[0],
        )
        if verbose:
            log.info(
                f"    Board origin: ({self.board.origin_x}, {self.board.origin_y}) mils"
            )

    def _parse_legacy_pin_pairs_section(self, ole: AltiumOleFile) -> None:
        """Fallback reader for legacy PinPairsSection/Data when Board6 has no pin pairs."""
        try:
            records, _ = _read_pcb_text_records(ole, "PinPairsSection/Data")
        except Exception as exc:
            log.warning(f"    Error parsing PinPairsSection/Data: {exc}")
            return
        for record in records:
            parsed = parse_pin_pair_record(record)
            if parsed is not None:
                self.xsignals.append(parsed)

    def _parse_component_parameter_map(
        self,
        ole: AltiumOleFile,
        *,
        verbose: bool,
    ) -> dict[str, list[tuple[str, str]]]:
        """
        Parse PrimitiveParameters/Data into each component's parameter rows.

        Rows are keyed by the context's PRIMITIVEID, or by ``#<n>`` for a
        context whose PRIMITIVEID is empty and whose ID is ``Component#<n>``:
        Altium still attaches such a group to its component. Every row is kept,
        in order, including two with the same name.
        """
        parameter_map: dict[str, list[tuple[str, str]]] = {}
        if not ole.exists(["PrimitiveParameters", "Data"]):
            return parameter_map
        if verbose:
            log.info("  Parsing PrimitiveParameters/Data...")
        data = ole.openstream("PrimitiveParameters/Data")
        param_records, _ = decode_pcb_text_records(data, "PrimitiveParameters/Data")
        empty_records = _empty_text_record_indexes(data)
        current_key: str | None = None
        for index, record in enumerate(param_records):
            if index in empty_records:
                # Altium fails the section at an empty record and keeps the
                # rows read before it.
                log.warning(
                    "PrimitiveParameters/Data: an empty record ends the section"
                )
                break
            if "PRIMITIVEID" in record:
                current_key = _parameter_context_key(record)
                continue
            if current_key is None:
                # A row before any context fails the whole section in Altium,
                # while the board still opens.
                log.warning(
                    "PrimitiveParameters/Data: a parameter row comes before any "
                    "PRIMITIVEID context; the section is not loaded"
                )
                return {}
            row = _parameter_row(record)
            if row is not None and current_key:
                parameter_map.setdefault(current_key, []).append(row)
        if verbose:
            log.info(f"    Found parameters for {len(parameter_map)} components")
        return parameter_map

    def _parse_components_stream(
        self,
        ole: AltiumOleFile,
        *,
        designator_map: dict[int, str],
        parameter_map: dict[str, list[tuple[str, str]]],
        verbose: bool,
    ) -> None:
        """
        Parse Components6/Data into component objects.
        """
        if not ole.exists(["Components6", "Data"]):
            return
        if verbose:
            log.info("  Parsing Components6/Data...")
        component_records, sources = _load_pcb_text_section(ole, "Components6/Data")
        for index, (record, source) in enumerate(
            zip(component_records, sources, strict=True)
        ):
            unique_id = str(record.get("UNIQUEID") or "")
            rows = parameter_map.get(unique_id, []) + parameter_map.get(f"#{index}", [])
            component_parameters: dict[str, object] = {}
            for name, value in rows:
                # A dictionary holds one value per name; the first row wins, as
                # Altium's lookups take the first occurrence.
                component_parameters.setdefault(name, value)
            raw_record: dict[str, object] = {
                str(key): value for key, value in record.items() if value is not None
            }
            self.components.append(
                AltiumPcbComponent(
                    designator=str(
                        designator_map.get(index)
                        or record.get("SOURCEDESIGNATOR")
                        or ""
                    ),
                    footprint=str(record.get("PATTERN") or ""),
                    layer=str(record.get("LAYER") or ""),
                    x=str(record.get("X") or ""),
                    y=str(record.get("Y") or ""),
                    rotation=str(record.get("ROTATION") or ""),
                    unique_id=unique_id,
                    union_index=parse_pcb_record_int(record.get("UNIONINDEX")),
                    description=str(record.get("SOURCEDESCRIPTION") or ""),
                    parameters=component_parameters,
                    parameter_rows=tuple(rows),
                    raw_record=raw_record,
                    component_kind=parse_pcb_component_kind(record),
                    _source_payload=source,
                )
            )
        if verbose:
            log.info(f"    Found {len(self.components)} components")

    def _parse_optional_record_collection(
        self,
        ole: AltiumOleFile,
        *,
        section_name: str,
        label: str,
        record_factory: Any,
        target: list[Any],
        verbose: bool,
    ) -> None:
        """
        Parse a text-record collection stream into a target list.
        """
        stream_parts = section_name.split("/")
        if not ole.exists(stream_parts):
            return
        if verbose:
            log.info(f"  Parsing {section_name}...")
        try:
            records, sources = _read_pcb_text_records(ole, section_name)
            for record, source in zip(records, sources, strict=True):
                target.append(record_factory(record, source))
            if verbose:
                log.info(f"    Found {len(target)} {label}")
        except Exception as exc:
            if section_name in {
                "Nets6/Data",
                "Classes6/Data",
                "DifferentialPairs6/Data",
            }:
                self._routing_context_failures += (
                    PcbRoutingContextParseFailure(
                        cast(_RoutingContextSection, section_name), exc
                    ),
                )
            log.warning(f"    Error parsing {section_name}: {exc}")

    def _parse_rules_stream(self, ole: AltiumOleFile, *, verbose: bool) -> None:
        """
        Parse Rules6/Data into PCB rule objects.
        """
        if not ole.exists(["Rules6", "Data"]):
            return
        if verbose:
            log.info("  Parsing Rules6/Data...")
        try:
            rules_data = ole.openstream(["Rules6", "Data"])
            for index, (record, leader, payload) in enumerate(
                self._iter_rules6_records(rules_data)
            ):
                self.rules.append(
                    AltiumPcbRule.from_record(
                        record,
                        index=index,
                        record_leader=leader,
                        record_payload=payload,
                    )
                )
            if verbose:
                log.info(f"    Found {len(self.rules)} rules")
        except Exception as exc:
            self._routing_context_failures += (
                PcbRoutingContextParseFailure("Rules6/Data", exc),
            )
            log.warning(f"    Error parsing Rules6/Data: {exc}")

    def _parse_dimensions_stream(self, ole: AltiumOleFile, *, verbose: bool) -> None:
        """
        Parse Dimensions6/Data into PCB dimension objects.
        """
        if not ole.exists(["Dimensions6", "Data"]):
            return
        if verbose:
            log.info("  Parsing Dimensions6/Data...")
        try:
            dimensions_data = ole.openstream(["Dimensions6", "Data"])
            self.dimensions = parse_dimensions6_stream(dimensions_data)
            if verbose:
                log.info(f"    Found {len(self.dimensions)} dimensions")
        except Exception as exc:
            log.warning(f"    Error parsing Dimensions6/Data: {exc}")

    def _parse_extended_primitive_information_stream(
        self,
        ole: AltiumOleFile,
        *,
        verbose: bool,
    ) -> None:
        """
        Parse ExtendedPrimitiveInformation/Data.
        """
        if not ole.exists(["ExtendedPrimitiveInformation", "Data"]):
            return
        if verbose:
            log.info("  Parsing ExtendedPrimitiveInformation/Data...")
        try:
            extended_info_data = ole.openstream(
                ["ExtendedPrimitiveInformation", "Data"]
            )
            self.extended_primitive_information = (
                parse_extended_primitive_information_stream(extended_info_data)
            )
            if verbose:
                log.info(
                    "    Found %d extended primitive information records",
                    len(self.extended_primitive_information),
                )
        except Exception as exc:
            log.warning(f"    Error parsing ExtendedPrimitiveInformation/Data: {exc}")

    def _parse_corner_radius_chamfer_stream(
        self,
        ole: AltiumOleFile,
        *,
        verbose: bool,
    ) -> None:
        """
        Parse CornerRadiusChamfer/Data (exact pad corner-radius percents).
        """
        if not ole.exists(["CornerRadiusChamfer", "Data"]):
            return
        if verbose:
            log.info("  Parsing CornerRadiusChamfer/Data...")
        try:
            corner_data = ole.openstream(["CornerRadiusChamfer", "Data"])
            self.corner_radius_chamfer = parse_corner_radius_chamfer_records(
                corner_data
            )
            if verbose:
                log.info(
                    "    Found %d corner-radius records",
                    len(self.corner_radius_chamfer),
                )
        except Exception as exc:
            log.warning(f"    Error parsing CornerRadiusChamfer/Data: {exc}")

    def _parse_custom_shapes_streams(
        self, ole: AltiumOleFile, *, verbose: bool
    ) -> None:
        """
        Parse CustomShapes header/data streams when present.
        """
        if ole.exists(["CustomShapes", "Header"]):
            self.raw_custom_shapes_header = ole.openstream(["CustomShapes", "Header"])

        if not ole.exists(["CustomShapes", "Data"]):
            return
        if verbose:
            log.info("  Parsing CustomShapes/Data...")
        try:
            self.raw_custom_shapes_data = ole.openstream(["CustomShapes", "Data"])
            self.custom_shapes = parse_custom_shapes_stream(self.raw_custom_shapes_data)
            if verbose:
                log.info("    Found %d custom shape record(s)", len(self.custom_shapes))
        except Exception as exc:
            log.warning(f"    Error parsing CustomShapes/Data: {exc}")

    def _parse_component_and_text_record_streams(
        self,
        ole: AltiumOleFile,
        *,
        designator_map: dict[int, str],
        parameter_map: dict[str, list[tuple[str, str]]],
        verbose: bool,
    ) -> None:
        """
        Parse text-based component, net, class, and polygon streams.
        """
        self._parse_components_stream(
            ole,
            designator_map=designator_map,
            parameter_map=parameter_map,
            verbose=verbose,
        )
        self._parse_optional_record_collection(
            ole,
            section_name="Nets6/Data",
            label="nets",
            record_factory=AltiumPcbNet.from_record,
            target=self.nets,
            verbose=verbose,
        )
        self._parse_optional_record_collection(
            ole,
            section_name="Classes6/Data",
            label="net classes",
            record_factory=AltiumPcbNetClass.from_record,
            target=self.net_classes,
            verbose=verbose,
        )
        self._parse_optional_record_collection(
            ole,
            section_name="SignalClasses/Data",
            label="xSignal classes",
            record_factory=AltiumPcbNetClass.from_record,
            target=self.xsignal_classes,
            verbose=verbose,
        )
        self._parse_optional_record_collection(
            ole,
            section_name="xNetClassesSection/Data",
            label="xNet classes",
            record_factory=AltiumPcbNetClass.from_record,
            target=self.xnet_classes,
            verbose=verbose,
        )
        self._parse_optional_record_collection(
            ole,
            section_name="DifferentialPairs6/Data",
            label="differential pairs",
            record_factory=AltiumPcbDifferentialPair.from_record,
            target=self.differential_pairs,
            verbose=verbose,
        )
        self._parse_optional_record_collection(
            ole,
            section_name="Polygons6/Data",
            label="polygon pours",
            record_factory=AltiumPcbPolygon.from_record,
            target=self.polygons,
            verbose=verbose,
        )

    def _parse_additional_metadata_streams(
        self, ole: AltiumOleFile, *, verbose: bool
    ) -> None:
        """
        Parse additional metadata/configuration streams that are not primitive binaries.
        """
        self._parse_rules_stream(ole, verbose=verbose)
        self._parse_dimensions_stream(ole, verbose=verbose)
        self._parse_extended_primitive_information_stream(ole, verbose=verbose)
        self._parse_corner_radius_chamfer_stream(ole, verbose=verbose)
        self._parse_custom_shapes_streams(ole, verbose=verbose)

    def _parse_embedded_boards_stream(
        self,
        ole: AltiumOleFile,
        *,
        verbose: bool,
    ) -> None:
        """Parse immutable child-board source references without loading children."""

        has_data = ole.exists(["EmbeddedBoards6", "Data"])
        has_header = ole.exists(["EmbeddedBoards6", "Header"])
        if not has_data and not has_header:
            return
        # The Header count decides how many boards Altium loads, Data or not
        # (read_embedded_boards6_section); the section never fails the board.
        section = read_embedded_boards6_section(
            ole.openstream(["EmbeddedBoards6", "Header"]) if has_header else None,
            ole.openstream(["EmbeddedBoards6", "Data"]) if has_data else None,
        )
        self.embedded_boards = section.records
        self.embedded_board_section_diagnostics = section.diagnostics
        for diagnostic in section.diagnostics:
            log.warning("EmbeddedBoards6: %s", diagnostic.message)
        if verbose:
            log.info(
                "    Found %d embedded-board references", len(self.embedded_boards)
            )

    def _parse_binary_primitive_streams(
        self,
        ole: AltiumOleFile,
        *,
        string_table: dict[int, str],
        verbose: bool,
    ) -> None:
        """
        Parse binary primitive and embedded-resource streams.
        """
        for section_name in _PRIMITIVE_SECTIONS:
            if not ole.exists(section_name.split("/")):
                continue
            if verbose:
                log.info(f"  Parsing {section_name} (binary)...")
            self._read_section(
                section_name.split("/")[0],
                lambda name=section_name: self._parse_primitive_section(
                    ole, name, string_table
                ),
                None,
            )

        if ole.exists(["ModelsNoEmbed", "Data"]) or ole.exists(["Models", "Data"]):
            if verbose:
                log.info("  Checking ModelsNoEmbed/Data and Models/Data...")
            self._parse_models(ole, verbose=verbose)

        if ole.exists(["EmbeddedFonts6", "Data"]):
            if verbose:
                log.info("  Parsing EmbeddedFonts6/Data...")
            self._parse_embedded_fonts(ole, verbose=verbose)

    def _finalize_parsed_board_geometry(self, *, verbose: bool) -> None:
        """
        Finalize board outline fallback/cutout state after primitive parsing.
        """
        if self.board is None:
            return
        if self.board.outline and self.board.outline.vertex_count > 0:
            if verbose:
                log.info(
                    f"  Board outline: {self.board.outline.vertex_count} vertices from Board6/Data"
                )
        else:
            log.warning(
                "  Board outline: missing Board6/Data VX/VY vertices; "
                "not deriving canonical board outline from layer primitives"
            )
            return
        if self.board.outline is None:
            return
        self.board.outline.cutouts = self._collect_board_outline_cutouts()
        if verbose and self.board.outline.cutouts:
            log.info(
                f"  Board outline cutouts: {len(self.board.outline.cutouts)} "
                "(from ShapeBasedRegions6/Regions6)"
            )

    @staticmethod
    def _iter_rules6_records(raw: bytes) -> list[tuple[dict[str, str], bytes, bytes]]:
        """
        Parse native Rules6/Data records: 2-byte leader + 4-byte length + text.
        """
        records: list[tuple[dict[str, str], bytes, bytes]] = []
        pos = 0
        while pos + 6 <= len(raw):
            leader = raw[pos : pos + 2]
            length = int.from_bytes(raw[pos + 2 : pos + 6], byteorder="little")
            pos += 6
            if pos + length > len(raw):
                break
            raw_payload = raw[pos : pos + length]
            record_bytes = raw_payload
            pos += length
            # Altium ignores a zero-length Rules6 record and reads the rules
            # after it, and keeps a rule with no RULEKIND text, whose leader
            # carries its kind.
            if not raw_payload:
                continue
            if record_bytes[-1] == 0:
                record_bytes = record_bytes[:-1]
            fields = parse_pcb_property_payload(record_bytes)
            records.append((fields, leader, raw_payload))
        return records

    @staticmethod
    def _parse_rules6_records(raw: bytes) -> list[dict[str, str]]:
        return [record for record, _, _ in AltiumPcbDoc._iter_rules6_records(raw)]

    @staticmethod
    def _is_board_cutout_region(region: object) -> bool:
        """
        Return True when a REGION/ShapeBasedRegion represents a board cutout.
        """
        props = dict(getattr(region, "properties", {}) or {})
        is_prop = str(props.get("ISBOARDCUTOUT", "")).strip("\x00").upper() == "TRUE"
        is_flag = bool(getattr(region, "is_board_cutout", False))
        kind = getattr(region, "kind", None)

        kind_value: int | None = None
        try:
            if kind is not None:
                kind_value = int(getattr(kind, "value", kind))
        except (TypeError, ValueError):
            kind_value = None

        is_legacy_region_cutout = (
            isinstance(region, AltiumPcbRegion) and kind_value == 3
        )
        is_shapebased_cutout = (
            isinstance(region, AltiumPcbShapeBasedRegion) and kind_value == 1
        )
        return is_prop or is_flag or is_legacy_region_cutout or is_shapebased_cutout

    @staticmethod
    def _region_cutout_vertices(region: object) -> list["BoardOutlineVertex"]:
        """
        Project REGION/ShapeBasedRegion cutout geometry into board-outline vertices.
        """
        from .altium_board import BoardOutlineVertex

        if isinstance(region, AltiumPcbRegion):
            return [
                BoardOutlineVertex(x_mils=v.x_mils, y_mils=v.y_mils)
                for v in (region.outline_vertices or [])
            ]

        if isinstance(region, AltiumPcbShapeBasedRegion):
            outline = list(region.outline or [])
            if len(outline) >= 2:
                first = outline[0]
                last = outline[-1]
                if math.isclose(
                    first.x_mils, last.x_mils, abs_tol=1e-6
                ) and math.isclose(first.y_mils, last.y_mils, abs_tol=1e-6):
                    outline = outline[:-1]

            result: list[BoardOutlineVertex] = []
            for vertex in outline:
                radius_mils = float(getattr(vertex, "radius_mils", 0.0) or 0.0)
                result.append(
                    BoardOutlineVertex(
                        x_mils=float(vertex.x_mils),
                        y_mils=float(vertex.y_mils),
                        is_arc=bool(
                            getattr(vertex, "is_round", False) and radius_mils > 0.0
                        ),
                        center_x_mils=float(
                            getattr(vertex, "center_x_mils", 0.0) or 0.0
                        ),
                        center_y_mils=float(
                            getattr(vertex, "center_y_mils", 0.0) or 0.0
                        ),
                        radius_mils=radius_mils,
                        start_angle_deg=float(getattr(vertex, "start_angle", 0.0)),
                        end_angle_deg=float(getattr(vertex, "end_angle", 0.0)),
                    )
                )
            return result

        return []

    def _collect_board_outline_cutouts(self) -> list[list["BoardOutlineVertex"]]:
        """
        Collect board cutout contours, preferring ShapeBasedRegions arc geometry.
        """
        shapebased_cutouts: list[list["BoardOutlineVertex"]] = []
        for region in self.shapebased_regions:
            if not self._is_board_cutout_region(region):
                continue
            vertices = self._region_cutout_vertices(region)
            if vertices:
                shapebased_cutouts.append(vertices)

        if shapebased_cutouts:
            return shapebased_cutouts

        region_cutouts: list[list["BoardOutlineVertex"]] = []
        for region in self.regions:
            if not self._is_board_cutout_region(region):
                continue
            vertices = self._region_cutout_vertices(region)
            if vertices:
                region_cutouts.append(vertices)
        return region_cutouts

    def _parse_primitive_section(
        self, ole: AltiumOleFile, section: str, string_table: dict[int, str]
    ) -> None:
        """
        Read one binary primitive section record by record, as Altium does.

        The Header count limits the read (one too low drops the last record,
        one too high stops at the stream end), each record's own type byte
        decides its kind (a Track record inside Arcs6/Data loads as a Track),
        and bytes after the last record are ignored. A record that cannot be
        read ends the section and keeps the records before it; every other
        section still loads.
        """
        # A Data stream whose sector chain loops reads the records before the
        # damage; `_store_raw_streams` reports and keeps it.
        data, _damage = ole.openstream_lossy(section)
        count = _section_header_count(ole, section)
        offset = 0
        read = 0
        while offset < len(data) and (count is None or read < count):
            try:
                consumed = self._parse_primitive_at(
                    section, data, offset, string_table, source_index=read
                )
            except Exception as exc:  # the record ends the section
                log.warning(
                    f"{section}: record at offset {offset} was not loaded: {exc}"
                )
                return
            if consumed is None:
                log.warning(
                    f"{section}: record type 0x{data[offset]:02X} at offset "
                    f"{offset} is not a primitive; the rest is not loaded"
                )
                return
            offset += consumed
            read += 1

    def _parse_primitive_at(
        self,
        section: str,
        data: bytes,
        offset: int,
        string_table: dict[int, str],
        *,
        source_index: int | None = None,
    ) -> int | None:
        """Parse the record at ``offset``; its size, or None for an unknown type."""
        factory = _SECTION_RECORD_FACTORIES.get(
            (section, data[offset])
        ) or _RECORD_FACTORIES.get(data[offset])
        if factory is None:
            return None
        make_record, target = factory
        record = make_record()
        consumed = record.parse_from_binary(data, offset)
        if isinstance(record, AltiumPcbText):
            record.resolve_text_content(string_table)
            # The signature must reflect the resolved text, or an unchanged
            # text reads as edited and is written again.
            record._raw_binary_signature = record._state_signature()
        getattr(self, target).append(record)
        if isinstance(record, AltiumPcbComponentBody):
            self._body_companion_source.capture(record, section, offset, source_index)
        return consumed if consumed > 0 else None

    def _parse_via_structure_streams(
        self, ole: AltiumOleFile, verbose: bool = False
    ) -> None:
        """
        Parse IPC-4761 via-structure side tables and attach them to VIAs.
        """
        if not ole.exists(["ViaStructureManager", "Data"]):
            return
        if not ole.exists(["ViaStructures", "Data"]):
            return

        try:
            if ole.exists(["ViaStructureManager", "Header"]):
                self.via_structure_manager_count = via_structure_header_count(
                    ole.openstream(["ViaStructureManager", "Header"])
                )
            if ole.exists(["ViaStructures", "Header"]):
                self.via_structure_link_count = via_structure_header_count(
                    ole.openstream(["ViaStructures", "Header"])
                )
            structures = parse_via_structure_manager_stream(
                ole.openstream(["ViaStructureManager", "Data"])
            )
            links = parse_via_structure_links_stream(
                ole.openstream(["ViaStructures", "Data"])
            )
        except Exception as exc:
            self._via_structure_parse_failed = True
            log.warning("Failed to parse via-structure streams: %s", exc)
            return

        self.via_structures = list(structures)
        self.via_structure_links = list(links)
        self._via_structure_parse_failed = False
        attach_via_structures_to_vias(self.vias, structures, links)
        if verbose:
            log.info(
                "    Parsed %d via structures and %d via-structure links",
                len(self.via_structures),
                len(self.via_structure_links),
            )

    def _parse_models(self, ole: AltiumOleFile, verbose: bool = False) -> None:
        """
        Parse model stream (length-prefixed MODEL property records).

        Stream preference:
        1. ModelsNoEmbed/Data (full list: embedded + linked models)
        2. Models/Data (legacy/embedded subset)
        """
        self.models, self._models_stream_source = read_pcbdoc_model_catalog(
            ole, verbose=verbose
        )

    @property
    def embedded_fonts_end(self) -> EmbeddedFontsEnd | None:
        """Where Altium stops loading the board's embedded fonts
        (``EmbeddedFontsEnd``; Rust ``PcbEmbeddedFonts::end``): at the first
        counted record whose payload ZDecompress fails on (a corrupt or
        preset-dictionary zlib header, deflate data or an adler32 trailer in
        error, or a stream cut short, on which Altium stops responding), or
        whose fields run past the stream, or after the records the Header
        counts when Data holds more; None where it loads them all. Only
        ``embedded_fonts[:loaded]`` get font cache entries."""
        return embedded_fonts_end(self.embedded_fonts, self._embedded_fonts_walk_end)

    def _parse_embedded_fonts(self, ole: AltiumOleFile, verbose: bool = False) -> None:
        """
        Parse EmbeddedFonts6/Data stream to extract embedded fonts.

        Args:
            ole: Open OLE file
            verbose: Enable verbose output
        """
        try:
            data = ole.openstream(["EmbeddedFonts6", "Data"])
            # Altium reads as many records as the Header counts; a section
            # without its Header loads none.
            count = _section_header_count(ole, "EmbeddedFonts6/Data")
            self.embedded_fonts, self._embedded_fonts_walk_end = (
                parse_embedded_fonts_section(data, 0 if count is None else count)
            )

            if verbose:
                for font in self.embedded_fonts:
                    log.info(f"    Found embedded font: {font.filename}")
        except Exception as e:
            log.warning(f"Failed to parse embedded fonts: {e}")

    def _store_raw_streams(
        self, ole: AltiumOleFile, verbose: bool = False
    ) -> tuple[bytes | None, bytes | None]:
        """
        Store ALL streams as raw binary for complete round-trip preservation.

        CRITICAL: We store raw binary for EVERY stream (both parsed and unparsed)
        because our OOP serialization is not yet complete. This ensures that:
        1. Files open correctly in Altium (all required streams present)
        2. Round-trip preserves everything byte-for-byte
        3. We can incrementally add OOP serialization per-stream

        Once we have complete OOP serialization for a stream, we can exclude it
        from this passthrough and use serialize methods instead.

        Args:
            ole: Open OLE file
            verbose: Enable verbose output
        """
        board_region_header: bytes | None = None
        board_region_data: bytes | None = None
        # Store EVERYTHING - both parsed and unparsed streams
        # This ensures complete preservation until OOP serialization is ready
        for path in ole.listdir():
            if not path:
                continue
            stream_name = "/".join(path)
            try:
                raw, unreadable = ole.openstream_lossy(path)
                if unreadable is not None:
                    # Keep the bytes the chain holds so the save does not
                    # leave the stream out; report the damage.
                    self._unreadable_streams.append((stream_name, unreadable))
                    log.warning(
                        "PcbDoc stream %s is damaged (%s); its %d readable "
                        "bytes are kept",
                        stream_name,
                        unreadable,
                        len(raw),
                    )
                self._raw_streams[stream_name] = raw
                if stream_name == "BoardRegions/Header":
                    board_region_header = raw
                elif stream_name == "BoardRegions/Data":
                    board_region_data = raw
                if verbose:
                    log.debug(
                        f"    Stored raw stream: {stream_name} ({len(self._raw_streams[stream_name])} bytes)"
                    )
            except Exception as e:
                log.warning(f"Could not read stream {stream_name}: {e}")
        return board_region_header, board_region_data

    def _capture_board_region_source_negative_evidence(
        self,
        ole: AltiumOleFile,
        header: bytes | None,
        data: bytes | None,
    ) -> None:
        has_header = ole.exists(["BoardRegions", "Header"])
        has_data = ole.exists(["BoardRegions", "Data"])
        if not has_header and not has_data:
            self._board_region_source_negative_evidence = "absent"
        elif has_header and has_data and header == bytes(4) and data == b"":
            # Fresh read results exclude stale passthrough entries after reparse.
            self._board_region_source_negative_evidence = "empty"

    def _parse_union_streams(self, *, verbose: bool) -> None:
        """
        Decode read-only union catalogs from raw passthrough streams.
        """
        # A union section that fails to load is reported and read as empty,
        # as Altium's loader does for any storage section (Altium
        # the reader tolerance notes); the stream still saves back unchanged.
        try:
            self.union_name_records = decode_pcb_union_name_records_from_streams(
                self._raw_streams
            )
        except ValueError as exc:
            log.warning(f"UnionNames/Data was not loaded: {exc}")
        try:
            self.smart_unions = decode_pcb_smart_union_records_from_streams(
                self._raw_streams
            )
        except ValueError as exc:
            log.warning(f"SmartUnions/Data was not loaded: {exc}")
        if verbose and (self.union_name_records or self.smart_unions):
            log.info(
                "    Parsed %d union name record(s), %d smart-union record(s)",
                len(self.union_name_records),
                len(self.smart_unions),
            )

    def _parse_custom_mask_shapes(self) -> None:
        """Decode the pads' mask-layer shapes from the raw passthrough
        streams; the stream still saves back unchanged."""

        try:
            self.custom_mask_shapes = decode_pcb_custom_mask_shapes_from_streams(
                self._raw_streams
            )
        except ValueError as exc:
            log.warning(f"CustomMaskShapes/Data was not loaded: {exc}")

    def pad_mask_shape(
        self, pad_index: int, layer: PcbMaskShapeLayer
    ) -> PcbMaskLayerShape | None:
        """The shape the pad at ``pad_index`` in ``pads`` keeps on mask
        ``layer``: the first record naming the pad that saves a slot for it."""

        for record in self.custom_mask_shapes:
            if record.pad == pad_index:
                shape = record.layer(layer)
                if shape is not None:
                    return shape
        return None

    def _parse_layer_kind_mapping(self) -> None:
        """
        Decode mechanical layer kind assignments from raw passthrough streams.
        """
        data = self._raw_streams.get("LayerKindMapping/Data")
        if data is None:
            self._layer_kind_mapping_data = PcbLayerKindMapping.make_default()
        else:
            self._layer_kind_mapping_data = PcbLayerKindMapping.from_bytes(data)
        self.mechanical_layer_kinds = self._layer_kind_mapping_data.mapping

    def save(self, filepath: Path | str, verbose: bool = False) -> None:
        """
        Save to binary PcbDoc format.

        This is the canonical public write path for PcbDoc files.

        Args:
            filepath: Destination `.PcbDoc` path.
            verbose: Enable progress logging during serialization.
        """
        output_path = Path(filepath)
        if self._authoring_builder is not None:
            self._authoring_builder.save(output_path)
            if self._union_authoring_dirty:
                parsed = self.from_file(output_path, verbose=verbose)
                parsed.union_name_records = self.union_name_records
                parsed.smart_unions = self.smart_unions
                parsed._union_authoring_dirty = True
                parsed._smart_union_authoring_dirty = self._smart_union_authoring_dirty
                parsed._to_file_impl(output_path, verbose=verbose)
            self._sync_from_saved_authoring_file(output_path, verbose=verbose)
            return
        self._to_file_impl(output_path, verbose=verbose)

    def _write_passthrough_streams(
        self, writer: AltiumOleWriter, *, verbose: bool
    ) -> None:
        """
        Write untouched OLE streams back into the output document.
        """
        owns_via_structure_streams = via_model_owns_structure_streams(
            self.vias,
            via_structures=self.via_structures,
            via_structure_links=self.via_structure_links,
            parse_failed=self._via_structure_parse_failed,
        )
        for stream_name, data in self._raw_streams.items():
            if owns_via_structure_streams and stream_name in VIA_STRUCTURE_STREAM_NAMES:
                continue
            if self._xsignals_dirty and stream_name == "Board6/Data":
                continue
            if self._xsignal_classes_dirty and stream_name in {
                "SignalClasses/Header",
                "SignalClasses/Data",
            }:
                continue
            writer.add_stream(stream_name, data)
            if verbose:
                log.info(f"  Wrote passthrough stream: {stream_name}")

    @staticmethod
    def _strict_shapebased_region_count(data: bytes) -> int:
        """Count complete shape-region frames and reject gaps or trailers."""
        offset = 0
        count = 0
        while offset < len(data):
            frame_size = 5 + struct.unpack_from("<I", data, offset + 1)[0]
            frame_end = offset + frame_size
            if frame_end > len(data):
                raise ValueError(
                    f"Truncated ShapeBasedRegions6 frame at offset {offset}"
                )
            consumed = AltiumPcbShapeBasedRegion().parse_from_binary(
                data[offset:frame_end]
            )
            if consumed != frame_size:
                raise ValueError(
                    f"Invalid ShapeBasedRegions6 frame length at offset {offset}"
                )
            offset = frame_end
            count += 1
        if offset != len(data):
            raise ValueError(
                f"ShapeBasedRegions6 has trailing bytes at offset {offset}"
            )
        return count

    def _capture_source_counted_section_state(self) -> None:
        """Capture parse-time counts needed to distinguish deletion from no-op."""
        self._source_counted_section_counts = {
            "Tracks6": len(self.tracks),
            "Arcs6": len(self.arcs),
            "Pads6": len(self.pads),
            "Vias6": len(self.vias),
            "Texts6": len(self.texts),
            "WideStrings6": len(self.widestrings_table),
            "Fills6": len(self.fills),
            "Regions6": len(self.regions),
            "BoardRegions": len(self.board_regions),
            "ShapeBasedRegions6": len(self.shapebased_regions),
            "ComponentBodies6": len(self.component_bodies),
            "ShapeBasedComponentBodies6": len(self.shapebased_component_bodies),
            "Models": sum(1 for model in self.models if model.is_embedded),
            "ModelsNoEmbed": (
                len(self.models)
                if self._models_stream_source == "ModelsNoEmbed/Data"
                else 0
            ),
            "Rules6": len(self.rules),
            "DifferentialPairs6": len(self.differential_pairs),
            "Dimensions6": len(self.dimensions),
            "ExtendedPrimitiveInformation": len(self.extended_primitive_information),
            "CornerRadiusChamfer": len(self.corner_radius_chamfer),
            "CustomShapes": len(self.custom_shapes),
            "Components6": len(self.components),
            "ViaStructureManager": len(self.via_structures),
            "ViaStructures": len(self.via_structure_links),
        }
        self._source_counted_sections_needing_repair = set()
        for section_name, expected_count in self._source_counted_section_counts.items():
            header_key = f"{section_name}/Header"
            data_key = f"{section_name}/Data"
            header = self._raw_streams.get(header_key)
            data = self._raw_streams.get(data_key)
            has_header = header_key in self._raw_streams
            has_data = data_key in self._raw_streams
            if not has_header and not has_data:
                continue
            malformed_pair = (
                not has_header
                or not has_data
                or header is None
                or len(header) != 4
                or struct.unpack("<I", header)[0] != expected_count
            )
            repair_is_lossless = expected_count > 0 or not has_data or data == b""
            if malformed_pair and repair_is_lossless:
                self._source_counted_sections_needing_repair.add(section_name)

        raw = self._raw_streams.get("ShapeBasedRegions6/Data", b"")
        raw_records = b"".join(
            bytes(region._raw_binary or b"") for region in self.shapebased_regions
        )
        try:
            strict_count = self._strict_shapebased_region_count(raw)
        except (ValueError, IndexError, OverflowError, struct.error):
            self._source_shapebased_regions_rewrite_safe = False
        else:
            self._source_shapebased_regions_rewrite_safe = (
                strict_count == len(self.shapebased_regions) and raw_records == raw
            )
        if not self._source_shapebased_regions_rewrite_safe:
            self._source_counted_sections_needing_repair.discard("ShapeBasedRegions6")

    def _should_write_counted_section(
        self,
        section_name: str,
        record_count: int,
    ) -> bool:
        return (
            record_count > 0
            or self._source_counted_section_counts.get(section_name, 0) > 0
            or section_name in self._source_counted_sections_needing_repair
        )

    def _write_counted_section(
        self,
        writer: AltiumOleWriter,
        section_name: str,
        *,
        record_count: int,
        data: bytes,
        force: bool = False,
    ) -> bool:
        """Write a counted Header/Data pair from one authoritative count."""
        if not force and not self._should_write_counted_section(
            section_name, record_count
        ):
            return False
        if record_count < 0 or record_count > 0xFFFFFFFF:
            raise ValueError(f"{section_name} record count exceeds uint32")
        writer.add_stream(f"{section_name}/Header", struct.pack("<I", record_count))
        writer.add_stream(f"{section_name}/Data", data)
        return True

    def _write_via_structure_streams(
        self, writer: AltiumOleWriter, *, verbose: bool
    ) -> None:
        """
        Write IPC-4761 via-structure side-table streams from the VIA model.
        """
        if not via_model_owns_structure_streams(
            self.vias,
            via_structures=self.via_structures,
            via_structure_links=self.via_structure_links,
            parse_failed=self._via_structure_parse_failed,
        ):
            return
        structures, links = build_via_structure_model_for_vias(
            self.vias,
            existing_structures=self.via_structures,
        )
        self.via_structures = structures
        self.via_structure_links = links
        self.via_structure_manager_count = len(structures)
        self.via_structure_link_count = len(links)
        if verbose:
            log.info(
                "  Writing IPC-4761 via structures (%d structures, %d links)...",
                len(structures),
                len(links),
            )
        self._write_counted_section(
            writer,
            "ViaStructureManager",
            record_count=len(structures),
            data=serialize_via_structure_manager_stream(structures),
            force=True,
        )
        self._write_counted_section(
            writer,
            "ViaStructures",
            record_count=len(links),
            data=serialize_via_structure_links_stream(links),
            force=True,
        )

    def _write_union_streams(self, writer: AltiumOleWriter, *, verbose: bool) -> None:
        """
        Write user-union catalog streams after explicit union authoring.
        """
        if not self._union_authoring_dirty:
            return
        writer.add_stream("UnionNames/Header", b"\x01\x00\x00\x00")
        writer.add_stream(
            "UnionNames/Data",
            encode_pcb_union_name_records(self.union_name_records),
        )
        if self._smart_union_authoring_dirty:
            # SmartUnions/Header is the record count.
            writer.add_stream(
                "SmartUnions/Header", struct.pack("<I", len(self.smart_unions))
            )
            writer.add_stream(
                "SmartUnions/Data", encode_pcb_smart_union_records(self.smart_unions)
            )
        if verbose:
            log.info(
                "  Wrote UnionNames streams (%d record(s))",
                len(self.union_name_records),
            )

    def _write_basic_primitive_streams(
        self, writer: AltiumOleWriter, *, verbose: bool
    ) -> None:
        """
        Write the primary primitive data streams.
        """
        if self._should_write_counted_section("Tracks6", len(self.tracks)):
            if verbose:
                log.info(f"  Writing Tracks6/Data ({len(self.tracks)} tracks)...")
            self._write_counted_section(
                writer,
                "Tracks6",
                record_count=len(self.tracks),
                data=self._serialize_tracks(),
                force=True,
            )

        if self._should_write_counted_section("Arcs6", len(self.arcs)):
            if verbose:
                log.info(f"  Writing Arcs6/Data ({len(self.arcs)} arcs)...")
            self._write_counted_section(
                writer,
                "Arcs6",
                record_count=len(self.arcs),
                data=self._serialize_arcs(),
                force=True,
            )

        if self._should_write_counted_section("Pads6", len(self.pads)):
            if verbose:
                log.info(f"  Writing Pads6/Data ({len(self.pads)} pads)...")
            self._write_counted_section(
                writer,
                "Pads6",
                record_count=len(self.pads),
                data=self._serialize_pads(),
                force=True,
            )

        if self._should_write_counted_section("Vias6", len(self.vias)):
            if verbose:
                log.info(f"  Writing Vias6/Data ({len(self.vias)} vias)...")
            self._write_counted_section(
                writer,
                "Vias6",
                record_count=len(self.vias),
                data=self._serialize_vias(),
                force=True,
            )

        if self._should_write_counted_section("Texts6", len(self.texts)):
            if verbose:
                log.info(f"  Writing Texts6/Data ({len(self.texts)} texts)...")
            widestrings_data = self._serialize_widestrings6()
            self._write_counted_section(
                writer,
                "WideStrings6",
                record_count=len(self.widestrings_table),
                data=widestrings_data,
                force=True,
            )
            self._write_counted_section(
                writer,
                "Texts6",
                record_count=len(self.texts),
                data=self._serialize_texts(),
                force=True,
            )

        if self._should_write_counted_section("Fills6", len(self.fills)):
            if verbose:
                log.info(f"  Writing Fills6/Data ({len(self.fills)} fills)...")
            self._write_counted_section(
                writer,
                "Fills6",
                record_count=len(self.fills),
                data=self._serialize_fills(),
                force=True,
            )

        if self._should_write_counted_section("Regions6", len(self.regions)):
            if verbose:
                log.info(f"  Writing Regions6/Data ({len(self.regions)} regions)...")
            self._write_counted_section(
                writer,
                "Regions6",
                record_count=len(self.regions),
                data=self._serialize_regions(),
                force=True,
            )

        if self._should_write_counted_section("BoardRegions", len(self.board_regions)):
            if verbose:
                log.info(
                    f"  Writing BoardRegions/Data ({len(self.board_regions)} board regions)..."
                )
            self._write_counted_section(
                writer,
                "BoardRegions",
                record_count=len(self.board_regions),
                data=self._serialize_board_regions(),
                force=True,
            )

    def _write_component_streams(
        self, writer: AltiumOleWriter, *, verbose: bool
    ) -> None:
        """
        Write component placement records after semantic component mutation.
        """
        if not self._union_authoring_dirty:
            return
        if verbose:
            log.info(
                f"  Writing Components6/Data ({len(self.components)} components)..."
            )
        self._write_counted_section(
            writer,
            "Components6",
            record_count=len(self.components),
            data=build_component_stream(self.components),
            force=True,
        )

    def _write_shapebased_region_stream(
        self, writer: AltiumOleWriter, *, verbose: bool
    ) -> None:
        """
        Write shape-based regions when OOP serialization is safe to use.
        """
        current_count = len(self.shapebased_regions)
        if not self._should_write_counted_section("ShapeBasedRegions6", current_count):
            return
        if verbose:
            log.info(
                f"  Writing ShapeBasedRegions6/Data ({len(self.shapebased_regions)} shape-based regions)..."
            )
        raw_stream_key = "ShapeBasedRegions6/Data"
        raw_stream = self._raw_streams.get(raw_stream_key)
        source_count = self._source_counted_section_counts.get("ShapeBasedRegions6", 0)
        count_changed = current_count != source_count
        repair_needed = (
            "ShapeBasedRegions6" in self._source_counted_sections_needing_repair
        )
        if repair_needed and not self._source_shapebased_regions_rewrite_safe:
            raise ValueError(
                "Cannot repair ShapeBasedRegions6 Header because the source "
                "Data stream contains unparsed bytes"
            )
        if count_changed and not self._source_shapebased_regions_rewrite_safe:
            raise ValueError(
                "Cannot change ShapeBasedRegions6 record count because the "
                "source Data stream contains unparsed bytes"
            )
        shapebased_regions_data = self._serialize_shapebased_regions()
        if self._source_shapebased_regions_rewrite_safe:
            try:
                serialized_count = self._strict_shapebased_region_count(
                    shapebased_regions_data
                )
            except (ValueError, IndexError, OverflowError, struct.error) as exc:
                raise ValueError(
                    "Cannot write invalid ShapeBasedRegions6 record framing"
                ) from exc
            if serialized_count != current_count:
                raise ValueError(
                    "ShapeBasedRegions6 serialized count does not match collection"
                )
        elif raw_stream is not None and len(shapebased_regions_data) != len(raw_stream):
            log.debug(
                f"  SBR stream size mismatch ({len(shapebased_regions_data)} vs "
                f"{len(raw_stream)}), using raw stream passthrough"
            )
            return
        self._write_counted_section(
            writer,
            "ShapeBasedRegions6",
            record_count=current_count,
            data=shapebased_regions_data,
            force=True,
        )

    def _write_component_body_streams(
        self, writer: AltiumOleWriter, *, verbose: bool
    ) -> None:
        """
        Write component body streams.
        """
        if self._should_write_counted_section(
            "ComponentBodies6", len(self.component_bodies)
        ):
            if verbose:
                log.info(
                    f"  Writing ComponentBodies6/Data ({len(self.component_bodies)} component bodies)..."
                )
            self._write_counted_section(
                writer,
                "ComponentBodies6",
                record_count=len(self.component_bodies),
                data=self._serialize_component_bodies(),
                force=True,
            )

        if self._should_write_counted_section(
            "ShapeBasedComponentBodies6", len(self.shapebased_component_bodies)
        ):
            if verbose:
                log.info(
                    "  Writing ShapeBasedComponentBodies6/Data (%d shape-based component bodies)...",
                    len(self.shapebased_component_bodies),
                )
            self._write_counted_section(
                writer,
                "ShapeBasedComponentBodies6",
                record_count=len(self.shapebased_component_bodies),
                data=self._serialize_shapebased_component_bodies(),
                force=True,
            )

    def _model_catalog_unchanged(self) -> bool:
        """
        Whether the model records still serialize to the catalog they came from.

        Altium's split of models between `Models` and `ModelsNoEmbed` is not
        a simple embedded filter, so a catalog that was
        not edited keeps both source streams as Altium wrote them.
        """
        source = self._models_stream_source
        if source is None or source not in self._raw_streams:
            return False
        if {"Models", "ModelsNoEmbed"} & self._source_counted_sections_needing_repair:
            return False
        return self._serialize_models(self.models) == self._raw_streams[source]

    def _write_model_streams(self, writer: AltiumOleWriter, *, verbose: bool) -> None:
        """
        Write embedded and linked model metadata streams.
        """
        embedded_models = [model for model in self.models if model.is_embedded]
        if not (
            self.models
            or self._source_counted_section_counts.get("Models", 0) > 0
            or self._source_counted_section_counts.get("ModelsNoEmbed", 0) > 0
            or "Models" in self._source_counted_sections_needing_repair
            or "ModelsNoEmbed" in self._source_counted_sections_needing_repair
        ):
            return
        if self._model_catalog_unchanged():
            # The raw Models and ModelsNoEmbed streams are already written.
            return
        if verbose:
            log.info(
                f"  Writing model metadata streams ({len(self.models)} model records)..."
            )

        models_data_all = self._serialize_models(self.models)
        models_data_embedded = self._serialize_models(embedded_models)
        write_models_no_embed = (
            self._models_stream_source == "ModelsNoEmbed/Data"
            or "ModelsNoEmbed/Data" in self._raw_streams
            or len(embedded_models) != len(self.models)
        )
        if write_models_no_embed:
            self._write_counted_section(
                writer,
                "ModelsNoEmbed",
                record_count=len(self.models),
                data=models_data_all,
                force=True,
            )
            self._write_counted_section(
                writer,
                "Models",
                record_count=len(embedded_models),
                data=models_data_embedded,
                force=True,
            )
            return
        self._write_counted_section(
            writer,
            "Models",
            record_count=len(self.models),
            data=models_data_all,
            force=True,
        )

    def _write_support_streams(self, writer: AltiumOleWriter, *, verbose: bool) -> None:
        """
        Write remaining parsed support streams.
        """
        if self._should_write_counted_section("Rules6", len(self.rules)):
            if verbose:
                log.info(f"  Writing Rules6/Data ({len(self.rules)} rules)...")
            self._write_counted_section(
                writer,
                "Rules6",
                record_count=len(self.rules),
                data=self._serialize_rules(),
                force=True,
            )

        if self._should_write_counted_section(
            "DifferentialPairs6", len(self.differential_pairs)
        ):
            if verbose:
                log.info(
                    "  Writing DifferentialPairs6/Data (%d pairs)...",
                    len(self.differential_pairs),
                )
            self._write_counted_section(
                writer,
                "DifferentialPairs6",
                record_count=len(self.differential_pairs),
                data=self._serialize_differential_pairs(),
                force=True,
            )

        if self._should_write_counted_section("Dimensions6", len(self.dimensions)):
            if verbose:
                log.info(
                    f"  Writing Dimensions6/Data ({len(self.dimensions)} dimensions)..."
                )
            self._write_counted_section(
                writer,
                "Dimensions6",
                record_count=len(self.dimensions),
                data=self._serialize_dimensions(),
                force=True,
            )

        if self._should_write_counted_section(
            "ExtendedPrimitiveInformation",
            len(self.extended_primitive_information),
        ):
            if verbose:
                log.info(
                    "  Writing ExtendedPrimitiveInformation/Data (%d records)...",
                    len(self.extended_primitive_information),
                )
            self._write_counted_section(
                writer,
                "ExtendedPrimitiveInformation",
                record_count=len(self.extended_primitive_information),
                data=self._serialize_extended_primitive_information(),
                force=True,
            )

        corner_records = corner_radius_chamfer_records_for_pads(
            self.corner_radius_chamfer, self.pads
        )
        self.corner_radius_chamfer = corner_records
        if self._should_write_counted_section(
            "CornerRadiusChamfer", len(corner_records)
        ):
            if verbose:
                log.info(
                    "  Writing CornerRadiusChamfer/Data (%d records)...",
                    len(corner_records),
                )
            self._write_counted_section(
                writer,
                "CornerRadiusChamfer",
                record_count=len(corner_records),
                data=serialize_corner_radius_chamfer_records(corner_records),
                force=True,
            )

        if self._should_write_counted_section("CustomShapes", len(self.custom_shapes)):
            if verbose:
                log.info(
                    "  Writing CustomShapes/Data (%d records)...",
                    len(self.custom_shapes),
                )
            self._write_counted_section(
                writer,
                "CustomShapes",
                record_count=len(self.custom_shapes),
                data=self._serialize_custom_shapes(),
                force=True,
            )

        self._write_xsignal_streams(writer)

    def _write_xsignal_streams(self, writer: AltiumOleWriter) -> None:
        """Write modified Board6 PINPAIR* xSignals and SignalClasses streams."""
        if self._xsignals_dirty and "Board6/Data" in self._raw_streams:
            from .altium_pcbdoc_builder import PcbDocBoardData

            updated_board6 = (
                PcbDocBoardData.from_bytes(self._raw_streams["Board6/Data"])
                .with_xsignals(self.xsignals)
                .build_stream()
            )
            writer.add_stream("Board6/Data", updated_board6)

        if self._xsignal_classes_dirty:
            from .altium_pcbdoc_builder import PcbDocSignalClassesData

            raw_sig = self._raw_streams.get("SignalClasses/Data")
            sig_data = (
                PcbDocSignalClassesData.from_bytes(raw_sig)
                if raw_sig
                else PcbDocSignalClassesData.default()
            )
            for cls_obj in self.xsignal_classes:
                if cls_obj.super_class:
                    continue
                if (
                    self._dirty_xsignal_class_names
                    and cls_obj.name.strip().upper() not in self._dirty_xsignal_class_names
                ):
                    continue
                sig_data = sig_data.with_added_class(
                    cls_obj.name,
                    cls_obj.members,
                    unique_id=cls_obj.unique_id or None,
                )
            writer.add_stream("SignalClasses/Header", sig_data.build_header())
            writer.add_stream("SignalClasses/Data", sig_data.build_stream())

    def _to_file_impl(self, filepath: Path, verbose: bool = False) -> None:
        """
        Internal write implementation.
        """
        filepath = Path(filepath).resolve()

        if verbose:
            log.info(f"Writing PcbDoc: {filepath.name}")

        # Create OLE writer
        writer = AltiumOleWriter()

        self._write_passthrough_streams(writer, verbose=verbose)
        self._write_component_streams(writer, verbose=verbose)
        self._write_basic_primitive_streams(writer, verbose=verbose)
        self._write_shapebased_region_stream(writer, verbose=verbose)
        self._write_component_body_streams(writer, verbose=verbose)
        self._write_model_streams(writer, verbose=verbose)
        self._write_support_streams(writer, verbose=verbose)
        self._write_via_structure_streams(writer, verbose=verbose)
        self._write_union_streams(writer, verbose=verbose)

        # Write to file
        writer.write(str(filepath))

        if verbose:
            log.info(f"Successfully wrote {filepath.name}")

    def compute_board_centroid_mils(self) -> tuple[float, float] | None:
        """
        Compute a stable board centroid in mils from board-outline geometry.

        Uses polygon centroid (shoelace) when possible and falls back to the
        board-outline bounding-box center for degenerate outlines.

        Returns:
            `(x_mils, y_mils)` centroid in board coordinates, or `None` when
            the document has no board outline.
        """
        outline = getattr(self.board, "outline", None) if self.board else None
        vertices = list(getattr(outline, "vertices", []) or [])
        if not vertices:
            return None

        points = [(float(v.x_mils), float(v.y_mils)) for v in vertices]
        if len(points) < 3:
            if outline is None:
                return None
            min_x, min_y, max_x, max_y = outline.bounding_box
            return ((min_x + max_x) * 0.5, (min_y + max_y) * 0.5)

        if points[0] != points[-1]:
            points.append(points[0])

        area2 = 0.0
        cx_acc = 0.0
        cy_acc = 0.0
        for idx in range(len(points) - 1):
            x0, y0 = points[idx]
            x1, y1 = points[idx + 1]
            cross = x0 * y1 - x1 * y0
            area2 += cross
            cx_acc += (x0 + x1) * cross
            cy_acc += (y0 + y1) * cross

        if math.isclose(area2, 0.0, abs_tol=1e-9):
            if outline is None:
                return None
            min_x, min_y, max_x, max_y = outline.bounding_box
            return ((min_x + max_x) * 0.5, (min_y + max_y) * 0.5)

        centroid_x = cx_acc / (3.0 * area2)
        centroid_y = cy_acc / (3.0 * area2)
        return (centroid_x, centroid_y)

    def compute_board_centroid_relative_to_origin_mils(
        self,
    ) -> tuple[float, float] | None:
        """
        Compute board centroid offset from board datum/origin in mils.

        Returns:
            `(x_mils, y_mils)` centroid relative to the board origin, or `None`
            when the document has no board outline.
        """
        centroid = self.compute_board_centroid_mils()
        if centroid is None:
            return None
        origin_x = float(getattr(self.board, "origin_x", 0.0)) if self.board else 0.0
        origin_y = float(getattr(self.board, "origin_y", 0.0)) if self.board else 0.0
        return (centroid[0] - origin_x, centroid[1] - origin_y)

    def fab(self, **options: "Unpack[ContextOptions]") -> "Fab":
        """
        This board's Fab outputs and views, with its inputs fixed.

        Args:
            **options: The board's inputs (`ContextOptions`): its project
                (by default the PrjPcb that lists the board), parameters,
                variant, output moment, build number and fonts, and the
                view options every output shares.

        Returns:
            A `Fab`, whose `to_gerbers`, `to_nc_drill` and `view` calls
            share one draw of the board.

        Raises:
            TypeError: For an option the inputs do not have.
            ValueError: For a value an option rejects.
        """
        from .fab.fab import Fab, decoded_options
        from .fab_view_contracts.generated import FabContextOptions

        return Fab(self, decoded_options(options, FabContextOptions))

    def to_gerbers(self, **options: "Unpack[BoardGerberOptions]") -> "FabOutput":
        """
        This board's Gerber files, in memory, in one call.

        Args:
            **options: The board's inputs (`ContextOptions`, as `fab` takes
                them) and the Gerber options (`GerberOptions`), together.

        Returns:
            The `FabOutput` of `self.fab(...).to_gerbers(...)`.

        Raises:
            TypeError: For an option neither takes.
            ValueError: For a value an option rejects.
        """
        from .fab.fab import board_output

        return board_output(self, "gerber", options)

    def to_nc_drill(self, **options: "Unpack[BoardNcDrillOptions]") -> "FabOutput":
        """
        This board's NC drill set, in memory, in one call.

        Args:
            **options: The board's inputs (`ContextOptions`, as `fab` takes
                them) and the NC drill options (`NcDrillOptions`), together.

        Returns:
            The `FabOutput` of `self.fab(...).to_nc_drill(...)`.

        Raises:
            TypeError: For an option neither takes.
            ValueError: For a value an option rejects.
        """
        from .fab.fab import board_output

        return board_output(self, "nc_drill", options)

    def to_pnp(self, **options: "Unpack[BoardPnpOptions]") -> "FabOutput":
        """
        This board's Pick and Place file as Altium writes it, in memory, in
        one call.

        Args:
            **options: The board's inputs (`ContextOptions`, as `fab` takes
                them) and the Pick and Place options (`PnpOptions`: `units`,
                `panel`), together.

        Returns:
            The `FabOutput` of `self.fab(...).to_pnp(...)`: one CSV,
            `Pick Place for <board>.csv`.

        Raises:
            TypeError: For an option neither takes.
            ValueError: For a value an option rejects.
        """
        from .fab.fab import board_output

        return board_output(self, "pnp", options)

    def to_bom(self, **options: "Unpack[BoardBomOptions]") -> "FabOutput":
        """
        This board's PCB BOM as Altium writes it from the PcbDoc, in memory,
        in one call.

        Args:
            **options: The board's inputs (`ContextOptions`, as `fab` takes
                them) and the BOM options (`BomOptions`: `bom_rules`,
                `panel`), together.

        Returns:
            The `FabOutput` of `self.fab(...).to_bom(...)`: one CSV,
            `Bill of Materials-<board>.csv`, one row per part.

        Raises:
            TypeError: For an option neither takes.
            ValueError: For a value an option rejects.
        """
        from .fab.fab import board_output

        return board_output(self, "bom", options)

    def to_ipc2581(self, **options: "Unpack[BoardIpc2581Options]") -> "FabOutput":
        """
        This board's IPC-2581B document, in memory, in one call.

        Args:
            **options: The board's inputs (`ContextOptions`, as `fab` takes
                them) and the IPC-2581 options (`Ipc2581Options`), together.

        Returns:
            The `FabOutput` of `self.fab(...).to_ipc2581(...)`: one file,
            `<stem>.cvg`.

        Raises:
            TypeError: For an option neither takes.
            ValueError: For a value an option rejects.
        """
        from .fab.fab import board_output

        return board_output(self, "ipc2581", options)

    def to_odbpp(self, **options: "Unpack[BoardOdbppOptions]") -> "FabOutput":
        """
        This board's ODB++Design v8.1u4 job, in memory, in one call.

        Args:
            **options: The board's inputs (`ContextOptions`, as `fab` takes
                them) and the ODB++ options (`OdbppOptions`), together.

        Returns:
            The `FabOutput` of `self.fab(...).to_odbpp(...)`: one archive file
            (`<job_name>.tgz` or `<job_name>.zip`) or directory file tree.

        Raises:
            TypeError: For an option neither takes.
            ValueError: For a value an option rejects.
        """
        from .fab.fab import board_output

        return board_output(self, "odbpp", options)

    def to_svg(self, **options: "Unpack[BoardSvgOptions]") -> "FabOutput":
        """
        This board as one SVG image, in memory, in one call.

        Args:
            **options: The board's inputs (`ContextOptions`, as `fab` takes
                them; project parameters are `parameters`) and the SVG options
                (`SvgOptions`: `layers`, `layer_colours`, `scale`, `mirror`,
                `clip_to_outline`, `clip_holes`, `metadata`,
                `hidden_component_texts`, `degenerate_strokes`), together.

        Returns:
            The `FabOutput` of `self.fab(...).to_svg(...)`: one file,
            `board.svg` (`output["board.svg"].text`).

        Raises:
            TypeError: For an option neither takes.
            ValueError: For a value an option rejects.
        """
        from .fab.fab import board_output

        return board_output(self, "svg", options)

    def to_layer_svgs(self, **options: "Unpack[BoardSvgOptions]") -> "FabOutput":
        """
        This board as one SVG image per layer key, in memory, in one call.

        Args:
            **options: The board's inputs (`ContextOptions`) and the SVG
                options (`SvgOptions`), together, as `to_svg` takes them.

        Returns:
            The `FabOutput` of `self.fab(...).to_layer_svgs(...)`: one file
            per layer key of the board's Fab view (`<key>.svg`) and the
            holes (`DRILLS.svg`), each in the board's frame.

        Raises:
            TypeError: For an option neither takes.
            ValueError: For a value an option rejects.
        """
        from .fab.fab import board_output

        return board_output(self, "layer_svgs", options)

    def _build_footprint_group_index(
        self,
    ) -> tuple[
        list[tuple[tuple[str, str], str, int]], dict[tuple[str, str], list[int]], int
    ]:
        """
        Group components by extracted footprint identity while preserving board order.
        """
        group_order: list[tuple[tuple[str, str], str, int]] = []
        groups: dict[tuple[str, str], list[int]] = {}
        counts: dict[str, int] = {}
        emitted_names: set[str] = set()
        unique_patterns: dict[str, None] = {}
        for idx, comp in enumerate(self.components):
            if not comp.footprint:
                continue
            pattern = comp.footprint
            unique_patterns.setdefault(pattern, None)
            source_footprint_library = str(
                getattr(comp, "source_footprint_library", "") or ""
            )
            group_key = (pattern, source_footprint_library)
            if group_key not in groups:
                pattern_key = pattern.casefold()
                occurrence = counts.get(pattern_key, 0) + 1
                emitted_name = pattern if occurrence == 1 else f"{pattern}_{occurrence}"
                while emitted_name.casefold() in emitted_names:
                    occurrence += 1
                    emitted_name = f"{pattern}_{occurrence}"
                counts[pattern_key] = occurrence
                emitted_names.add(emitted_name.casefold())
                groups[group_key] = []
                group_order.append((group_key, emitted_name, occurrence))
            groups[group_key].append(idx)
        return group_order, groups, len(unique_patterns)

    @staticmethod
    def _primitive_component_index(prim: object, component_count: int) -> int | None:
        value = getattr(prim, "component_index", None)
        if not isinstance(value, int) or value < 0 or value >= component_count:
            return None
        return value

    def _footprint_asset_counts(
        self,
        group_order: list[tuple[tuple[str, str], str, int]],
        fp_groups: dict[tuple[str, str], list[int]],
    ) -> list[tuple[int, int]]:
        """
        Return `(pad_count, primitive_count)` in footprint group order.

        This mirrors the normal PcbDoc footprint extraction selection rules
        without constructing localized footprint objects. Custom pads still use
        the extraction path because their region localization can synthesize
        footprint-local shape records.
        """
        representative_indices: list[int] = []
        for group_key, _emitted_name, _occurrence in group_order:
            component_indices = fp_groups[group_key]
            if not component_indices:
                raise RuntimeError(
                    "PcbDoc footprint inventory group has no representative component"
                )
            representative_indices.append(component_indices[0])

        component_count = len(self.components)
        pad_counts = [0] * component_count
        direct_primitive_counts = [0] * component_count
        region_counts = [0] * component_count
        shape_based_region_counts = [0] * component_count
        component_body_counts = [0] * component_count
        shape_based_component_body_counts = [0] * component_count
        custom_pad_components: set[int] = set()

        for pad in self.pads:
            comp_idx = self._primitive_component_index(pad, component_count)
            if comp_idx is None:
                continue
            pad_counts[comp_idx] += 1
            direct_primitive_counts[comp_idx] += 1
            if getattr(pad, "custom_shape", None) is not None:
                custom_pad_components.add(comp_idx)

        if any(
            comp_idx in custom_pad_components for comp_idx in representative_indices
        ):
            extracted_footprints = self._extract_footprints()
            if len(extracted_footprints) != len(group_order):
                raise RuntimeError(
                    "PcbDoc footprint extraction count does not match inventory groups"
                )
            return [
                (
                    len(getattr(footprint, "pads", []) or []),
                    len(getattr(footprint, "_record_order", []) or []),
                )
                for footprint in extracted_footprints
            ]

        for primitives in (self.vias, self.tracks, self.arcs, self.fills):
            for prim in primitives:
                comp_idx = self._primitive_component_index(prim, component_count)
                if comp_idx is not None:
                    direct_primitive_counts[comp_idx] += 1

        for text in self.texts:
            comp_idx = self._primitive_component_index(text, component_count)
            if (
                comp_idx is not None
                and not getattr(text, "is_comment", False)
                and not getattr(text, "is_designator", False)
            ):
                direct_primitive_counts[comp_idx] += 1

        for region in self.regions:
            comp_idx = self._primitive_component_index(region, component_count)
            if comp_idx is not None:
                region_counts[comp_idx] += 1
                direct_primitive_counts[comp_idx] += 1

        for region in self.shapebased_regions:
            comp_idx = self._primitive_component_index(region, component_count)
            if comp_idx is not None:
                shape_based_region_counts[comp_idx] += 1

        for body in self.component_bodies:
            comp_idx = self._primitive_component_index(body, component_count)
            if comp_idx is not None:
                component_body_counts[comp_idx] += 1
                direct_primitive_counts[comp_idx] += 1

        for body in self.shapebased_component_bodies:
            comp_idx = self._primitive_component_index(body, component_count)
            if comp_idx is not None:
                shape_based_component_body_counts[comp_idx] += 1

        return [
            (
                pad_counts[comp_idx],
                direct_primitive_counts[comp_idx]
                + (
                    0
                    if region_counts[comp_idx]
                    else shape_based_region_counts[comp_idx]
                )
                + (
                    0
                    if component_body_counts[comp_idx]
                    else shape_based_component_body_counts[comp_idx]
                ),
            )
            for comp_idx in representative_indices
        ]

    @staticmethod
    def _component_transform_params(comp: Any) -> tuple[int, int, float, bool]:
        """
        Resolve component-local extraction transform parameters.
        """
        # Altium rounds mils x 10000 to the internal unit; truncating moved
        # 6-7% of 4-decimal positions by one unit.
        cx = _mils_text_to_internal(comp.x)
        cy = _mils_text_to_internal(comp.y)
        rotation = comp.get_rotation_degrees()
        flipped = comp.get_layer_normalized() == "bottom"
        return cx, cy, rotation, flipped

    @staticmethod
    def _build_extracted_footprint(fp_name: str) -> Any:
        """
        Create an extracted footprint container with a stable OLE storage name.
        """
        from .altium_pcblib import AltiumPcbFootprint, _sanitize_ole_name

        footprint = AltiumPcbFootprint(fp_name)
        ole_name = _sanitize_ole_name(fp_name)
        if len(ole_name) > 31:
            ole_name = ole_name[:31]
        footprint._ole_storage_name = ole_name
        return footprint

    def _primitive_extraction_sources(self) -> list[tuple[str, list[Any], Any]]:
        """
        Return primitive sources used during footprint extraction.
        """
        return [
            ("pads", self.pads, _extract_transform_pad),
            ("tracks", self.tracks, _extract_transform_track),
            ("arcs", self.arcs, _extract_transform_arc),
            ("vias", self.vias, _extract_transform_via),
            ("texts", self.texts, _extract_transform_text),
            ("fills", self.fills, _extract_transform_fill),
            ("regions", self.regions, _extract_transform_region),
        ]

    def _copy_component_primitives_to_footprint(
        self,
        footprint: Any,
        *,
        comp_idx: int,
        cx: int,
        cy: int,
        rotation: float,
        flipped: bool,
        layer_flip_map: dict[int, int],
        v7_layer_flip_map: dict[int, int],
    ) -> dict[tuple[int, int], int | None]:
        """
        Deep-copy and localize standard primitive streams for a component.
        """
        emitted: dict[tuple[int, int], int | None] = {}
        for attr_name, prim_list, transform_fn in self._primitive_extraction_sources():
            for source_index, prim in enumerate(prim_list):
                if prim.component_index != comp_idx:
                    continue
                emitted[(int(prim.record_type), source_index)] = None
                if attr_name == "texts" and (
                    getattr(prim, "is_comment", False)
                    or getattr(prim, "is_designator", False)
                ):
                    continue
                if attr_name == "regions" and _should_skip_custom_pad_region_copy(
                    prim,
                    self.pads,
                    comp_idx,
                ):
                    continue
                primitive_copy = copy.deepcopy(prim)
                transform_fn(
                    primitive_copy,
                    cx,
                    cy,
                    rotation,
                    flipped,
                    layer_flip_map,
                    v7_layer_flip_map,
                )
                getattr(footprint, attr_name).append(primitive_copy)
                emitted[(int(prim.record_type), source_index)] = len(
                    footprint._record_order
                )
                footprint._record_order.append(primitive_copy)
        return emitted

    def _append_shapebased_region_fallback(
        self,
        footprint: Any,
        *,
        comp_idx: int,
        cx: int,
        cy: int,
        rotation: float,
        flipped: bool,
        layer_flip_map: dict[int, int],
    ) -> None:
        """
        Use shape-based regions only when a component has no classic regions.
        """
        if footprint.regions:
            return
        for prim in self.shapebased_regions:
            if prim.component_index != comp_idx:
                continue
            primitive_copy = copy.deepcopy(prim)
            _extract_transform_shapebased(
                primitive_copy, cx, cy, rotation, flipped, layer_flip_map
            )
            footprint.regions.append(primitive_copy)
            footprint._record_order.append(primitive_copy)

    def _localize_footprint_custom_pads(
        self,
        footprint: Any,
        *,
        comp_idx: int,
        cx: int,
        cy: int,
        rotation: float,
        flipped: bool,
        layer_flip_map: dict[int, int],
        emitted: dict[tuple[int, int], int | None],
        source_region_indices: dict[int, int],
    ) -> None:
        """
        Rebuild localized custom-pad contracts for extracted footprint pads.
        """
        source_component_pads = [
            prim for prim in self.pads if prim.component_index == comp_idx
        ]
        localized_regions: list[tuple[object, object]] = []
        emitted_copies = {
            id(self.regions[source_index]): footprint._record_order[target]
            for (record_type, source_index), target in emitted.items()
            if record_type == int(PcbRecordType.REGION) and target is not None
        }
        for local_pad_index, (source_pad, local_pad) in enumerate(
            zip(source_component_pads, footprint.pads)
        ):
            local_pad.custom_shape = None
            localized = _localize_custom_pad_contract(
                footprint,
                source_pad,
                local_pad,
                local_pad_index=local_pad_index,
                cx=cx,
                cy=cy,
                rot=rotation,
                flipped=flipped,
                layer_flip_map=layer_flip_map,
                emitted_copies=emitted_copies,
                film_regions=_pad_film_regions(
                    self.regions, self.shapebased_regions, source_pad
                ),
            )
            localized_regions.extend(localized)
        targets = {
            id(primitive): index
            for index, primitive in enumerate(footprint._record_order)
        }
        for source_region, local_region in localized_regions:
            source_index = source_region_indices.get(id(source_region))
            if source_index is not None:
                key = (int(PcbRecordType.REGION), source_index)
                target = targets[id(local_region)]
                previous = emitted.get(key)
                if previous is not None and previous != target:
                    raise ValueError(
                        "PCB custom-pad region has multiple emitted source copies"
                    )
                emitted[key] = target

    def _append_component_body_fallback(
        self,
        footprint: Any,
        *,
        comp_idx: int,
        cx: int,
        cy: int,
        rotation: float,
        flipped: bool,
        layer_flip_map: dict[int, int],
        emitted: dict[tuple[int, int], int | None],
    ) -> None:
        """
        Prefer standard component bodies, falling back to shape-based bodies.
        """
        standard_bodies = [
            (index, body)
            for index, body in enumerate(self.component_bodies)
            if body.component_index == comp_idx
        ]
        fallback_bodies: list[Any] = []
        if not standard_bodies:
            fallback_bodies = [
                body
                for body in self.shapebased_component_bodies
                if body.component_index == comp_idx
            ]
        selected = standard_bodies or [(None, body) for body in fallback_bodies]
        for source_index, prim in selected:
            primitive_copy = copy.deepcopy(prim)
            _extract_transform_component_body(
                primitive_copy,
                cx,
                cy,
                rotation,
                flipped,
                layer_flip_map,
            )
            footprint.component_bodies.append(primitive_copy)
            if source_index is not None:
                emitted[(int(PcbRecordType.COMPONENT_BODY), source_index)] = len(
                    footprint._record_order
                )
            footprint._record_order.append(primitive_copy)

    @staticmethod
    def _warn_on_far_footprint_primitives(footprint: Any, fp_name: str) -> None:
        """
        Warn about extracted primitives that remain far from the local footprint origin.
        """
        warn_dist_mils = 10000
        far_prims: list[tuple[str, float, float]] = []
        for prim in footprint._record_order:
            px = py = 0.0
            if hasattr(prim, "x") and hasattr(prim, "y"):
                px, py = abs(prim.x) / 10000.0, abs(prim.y) / 10000.0
            elif hasattr(prim, "start_x") and hasattr(prim, "start_y"):
                px = abs(prim.start_x) / 10000.0
                py = abs(prim.start_y) / 10000.0
            if px > warn_dist_mils or py > warn_dist_mils:
                far_prims.append((type(prim).__name__, px, py))
        if not far_prims:
            return
        log.warning(
            f"Footprint '{fp_name}': {len(far_prims)} primitive(s) far from origin "
            f"(possible hidden objects): {far_prims[0][0]} at "
            f"({far_prims[0][1]:.0f}, {far_prims[0][2]:.0f}) mil"
            + (f" (+{len(far_prims) - 1} more)" if len(far_prims) > 1 else "")
        )

    def _finalize_extracted_footprint_metadata(
        self,
        footprint: Any,
        *,
        fp_name: str,
        comp: Any,
        occurrence: int,
    ) -> None:
        """
        Populate extracted footprint metadata streams and parameters.
        """
        if footprint.texts:
            footprint.raw_widestrings = _build_pcblib_widestrings(
                footprint.texts,
                self.widestrings_table,
            )
        footprint.parameters.update(
            {
                "PATTERN": fp_name,
                "HEIGHT": (
                    str(getattr(comp, "height", "0mil") or "0mil")
                    if occurrence == 1
                    else "0mil"
                ),
                "DESCRIPTION": (
                    str(getattr(comp, "footprint_description", "") or "")
                    if occurrence == 1
                    else ""
                ),
                "ITEMGUID": "",
                "REVISIONGUID": "",
            }
        )
        footprint.raw_parameters = _build_footprint_parameters(fp_name)

    @staticmethod
    def _log_extracted_footprint_summary(footprint: Any) -> None:
        """
        Log a short primitive-count summary for an extracted footprint.
        """
        total = sum(
            len(getattr(footprint, attr))
            for attr in [
                "pads",
                "tracks",
                "arcs",
                "vias",
                "texts",
                "fills",
                "regions",
                "component_bodies",
            ]
        )
        log.info(
            f"    {total} primitives ({len(footprint.pads)} pads, "
            f"{len(footprint.tracks)} tracks, {len(footprint.arcs)} arcs, "
            f"{len(footprint.texts)} texts, {len(footprint.regions)} regions, "
            f"{len(footprint.component_bodies)} bodies)"
        )

    def _extract_footprints(self, verbose: bool = False) -> list:
        """
        Extract footprints from PcbDoc, reversing component placement transforms.

        Returns a list of AltiumPcbFootprint objects with footprint-local coordinates.
        Logs warnings for primitives found far from origin (possible hidden objects).

        Args:
            verbose: Enable verbose logging

        Returns:
            List of AltiumPcbFootprint objects
        """
        if verbose:
            log.info(
                f"Extracting footprints from {self.filepath.name if self.filepath else 'PcbDoc'}"
            )

        fp_group_order, fp_groups, unique_pattern_count = (
            self._build_footprint_group_index()
        )

        if verbose:
            log.info(
                "Found %d extracted footprint groups across %d unique patterns from %d components",
                len(fp_group_order),
                unique_pattern_count,
                len(self.components),
            )

        layer_flip_map = dict(getattr(self.board, "component_layer_flip_map", {}) or {})
        v7_layer_flip_map = dict(
            getattr(self.board, "component_v7_layer_flip_map", {}) or {}
        )

        companions = index_document_companions(self._raw_streams)
        source_region_indices = {
            id(region): index for index, region in enumerate(self.regions)
        }
        footprints = []
        for group_key, fp_name, occurrence in fp_group_order:
            comp_indices = fp_groups[group_key]
            comp_idx = comp_indices[0]
            comp = self.components[comp_idx]

            cx, cy, rotation, flipped = self._component_transform_params(comp)

            if verbose:
                side = "BOTTOM" if flipped else "TOP"
                suffix_note = f" instance#{occurrence}" if occurrence > 1 else ""
                log.info(
                    f"  {fp_name}: comp={comp.designator} at ({cx / 10000:.1f}, {cy / 10000:.1f}) "
                    f"rot={rotation:.0f} {side}{suffix_note}"
                )

            fp = self._build_extracted_footprint(fp_name)
            emitted = self._copy_component_primitives_to_footprint(
                fp,
                comp_idx=comp_idx,
                cx=cx,
                cy=cy,
                rotation=rotation,
                flipped=flipped,
                layer_flip_map=layer_flip_map,
                v7_layer_flip_map=v7_layer_flip_map,
            )
            self._append_shapebased_region_fallback(
                fp,
                comp_idx=comp_idx,
                cx=cx,
                cy=cy,
                rotation=rotation,
                flipped=flipped,
                layer_flip_map=layer_flip_map,
            )
            self._localize_footprint_custom_pads(
                fp,
                comp_idx=comp_idx,
                cx=cx,
                cy=cy,
                rotation=rotation,
                flipped=flipped,
                layer_flip_map=layer_flip_map,
                emitted=emitted,
                source_region_indices=source_region_indices,
            )
            self._append_component_body_fallback(
                fp,
                comp_idx=comp_idx,
                cx=cx,
                cy=cy,
                rotation=rotation,
                flipped=flipped,
                layer_flip_map=layer_flip_map,
                emitted=emitted,
            )
            fp._mask_companion_streams = extract_companions(
                companions,
                emitted,
                lambda x, y: _reverse_transform_point(x, y, cx, cy, rotation, flipped),
                lambda layer: _flip_layer(layer, layer_flip_map),
                lambda value: _reverse_transform_angle(value, rotation, flipped),
                rotation=rotation,
                flipped=flipped,
                top_side=comp.get_layer_normalized() == "top",
            )
            fp._mask_companion_primitives = tuple(fp._record_order)
            self._warn_on_far_footprint_primitives(fp, fp_name)
            self._finalize_extracted_footprint_metadata(
                fp,
                fp_name=fp_name,
                comp=comp,
                occurrence=occurrence,
            )
            footprints.append(fp)

            if verbose:
                self._log_extracted_footprint_summary(fp)

        return footprints

    def _get_embedded_model_entries(self) -> list[tuple[AltiumPcbModel, bytes]]:
        live_entries = live_embedded_model_entries_from_builder(self._authoring_builder)
        if live_entries:
            return list(live_entries)  # type: ignore[return-value]
        return collect_pcbdoc_embedded_model_entries(self._raw_streams, self.models)

    def _embedded_model_references(
        self, *, asset_index: int, asset_id: str
    ) -> tuple[EmbeddedAssetReference, ...]:
        normalized_asset_id = str(asset_id or "").upper()
        if not normalized_asset_id:
            return ()

        references: list[EmbeddedAssetReference] = []
        bodies = [*self.component_bodies, *self.shapebased_component_bodies]
        for body_index, body in enumerate(bodies):
            body_model_id = str(getattr(body, "model_id", "") or "").upper()
            if body_model_id != normalized_asset_id:
                continue
            references.append(
                EmbeddedAssetReference(
                    source_object_kind="component_body",
                    source_object_index=body_index,
                    asset_kind="model",
                    asset_index=asset_index,
                    asset_id=asset_id,
                    role="3d_model",
                )
            )
        return tuple(references)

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
            zlib-compressed bytes stored in the native `Models/<n>` streams.
        """
        return self._get_embedded_model_entries()

    def embedded_model_summaries(
        self, *, include_hashes: bool = False
    ) -> tuple[EmbeddedPcbModelSummary, ...]:
        """
        Return read-only embedded 3D model inventory summaries.
        """
        summaries: list[EmbeddedPcbModelSummary] = []
        for index, (model, compressed_payload) in enumerate(
            self._get_embedded_model_entries()
        ):
            model_id = str(getattr(model, "id", "") or "")
            summaries.append(
                embedded_model_summary(
                    index=index,
                    source_kind="pcbdoc",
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

    def embedded_font_summaries(
        self, *, include_hashes: bool = False
    ) -> tuple[EmbeddedPcbFontSummary, ...]:
        """
        Return read-only embedded TrueType font inventory summaries.
        """
        return tuple(
            embedded_font_summary(
                index=index,
                source_kind="pcbdoc",
                source_path=self.filepath,
                font=font,
                include_hashes=include_hashes,
            )
            for index, font in enumerate(self.embedded_fonts)
        )

    def get_embedded_model_payload(self, index: int) -> bytes:
        """
        Return one decompressed embedded model payload by inventory index.
        """
        entries = self._get_embedded_model_entries()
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
                self._get_embedded_model_entries()
            )
        )

    def get_embedded_font_payload(self, index: int) -> bytes:
        """
        Return one decompressed embedded font payload by inventory index.
        """
        if index < 0 or index >= len(self.embedded_fonts):
            raise IndexError(f"embedded font index out of range: {index}")
        return embedded_font_payload(self.embedded_fonts[index], index=index)

    def embedded_font_payloads(self) -> tuple[bytes, ...]:
        """
        Return decompressed embedded font payloads in summary order.
        """
        return tuple(
            embedded_font_payload(font, index=index)
            for index, font in enumerate(self.embedded_fonts)
        )

    def embedded_asset_inventory(
        self, *, include_hashes: bool = False
    ) -> EmbeddedAssetInventory:
        """
        Return an aggregate read-only inventory for embedded PCB assets.
        """
        return EmbeddedAssetInventory(
            source_kind="pcbdoc",
            source_path=str(self.filepath) if self.filepath is not None else None,
            models=self.embedded_model_summaries(include_hashes=include_hashes),
            fonts=self.embedded_font_summaries(include_hashes=include_hashes),
            opaque_assets=(),
        )

    def _footprint_asset_summaries(self) -> tuple[AltiumAssetSummary, ...]:
        """
        Return extractable footprint summaries in PcbLib extraction order.
        """
        group_order, fp_groups, _unique_pattern_count = (
            self._build_footprint_group_index()
        )
        footprint_counts = self._footprint_asset_counts(group_order, fp_groups)
        summaries: list[AltiumAssetSummary] = []
        source_path = str(self.filepath) if self.filepath is not None else None
        source_instance_id = source_instance_id_for(self, source_path)
        for index, (group_key, emitted_name, occurrence) in enumerate(group_order):
            pattern, source_footprint_library = group_key
            component_indices = tuple(fp_groups[group_key])
            pad_count, primitive_count = footprint_counts[index]
            kind = "pcb_footprint"
            filename_base = sanitize_embedded_asset_name(
                emitted_name,
                f"footprint_{index:03d}",
            )
            summaries.append(
                AltiumAssetSummary(
                    ref=AltiumAssetRef(
                        source_kind="pcbdoc",
                        source_path=source_path,
                        kind=kind,
                        key=semantic_asset_key(
                            kind,
                            pattern,
                            source_footprint_library,
                            occurrence,
                        ),
                        index=index,
                        name=emitted_name,
                        source_instance_id=source_instance_id,
                    ),
                    kind=kind,
                    name=emitted_name,
                    extraction_filename=f"{filename_base}.PcbLib",
                    native_extension="PcbLib",
                    can_extract=True,
                    payload_available=False,
                    details=PcbFootprintAssetDetails(
                        pattern=pattern,
                        occurrence=occurrence,
                        component_indices=component_indices,
                        component_designators=tuple(
                            self.components[component_index].designator
                            for component_index in component_indices
                        ),
                        component_count=len(component_indices),
                        source_footprint_library=source_footprint_library,
                        pad_count=pad_count,
                        primitive_count=primitive_count,
                    ),
                )
            )
        return tuple(summaries)

    def asset_inventory(self, *, include_hashes: bool = False) -> AltiumAssetInventory:
        """
        Return extractable asset inventory for this PcbDoc.
        """
        source_path = str(self.filepath) if self.filepath is not None else None
        source_instance_id = source_instance_id_for(self, source_path)
        embedded_assets = embedded_inventory_asset_summaries(
            self.embedded_asset_inventory(include_hashes=include_hashes),
            source_instance_id=source_instance_id,
        )
        return AltiumAssetInventory(
            source_kind="pcbdoc",
            source_path=source_path,
            assets=embedded_assets + self._footprint_asset_summaries(),
        )

    def extract_footprint(
        self,
        ref_or_name_or_index: object,
        *,
        verbose: bool = False,
    ) -> "AltiumPcbLib":
        """
        Extract one PcbDoc footprint as a single-footprint PcbLib.
        """
        summaries = self._footprint_asset_summaries()
        index = selected_asset_index(
            ref_or_name_or_index,
            summaries=summaries,
            expected_source_kind="pcbdoc",
            expected_kind="pcb_footprint",
        )
        footprints = self._extract_footprints(verbose=verbose)
        if index >= len(footprints):
            raise IndexError(f"pcb_footprint asset index out of range: {index}")
        return self._build_pcblib_with_builder([footprints[index]])

    def extract_asset(self, ref: AltiumAssetRef) -> AltiumExtractedAsset:
        """
        Extract one asset selected from `asset_inventory()`.
        """
        if ref.source_kind != "pcbdoc":
            raise ValueError(
                f"asset reference source mismatch: expected pcbdoc, got {ref.source_kind}"
            )

        if ref.kind == "embedded_model":
            index = selected_asset_index(
                ref,
                summaries=self.asset_inventory().by_kind("embedded_model"),
                expected_source_kind="pcbdoc",
                expected_kind="embedded_model",
            )
            summary = self.embedded_model_summaries()[index]
            return AltiumExtractedAsset(
                ref=ref,
                filename=summary.extraction_filename,
                payload=self.get_embedded_model_payload(index),
            )

        if ref.kind == "embedded_font":
            index = selected_asset_index(
                ref,
                summaries=self.asset_inventory().by_kind("embedded_font"),
                expected_source_kind="pcbdoc",
                expected_kind="embedded_font",
            )
            summary = self.embedded_font_summaries()[index]
            return AltiumExtractedAsset(
                ref=ref,
                filename=summary.extraction_filename,
                payload=self.get_embedded_font_payload(index),
            )

        if ref.kind == "pcb_footprint":
            summaries = self._footprint_asset_summaries()
            index = selected_asset_index(
                ref,
                summaries=summaries,
                expected_source_kind="pcbdoc",
                expected_kind="pcb_footprint",
            )
            return AltiumExtractedAsset(
                ref=ref,
                filename=summaries[index].extraction_filename
                or f"footprint_{index:03d}.PcbLib",
                pcblib=self.extract_footprint(ref),
            )

        raise ValueError(f"unsupported PcbDoc extractable asset kind: {ref.kind}")

    def extract_embedded_fonts(
        self, output_dir: Path, verbose: bool = False
    ) -> list[Path]:
        """
        Extract embedded PCB TrueType fonts to `output_dir`.

        Files are written as `<index:03d>__<font filename>.ttf` after decompression.

        Args:
            output_dir: Directory where extracted font files will be written.
            verbose: Enable progress logging.

        Returns:
            Paths to the font files written.
        """
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)

        written: list[Path] = []
        for index, font in enumerate(self.embedded_fonts):
            filename = self._sanitize_embedded_asset_name(
                font.filename, f"font_{index:03d}.ttf"
            )
            output_path = output_dir / f"{index:03d}__{filename}"
            font.save_to_file(output_path)
            if output_path.exists():
                written.append(output_path)
                if verbose:
                    log.info("Extracted embedded font: %s", output_path.name)
        return written

    def extract_embedded_models(
        self, output_dir: Path, verbose: bool = False
    ) -> list[Path]:
        """
        Extract embedded 3D model payloads to `output_dir`.

        Files are written as `<index:03d>__<model filename>` after zlib decompression.

        Args:
            output_dir: Directory where extracted model payloads will be written.
            verbose: Enable progress logging and decompression warnings.

        Returns:
            Paths to the model files written.
        """
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)

        written: list[Path] = []
        for index, (model, compressed_payload) in enumerate(
            self._get_embedded_model_entries()
        ):
            filename = self._sanitize_embedded_asset_name(
                str(getattr(model, "name", "") or ""),
                f"model_{index:03d}.bin",
            )
            output_path = output_dir / f"{index:03d}__{filename}"
            try:
                payload = zlib.decompress(compressed_payload)
            except Exception:
                payload = b""
            if not payload:
                log.warning("Failed to decompress embedded model payload: %s", filename)
                continue
            output_path.write_bytes(payload)
            written.append(output_path)
            if verbose:
                log.info("Extracted embedded model: %s", output_path.name)
        return written

    def _build_pcblib_with_builder(self, footprints: list) -> "AltiumPcbLib":
        from .altium_pcblib_builder import PcbLibBuilder

        builder = PcbLibBuilder()
        model_entries = self._get_embedded_model_entries()
        seen_model_signatures: set[tuple] = set()
        for footprint in footprints:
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

        return builder.build()

    def extract_pcblib(
        self, output_path: Path | None = None, verbose: bool = False
    ) -> "AltiumPcbLib":
        """
        Extract footprints from PcbDoc as an AltiumPcbLib object.

        Reverses Altium's component placement transform (translate + rotate + flip)
        to recover footprint-local coordinates from board-absolute coordinates.
        Returns an AltiumPcbLib containing one footprint per component
        instance. Duplicate PATTERN names are suffixed `_2`, `_3`, ... to match
        Altium's combined-library extraction behavior.

        If `output_path` is provided, also writes the combined PcbLib file as a
        convenience. Use the returned object's `save(...)` and `split(...)` for
        more control.

        Args:
            output_path: Optional path to write a combined `.PcbLib` file.
            verbose: Enable progress logging.

        Returns:
            `AltiumPcbLib` object with extracted footprints.
        """
        footprints = self._extract_footprints(verbose=verbose)
        pcblib = self._build_pcblib_with_builder(footprints)

        if output_path is not None:
            pcblib.save(output_path)
            if verbose:
                log.info(
                    f"Wrote {output_path.name} with {len(pcblib.footprints)} footprints"
                )

        return pcblib

    def _serialize_tracks(self) -> bytes:
        """
        Serialize all TRACK records to binary format.
        """
        data = bytearray()
        for track in self.tracks:
            track_bytes = track.serialize_to_binary()
            data.extend(track_bytes)
        return bytes(data)

    def _serialize_arcs(self) -> bytes:
        """
        Serialize all ARC records to binary format.
        """
        data = bytearray()
        for arc in self.arcs:
            arc_bytes = arc.serialize_to_binary()
            data.extend(arc_bytes)
        return bytes(data)

    def _serialize_pads(self) -> bytes:
        """
        Serialize all PAD records to binary format.
        """
        data = bytearray()
        for pad in self.pads:
            pad_bytes = pad.serialize_to_binary()
            data.extend(pad_bytes)
        return bytes(data)

    def _serialize_vias(self) -> bytes:
        """
        Serialize all VIA records to binary format.
        """
        data = bytearray()
        for via in self.vias:
            via_bytes = via.serialize_to_binary()
            data.extend(via_bytes)
        return bytes(data)

    def _allocate_missing_widestring_indices(self, table: dict[int, str]) -> None:
        """
        Assign deterministic WideStrings indices for text records missing one.
        """
        # Altium numbers a new board's strings from 0 in Texts6 order.
        next_index = max(table) + 1 if table else 0
        for text in self.texts:
            if text.widestring_index is not None:
                continue
            while next_index in table:
                next_index += 1
            text.widestring_index = next_index
            next_index += 1

    def _serialize_widestrings6(self) -> bytes:
        """
        Serialize WideStrings6/Data from stored table plus current TEXT contents.

        This enables deterministic text round-trip for mutated/new TEXT records.
        """
        table = dict(self.widestrings_table)
        self._allocate_missing_widestring_indices(table)

        for text in self.texts:
            if text.widestring_index is None:
                continue
            table[int(text.widestring_index)] = text.text_content or ""

        self.widestrings_table = dict(table)
        out = bytearray()
        for index in sorted(table.keys()):
            value = table[index]
            out.extend(struct.pack("<I", int(index)))
            if value == "":
                # Empty WideStrings entries are encoded with length<=2 and no payload.
                out.extend(struct.pack("<I", 2))
                continue
            payload = encode_pcb_utf16(value) + b"\x00\x00"
            out.extend(struct.pack("<I", len(payload)))
            out.extend(payload)
        return bytes(out)

    def _serialize_texts(self) -> bytes:
        """
        Serialize all TEXT records to binary format.
        """
        data = bytearray()
        for text in self.texts:
            text_bytes = text.serialize_to_binary()
            data.extend(text_bytes)
        return bytes(data)

    def _serialize_fills(self) -> bytes:
        """
        Serialize all FILL records to binary format.
        """
        data = bytearray()
        for fill in self.fills:
            fill_bytes = fill.serialize_to_binary()
            data.extend(fill_bytes)
        return bytes(data)

    def _serialize_regions(self) -> bytes:
        """
        Serialize all REGION records to binary format.
        """
        data = bytearray()
        for region in self.regions:
            region_bytes = region.serialize_to_binary()
            data.extend(region_bytes)
        return bytes(data)

    def _serialize_board_regions(self) -> bytes:
        """
        Serialize all BoardRegion records to binary format.
        """
        data = bytearray()
        for board_region in self.board_regions:
            data.extend(board_region.serialize_to_binary())
        return bytes(data)

    def _serialize_shapebased_regions(self) -> bytes:
        """
        Serialize all shape-based REGION records to binary format.
        """
        data = bytearray()
        for region in self.shapebased_regions:
            region_bytes = region.serialize_to_binary()
            data.extend(region_bytes)
        return bytes(data)

    def _serialize_component_bodies(self) -> bytes:
        """
        Serialize all COMPONENT_BODY records to binary format.
        """
        data = bytearray()
        for body in self.component_bodies:
            body_bytes = body.serialize_to_binary()
            data.extend(body_bytes)
        return bytes(data)

    def _serialize_shapebased_component_bodies(self) -> bytes:
        """
        Serialize all shape-based COMPONENT_BODY records to binary format.
        """
        data = bytearray()
        for body in self.shapebased_component_bodies:
            body_bytes = body.serialize_to_binary()
            data.extend(body_bytes)
        return bytes(data)

    def _serialize_models(self, models: list[AltiumPcbModel] | None = None) -> bytes:
        """
        Serialize MODEL property records to stream-ready bytes.
        """
        records = self.models if models is None else models
        data = bytearray()
        for model in records:
            model_bytes = model.serialize_to_binary()
            data.extend(model_bytes)
        return bytes(data)

    def _serialize_rules(self) -> bytes:
        """
        Serialize typed Rules6/Data records back to native leader+length records.
        """
        data = bytearray()
        for rule in self.rules:
            data.extend(rule.record_leader or b"\x00\x00")
            if getattr(rule, "can_passthrough_raw_payload", lambda: False)():
                payload = bytes(getattr(rule, "raw_record_payload", b""))
                data.extend(len(payload).to_bytes(4, byteorder="little"))
                data.extend(payload)
                continue
            encoded = encode_pcb_text_record(
                rule.to_record(), source=getattr(rule, "raw_record_payload", None)
            )
            data.extend(encoded[:4])
            data.extend(encoded[4:])
        return bytes(data)

    def _serialize_differential_pairs(self) -> bytes:
        """
        Serialize typed DifferentialPairs6/Data records.
        """
        return build_differential_pair_stream(self.differential_pairs)

    def _serialize_dimensions(self) -> bytes:
        """
        Serialize typed Dimensions6/Data records back to native type+leader+length+payload.
        """
        data = bytearray()
        for dimension in self.dimensions:
            data.append(int(getattr(dimension, "record_type", 0)) & 0xFF)
            data.append(int(getattr(dimension, "record_leader", 0)) & 0xFF)
            payload = dimension.serialize_record_payload()
            data.extend(len(payload).to_bytes(4, byteorder="little"))
            data.extend(payload)
        return bytes(data)

    def _serialize_extended_primitive_information(self) -> bytes:
        """
        Serialize typed ExtendedPrimitiveInformation/Data records.
        """
        data = bytearray()
        for item in self.extended_primitive_information:
            data.extend(item.serialize_record())
        return bytes(data)

    def _serialize_custom_shapes(self) -> bytes:
        """
        Serialize typed CustomShapes/Data records.
        """
        return serialize_custom_shapes_stream(self.custom_shapes)

    @staticmethod
    def _records_require_serialize(records: list[object]) -> bool:
        """
        Return True when at least one record cannot be safely passthrough-preserved.

        A record is considered safe for passthrough if it has raw bytes and an unchanged
        state signature.
        """
        for record in records:
            raw_binary = getattr(record, "_raw_binary", None)
            raw_sig = getattr(record, "_raw_binary_signature", None)
            state_sig_fn = getattr(record, "_state_signature", None)
            if raw_binary is None or raw_sig is None or not callable(state_sig_fn):
                return True
            try:
                if raw_sig != state_sig_fn():
                    return True
            except Exception:
                return True
        return False

    def get_component_primitives(self, component_index: int) -> dict[str, list]:
        """
        Get all primitives belonging to a component by index.

        Args:
            component_index: Zero-based index into `components`.

        Returns:
            Dict with primitive-family keys such as `pads`, `tracks`, `arcs`,
            `vias`, `fills`, `texts`, `regions`, `board_regions`, and
            `component_bodies`. Each value is a list of matching primitive
            objects. Polygons are excluded because they do not carry a
            component index.
        """
        result: dict[str, list] = {
            "pads": [],
            "tracks": [],
            "arcs": [],
            "vias": [],
            "fills": [],
            "texts": [],
            "regions": [],
            "board_regions": [],
            "component_bodies": [],
        }
        for pad in self.pads:
            if pad.component_index == component_index:
                result["pads"].append(pad)
        for track in self.tracks:
            if track.component_index == component_index:
                result["tracks"].append(track)
        for arc in self.arcs:
            if arc.component_index == component_index:
                result["arcs"].append(arc)
        for via in self.vias:
            if via.component_index == component_index:
                result["vias"].append(via)
        for fill in self.fills:
            if fill.component_index == component_index:
                result["fills"].append(fill)
        for text in self.texts:
            if text.component_index == component_index:
                result["texts"].append(text)
        for region in self.regions:
            if region.component_index == component_index:
                result["regions"].append(region)
        for board_region in self.board_regions:
            if board_region.component_index == component_index:
                result["board_regions"].append(board_region)
        for body in self.component_bodies:
            if body.component_index == component_index:
                result["component_bodies"].append(body)
        return result

    def get_component_pick_place_center_mils(
        self,
        component_index: int,
        *,
        origin_relative: bool = True,
    ) -> tuple[float, float]:
        """
        Return Altium-style pick-and-place center coordinates for a component.

        Altium's Pick Place export uses the center of the bounding box formed
        by the component-owned pad anchor points. A component with no owned
        pads sits at the board origin (0, 0 relative to it), wherever it is
        placed, as Altium's Pick Place writes it.

        Args:
            component_index: Zero-based index into `components`.
            origin_relative: If True, subtract the board origin.

        Returns:
            ``(x_mils, y_mils)`` in mils.
        """
        if component_index < 0 or component_index >= len(self.components):
            raise IndexError(f"component index out of range: {component_index}")

        origin_x = self.board.origin_x if self.board and origin_relative else 0.0
        origin_y = self.board.origin_y if self.board and origin_relative else 0.0

        pad_xs: list[int] = []
        pad_ys: list[int] = []
        for pad in self.pads:
            if pad.component_index != component_index:
                continue
            pad_xs.append(int(pad.x))
            pad_ys.append(int(pad.y))

        if pad_xs and pad_ys:
            return (
                _box_centre_mils(pad_xs) - origin_x,
                _box_centre_mils(pad_ys) - origin_y,
            )

        # A component with no pads sits at the board origin, wherever the
        # component is placed: Altium's Pick and Place writes it at 0, 0.
        if self.board is None:
            return 0.0, 0.0
        return self.board.origin_x - origin_x, self.board.origin_y - origin_y

    def _pick_place_index(self) -> _PickPlaceIndex:
        """Each component's comment Text and the box of its pads' anchors,
        read in one pass over the Texts and the pads, as
        ``get_component_pick_place_center_mils`` reads them one component at
        a time; kept until the document is marked modified."""

        cached = self._pick_place_index_cache
        if cached is not None and cached[0] == self._modification_token:
            return cached[1]
        comments: dict[int, str] = {}
        for text in self.texts:
            if text.component_index is not None and text.is_comment:
                comments[text.component_index] = str(text.text_content)
        anchors: dict[int, tuple[list[int], list[int]]] = {}
        for pad in self.pads:
            if pad.component_index is None:
                continue
            xs, ys = anchors.setdefault(pad.component_index, ([], []))
            xs.append(int(pad.x))
            ys.append(int(pad.y))
        centres = {
            index: (_box_centre_mils(xs), _box_centre_mils(ys))
            for index, (xs, ys) in anchors.items()
        }
        origin = (
            (self.board.origin_x, self.board.origin_y)
            if self.board is not None
            else (0.0, 0.0)
        )
        index = _PickPlaceIndex(comments, centres, origin)
        self._pick_place_index_cache = (self._modification_token, index)
        return index

    def get_component_origin_mils(
        self,
        component_index: int,
        *,
        origin_relative: bool = True,
    ) -> tuple[float, float]:
        """
        Return the PcbDoc component placement origin in mils.

        Args:
            component_index: Zero-based index into `components`.
            origin_relative: If True, subtract the board origin.

        Returns:
            ``(x_mils, y_mils)`` in mils.
        """
        if component_index < 0 or component_index >= len(self.components):
            raise IndexError(f"component index out of range: {component_index}")

        origin_x = self.board.origin_x if self.board and origin_relative else 0.0
        origin_y = self.board.origin_y if self.board and origin_relative else 0.0
        component = self.components[component_index]
        return (
            component.get_x_mils(origin_x),
            component.get_y_mils(origin_y),
        )

    def get_component_pnp_position_mils(
        self,
        component_index: int,
        *,
        position_mode: PnpPositionMode | str = PNP_POSITION_MODE_ALTIUM_PICK_PLACE,
        origin_relative: bool = True,
    ) -> tuple[float, float]:
        """
        Return a component PnP position in mils for the selected public mode.

        Args:
            component_index: Zero-based index into `components`.
            position_mode: ``altium-pick-place`` or ``component-origin``.
            origin_relative: If True, subtract the board origin.

        Returns:
            ``(x_mils, y_mils)`` in mils.
        """
        mode = normalize_pnp_position_mode(position_mode)
        if mode == PNP_POSITION_MODE_COMPONENT_ORIGIN:
            return self.get_component_origin_mils(
                component_index,
                origin_relative=origin_relative,
            )
        return self.get_component_pick_place_center_mils(
            component_index,
            origin_relative=origin_relative,
        )

    def get_net_primitives(self, net_index: int) -> dict[str, list]:
        """
        Get all primitives assigned to a net by index.

        Args:
            net_index: Zero-based index into `nets`.

        Returns:
            Dict with primitive-family keys such as `pads`, `tracks`, `arcs`,
            `vias`, `fills`, `regions`, and `polygons`. Each value is a list of
            matching primitive objects. Text records are excluded because they
            do not carry a net index.
        """
        result: dict[str, list] = {
            "pads": [],
            "tracks": [],
            "arcs": [],
            "vias": [],
            "fills": [],
            "regions": [],
            "polygons": [],
        }
        for pad in self.pads:
            if pad.net_index == net_index:
                result["pads"].append(pad)
        for track in self.tracks:
            if track.net_index == net_index:
                result["tracks"].append(track)
        for arc in self.arcs:
            if arc.net_index == net_index:
                result["arcs"].append(arc)
        for via in self.vias:
            if via.net_index == net_index:
                result["vias"].append(via)
        for fill in self.fills:
            if fill.net_index == net_index:
                result["fills"].append(fill)
        for region in self.regions:
            if region.net_index == net_index:
                result["regions"].append(region)
        for polygon in self.polygons:
            if polygon.net == net_index:
                result["polygons"].append(polygon)
        return result

    def get_differential_pair(
        self,
        name: str,
    ) -> AltiumPcbDifferentialPair | None:
        """
        Return a differential pair by name, case-insensitively.
        """
        normalized = name.strip().upper()
        for pair in self.differential_pairs:
            if pair.name.strip().upper() == normalized:
                return pair
        return None

    @staticmethod
    def _parse_pad_unique_id_record(text: str) -> tuple[str, int] | None:
        """Extract (UNIQUEID, PRIMITIVEINDEX) when a row describes a Pad."""
        obj_id = ""
        idx_val: int | None = None
        uid_val = ""
        for token in text.split("|"):
            if "=" not in token:
                continue
            key, val = token.split("=", 1)
            ku = key.strip().upper()
            vt = val.strip()
            if ku == "PRIMITIVEOBJECTID":
                obj_id = vt
            elif ku == "PRIMITIVEINDEX":
                idx_val = int(vt) if vt.isdigit() else None
            elif ku == "UNIQUEID":
                uid_val = vt.upper()
        if obj_id.lower() == "pad" and idx_val is not None and uid_val:
            return (uid_val, idx_val)
        return None

    def _parse_pad_unique_ids_section(self, ole: Any) -> None:
        """Read pad UNIQUEID rows from UniqueIDPrimitiveInformation/Data."""
        stream = ole.openstream(["UniqueIDPrimitiveInformation", "Data"])
        raw = stream if isinstance(stream, (bytes, bytearray)) else stream.read()
        pos = 0
        limit = len(raw)
        parsed: dict[str, int] = {}
        while pos + 4 <= limit:
            rec_len = struct.unpack_from("<I", raw, pos)[0]
            pos += 4
            if rec_len == 0 or pos + rec_len > limit:
                break
            chunk = raw[pos : pos + rec_len]
            pos += rec_len
            nul = chunk.find(0)
            text = (chunk[:nul] if nul >= 0 else chunk).decode("cp1252", errors="replace")
            pair = self._parse_pad_unique_id_record(text)
            if pair is not None:
                parsed.setdefault(pair[0], pair[1])
        self._pad_unique_ids = parsed

    def pad_index_by_unique_id(self, unique_id: str) -> int | None:
        """Resolve a Pads6 record index from a UniqueIDPrimitiveInformation token."""
        key = unique_id.strip().upper()
        if not key:
            return None
        return self._pad_unique_ids.get(key)

    def get_xsignal(
        self,
        name: str,
    ) -> AltiumPcbXSignal | None:
        """
        Return an xSignal by name, case-insensitively.
        """
        normalized = name.strip().upper()
        for xsignal in self.xsignals:
            if xsignal.name.strip().upper() == normalized:
                return xsignal
        return None

    @property
    def differential_pair_classes(self) -> list[AltiumPcbNetClass]:
        """
        Return `Classes6/Data` object classes whose members are pair names.
        """
        return [
            pcb_class
            for pcb_class in self.net_classes
            if pcb_class.kind == PcbNetClassKind.DIFF_PAIR
        ]

    @property
    def differential_pairs_by_net_name(self) -> dict[str, AltiumPcbDifferentialPair]:
        """
        Map each referenced net name to its differential-pair object.
        """
        pairs: dict[str, AltiumPcbDifferentialPair] = {}
        for pair in self.differential_pairs:
            if pair.positive_net_name:
                pairs[pair.positive_net_name] = pair
            if pair.negative_net_name:
                pairs[pair.negative_net_name] = pair
        return pairs

    def unlinked_custom_pad_bodies(self) -> tuple[PcbUnlinkedCustomPadBody, ...]:
        """
        Return the Region and ShapeBasedRegion records whose saved PADINDEX
        names no pad of the board, or does not read, in section and record
        order.

        Altium draws these records nowhere: not as a pad's shape, not as a
        free Region. Rust `PcbDoc::unlinked_custom_pad_bodies`.
        """
        return unlinked_custom_pad_bodies(self)

    def custom_pads_without_body(self) -> tuple[int, ...]:
        """
        Return the Pads6 indices of the custom pads that save no body:
        CustomShapes seeds them and no Regions6 record names them by PADINDEX.

        Altium draws each such pad as its stack's land, with its own mask and
        paste openings. Rust `PcbDoc::custom_pads_without_body` and
        `PcbCustomPadAnchorIssue::NoBody`.
        """
        return custom_pads_without_body(self)

    @property
    def user_unions(self) -> tuple[PcbUserUnion, ...]:
        """
        Return read-only semantic views of named user-defined PCB unions.

        Typed smart unions are excluded from this view. Known generated
        via-stitching and via-shielding child vias are also excluded when their
        byte-sized primitive union index collides with a user-union id.
        """
        return build_pcb_user_unions(self)

    @staticmethod
    def _validate_user_union_name(name: str) -> str:
        value = str(name)
        if not value:
            raise ValueError("User union name must not be empty")
        if "\x00" in value:
            raise ValueError("User union name must not contain NUL characters")
        return value

    def _typed_smart_union_indexes(self) -> set[int]:
        return {record.union_index for record in self.smart_unions}

    def _user_union_record(self, union_index: int) -> PcbUnionNameRecord | None:
        for record in self.union_name_records:
            if record.union_index == int(union_index):
                return record
        return None

    def _require_user_union_record(self, union_index: int) -> PcbUnionNameRecord:
        typed_indexes = self._typed_smart_union_indexes()
        if int(union_index) in typed_indexes:
            raise ValueError(f"Union {union_index} is a typed smart union")
        record = self._user_union_record(int(union_index))
        if record is None:
            raise ValueError(f"User union {union_index} does not exist")
        return record

    def _typed_via_child_collision_indexes(self) -> set[int]:
        return {
            record.union_index & 0xFF
            for record in self.smart_unions
            if record.union_type in {2, 6} and record.union_index & 0xFF
        }

    def _next_user_union_index(self) -> int:
        used = {record.union_index for record in self.union_name_records}
        used.update(self._typed_smart_union_indexes())
        small_used = [index for index in used if 0 < index < 0x100000]
        candidate = max(small_used, default=0) + 1
        via_child_collisions = self._typed_via_child_collision_indexes()
        while candidate in used or candidate in via_child_collisions:
            candidate += 1
        return candidate

    def _validate_new_user_union_index(self, union_index: int | None) -> int:
        if union_index is None:
            return self._next_user_union_index()
        value = int(union_index)
        if value <= 0:
            raise ValueError("User-union indexes must be positive")
        if value > 0x7FFFFF:
            raise ValueError(
                "User-union indexes must fit the AD packed membership field"
            )
        if value in self._typed_smart_union_indexes():
            raise ValueError(f"Union {value} is a typed smart union")
        if self._user_union_record(value) is not None:
            raise ValueError(f"User union {value} already exists")
        if value in self._typed_via_child_collision_indexes():
            raise ValueError(
                f"User union {value} collides with a generated via smart-union child"
            )
        return value

    def _set_union_name_records(
        self,
        records: tuple[PcbUnionNameRecord, ...],
    ) -> None:
        self.union_name_records = records
        self._union_authoring_dirty = True
        self.mark_modified()

    def _user_union_view_for_index(self, union_index: int) -> PcbUserUnion:
        for user_union in self.user_unions:
            if user_union.union_index == int(union_index):
                return user_union
        record = self._require_user_union_record(int(union_index))
        return PcbUserUnion(record.union_index, record.name, ())

    def _mark_user_union_member_collection_dirty(self, collection: str) -> None:
        builder = self._authoring_builder
        if builder is None:
            return
        dirty_attr_by_collection = {
            "fills": "_fills_dirty",
            "pads": "_pads_dirty",
            "vias": "_vias_dirty",
            "texts": "_texts_dirty",
            "components": "_components_dirty",
            "regions": "_regions_dirty",
            "shapebased_regions": "_regions_dirty",
            "polygons": "_polygons_dirty",
            "component_bodies": "_component_bodies_dirty",
            "shapebased_component_bodies": "_component_bodies_dirty",
        }
        dirty_attr = dirty_attr_by_collection.get(collection)
        if dirty_attr is not None:
            setattr(builder, dirty_attr, True)

    @staticmethod
    def _member_union_index(collection: str, obj: object) -> int:
        if collection in {"tracks", "arcs", "fills"}:
            return pcb_packed_mask_user_union_index(obj) or -1
        if collection == "pads":
            return pcb_pad_user_union_index(obj) or -1
        if collection == "texts":
            return int(getattr(obj, "text_union_index", 0))
        if collection == "vias":
            return int(getattr(obj, "native_union_index", 0))
        return int(getattr(obj, "union_index", 0))

    @staticmethod
    def _set_packed_mask_user_union_index(
        primitive: object,
        union_index: int | None,
    ) -> None:
        raw_value = int(getattr(primitive, "solder_mask_expansion", 0))
        encoded = raw_value & 0xFF
        if union_index is not None:
            union_value = int(union_index)
            if union_value < 0 or union_value > 0x7FFFFF:
                raise ValueError(
                    "User-union indexes must fit the AD packed membership field"
                )
            encoded |= union_value << 8
        setattr(primitive, "union_index", 0xFFFFFFFF)
        setattr(primitive, "solder_mask_expansion", encoded)

    @staticmethod
    def _set_pad_user_union_index(pad: object, union_index: int | None) -> None:
        if union_index is not None:
            union_value = int(union_index)
            if union_value < 0 or union_value > 0xFFFFFFFF:
                raise ValueError("Pad user-union indexes must fit uint32")
        else:
            union_value = 0
        setattr(pad, "union_index", 0xFFFFFFFF)
        setattr(pad, "pad_user_union_index", union_value)

    def _build_union_member_id_index(self) -> dict[int, tuple[str, int]]:
        index: dict[int, tuple[str, int]] = {}
        for collection, _union_attr in PCB_USER_UNION_MEMBER_COLLECTIONS:
            for object_index, obj in enumerate(getattr(self, collection, ())):
                index[id(obj)] = (collection, object_index)
        return index

    def _locate_user_union_member(
        self,
        member: object,
        *,
        id_index: Mapping[int, tuple[str, int]] | None = None,
    ) -> PcbUnionMemberRef:
        if isinstance(member, PcbUnionMemberRef):
            coll = getattr(self, member.collection, ())
            if (
                0 <= member.object_index < len(coll)
                and coll[member.object_index] is member.obj
            ):
                return PcbUnionMemberRef(
                    collection=member.collection,
                    object_index=member.object_index,
                    union_index=self._member_union_index(member.collection, member.obj),
                    obj=member.obj,
                )
            member = member.obj
        if id_index is not None:
            found = id_index.get(id(member))
            if found is not None:
                collection, object_index = found
                return PcbUnionMemberRef(
                    collection=collection,
                    object_index=object_index,
                    union_index=self._member_union_index(collection, member),
                    obj=member,
                )
            raise ValueError("Union member does not belong to this PcbDoc")
        for collection, _union_attr in PCB_USER_UNION_MEMBER_COLLECTIONS:
            for object_index, obj in enumerate(getattr(self, collection, ())):
                if obj is member:
                    return PcbUnionMemberRef(
                        collection=collection,
                        object_index=object_index,
                        union_index=self._member_union_index(collection, obj),
                        obj=obj,
                    )
        raise ValueError("Union member does not belong to this PcbDoc")

    def _component_user_union_member_refs(
        self,
        component_index: int,
        *,
        id_index: Mapping[int, tuple[str, int]] | None = None,
    ) -> tuple[PcbUnionMemberRef, ...]:
        refs: list[PcbUnionMemberRef] = [
            PcbUnionMemberRef(
                collection="components",
                object_index=component_index,
                union_index=self._member_union_index(
                    "components", self.components[component_index]
                ),
                obj=self.components[component_index],
            )
        ]
        primitives_by_collection = self.get_component_primitives(component_index)
        for collection, primitives in primitives_by_collection.items():
            if collection == "board_regions":
                continue
            for primitive in primitives:
                refs.append(
                    self._locate_user_union_member(primitive, id_index=id_index)
                )
        for object_index, body in enumerate(self.shapebased_component_bodies):
            if body.component_index != component_index:
                continue
            refs.append(
                PcbUnionMemberRef(
                    collection="shapebased_component_bodies",
                    object_index=object_index,
                    union_index=self._member_union_index(
                        "shapebased_component_bodies", body
                    ),
                    obj=body,
                )
            )
        if not refs:
            raise ValueError(
                f"Component {component_index} has no union-authorable primitives"
            )
        return tuple(refs)

    def _expand_user_union_member_refs(
        self,
        members: Sequence[object],
    ) -> tuple[PcbUnionMemberRef, ...]:
        refs: list[PcbUnionMemberRef] = []
        seen: set[tuple[str, int]] = set()
        needs_lookup = any(not isinstance(m, PcbUnionMemberRef) for m in members)
        id_index = (
            self._build_union_member_id_index()
            if needs_lookup and len(members) > 2
            else None
        )
        comp_by_id = (
            {id(comp): idx for idx, comp in enumerate(self.components)}
            if needs_lookup
            else {}
        )
        for member in members:
            expanded: tuple[PcbUnionMemberRef, ...] | None = None
            if isinstance(member, PcbUnionMemberRef):
                expanded = (self._locate_user_union_member(member, id_index=id_index),)
            else:
                component_index = comp_by_id.get(id(member))
                if component_index is not None:
                    expanded = self._component_user_union_member_refs(
                        component_index, id_index=id_index
                    )
            if expanded is None:
                expanded = (self._locate_user_union_member(member, id_index=id_index),)
            for ref in expanded:
                refs_to_add = [ref]
                if ref.collection == "shapebased_regions" and ref.object_index < len(
                    self.regions
                ):
                    paired_region = self.regions[ref.object_index]
                    refs_to_add.append(
                        PcbUnionMemberRef(
                            collection="regions",
                            object_index=ref.object_index,
                            union_index=self._member_union_index(
                                "regions", paired_region
                            ),
                            obj=paired_region,
                        )
                    )
                for ref_to_add in refs_to_add:
                    key = (ref_to_add.collection, ref_to_add.object_index)
                    if key in seen:
                        continue
                    seen.add(key)
                    refs.append(ref_to_add)
        return tuple(refs)

    def _set_user_union_member_ref(
        self,
        member: PcbUnionMemberRef,
        union_index: int | None,
    ) -> None:
        if member.collection in {"tracks", "arcs", "fills"}:
            self._set_packed_mask_user_union_index(member.obj, union_index)
        elif member.collection == "texts":
            setattr(
                member.obj,
                "text_union_index",
                0 if union_index is None else union_index,
            )
        elif member.collection == "pads":
            self._set_pad_user_union_index(member.obj, union_index)
        elif member.collection == "vias":
            setattr(
                member.obj,
                "native_union_index",
                0 if union_index is None else int(union_index),
            )
        elif member.collection == "components":
            union_value = 0 if union_index is None else int(union_index)
            setattr(member.obj, "union_index", union_value)
            raw_record = getattr(member.obj, "raw_record", None)
            if isinstance(raw_record, dict):
                raw_record["UNIONINDEX"] = str(union_value)
        else:
            setattr(
                member.obj, "union_index", 0 if union_index is None else union_index
            )
            if member.collection in {
                "component_bodies",
                "shapebased_component_bodies",
                "regions",
                "shapebased_regions",
            }:
                properties = getattr(member.obj, "properties", None)
                if isinstance(properties, dict):
                    properties["UNIONINDEX"] = str(
                        0 if union_index is None else int(union_index)
                    )
                if member.collection == "regions":
                    setattr(member.obj, "_properties_raw", None)
                    setattr(member.obj, "_properties_raw_signature", None)
                if member.collection == "shapebased_regions":
                    setattr(member.obj, "_raw_properties_bytes", None)
                    setattr(member.obj, "_props_has_trailing_null", False)
        self._mark_user_union_member_collection_dirty(member.collection)
        self._union_authoring_dirty = True
        self.mark_modified()

    @property
    def via_stitching_unions(self) -> tuple[PcbViaStitchingUnion, ...]:
        """Typed via-stitching SmartUnions, in SmartUnions/Data order."""
        return tuple(
            union
            for record in self.smart_unions
            if (union := PcbViaStitchingUnion.from_record(record)) is not None
        )

    @property
    def via_shielding_unions(self) -> tuple[PcbViaShieldingUnion, ...]:
        """Typed via-shielding SmartUnions, in SmartUnions/Data order."""
        return tuple(
            union
            for record in self.smart_unions
            if (union := PcbViaShieldingUnion.from_record(record)) is not None
        )

    def unbacked_via_pattern_unions(
        self,
    ) -> tuple[PcbUnbackedViaPatternUnion, ...]:
        """Return read-only groups of vias with unbacked via-pattern union ids.

        Covers full native via union ids in `[0x100000, 0x300000)` that have no
        backing `SmartUnions` controller or `UnionNames` catalog entry, without
        fabricating controller settings or union names.
        """
        return build_pcb_unbacked_via_pattern_unions(self)

    def _used_union_indexes(self) -> set[int]:
        used = {record.union_index for record in self.union_name_records}
        used.update(self._typed_smart_union_indexes())
        used.update(via.native_union_index for via in self.vias)
        return used

    def _set_smart_union_records(
        self, records: tuple[PcbSmartUnionRecord, ...]
    ) -> None:
        self.smart_unions = tuple(
            replace(record, record_index=index) for index, record in enumerate(records)
        )
        self._smart_union_authoring_dirty = True
        self._union_authoring_dirty = True
        self.mark_modified()

    @staticmethod
    def _smart_union_record(
        union: PcbViaStitchingUnion | PcbViaShieldingUnion, record_index: int
    ) -> PcbSmartUnionRecord:
        items = union.to_items()
        payload = encode_pcb_smart_union_payload(items)
        properties: dict[str, str] = {}
        for key, value in items:
            properties.setdefault(key, value)
        return PcbSmartUnionRecord(
            record_index=record_index,
            byte_count=len(payload),
            properties=MappingProxyType(properties),
            raw_text=payload.decode("ascii").rstrip("\x00"),
            items=items,
            payload=payload,
        )

    def replace_via_pattern_union(
        self, union: PcbViaStitchingUnion | PcbViaShieldingUnion
    ) -> None:
        """
        Replace one via-stitching or via-shielding SmartUnion with `union`.

        The via pattern with `union.union_index` is re-encoded in Altium 26.10's
        current format; every other SmartUnion keeps its saved bytes. Member
        vias are not changed: Altium keeps saved children on load.
        """
        records = list(self.smart_unions)
        for index, record in enumerate(records):
            saved = PcbViaStitchingUnion.from_record(
                record
            ) or PcbViaShieldingUnion.from_record(record)
            if saved is not None and saved.union_index == union.union_index:
                records[index] = self._smart_union_record(union, index)
                self._set_smart_union_records(tuple(records))
                return
        raise ValueError(f"Union {union.union_index} is not a SmartUnion")

    def _add_via_pattern_union(
        self,
        union: PcbViaStitchingUnion | PcbViaShieldingUnion,
        *,
        name: str,
        template_via: AltiumPcbVia,
        via_net: str,
        member_positions_mils: Sequence[PcbDocPointMils],
    ) -> None:
        union_name = self._validate_user_union_name(name)
        if not member_positions_mils:
            raise ValueError("A via pattern needs at least one member via")
        radius = int(template_via.diameter) // 2
        members: list[AltiumPcbVia] = []
        for position in member_positions_mils:
            via = self.add_via(
                position_mils=position,
                diameter_mils=template_via.diameter / 10000.0,
                hole_size_mils=template_via.hole_size / 10000.0,
                layer_start=PcbLayer(int(template_via.layer_start)),
                layer_end=PcbLayer(int(template_via.layer_end)),
                net=via_net or None,
                is_tent_top=bool(template_via.is_tent_top),
                is_tent_bottom=bool(template_via.is_tent_bottom),
            )
            via.native_union_index = union.union_index
            members.append(via)
        self._mark_user_union_member_collection_dirty("vias")
        xs = [via.x for via in members]
        ys = [via.y for via in members]
        bounded = replace(
            union,
            header=replace(
                union.header,
                bounds=(
                    min(xs) - radius,
                    min(ys) - radius,
                    max(xs) + radius,
                    max(ys) + radius,
                ),
            ),
        )
        record = self._smart_union_record(bounded, len(self.smart_unions))
        self._set_smart_union_records((*self.smart_unions, record))
        self._set_union_name_records(
            (
                *self.union_name_records,
                PcbUnionNameRecord(
                    union_index=union.union_index,
                    name=union_name,
                    byte_count=pcb_union_name_byte_count(union_name),
                ),
            )
        )

    def add_via_stitching_union(
        self,
        *,
        name: str,
        options: PcbViaStitchingOptions,
        template_via: AltiumPcbVia,
        member_positions_mils: Sequence[PcbDocPointMils],
        area_points_mils: Sequence[PcbDocPointMils],
        constrain_area: bool = True,
        union_index: int | None = None,
    ) -> PcbViaStitchingUnion:
        """
        Add a via-stitching SmartUnion with its member vias, as Altium saves one.

        `options` lengths are internal units; `options.net_name` is the vias'
        net. Each member is `template_via` at a position, on that net and
        holding the union id. `union_index` defaults to the id Altium's
        GenerateUnionID gives the next stitching pattern.
        """
        used = self._used_union_indexes()
        index = (
            next_pcb_via_pattern_union_index(PcbSmartUnionKind.VIA_STITCHING, used)
            if union_index is None
            else int(union_index)
        )
        if index in used:
            raise ValueError(f"Union {index} already exists")
        area = tuple(
            PcbRegionNativeVertex(
                x=mil_to_internal_units(point[0]), y=mil_to_internal_units(point[1])
            )
            for point in (*area_points_mils, area_points_mils[0])
        )
        union = PcbViaStitchingUnion(
            header=PcbSmartUnionHeader(union_index=index),
            options=options,
            template_via=PcbSmartUnionTemplateVia.from_via(template_via, index),
            constrain_area=constrain_area,
            area=area,
        )
        self._add_via_pattern_union(
            union,
            name=name,
            template_via=template_via,
            via_net=options.net_name,
            member_positions_mils=member_positions_mils,
        )
        return self.via_stitching_unions[-1]

    def add_via_shielding_union(
        self,
        *,
        name: str,
        options: PcbViaShieldingOptions,
        template_via: AltiumPcbVia,
        member_positions_mils: Sequence[PcbDocPointMils],
        union_index: int | None = None,
    ) -> PcbViaShieldingUnion:
        """
        Add a via-shielding SmartUnion with its member vias, as Altium saves one.

        `options` lengths are internal units; `options.via_net_name` is the
        vias' net and `options.net_name` the shielded net. Each member is
        `template_via` at a position, holding the union id. `union_index`
        defaults to the id Altium's GenerateUnionID gives the next shielding
        pattern.
        """
        used = self._used_union_indexes()
        index = (
            next_pcb_via_pattern_union_index(PcbSmartUnionKind.VIA_SHIELDING, used)
            if union_index is None
            else int(union_index)
        )
        if index in used:
            raise ValueError(f"Union {index} already exists")
        union = PcbViaShieldingUnion(
            header=PcbSmartUnionHeader(union_index=index),
            options=options,
            template_via=PcbSmartUnionTemplateVia.from_via(template_via, index),
        )
        self._add_via_pattern_union(
            union,
            name=name,
            template_via=template_via,
            via_net=options.via_net_name,
            member_positions_mils=member_positions_mils,
        )
        return self.via_shielding_unions[-1]

    def next_via_pattern_union_index(self, kind: PcbSmartUnionKind) -> int:
        """The union id Altium allocates for the next via pattern of `kind`."""
        return next_pcb_via_pattern_union_index(kind, self._used_union_indexes())

    def add_via_pattern(
        self,
        name: str,
        union: PcbViaStitchingUnion | PcbViaShieldingUnion,
        members: Sequence[AltiumPcbVia],
    ) -> PcbViaStitchingUnion | PcbViaShieldingUnion:
        """
        Add a via-stitching or via-shielding SmartUnion over existing board vias.

        Member vias keep their geometry and net, receive `union.union_index` in
        their native `UnionIndex`, and define the SmartUnion header bounds. All
        members must be free vias belonging to this board and not already in a
        union.
        """
        union_name = self._validate_user_union_name(name)
        union_index = int(union.union_index)
        if union_index <= 0 or union_index in self._used_union_indexes():
            raise ValueError(f"Union {union_index} is zero or already exists")
        bounds = self._validate_via_pattern_members(members)
        for via in members:
            via.native_union_index = union_index
        self._mark_user_union_member_collection_dirty("vias")
        bounded = replace(union, header=replace(union.header, bounds=bounds))
        record = self._smart_union_record(bounded, len(self.smart_unions))
        self._set_smart_union_records((*self.smart_unions, record))
        self._set_union_name_records(
            (
                *self.union_name_records,
                PcbUnionNameRecord(
                    union_index=union_index,
                    name=union_name,
                    byte_count=pcb_union_name_byte_count(union_name),
                ),
            )
        )
        if isinstance(union, PcbViaStitchingUnion):
            return self.via_stitching_unions[-1]
        return self.via_shielding_unions[-1]

    def _check_via_pattern_member(
        self, via: AltiumPcbVia, seen_ids: set[int]
    ) -> tuple[int, int, int, int]:
        if _index_of(self.vias, via) is None:
            raise ValueError("via pattern member via does not belong to this board")
        if id(via) in seen_ids:
            raise ValueError("via pattern member via is listed twice")
        seen_ids.add(id(via))
        if via.component_index not in (None, PCB_UNLINKED_INDEX):
            raise ValueError("via pattern member via belongs to a component")
        if int(via.native_union_index or 0) != 0:
            raise ValueError(
                f"via pattern member via is already in union {via.native_union_index}"
            )
        radius = int(via.diameter) // 2
        return (
            int(via.x) - radius,
            int(via.y) - radius,
            int(via.x) + radius,
            int(via.y) + radius,
        )

    def _validate_via_pattern_members(
        self, members: Sequence[AltiumPcbVia]
    ) -> tuple[int, int, int, int]:
        if not members:
            raise ValueError("a via pattern needs at least one member via")
        seen_ids: set[int] = set()
        extents = [self._check_via_pattern_member(via, seen_ids) for via in members]
        bounds = (
            min(item[0] for item in extents),
            min(item[1] for item in extents),
            max(item[2] for item in extents),
            max(item[3] for item in extents),
        )
        if any(value < -0x80000000 or value > 0x7FFFFFFF for value in bounds):
            raise ValueError("via pattern bounds exceed i32")
        return bounds

    def create_user_union(
        self,
        name: str,
        members: Sequence[object] = (),
        *,
        union_index: int | None = None,
    ) -> PcbUserUnion:
        """
        Create a named user-defined PCB union and optionally assign members.

        `members` may contain parsed primitive objects, `PcbUnionMemberRef`
        objects, or component records. Component records expand to the parsed
        union-authorable primitives owned by that component. `union_index` is
        optional replay metadata for deterministic round-trip/recreation flows;
        omit it for normal auto allocation.
        """
        union_name = self._validate_user_union_name(name)
        resolved_union_index = self._validate_new_user_union_index(union_index)
        records = (
            *self.union_name_records,
            PcbUnionNameRecord(
                union_index=resolved_union_index,
                name=union_name,
                byte_count=pcb_union_name_byte_count(union_name),
            ),
        )
        self._set_union_name_records(records)
        expanded = self._expand_user_union_member_refs(members)
        for member in expanded:
            self._set_user_union_member_ref(member, resolved_union_index)
        collection_rank = {
            collection: rank
            for rank, (collection, _attr) in enumerate(
                PCB_USER_UNION_MEMBER_COLLECTIONS
            )
        }
        updated_members = tuple(
            PcbUnionMemberRef(
                collection=member.collection,
                object_index=member.object_index,
                union_index=resolved_union_index,
                obj=member.obj,
            )
            for member in sorted(
                expanded,
                key=lambda item: (
                    collection_rank.get(item.collection, len(collection_rank)),
                    item.object_index,
                ),
            )
        )
        return PcbUserUnion(resolved_union_index, union_name, updated_members)

    def rename_user_union(self, union_index: int, name: str) -> PcbUserUnion:
        """
        Rename an existing user-defined PCB union.
        """
        self._require_user_union_record(union_index)
        union_name = self._validate_user_union_name(name)
        records = tuple(
            PcbUnionNameRecord(
                union_index=record.union_index,
                name=union_name,
                byte_count=pcb_union_name_byte_count(union_name),
            )
            if record.union_index == int(union_index)
            else record
            for record in self.union_name_records
        )
        self._set_union_name_records(records)
        return self._user_union_view_for_index(int(union_index))

    def add_user_union_member(
        self,
        union_index: int,
        member: object,
    ) -> PcbUserUnion:
        """
        Add one primitive, member reference, or component to a user union.
        """
        self._require_user_union_record(union_index)
        typed_indexes = self._typed_smart_union_indexes()
        user_indexes = {
            record.union_index
            for record in self.union_name_records
            if record.union_index not in typed_indexes
        }
        for ref in self._expand_user_union_member_refs((member,)):
            if ref.union_index in typed_indexes:
                raise ValueError("Cannot move a typed smart-union member")
            if ref.union_index in user_indexes and ref.union_index != int(union_index):
                raise ValueError(
                    f"Member already belongs to user union {ref.union_index}"
                )
            self._set_user_union_member_ref(ref, int(union_index))
        return self._user_union_view_for_index(int(union_index))

    def remove_user_union_member(
        self,
        union_index: int,
        member: object,
    ) -> PcbUserUnion:
        """
        Remove one primitive, member reference, or component from a user union.
        """
        self._require_user_union_record(union_index)
        refs = self._expand_user_union_member_refs((member,))
        removed = False
        for ref in refs:
            if ref.union_index != int(union_index):
                continue
            self._set_user_union_member_ref(ref, None)
            removed = True
        if not removed:
            raise ValueError(f"Member is not in user union {union_index}")
        return self._user_union_view_for_index(int(union_index))

    def delete_user_union(self, union_index: int) -> None:
        """
        Delete a user-defined PCB union and clear its parsed member fields.
        """
        self._require_user_union_record(union_index)
        for user_union in self.user_unions:
            if user_union.union_index != int(union_index):
                continue
            for member in user_union.members:
                self._set_user_union_member_ref(member, None)
            break
        self._set_union_name_records(
            tuple(
                record
                for record in self.union_name_records
                if record.union_index != int(union_index)
            )
        )

    def get_unique_footprints(self) -> set[str]:
        """
        Get unique footprint names used in the design.

        Returns:
            Set of unique footprint names from component `PATTERN` fields.
        """
        footprints = set()
        for comp in self.components:
            if comp.footprint:
                footprints.add(comp.footprint)
        return footprints

    def get_components_by_footprint(self, footprint: str) -> list[AltiumPcbComponent]:
        """
        Get all components using a specific footprint.

        Args:
            footprint: Exact component footprint pattern name to search for.

        Returns:
            List of `AltiumPcbComponent` instances using this footprint.
        """
        return [comp for comp in self.components if comp.footprint == footprint]

    def __str__(self) -> str:
        """
        String representation.
        """
        name = self.filepath.name if self.filepath is not None else "<memory>"
        return f"AltiumPcbDoc({name}, {len(self.components)} components, {len(self.get_unique_footprints())} unique footprints)"

    def __repr__(self) -> str:
        """
        Developer representation.
        """
        return f"AltiumPcbDoc(filepath={self.filepath}, components={len(self.components)}, nets={len(self.nets)})"


def get_footprints_from_pcbdoc(pcbdoc_path: Path, verbose: bool = False) -> set[str]:
    """
    Extract unique footprint names from a PcbDoc file.

    Convenience function for quick footprint extraction.

    Args:
        pcbdoc_path: Path to .PcbDoc file
        verbose: If True, print parsing progress

    Returns:
        Set of unique footprint names
    """
    pcbdoc = AltiumPcbDoc.from_file(pcbdoc_path, verbose=verbose)
    return pcbdoc.get_unique_footprints()


def find_pcblib_files(
    footprint_name: str, search_dirs: list[Path], verbose: bool = False
) -> list[Path]:
    """
    Find PcbLib files matching a footprint name.

    Searches for exact match (case-insensitive) in search directories.

    Args:
        footprint_name: Name of footprint to find
        search_dirs: List of directories to search
        verbose: If True, print search progress

    Returns:
        List of matching PcbLib file paths (empty if not found)
    """
    matches = []

    for search_dir in search_dirs:
        if not search_dir.exists():
            log.warning(f"  Search directory not found: {search_dir}")
            continue

        # Look for exact match: footprint_name.PcbLib
        exact_match = search_dir / f"{footprint_name}.PcbLib"
        if exact_match.exists():
            matches.append(exact_match)
            continue

        # Look for case-insensitive match
        for pcblib_file in search_dir.glob("*.PcbLib"):
            if pcblib_file.stem.lower() == footprint_name.lower():
                matches.append(pcblib_file)
                break

    return matches


def extract_footprints_from_pcbdoc(
    pcbdoc_path: Path,
    output_dir: Path,
    search_dirs: list[Path],
    copy_files: bool = True,
    verbose: bool = True,
) -> dict[str, Path | None]:
    """
    Extract footprints from a PcbDoc file by copying matching PcbLib files.

    Args:
        pcbdoc_path: Path to .PcbDoc file
        output_dir: Directory to copy footprint files to
        search_dirs: List of directories to search for PcbLib files
        copy_files: If True, copy files. If False, just report matches.
        verbose: If True, print detailed progress

    Returns:
        Dict mapping footprint name -> PcbLib file path (None if not found)

        for fp, path in results.items():
            if path:
                log.info(f"Found: {fp}")
            else:
                log.info(f"Missing: {fp}")
    """
    import shutil

    if verbose:
        log.info("")
        log.info("=" * 80)
        log.info(f"Extracting Footprints: {pcbdoc_path.name}")
        log.info("=" * 80)
        log.info("")

    # Get unique footprints
    if verbose:
        log.info("Parsing PcbDoc file...")
    footprints = get_footprints_from_pcbdoc(pcbdoc_path, verbose=verbose)

    if verbose:
        log.info(f"Found {len(footprints)} unique footprints")
        log.info("")
        log.info("Searching for PcbLib files...")
        log.info("")

    # Find matching PcbLib files
    results = {}
    for footprint in sorted(footprints):
        matches = find_pcblib_files(footprint, search_dirs, verbose=False)

        if matches:
            results[footprint] = matches[0]
            if verbose:
                log.info(f"  [FOUND] {footprint}")
                log.info(f"          {matches[0]}")

            if copy_files:
                # Copy to output directory
                output_dir.mkdir(parents=True, exist_ok=True)
                dest = output_dir / matches[0].name
                shutil.copy2(matches[0], dest)
                if verbose:
                    log.info(f"          Copied to: {dest}")
        else:
            results[footprint] = None
            log.warning(f"  [MISSING] {footprint}")

    # Summary
    if verbose:
        log.info("")
        log.info("=" * 80)
        log.info("Summary")
        log.info("=" * 80)
        found_count = sum(1 for v in results.values() if v is not None)
        missing_count = len(results) - found_count
        log.info(f"  Found: {found_count}/{len(results)} footprints")
        if missing_count > 0:
            log.warning(f"  Missing: {missing_count}/{len(results)} footprints")

    return results
