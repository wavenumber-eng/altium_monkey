"""
Parse `.SchDoc` schematic files into an object model.
"""

from __future__ import annotations

import logging
import math
import os
import re
import tempfile
import base64
import json
import zlib
from collections.abc import Collection, Mapping
from copy import deepcopy
from dataclasses import dataclass, replace
from pathlib import Path, PureWindowsPath
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Callable, Iterable, Literal, TypeVar, cast

from .altium_api_markers import public_api
from .altium_extractable_assets import (
    AltiumAssetInventory,
    AltiumAssetRef,
    AltiumAssetSummary,
    AltiumExtractedAsset,
    SchSymbolAssetDetails,
    semantic_asset_key,
    selected_asset_index,
    source_instance_id_for,
)
from .altium_json_apply_helpers import (
    JsonBlobBudget,
    JsonApplyMixin,
    _json_casefold_value,
    json_object_rows,
    json_record_from_object,
    load_bounded_json_source,
)
from .altium_text_semantics import altium_name_key
from .altium_sch_display_mode import (
    pin_belongs_to_component_view,
    pin_is_managed_part_member,
    pin_is_runtime_hidden,
)
from .altium_sch_enums import PortStyle
from . import (
    AltiumSchArc,
    AltiumSchBezier,
    AltiumSchBlanket,
    AltiumSchBus,
    AltiumSchBusEntry,
    AltiumSchCompileMask,
    AltiumSchComponent,
    AltiumSchCrossSheetConnector,
    AltiumSchDesignator,
    AltiumSchEllipse,
    AltiumSchEllipticalArc,
    AltiumSchFileName,
    AltiumSchHarnessConnector,
    AltiumSchHarnessEntry,
    AltiumSchHarnessType,
    AltiumSchIeeeSymbol,
    AltiumSchImage,
    AltiumSchImplementation,
    AltiumSchImplementationList,
    AltiumSchImplParams,
    AltiumSchMapDefiner,
    AltiumSchMapDefinerList,
    AltiumSchJunction,
    AltiumSchLabel,
    AltiumSchLine,
    AltiumSchNetLabel,
    AltiumSchNote,
    AltiumSchNoErc,
    AltiumSchParameter,
    AltiumSchParameterSet,
    AltiumSchPin,
    AltiumSchPolygon,
    AltiumSchPolyline,
    AltiumSchPort,
    AltiumSchPowerPort,
    AltiumSchRectangle,
    AltiumSchRoundedRectangle,
    AltiumSchSheet,
    AltiumSchSheetEntry,
    AltiumSchSheetName,
    AltiumSchSheetSymbol,
    AltiumSchSignalHarness,
    AltiumSchTemplate,
    AltiumSchTextFrame,
    AltiumSchWire,
)
from .altium_sch_record_factory import create_record_from_record
from .altium_record_sch__component import AltiumSchHarnessComponent
from ._altium_sch_bounds_accessibility import (
    _BoundsImportedAccessibility,
    _capture_bounds_import_accessibility,
)
from ._altium_sch_bounds_source_tree import _build_bounds_source_tree
from ._sch_source_admission import _SourceAdmission
from .altium_record_sch__parameter import (
    AltiumSchImageParameter,
)
from ._altium_record_sch__physical_model import (
    _AltiumSchHarnessCavity,
    _AltiumSchHarnessCavityComponent,
    _AltiumSchLineView,
)
from ._altium_record_sch__harness_layout import (
    AltiumSchHarnessBundle,
    AltiumSchHarnessLayoutConnectionPoint,
    AltiumSchHarnessLayoutCovering,
    AltiumSchHarnessLayoutLabel,
    AltiumSchHarnessSplice,
    HarnessLayoutConnectionPointStyle,
    _HarnessCompileMaskIndex,
    _HarnessComponentIndex,
    _HarnessConnectionBundleIndex,
    _HarnessCoveringTopologyIndex,
    _abs_safe_i32,
    _float_to_i32,
    _harness_internal_location,
    _unchecked_i32_offset,
    _utf16_code_unit_prefix,
)
from .altium_sch_harness_connection_points import (
    HarnessConnectionPointConnectorData,
    HarnessConnectionPointData,
    HarnessConnectionPointDataError,
    decode_harness_connection_point_stream,
    encode_harness_connection_point_stream,
)
from .altium_record_sch__object_definition import AltiumSchObjectDefinition
from .altium_sch_binding import SchematicBindingContext
from .altium_record_types import (
    CoordPoint,
    ReadOnlyState,
    SchPrimitive,
    SchRecordType,
    _generate_available_unique_id,
)
from ._sch_managed_defaults import TEXT_COLOR
from .altium_record_types import generate_unique_id as generate_sch_unique_id
from .altium_object_collection import ObjectCollection, ObjectCollectionView


from .altium_ole import AltiumOleFile, AltiumOleWriter
from .altium_sch_json_object_types import (
    SchJsonObjectType,
    sch_json_object_type_from_record,
    sch_record_type_from_json_object_type,
)
from .altium_sch_component_insert_helpers import (
    clone_symbol_children,
    load_or_cache_schlib,
    merge_schlib_fonts,
    remap_font_ids,
)
from .altium_sch_image_payload import (
    SchEmbeddedImageEntry,
    SchEmbeddedImageFormat,
    build_embedded_image_storage,
    decode_sch_embedded_image_payload,
    resolve_embedded_image_group,
)
from .altium_serializer import _read_param_boolean, try_parse_dotnet_integer
from .altium_sch_read_report import SchReadDiagnostic, describe_error
from .altium_schdoc_container import (
    SCHDOC_IGNORED_RECORD_CODES,
    SchDocContainerError,
    _SchDocWarehouse,
    _SchJsonLimits,
    _header_value,
    _parse_storage,
    _parse_warehouse,
    _record_code,
    _record_owner_index,
    _record_uses_additional_owner,
    _require_schdoc_file_kind,
    _root_stream,
    _root_stream_path,
    _snapshot_container,
    _storage_weight_is_stale,
    _validate_root_entry_names,
)
from .altium_sch_auxiliary_codec import _row_length
from .altium_schlib_container import (
    ALTIUM_OBJECT_CODES,
    _parse_instruction_stream,
    _read_int,
    _record_reading,
    _reuse_stored_records,
)
from .altium_schdoc_info import (
    SchComponentInfo,
    SchCrossSheetConnectorInfo,
    SchHarnessInfo,
    SchNetLabelInfo,
    SchPinInfo,
    SchPortInfo,
    SchPowerPortInfo,
    SchSheetSymbolInfo,
)
from .altium_utilities import as_dynamic as _as_dynamic
from .altium_utilities import get_records_in_section


def _display_document_path(path: str) -> str:
    """A host path as Altium shows it: ``\\\\?\\C:\\x`` reads ``C:\\x`` and
    ``\\\\?\\UNC\\server\\share`` reads ``\\\\server\\share``."""
    if path.startswith("\\\\?\\UNC\\"):
        return "\\\\" + path[8:]
    if path.startswith("\\\\?\\") and path[5:6] == ":":
        return path[4:]
    return path


def _shorten_managed_title_block_path(file_path: str) -> str:
    """Mirror the managed title-block path shortening rule (Windows '\\' and POSIX '/')."""
    utf16_units = sum(2 if ord(character) > 0xFFFF else 1 for character in file_path)
    if utf16_units < 40:
        return file_path
    sep = "\\" if "\\" in file_path else "/"
    first = file_path.find(sep)
    if first < 0 or first >= len(file_path) - 1:
        return file_path
    second = file_path.find(sep, first + 1)
    last = file_path.rfind(sep)
    if second > 0 and second != last:
        return file_path[:second] + f"{sep}.." + file_path[last:]
    return file_path


_WarehouseSlot = Literal["null", "document", "none", "unread", "opaque"]


class _SchDocUnloadedRecord:
    """
    A stored warehouse record Altium's document reader makes no object from.

    Altium's importer document V5 adds a null warehouse slot for a code
    Altium's object by binary code creation has no object for (slot
    ``"null"``), adds the document itself for a document record in Additional
    (``"document"``), takes no slot for an ignored code (``"none"``), and
    never reads a record after the Weight records (``"unread"``). Monkey keeps
    the record so an unchanged stream is written back as stored.

    An ``"opaque"`` slot is an object Altium does create that Monkey keeps
    only as its stored record: a kind with no Monkey model, or a record whose
    fields could not be read. It holds its warehouse index, can own children
    (so they stay in the document), and is written back as stored.
    """

    def __init__(
        self, record: dict[str, object], stream: str, slot: _WarehouseSlot
    ) -> None:
        self._raw_record = dict(record)
        self._source_stream = stream
        self.slot: _WarehouseSlot = slot
        self.record_code = _stored_record_code(record)

    def serialize_to_record(self) -> dict[str, object]:
        return dict(self._raw_record)


def _stored_record_code(record: dict[str, object]) -> int | None:
    for key, value in record.items():
        if key.casefold() == "record":
            return try_parse_dotnet_integer(value, -(1 << 31), (1 << 31) - 1)
    return None


def _warehouse_slots(objects: Iterable[object]) -> list[object]:
    """
    The objects that hold a warehouse index in Altium's reader
    (Altium's object list positions that OwnerIndex names), in order.
    """
    return [
        obj
        for obj in objects
        if not (
            isinstance(obj, _SchDocUnloadedRecord) and obj.slot in ("none", "unread")
        )
    ]


def _unread_tail_length(objects: list[object]) -> int:
    """The number of records after the Weight records at the end of a stream."""
    count = 0
    for obj in reversed(objects):
        if not (isinstance(obj, _SchDocUnloadedRecord) and obj.slot == "unread"):
            break
        count += 1
    return count


def _first_frame(stream: bytes) -> bytes:
    """A stream's first record as stored, length word included."""
    if len(stream) < 4:
        return stream
    return stream[: 4 + _row_length(stream, 0, int.from_bytes(stream[:4], "little"))]


def _records_read_as_stored(
    source: bytes, stream: str, staged_records: tuple[bytes, ...]
) -> bool:
    """Whether each staged record reads as the stored record in its place."""
    stored = _parse_instruction_stream(source, stream)[1:]
    candidate = _parse_instruction_stream(b"".join(staged_records), stream)
    return len(stored) == len(candidate) and all(
        _record_reading(left) == _record_reading(right)
        for left, right in zip(stored, candidate, strict=True)
    )


class _OwnerDomain:
    """One warehouse's filled slots and each object's physical position."""

    def __init__(self, stream: str, objects: list[object], slots: list[object]) -> None:
        self.stream = stream
        self.slots = slots
        self._positions = {id(obj): index for index, obj in enumerate(objects)}

    def position(self, obj: object) -> int:
        return self._positions[id(obj)]


if TYPE_CHECKING:
    from .sch_paint_ir._diagnostics import SchPaintDiagnostic, SchPaintReport
    from ._prepared_graphics_metadata import CapturedModifiedDate
    from .sch_paint_ir._producer_schdoc import DirectDocumentResult
    from .altium_design import _LogicalPaintRequest, _PhysicalPaintRequest
    from .sch_paint_ir._producer_parameters import PublicOrdinaryParameters
    from .sch_paint_ir._producer_sheetowners import SheetOwnerRequest
    from .sch_paint_ir._producer_wires import (
        EffectiveJunctionColors,
        EffectiveJunctionSettings,
    )
    from ._altium_sch_component_project_state import _ComponentProjectRenderState
    from ._altium_sch_component_bounds_query import _ComponentBoundsQueries
    from ._altium_sch_component_bounds_query import (
        _BoundsLabelText,
        _BoundsParameterSetText,
    )
    from ._altium_sch_bounds_source_tree import _BoundsDocumentOwnerState
    from .altium_font_manager import FontIDManager, _FontSpec
    from .altium_sch_enums import Rotation90
    from .altium_schlib import AltiumSchLib, AltiumSymbol
    from ._sch_native_bounds import _NativeSchBounds
    from ._sch_paint_source_context import _PaintSourceContext
    from .sch_paint_ir import (
        SchPaintIR,
        SchPaintPngOptions,
        SchPaintSvgOptions,
        SchPaintView,
    )
    from .sch_paint_ir._artwork import SheetWatermark

_MISSING_SYNC_VALUE = object()


@dataclass(frozen=True)
class _SchObjectSyncState:
    target: object
    owner_index: object
    index_in_sheet: object
    record_index: object
    owner_index_additional_list: object
    not_auto_position: object
    source_stream: object
    raw_record: dict[str, object] | None


@dataclass(frozen=True)
class _SchLocalSyncSnapshot:
    objects: tuple[_SchObjectSyncState, ...]
    file_weight: int | None
    preserve_loaded_indices: bool
    index_dirty: bool
    dirty_index_owner_ids: frozenset[int]
    weight_dirty: frozenset[str]


@dataclass(frozen=True)
class _SchAuthoringMutationSnapshot:
    bounds_import_accessibility: dict[SchPrimitive, _BoundsImportedAccessibility]
    objects: tuple[object, ...]
    local_sync: _SchLocalSyncSnapshot
    fonts: dict[int, "_FontSpec"]
    font_id_count: int


@dataclass(frozen=True)
class _SchDocCommitPlan:
    object_states: tuple[_SchObjectSyncState, ...]
    objects: ObjectCollection
    sheet: object
    fileheader_objects: list[object]
    additional_objects: list[object]
    definition_objects: list[object]
    fileheader_raw_records: list[dict[str, object]]
    additional_raw_records: list[dict[str, object]]
    normalized_owner_refs: dict[int, tuple[str, int] | None]
    fileheader_header: dict[str, object] | None
    additional_header: dict[str, object] | None
    object_definitions_header: dict[str, object] | None
    file_weight: int | None
    embedded_images: dict[str, bytes]
    source_streams: dict[str, bytes]
    source_storages: tuple[str, ...]
    raw_storage_entries: dict[str, tuple[bytes, bytes]]
    filepath: Path


log = logging.getLogger(__name__)


def _optional_int(value: object) -> int | None:
    if value is None:
        return None
    if not isinstance(value, int | float | str):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


_PIN_STATE_PARAMETER_NAMES = frozenset(
    {
        altium_name_key("DefaultNet"),
        altium_name_key("HiddenNetName"),
    }
)


def _apply_pin_state_parameters(objects: Iterable[object]) -> None:
    for obj in objects:
        if isinstance(obj, AltiumSchPin):
            obj.hidden_net_name = ""
        elif isinstance(obj, AltiumSchParameter):
            parent = getattr(obj, "parent", None)
            if isinstance(parent, AltiumSchPin) and (
                altium_name_key(obj.name) in _PIN_STATE_PARAMETER_NAMES
            ):
                parent.hidden_net_name = obj.text


def _optional_float(value: object) -> float | None:
    if value is None:
        return None
    if not isinstance(value, int | float | str):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _apply_sheet_parameter_overrides(
    parameters: dict[str, str], overrides: Mapping[str, str] | None
) -> None:
    """Apply project-context values that outrank sheet parameters.

    Altium's project sheet numbering updates existing SheetNumber/SheetTotal
    parameters only; it never adds them to a sheet. Project special strings
    apply whether or not the sheet defines them.
    """
    for name, value in (overrides or {}).items():
        existing = [key for key in parameters if key.lower() == name.lower()]
        if not existing and name.lower() not in _ROW_ONLY_OVERRIDES:
            existing = [name]
        for key in existing:
            parameters[key] = value


_SHEET_NUMBERING_PARAMETERS = frozenset({"sheetnumber", "sheettotal"})
# Altium's parameter override lookup replaces these only on a sheet's own row.
_ROW_ONLY_OVERRIDES = _SHEET_NUMBERING_PARAMETERS | {"projectname"}


@dataclass(frozen=True)
class _PreparedProjectComponentBounds:
    query: _ComponentBoundsQueries
    index_by_source_id: Mapping[int, int]


@dataclass(frozen=True)
class _SchSourceOwnershipState:
    template_obj: AltiumSchTemplate | None
    template_idx: int | None
    show_template_graphics: bool
    multipart_suffix_component_ids: frozenset[int]
    component_owner_indexes: set[int]
    pin_owner_indexes: set[int]
    source_admission: _SourceAdmission = _SourceAdmission()

    def has_projected_owner(self, obj: object) -> bool:
        parents = self.source_admission.parent_by_source_id
        return parents is not None and id(obj) in parents

    def owner_index_of(self, obj: object) -> int | None:
        owner_index = getattr(obj, "owner_index", None)
        if owner_index is None:
            return None
        try:
            return int(owner_index)
        except (TypeError, ValueError):
            return None

    def is_component_owned(self, obj: object) -> bool:
        if self.has_projected_owner(obj):
            return isinstance(self.source_admission.parent(obj), AltiumSchComponent)
        parent = getattr(obj, "parent", None)
        if parent is not None:
            return isinstance(parent, AltiumSchComponent)
        owner_index = self.owner_index_of(obj)
        return owner_index is not None and owner_index in self.component_owner_indexes

    def is_template_owned(self, obj: object) -> bool:
        if self.has_projected_owner(obj):
            return (
                self.template_obj is not None
                and self.source_admission.parent(obj) is self.template_obj
            )
        parent = getattr(obj, "parent", None)
        if parent is not None:
            return parent is self.template_obj
        owner_index = self.owner_index_of(obj)
        return (
            self.template_idx is not None
            and self.template_idx > 0
            and owner_index == self.template_idx
        )

    def is_pin_owned(self, obj: object) -> bool:
        if self.has_projected_owner(obj):
            return isinstance(self.source_admission.parent(obj), AltiumSchPin)
        parent = getattr(obj, "parent", None)
        if parent is not None:
            return isinstance(parent, AltiumSchPin)
        owner_index = self.owner_index_of(obj)
        return owner_index is not None and owner_index in self.pin_owner_indexes


COMPONENT_GRAPHIC_CHILD_TYPES = (
    AltiumSchLine,
    AltiumSchRectangle,
    AltiumSchRoundedRectangle,
    AltiumSchEllipse,
    AltiumSchArc,
    AltiumSchIeeeSymbol,
    AltiumSchPolyline,
    AltiumSchPolygon,
    AltiumSchBezier,
    AltiumSchTextFrame,
    AltiumSchNoErc,
    AltiumSchParameterSet,
    AltiumSchCompileMask,
    AltiumSchBlanket,
    AltiumSchImage,
    AltiumSchLabel,
    AltiumSchNetLabel,
    AltiumSchPort,
    AltiumSchPowerPort,
    AltiumSchSheetSymbol,
    AltiumSchSheetEntry,
    AltiumSchHarnessEntry,
    AltiumSchHarnessConnector,
    AltiumSchSignalHarness,
    AltiumSchSheetName,
    AltiumSchFileName,
    AltiumSchDesignator,
    _AltiumSchHarnessCavity,
)


PARENT_BOUND_GEOMETRY_CHILD_TYPES = (AltiumSchSheetEntry, AltiumSchHarnessEntry)
HARNESS_LAYOUT_SPATIAL_CHILD_RECORD_TYPES = frozenset(
    {
        SchRecordType.COMPONENT,
        SchRecordType.HARNESS_COMPONENT,
        SchRecordType.PIN,
        SchRecordType.IEEE_SYMBOL,
        SchRecordType.LABEL,
        SchRecordType.BEZIER,
        SchRecordType.POLYLINE,
        SchRecordType.POLYGON,
        SchRecordType.ELLIPSE,
        SchRecordType.PIECHART,
        SchRecordType.ROUND_RECTANGLE,
        SchRecordType.ELLIPTICAL_ARC,
        SchRecordType.ARC,
        SchRecordType.LINE,
        SchRecordType.RECTANGLE,
        SchRecordType.SHEET_SYMBOL,
        SchRecordType.SHEET_ENTRY,
        SchRecordType.POWER_PORT,
        SchRecordType.PORT,
        SchRecordType.NO_ERC,
        SchRecordType.NET_LABEL,
        SchRecordType.BUS,
        SchRecordType.WIRE,
        SchRecordType.TEXT_FRAME,
        SchRecordType.JUNCTION,
        SchRecordType.IMAGE,
        SchRecordType.SHEET,
        SchRecordType.SHEET_NAME,
        SchRecordType.FILE_NAME,
        SchRecordType.DESIGNATOR,
        SchRecordType.BUS_ENTRY,
        SchRecordType.PARAMETER,
        SchRecordType.PARAMETER_SET,
        SchRecordType.HARNESS_SPLICE,
        SchRecordType.HARNESS_LAYOUT_LABEL,
        SchRecordType.HARNESS_LAYOUT_CONNECTION_POINT,
        SchRecordType.HARNESS_BUNDLE,
        SchRecordType.HARNESS_LAYOUT_COVERING,
        SchRecordType.HARNESS_CAVITY,
        SchRecordType.HARNESS_CAVITY_COMPONENT,
        SchRecordType.NOTE,
        SchRecordType.COMPILE_MASK,
        SchRecordType.HARNESS_CONNECTOR,
        SchRecordType.HARNESS_ENTRY,
        SchRecordType.HARNESS_TYPE,
        SchRecordType.SIGNAL_HARNESS,
        SchRecordType.BLANKET,
        SchRecordType.HYPERLINK,
    }
)
HARNESS_LAYOUT_DRAW_WITH_CHILDREN_TYPES = (
    AltiumSchHarnessBundle,
    AltiumSchHarnessLayoutConnectionPoint,
    AltiumSchHarnessLayoutCovering,
    AltiumSchHarnessLayoutLabel,
    AltiumSchHarnessSplice,
)
HARNESS_LAYOUT_CHILD_CONTAINER_TYPES = (
    AltiumSchHarnessConnector,
    AltiumSchSheetSymbol,
)


def _is_parent_bound_geometry_child(obj: object) -> bool:
    # Harness entries and sheet entries are not standalone graphics: their
    # geometry is defined relative to a harness connector or sheet symbol and
    # their to_geometry methods require parent_* context. Public mirror issue
    # #18 included a synthetic SchDoc where a harness entry's Additional-stream
    # OwnerIndex collided with a component index. Altium opens that file but
    # does not render the orphan entry, so generic/component dispatch should
    # skip these malformed children instead of trying to recover or draw them.
    return isinstance(obj, PARENT_BOUND_GEOMETRY_CHILD_TYPES)


def _font_resolution_hint_sort_key(diagnostic: dict[str, object]) -> tuple[object, ...]:
    # Canonical ordering for render_hints.font_resolution diagnostics: the
    # resolver dedupe key (tried_families excluded). Both the Python and C++
    # IR builders emit this order so the hint does not depend on the order in
    # which each render pass first touches a font.
    def optional_text(value: object) -> tuple[bool, str]:
        return (value is not None, "" if value is None else str(value))

    return (
        str(diagnostic["requested_family"]),
        bool(diagnostic["requested_bold"]),
        bool(diagnostic["requested_italic"]),
        optional_text(diagnostic["resolved_family"]),
        optional_text(diagnostic["resolved_name"]),
        str(diagnostic["status"]),
        str(diagnostic["source"]),
        optional_text(diagnostic["path"]),
    )


def _schdoc_json_record(obj: object) -> dict[str, object] | None:
    serializer = getattr(obj, "serialize_to_record", None)
    value = serializer() if callable(serializer) else obj
    if not isinstance(value, dict):
        return None
    return {str(key): item for key, item in value.items()}


def _schdoc_binary_json_object(
    record: dict[str, object], object_index: int
) -> dict[str, object] | None:
    binary_data = record.get("__BINARY_DATA__", b"")
    if not isinstance(binary_data, bytes | bytearray) or not binary_data:
        return None
    record_type = binary_data[0]
    object_type = sch_json_object_type_from_record(
        {"__BINARY_RECORD__": True, "__BINARY_DATA__": binary_data}
    )
    return {
        "ObjectType": (
            object_type.value if object_type is not None else f"Unknown_{record_type}"
        ),
        "ObjectIndex": object_index,
        # codec: base64 text is ASCII
        "BinaryData": base64.b64encode(zlib.compress(binary_data)).decode("ascii"),
        "_binary_record_type": record_type,
    }


def _schdoc_json_scalar(value: object) -> object:
    if value == "T":
        return True
    if value == "F":
        return False
    if not isinstance(value, str):
        return value
    stripped = value.lstrip("-")
    if stripped.isdigit() and (len(stripped) == 1 or not stripped.startswith("0")):
        return int(value)
    return value


def _schdoc_text_json_object(
    record: dict[str, object], object_index: int
) -> dict[str, object] | None:
    record_num = record.get("RECORD")
    if record_num is None:
        if "HEADER" not in record:
            return None
        return {
            "ObjectType": SchJsonObjectType.FILE_HEADER.value,
            "ObjectIndex": object_index,
            **record,
        }
    object_type = sch_json_object_type_from_record(record)
    record_type_int = _optional_int(record_num)
    if object_type is None and record_type_int is None:
        return None
    type_name = (
        object_type.value if object_type is not None else f"Unknown_{record_type_int}"
    )
    result: dict[str, object] = {
        "ObjectType": type_name,
        "ObjectIndex": object_index,
    }
    result.update(
        (key, _schdoc_json_scalar(value))
        for key, value in record.items()
        if key != "RECORD"
    )
    return result


def _schdoc_json_object(obj: object, object_index: int) -> dict[str, object] | None:
    record = _schdoc_json_record(obj)
    if record is None:
        return None
    if record.get("__BINARY_RECORD__"):
        return _schdoc_binary_json_object(record, object_index)
    return _schdoc_text_json_object(record, object_index)


def _schdoc_json_fonts(
    fonts: Mapping[int, _FontSpec],
) -> list[dict[str, object]]:
    result: list[dict[str, object]] = []
    for font_id, info in sorted(fonts.items()):
        entry: dict[str, object] = {
            "FontID": font_id,
            "FontName": info.get("name", "Unknown"),
            "FontSize": info.get("size", 10),
        }
        if info.get("bold"):
            entry["Bold"] = True
        if info.get("italic"):
            entry["Italic"] = True
        result.append(entry)
    return result


_T = TypeVar("_T")
_NO_PHYSICAL_TEXTS: Mapping[str, tuple[str, ...]] = MappingProxyType({})


def _first_keyed(mapping: Mapping[str, _T], keys: Iterable[str]) -> _T | None:
    """Return the value of the first key present in ``mapping``."""
    return next((mapping[key] for key in keys if key in mapping), None)


# Clean SchDoc API - wrapper classes and helper functions


_ASCII_SCHDOC_HEADER = b"|HEADER=Protel for Windows - Schematic Capture Ascii File"
_PROTEL_BINARY_SCHDOC_HEADER = (
    b"Protel for Windows - Schematic Capture Binary File Version "
)


def _refuse_ascii_schdoc(filepath: Path) -> None:
    """
    Altium can also save a schematic as ASCII text. Altium Monkey does not
    read ASCII SchDoc files; they are refused clearly.
    """
    with filepath.open("rb") as handle:
        prefix = handle.read(256)
    _refuse_protel_binary_schdoc(prefix, filepath.name)
    if not prefix.startswith(_ASCII_SCHDOC_HEADER):
        return
    header = prefix[len(b"|HEADER=") :].split(b"|")[0].splitlines()[0]
    raise ValueError(
        f"ASCII SchDoc is not supported: {header.decode('latin-1')} ({filepath.name})"
    )


def _refuse_protel_binary_schdoc(prefix: bytes, name: str) -> None:
    """
    Protel for Windows 1.x and 2.x wrote a schematic as one binary stream that
    starts with its header as a length-prefixed string, not as a compound
    file. Altium Monkey does not read Protel binary schematics; they are
    refused clearly.
    """
    if not prefix[1:].startswith(_PROTEL_BINARY_SCHDOC_HEADER):
        return
    header = prefix[1 : 1 + prefix[0]].decode("latin-1")
    raise ValueError(
        "Protel for Windows binary schematic (1.x/2.x) is not supported: "
        f"{header} ({name})"
    )


@public_api
class AltiumSchDoc(JsonApplyMixin):
    """
    Represents a complete .SchDoc schematic file.

    Attributes:
        filepath: Path to SchDoc file
        sheet: SHEET record (root container with font table)
        components: List of placed component instances (AltiumSchComponent with children)
        wires: List of wire connections
        buses: List of bus connections
        net_labels: List of net labels
        power_ports: List of power/ground symbols
        junctions: List of wire junctions
        ports: List of hierarchical ports
        sheet_symbols: List of hierarchical sheet boxes
        graphics: List of sheet-level graphical objects
        labels: List of sheet-level text labels
        embedded_images: Dict of embedded images
        all_objects: List of all parsed objects (preserves file order)
    """

    def __init__(
        self,
        filepath: Path | str | None = None,
        *,
        create_sheet: bool = True,
        debug: bool = False,
    ) -> None:
        """
        Create an AltiumSchDoc.

                Args:
                    filepath: Path to .SchDoc binary file to parse.
                              If None, creates an empty schematic for authoring.
                    create_sheet: If True and no filepath, auto-create default Sheet.
                    debug: Enable debug output.
        """
        self.filepath: Path | None = None
        self._json_filename = "unknown.SchDoc"
        self._json_embedded_image_count = 0
        self.sheet: AltiumSchSheet | None = None

        # Single authoritative object collection. Typed access is exposed via properties below.
        self._objects = ObjectCollection()

        # Embedded data
        self.embedded_images: dict[str, bytes] = {}
        self._raw_storage_entries: dict[str, tuple[bytes, bytes]] = {}
        self._source_streams: dict[str, bytes] = {}
        self._source_storages: tuple[str, ...] = ()
        self._fileheader_header: dict[str, object] | None = None
        self._additional_header: dict[str, object] | None = None
        self._object_definitions_header: dict[str, object] | None = None
        self._fileheader_objects: list[object] = []
        self._additional_objects: list[object] = []
        self._fileheader_raw_records: list[dict[str, object]] = []
        self._additional_raw_records: list[dict[str, object]] = []
        self._object_definition_objects: list[object] = []
        # Stored records and detached objects kept only for writing streams
        # back (see `_detach_objects_outside_document`).
        self._unloaded_objects: list[object] = []
        self._read_diagnostics: list[SchReadDiagnostic] = []
        self._normalized_owner_refs: dict[int, tuple[str, int] | None] = {}
        self._bounds_import_accessibility: dict[
            SchPrimitive, _BoundsImportedAccessibility
        ] = {}
        self._json_limits = _SchJsonLimits()
        self._schlib_cache: dict[Path, Any] = {}
        self._connection_points_cache: dict[
            tuple[
                bool,
                tuple[tuple[tuple[int, int], ...], ...],
                tuple[tuple[int, int], ...],
                tuple[tuple[int, int], ...],
            ],
            frozenset[tuple[int, int]],
        ] = {}
        self._geometry_source_positions: dict[int, int] = {}
        self._geometry_render_group_ids: dict[int, str] = {}
        self._geometry_parent_by_source_id: dict[int, object | None] | None = None
        self._geometry_refresh_compile_mask_state = True

        # Object definitions for custom power port graphics
        self.object_definitions: dict[str, list[dict]] = {}
        self._object_definition_records: list[
            tuple[AltiumSchObjectDefinition, list[dict[str, Any]]]
        ] = []

        # File-level metadata (preserved for round-trip)
        self._file_unique_id: str | None = None  # UniqueID from FileHeader
        self._file_weight: int | None = (
            None  # Original Weight from FileHeader (for round-trip)
        )
        self._preserve_loaded_index_in_sheet: bool = False
        self._index_sync_dirty: bool = filepath is None
        self._dirty_index_owner_ids: set[int] = set()
        self._stream_weight_dirty: set[str] = set()

        if filepath is not None:
            # Parse binary file - delegate to from_file logic
            self._load_from_file(Path(filepath), debug=debug)
            self._preserve_loaded_index_in_sheet = True
        elif create_sheet:
            # Empty authoring mode with default sheet
            self._create_default_sheet()

    # -- Read-only live views over authoritative membership --
    @property
    def objects(self) -> ObjectCollectionView:
        return ObjectCollectionView(self._objects, lambda _obj: True)

    @property
    def all_objects(self) -> ObjectCollectionView:
        return ObjectCollectionView(self._objects, lambda _obj: True)

    # -- Typed convenience properties --

    def _object_view(self, predicate: Callable[[object], bool]) -> ObjectCollectionView:
        """
        Return a live read-only query view over the authoritative object store.
        """
        return ObjectCollectionView(self._objects, predicate)

    @property
    def components(self) -> ObjectCollection:
        return self._object_view(lambda o: isinstance(o, AltiumSchComponent))

    @property
    def wires(self) -> ObjectCollection:
        return self._object_view(lambda o: type(o) is AltiumSchWire)

    @property
    def buses(self) -> ObjectCollection:
        return self._object_view(lambda o: type(o) is AltiumSchBus)

    @property
    def bus_entries(self) -> ObjectCollection:
        return self._object_view(lambda o: type(o) is AltiumSchBusEntry)

    @property
    def arcs(self) -> ObjectCollection:
        return self._object_view(lambda o: type(o) is AltiumSchArc)

    @property
    def lines(self) -> ObjectCollection:
        return self._object_view(lambda o: type(o) is AltiumSchLine)

    @property
    def rectangles(self) -> ObjectCollection:
        return self._object_view(lambda o: type(o) is AltiumSchRectangle)

    @property
    def compile_masks(self) -> ObjectCollection:
        return self._object_view(lambda o: type(o) is AltiumSchCompileMask)

    @property
    def rounded_rectangles(self) -> ObjectCollection:
        return self._object_view(lambda o: type(o) is AltiumSchRoundedRectangle)

    @property
    def polygons(self) -> ObjectCollection:
        return self._object_view(lambda o: type(o) is AltiumSchPolygon)

    @property
    def blankets(self) -> ObjectCollection:
        return self._object_view(lambda o: type(o) is AltiumSchBlanket)

    @property
    def beziers(self) -> ObjectCollection:
        return self._object_view(lambda o: type(o) is AltiumSchBezier)

    @property
    def polylines(self) -> ObjectCollection:
        return self._object_view(lambda o: type(o) is AltiumSchPolyline)

    @property
    def ellipses(self) -> ObjectCollection:
        return self._object_view(lambda o: type(o) is AltiumSchEllipse)

    @property
    def elliptical_arcs(self) -> ObjectCollection:
        return self._object_view(lambda o: type(o) is AltiumSchEllipticalArc)

    @property
    def net_labels(self) -> ObjectCollection:
        return self._object_view(lambda o: isinstance(o, AltiumSchNetLabel))

    @property
    def power_ports(self) -> ObjectCollection:
        return self._object_view(lambda o: type(o) is AltiumSchPowerPort)

    @property
    def cross_sheet_connectors(self) -> ObjectCollection:
        return self._object_view(lambda o: isinstance(o, AltiumSchCrossSheetConnector))

    @property
    def junctions(self) -> ObjectCollection:
        return self._object_view(lambda o: isinstance(o, AltiumSchJunction))

    @property
    def ports(self) -> ObjectCollection:
        return self._object_view(lambda o: isinstance(o, AltiumSchPort))

    @property
    def sheet_symbols(self) -> ObjectCollection:
        return self._object_view(lambda o: isinstance(o, AltiumSchSheetSymbol))

    @property
    def sheet_entries(self) -> ObjectCollection:
        return self._object_view(lambda o: isinstance(o, AltiumSchSheetEntry))

    @property
    def sheet_names(self) -> ObjectCollection:
        return self._object_view(lambda o: isinstance(o, AltiumSchSheetName))

    @property
    def file_names(self) -> ObjectCollection:
        return self._object_view(lambda o: isinstance(o, AltiumSchFileName))

    @property
    def labels(self) -> ObjectCollection:
        return self._object_view(lambda o: type(o) is AltiumSchLabel)

    @property
    def text_strings(self) -> ObjectCollection:
        return self._object_view(lambda o: type(o) is AltiumSchLabel)

    @property
    def text_frames(self) -> ObjectCollection:
        return self._object_view(lambda o: type(o) is AltiumSchTextFrame)

    @property
    def notes(self) -> ObjectCollection:
        return self._object_view(lambda o: isinstance(o, AltiumSchNote))

    @property
    def no_ercs(self) -> ObjectCollection:
        return self._object_view(lambda o: type(o) is AltiumSchNoErc)

    @property
    def parameter_sets(self) -> ObjectCollection:
        return self._object_view(lambda o: type(o) is AltiumSchParameterSet)

    @property
    def differential_pair_directives(self) -> ObjectCollection:
        return self._object_view(
            lambda o: isinstance(o, AltiumSchParameterSet) and o.is_differential_pair()
        )

    @property
    def parameters(self) -> ObjectCollection:
        return self._object_view(lambda o: isinstance(o, AltiumSchParameter))

    @property
    def designators(self) -> ObjectCollection:
        return self._object_view(lambda o: isinstance(o, AltiumSchDesignator))

    @property
    def images(self) -> ObjectCollection:
        return self._object_view(lambda o: isinstance(o, AltiumSchImage))

    @staticmethod
    def _sanitize_embedded_asset_name(name: str, fallback: str) -> str:
        """
        Sanitize embedded asset names for stable filesystem extraction.
        """
        text = str(name or "").strip()
        if not text:
            text = fallback
        text = text.replace("\x00", "").strip()
        text = re.sub(r'[<>:"/\\|?*]+', "_", text)
        text = re.sub(r"\s+", "_", text).strip("._ ")
        return text or fallback

    @staticmethod
    def _embedded_image_extension_from_format(
        image_format: SchEmbeddedImageFormat | None,
    ) -> str | None:
        if image_format == SchEmbeddedImageFormat.PNG:
            return ".png"
        if image_format == SchEmbeddedImageFormat.BMP:
            return ".bmp"
        if image_format == SchEmbeddedImageFormat.JPEG:
            return ".jpg"
        if image_format == SchEmbeddedImageFormat.GIF:
            return ".gif"
        if image_format == SchEmbeddedImageFormat.WEBP:
            return ".webp"
        if image_format == SchEmbeddedImageFormat.SVG:
            return ".svg"
        return None

    @staticmethod
    def _embedded_image_payload_for_output(data: bytes) -> tuple[bytes, str | None]:
        """
        Return export-ready embedded-image bytes and the matching extension.

        Altium may store a placed IMAGE as a BMP preview followed by a native
        payload such as `TdxPNGImage`. This internal helper returns the native
        payload when one is present, otherwise it returns the raw storage bytes.

        Public callers should normally use `extract_embedded_images(...)`
        instead of writing `AltiumSchImage.image_data` directly.
        """
        payload = decode_sch_embedded_image_payload(data)
        extension = AltiumSchDoc._embedded_image_extension_from_format(
            payload.preferred_format
        )
        return payload.preferred_data, extension

    @staticmethod
    def _embedded_image_extension_from_data(data: bytes) -> str | None:
        """
        Return the extension for an export-ready embedded-image payload.

        This is a private compatibility helper for package internals. It follows
        the same wrapper-unwrapping rules as `_embedded_image_payload_for_output`.
        """
        _, extension = AltiumSchDoc._embedded_image_payload_for_output(data)
        return extension

    @staticmethod
    def _embedded_image_output_name(image: AltiumSchImage, index: int) -> str:
        fallback = f"image_{index:03d}"
        original_name = PureWindowsPath(str(image.filename or "")).name
        stem = Path(original_name).stem if original_name else fallback
        stem = AltiumSchDoc._sanitize_embedded_asset_name(stem, fallback)

        data = image.image_data or b""
        _, extension = AltiumSchDoc._embedded_image_payload_for_output(data)
        if extension is None and original_name:
            original_extension = Path(original_name).suffix.lower()
            if original_extension in {
                ".bmp",
                ".gif",
                ".jpg",
                ".jpeg",
                ".png",
                ".svg",
                ".webp",
            }:
                extension = (
                    ".jpg" if original_extension == ".jpeg" else original_extension
                )
        extension = extension or ".bin"
        return f"{index:03d}__{stem}{extension}"

    def extract_embedded_images(
        self,
        output_dir: Path | str,
        *,
        verbose: bool = False,
    ) -> list[Path]:
        """
        Extract embedded schematic IMAGE payloads to `output_dir`.

        Files are written as `<index:03d>__<source stem>.<detected ext>`.
        Altium wrapper payloads are unwrapped first, so a BMP preview followed
        by `TdxPNGImage` extracts as the native PNG bytes. Plain BMP payloads
        remain BMP.

        Linked image records without embedded payload bytes are skipped.

        This is the public API to use when exporting image files. Direct access
        to `AltiumSchImage.image_data` is intended for preservation and
        round-trip work because it may contain Altium wrapper bytes rather than
        a standalone image file.
        """
        output_path = Path(output_dir)
        output_path.mkdir(parents=True, exist_ok=True)

        written: list[Path] = []
        for index, image in enumerate(self.images, start=1):
            if not image.image_data:
                if verbose:
                    log.info(
                        "Skipping image without embedded payload: %s",
                        image.filename or f"image_{index:03d}",
                    )
                continue
            filename = self._embedded_image_output_name(image, index)
            image_path = output_path / filename
            output_data, _ = self._embedded_image_payload_for_output(image.image_data)
            image_path.write_bytes(output_data)
            written.append(image_path)
            if verbose:
                log.info("Extracted embedded image: %s", image_path.name)

        return written

    @property
    def harness_connectors(self) -> ObjectCollection:
        return self._object_view(lambda o: isinstance(o, AltiumSchHarnessConnector))

    @property
    def harness_entries(self) -> ObjectCollection:
        return self._object_view(lambda o: isinstance(o, AltiumSchHarnessEntry))

    @property
    def harness_types(self) -> ObjectCollection:
        return self._object_view(lambda o: isinstance(o, AltiumSchHarnessType))

    @property
    def signal_harnesses(self) -> ObjectCollection:
        return self._object_view(lambda o: isinstance(o, AltiumSchSignalHarness))

    @property
    def graphics(self) -> ObjectCollection:
        """
        All graphical primitives (lines, rectangles, arcs, etc.).
        """
        return self._object_view(
            lambda o: isinstance(
                o,
                (
                    AltiumSchLine,
                    AltiumSchRectangle,
                    AltiumSchRoundedRectangle,
                    AltiumSchEllipse,
                    AltiumSchArc,
                    AltiumSchPolyline,
                    AltiumSchPolygon,
                    AltiumSchBezier,
                ),
            ),
        )

    def _create_default_sheet(self) -> None:
        """
        Create a default Sheet with reasonable defaults.

        Matches Altium File->New pattern:
        - A size sheet (9.5" x 7.5")
        - No title block
        - Reference zones on
        - Standard grids (10 mil snap/visible)
        - Font 1: Times New Roman 10pt
        """
        import random
        import string

        # Create sheet with defaults (AltiumSchSheet has good defaults)
        sheet = AltiumSchSheet()
        sheet.sheet_style = 5  # A size (9.5" x 7.5")
        sheet.title_block_on = False
        sheet.reference_zones_on = True
        sheet.owner_index = 0  # Sheet is root (owned by file header)
        sheet.index_in_sheet = -1

        self.sheet = sheet
        self._objects.append(sheet)

        # Add default system PARAMETER records (required by Altium)
        self._add_default_parameters()

        # Generate unique ID for file header
        self._file_unique_id = "".join(
            random.choices(string.ascii_uppercase + string.digits, k=8)
        )

    def _binding_context(self) -> SchematicBindingContext:
        """
        Get the narrow schematic binding context for this document.
        """
        context = getattr(self, "_schematic_binding_context", None)
        if context is None:
            context = SchematicBindingContext(self, kind="schdoc")
            self._schematic_binding_context = context
        return context

    def _bind_schematic_object(self, obj: Any) -> None:
        """
        Bind an object to this document's schematic context.
        """
        bind_hook = getattr(obj, "_bind_to_schematic_context", None)
        if callable(bind_hook):
            bind_hook(self._binding_context())

    def _bind_all_objects_to_context(self) -> None:
        """
        Bind every document object to this document context.
        """
        for obj in self.all_objects:
            self._bind_schematic_object(obj)

    def _lock_loaded_object_identities(self) -> None:
        """Apply the managed identity lock after document reconstruction."""
        for obj in self.all_objects:
            self._set_managed_unique_id_lock(obj, True)

    def _sync_embedded_images_from_objects(self) -> None:
        """
        Rebuild the embedded-image storage map from current IMAGE objects.

        Public mutation creates and edits real ``AltiumSchImage`` objects.
        Before save, synchronize the storage-stream payloads from those objects
        so ``add_object(make_sch_embedded_image(...))`` is the canonical public
        write path.
        """
        entries = (
            SchEmbeddedImageEntry(
                filename=image.filename,
                orientation=int(image.orientation),
                data=image.image_data,
            )
            for image in self.images
            if isinstance(image, AltiumSchImage)
            and image.embed_image
            and image.filename
            and image.image_data
        )
        synced_images = build_embedded_image_storage(entries)
        self.embedded_images = synced_images
        self._raw_storage_entries = {
            filename: entry
            for filename, entry in self._raw_storage_entries.items()
            if filename in synced_images
        }

    def _add_default_parameters(self) -> None:
        """
        Add default system PARAMETER records.

        Altium SchDoc files require system parameters like CurrentTime, Author, etc.
        Without these, Altium may freeze or fail to load the file.
        """
        from .altium_record_sch__parameter import AltiumSchParameter

        # System parameters required by Altium SchDoc format
        # These are the parameters found in a standard Altium-created SchDoc file
        default_params = [
            "CurrentTime",
            "CurrentDate",
            "Time",
            "Date",
            "DocumentFullPathAndName",
            "DocumentName",
            "ModifiedDate",
            "ApprovedBy",
            "CheckedBy",
            "Author",
            "CompanyName",
            "DrawnBy",
            "Engineer",
            "Organization",
            "Address1",
            "Address2",
            "Address3",
            "Address4",
            "Title",
            "DocumentNumber",
            "Revision",
            "SheetNumber",
            "SheetTotal",
            "Rule",
            "ImagePath",
            "ProjectName",
            "Application_BuildNumber",
        ]

        for i, name in enumerate(default_params):
            param = AltiumSchParameter()
            param.name = name
            param.text = ""  # Empty value by default
            param.owner_index = 0  # All owned by sheet (at position 0)
            _as_dynamic(param)._use_pascal_case = True  # SchDoc uses PascalCase

            # IndexInSheet: first param omits the persisted field, rest are sequential.
            if i == 0:
                param.index_in_sheet = -2
            else:
                param.index_in_sheet = i

            self._objects.append(param)

    @classmethod
    def _from_schdoc(cls, filepath: Path, debug: bool = False) -> AltiumSchDoc:
        """
        Parse a SchDoc file (convenience method for round-trip testing).

        This is the primary API method for loading SchDoc files.
        Use this method for all file loading operations.

        Args:
            filepath: Path to .SchDoc file
            debug: Enable debug output

        Returns:
            AltiumSchDoc instance with parsed data
        """
        return cls(filepath, debug=debug)

    def _load_from_file(self, filepath: Path, debug: bool = False) -> None:
        """
        Parse a SchDoc file into this instance.
        """
        if not filepath.exists():
            raise FileNotFoundError(f"SchDoc file not found: {filepath}")

        log.debug("Parsing SchDoc file: %s", filepath.name)
        self.filepath = filepath
        _refuse_ascii_schdoc(filepath)
        with AltiumOleFile(filepath) as ole:
            self._source_streams, self._source_storages = _snapshot_container(ole)
        _validate_root_entry_names(self._source_streams, self._source_storages)

        # FileHeader is required; opening a SchDoc without it fails.
        fileheader_data = _root_stream(self._source_streams, "FileHeader")
        if fileheader_data is None:
            raise SchDocContainerError(
                "missing", "SchDoc is missing FileHeader", stream="FileHeader"
            )
        fileheader = _parse_warehouse(fileheader_data, "FileHeader")
        _require_schdoc_file_kind(fileheader.header)

        additional_data = _root_stream(self._source_streams, "Additional")
        additional = (
            None
            if additional_data is None
            else _parse_warehouse(additional_data, "Additional")
        )

        storage_error: SchDocContainerError | None = None
        try:
            storage_entries = _parse_storage(
                _root_stream(self._source_streams, "Storage")
            )
        except SchDocContainerError as exc:
            # The stream stays as stored; the document loads without images.
            storage_entries, storage_error = (), exc

        definitions_data = _root_stream(self._source_streams, "ObjectDefinitions")
        definitions = (
            None
            if definitions_data is None
            else _parse_warehouse(definitions_data, "ObjectDefinitions")
        )

        self._fileheader_header = fileheader.header
        self._file_weight = fileheader.stored_weight
        unique_id = _header_value(fileheader.header, "UniqueID")
        self._file_unique_id = str(unique_id) if unique_id else None
        self._unloaded_objects = []
        self._read_diagnostics = []
        if storage_error is not None:
            self._read_diagnostics.append(
                SchReadDiagnostic(
                    "error",
                    "storage_unreadable",
                    "Storage",
                    0,
                    describe_error(storage_error),
                )
            )
        self._fileheader_objects, self._fileheader_raw_records = (
            self._load_warehouse_objects(fileheader, "FileHeader")
        )
        if additional is not None:
            self._additional_header = additional.header
            self._additional_objects, self._additional_raw_records = (
                self._load_warehouse_objects(additional, "Additional")
            )

        self._hydrate_harness_connection_point_connectors()

        self.embedded_images = {entry.name: entry.data for entry in storage_entries}
        self._raw_storage_entries = {
            entry.name: (entry.binary_header, entry.compressed_data)
            for entry in storage_entries
        }

        if definitions is not None:
            self._object_definitions_header = definitions.header
            self._parse_object_definition_records(definitions, debug=debug)

        self._validate_and_assign_owner_refs()
        self._detach_objects_outside_document()
        self._capture_base_bounds_accessibility()
        self._hydrate_pin_state_parameters()

        # Build component hierarchy (assign children to components based on OwnerIndex)
        self._build_component_hierarchy(debug)

        # Build ParameterSet hierarchy (assign child parameters based on OwnerIndex)
        self._build_parameterset_hierarchy(debug)

        # Build Implementation hierarchy (ImplementationList -> Implementation)
        self._build_implementation_hierarchy(debug)

        # Build harness and sheet symbol hierarchy
        self._build_harness_and_sheet_hierarchy(debug)

        # Link images with embedded data
        self._link_embedded_images(debug)

        # Set parent references for any remaining objects not covered above.
        self._set_all_parent_references(debug)
        self._hydrate_harness_physical_models()
        self._refresh_harness_bundle_field_identities()
        self._lock_loaded_object_identities()
        self._bind_all_objects_to_context()

        log.debug(
            f"  Parsed successfully: {len(self.all_objects)} total objects, "
            f"{len(self.components)} components"
        )

    def _load_warehouse_objects(
        self, warehouse: _SchDocWarehouse, stream: str
    ) -> tuple[list[object], list[dict[str, object]]]:
        """
        Load one warehouse's records in stream order, as
        Altium's base warehouse reader (FileHeader) and
        Altium's additional warehouse reader (Additional) do, and return the physical
        object vector with each record as stored. Records Altium makes no
        object from are `_SchDocUnloadedRecord` entries.
        """
        objects: list[object] = [
            self._load_warehouse_record(record, stream, index)
            for index, record in enumerate(warehouse.records)
        ]
        objects.extend(
            _SchDocUnloadedRecord(record, stream, "unread")
            for record in warehouse.unread
        )
        for index, obj in enumerate(objects):
            _as_dynamic(obj)._stream_record_index = index
            if isinstance(obj, _SchDocUnloadedRecord):
                self._unloaded_objects.append(obj)
        records = [dict(record) for record in (*warehouse.records, *warehouse.unread)]
        return objects, records

    def _load_warehouse_record(
        self, record: dict[str, object], stream: str, index: int
    ) -> object:
        try:
            code = _record_code(record, stream)
        except SchDocContainerError as exc:
            # Altium's the byte read refuses a RECORD outside a byte; Monkey keeps
            # the record as stored in a null slot and reads on.
            self._read_diagnostics.append(
                SchReadDiagnostic(
                    "error", "record_unreadable", stream, index, describe_error(exc)
                )
            )
            return _SchDocUnloadedRecord(record, stream, "null")
        # The FileHeader and Additional loops skip ignoredObjects without a
        # slot; Additional adds the document itself for the document record.
        if code in SCHDOC_IGNORED_RECORD_CODES:
            return _SchDocUnloadedRecord(record, stream, "none")
        if code == SchRecordType.SHEET and stream == "Additional":
            return _SchDocUnloadedRecord(record, stream, "document")
        try:
            obj = self._parse_record(record, code, stream, index)
        except Exception as exc:  # noqa: BLE001 - one record never stops a read
            return self._unreadable_record(record, code, stream, index, exc)
        if obj is None:
            if code in ALTIUM_OBJECT_CODES:
                # Altium creates an object for this code
                # (Altium's object by binary code internal creation); Monkey has
                # no model for it, so it is kept as stored with its children.
                self._read_diagnostics.append(
                    SchReadDiagnostic(
                        "warning",
                        "record_kind_not_modelled",
                        stream,
                        index,
                        f"RECORD {code} is kept as stored and not drawn",
                    )
                )
                return _SchDocUnloadedRecord(record, stream, "opaque")
            return _SchDocUnloadedRecord(record, stream, "null")
        # Altium's data object import reads IgnoreOnLoad, and the warehouse
        # adds a null slot for such an object (Altium's ignore-on-load flag).
        # A document record has already imported its values into the document.
        if _read_param_boolean(record, "IgnoreOnLoad"):
            if obj is not self.sheet:
                self._objects.remove(obj)
            return _SchDocUnloadedRecord(record, stream, "null")
        return obj

    def _unreadable_record(
        self,
        record: dict[str, object],
        code: int,
        stream: str,
        index: int,
        error: Exception,
    ) -> _SchDocUnloadedRecord:
        """Keep a record whose fields cannot be read as stored; it costs only itself."""
        self._read_diagnostics.append(
            SchReadDiagnostic(
                "error",
                "record_unreadable",
                stream,
                index,
                f"RECORD {code}: {describe_error(error)}",
            )
        )
        slot: _WarehouseSlot = "document" if code == SchRecordType.SHEET else "opaque"
        return _SchDocUnloadedRecord(record, stream, slot)

    @property
    def read_diagnostics(self) -> tuple[SchReadDiagnostic, ...]:
        """Problems met while reading the file, in the order they were met.

        A record that could not be read is kept as stored (an unchanged save
        writes it back) and costs only itself; a record kind Monkey has no
        model for is kept the same way, with a warning.
        """
        return tuple(self._read_diagnostics)

    def _hydrate_harness_connection_point_connectors(self) -> None:
        stream = _root_stream(
            self._source_streams,
            "HarnessConnectionPointConnector",
        )
        if stream is None:
            return
        known: dict[str, AltiumSchHarnessLayoutConnectionPoint] = {}

        def known_points() -> Collection[str]:
            known.update(self._harness_connection_points_by_uid())
            return known

        try:
            rows = decode_harness_connection_point_stream(stream, known_points)
        except HarnessConnectionPointDataError as exc:
            # The stream stays as stored (a save writes it back); only its
            # connector-pin links are left out.
            self._read_diagnostics.append(
                SchReadDiagnostic(
                    "error",
                    "stream_unreadable",
                    "HarnessConnectionPointConnector",
                    0,
                    describe_error(exc),
                )
            )
            return
        self._apply_harness_connection_point_rows(known, rows)

    def _harness_connection_points_by_uid(
        self,
    ) -> dict[str, AltiumSchHarnessLayoutConnectionPoint]:
        # Altium's harness layout connection point reader
        # ConnectorsData looks points up among the FileHeader objects.
        by_uid: dict[str, AltiumSchHarnessLayoutConnectionPoint] = {}
        for obj in self._fileheader_objects:
            if type(obj) is not AltiumSchHarnessLayoutConnectionPoint:
                continue
            unique_id = str(obj.unique_id or "")
            if unique_id in by_uid:
                # The first point keeps the UniqueID; no Altium refusal is known.
                self._read_diagnostics.append(
                    SchReadDiagnostic(
                        "warning",
                        "duplicate_connection_point_unique_id",
                        "HarnessConnectionPointConnector",
                        0,
                        f"UniqueID {unique_id!r}",
                    )
                )
                continue
            by_uid[unique_id] = obj
        return by_uid

    @staticmethod
    def _apply_harness_connection_point_rows(
        by_uid: Mapping[str, AltiumSchHarnessLayoutConnectionPoint],
        rows: Iterable[HarnessConnectionPointData],
    ) -> None:
        for row in rows:
            connection_point = by_uid.get(row.connection_point_id)
            if connection_point is None:
                continue
            for connector_row in row.connectors:
                connector = connection_point.add_connector(connector_row.connector_id)
                for pin_id in connector_row.pin_ids:
                    connector.add_pin(pin_id)

    def _parse_object_definitions(self, ole: Any, debug: bool = False) -> None:
        """
        Parse ObjectDefinitions stream for custom power port/connector graphics.

                The ObjectDefinitions stream contains object-definition headers
                followed by child primitive records (Lines, Polygons, etc.) in
                local coordinates. These define custom graphics for power ports
                that have an ObjectDefinitionId GUID.

                Structure:
                    [0] Header record
                    [1] ObjectDefinition {ObjectDefinitionId=GUID}
                    [2..N] Child primitives (Line, Polygon, etc.)
                    [N+1] Next definition header (if multiple)
        """
        records = get_records_in_section(ole, "ObjectDefinitions")
        if not records:
            return

        self.object_definitions = {}
        self._object_definition_records = []
        current_definition: AltiumSchObjectDefinition | None = None
        current_children: list[dict[str, Any]] = []

        for rec in records[1:]:  # Skip header
            record_type = rec.get("RECORD", "")
            if str(record_type) == "129":
                self._remember_object_definition(current_definition, current_children)
                current_definition = AltiumSchObjectDefinition()
                current_definition.parse_from_record(rec)
                current_children = []
                if debug:
                    log.debug(
                        "    ObjectDefinition: %s (%s)",
                        current_definition.lib_reference,
                        current_definition.definition_id,
                    )
            else:
                current_children.append(rec)

        self._remember_object_definition(current_definition, current_children)

        if self.object_definitions:
            log.debug(f"    Found {len(self.object_definitions)} object definitions")

    def _parse_object_definition_records(
        self,
        warehouse: _SchDocWarehouse,
        *,
        debug: bool = False,
    ) -> None:
        """
        Load ObjectDefinitions as Altium's custom warehouse import
        does: every Weight record whose code has an object is imported and
        attached through Altium's owner update to an earlier container of
        the warehouse (an OwnerIndex naming no earlier container leaves it
        unowned), and a code with no object is a null slot. Each definition's
        children are the records its definition owns directly or through
        other children (Altium's post-import definition update).
        """
        self.object_definitions = {}
        self._object_definition_records = []
        self._object_definition_objects = []
        slots: list[object | None] = []
        positions: dict[int, int] = {}
        definition_of: dict[int, AltiumSchObjectDefinition] = {}
        children: dict[int, list[dict[str, object]]] = {}
        for index, record in enumerate(warehouse.records):
            obj = self._parse_definition_object(record, index)
            slots.append(obj)
            if obj is None:
                continue
            positions[id(obj)] = len(self._object_definition_objects)
            self._object_definition_objects.append(obj)
            owner = _record_owner_index(record)
            parent = slots[owner] if 0 <= owner < index else None
            if parent is not None and not self._is_valid_owner_target(parent):
                parent = None
            self._normalized_owner_refs[id(obj)] = (
                None if parent is None else ("ObjectDefinitions", positions[id(parent)])
            )
            if parent is not None and hasattr(obj, "parent"):
                _as_dynamic(obj).parent = parent
            if isinstance(obj, AltiumSchObjectDefinition):
                definition_of[id(obj)] = obj
                children[id(obj)] = []
                continue
            definition = definition_of.get(id(parent)) if parent is not None else None
            if definition is not None:
                definition_of[id(obj)] = definition
                children[id(definition)].append(dict(record))
        for obj in self._object_definition_objects:
            if isinstance(obj, AltiumSchObjectDefinition):
                self._remember_object_definition(obj, children[id(obj)])
        if debug and self.object_definitions:
            log.debug("    Found %d object definitions", len(self.object_definitions))

    def _parse_definition_object(
        self, record: dict[str, object], index: int
    ) -> object | None:
        """An ObjectDefinitions record's object, or None for a null slot."""
        code = _record_code(record, "ObjectDefinitions")
        obj = create_record_from_record(record) if code in ALTIUM_OBJECT_CODES else None
        if obj is None:
            return None
        self._parse_record_object(obj, record, "ObjectDefinitions", index)
        _as_dynamic(obj)._source_stream = "ObjectDefinitions"
        _as_dynamic(obj)._stream_record_index = index
        _as_dynamic(obj)._record_index = index
        return obj

    def _capture_base_bounds_accessibility(self) -> None:
        """Capture the validated Base phase before combined hierarchy binding."""
        self._bounds_import_accessibility = {}
        if self.sheet is None or self.sheet.is_boc:
            return
        sources = self._fileheader_objects
        calls = [
            index
            for index, source in enumerate(sources)
            if type(source) in (AltiumSchComponent, AltiumSchHarnessComponent)
        ]
        if not calls:
            return
        parents: dict[int, object | None] = {}
        for source in sources:
            reference = self._normalized_owner_refs[id(source)]
            if reference is None:
                parents[id(source)] = None
            else:
                stream, index = reference
                if stream != "FileHeader":
                    raise ValueError("Base bounds ownership crosses physical streams")
                parents[id(source)] = sources[index]
        tree = _build_bounds_source_tree(sources, parents, max_sources=len(sources))
        self._bounds_import_accessibility = _capture_bounds_import_accessibility(
            tree, calls, max_calls=len(calls)
        )

    def _validate_and_assign_owner_refs(self) -> None:
        """Resolve both physical owner domains and retain normalized references."""
        definition_ids = {id(obj) for obj in self._object_definition_objects}
        self._normalized_owner_refs = {
            object_id: reference
            for object_id, reference in self._normalized_owner_refs.items()
            if object_id in definition_ids
        }
        self._assign_owner_vector(
            self._fileheader_objects,
            self._fileheader_raw_records,
            stream="FileHeader",
            base_objects=None,
        )
        self._assign_owner_vector(
            self._additional_objects,
            self._additional_raw_records,
            stream="Additional",
            base_objects=self._fileheader_objects,
        )

    def _assign_owner_vector(
        self,
        objects: list[object],
        records: list[dict[str, object]],
        *,
        stream: str,
        base_objects: list[object] | None,
    ) -> None:
        """
        Attach each object as Altium's owner update does: OwnerIndex
        (the integer read) names a slot of the FileHeader warehouse, or of Additional
        when OwnerIndexAdditionalList is set, and the object joins that slot's
        container (Altium's owner lookup). An index outside the slots filled so far,
        a null slot, or an object that is not a container leaves the object
        unowned; a slot holding the document makes it a top-level object.
        """
        if len(objects) != len(records):
            raise SchDocContainerError(
                "malformed", f"{stream} object and frame counts differ", stream=stream
            )
        local = _OwnerDomain(stream, objects, [])
        base = (
            None
            if base_objects is None
            else _OwnerDomain(
                "FileHeader", base_objects, _warehouse_slots(base_objects)
            )
        )
        for index, (obj, record) in enumerate(zip(objects, records, strict=True)):
            _as_dynamic(obj)._stream_record_index = index
            if isinstance(obj, AltiumSchSheet) or (
                isinstance(obj, _SchDocUnloadedRecord) and obj.slot != "opaque"
            ):
                self._normalized_owner_refs[id(obj)] = None
            else:
                in_additional_list = (
                    stream == "Additional" and _record_uses_additional_owner(record)
                )
                domain = local if base is None or in_additional_list else base
                self._assign_object_owner(obj, _record_owner_index(record), domain)
            if _warehouse_slots((obj,)):
                local.slots.append(obj)

    def _assign_object_owner(
        self, obj: object, owner: int, domain: "_OwnerDomain"
    ) -> None:
        # Altium's base warehouse reader adds an object before Altium's owner update, so
        # a FileHeader object can name its own slot; a container cannot own itself, so
        # Monkey leaves such an object unowned (the slot is not filled yet).
        parent = domain.slots[owner] if 0 <= owner < len(domain.slots) else None
        if parent is None or not self._is_owner_slot(parent):
            self._normalized_owner_refs[id(obj)] = None
            return
        self._normalized_owner_refs[id(obj)] = (
            domain.stream,
            domain.position(parent),
        )
        if hasattr(obj, "parent") and not self._is_document_slot(parent):
            _as_dynamic(obj).parent = parent

    def _is_owner_slot(self, obj: object) -> bool:
        if isinstance(obj, _SchDocUnloadedRecord):
            # An object Monkey keeps only as stored may be a container in
            # Altium; its children stay with it.
            return obj.slot in ("document", "opaque")
        return self._is_document_slot(obj) or self._is_valid_owner_target(obj)

    @staticmethod
    def _is_document_slot(obj: object) -> bool:
        """
        A slot that holds the document: a FileHeader document record, which Altium's
        base warehouse reader imports into the document itself, or an Additional one,
        which Altium's additional warehouse reader adds as the document.
        """
        return isinstance(obj, AltiumSchSheet) or (
            isinstance(obj, _SchDocUnloadedRecord) and obj.slot == "document"
        )

    def _owner_object(self, reference: tuple[str, int]) -> object | None:
        stream, index = reference
        objects = (
            self._fileheader_objects
            if stream == "FileHeader"
            else self._additional_objects
        )
        return objects[index] if 0 <= index < len(objects) else None

    def _is_document_owner_ref(self, reference: tuple[str, int] | None) -> bool:
        return reference is not None and self._is_document_slot(
            self._owner_object(reference)
        )

    def _detach_objects_outside_document(self) -> None:
        """
        Keep in the document only what Altium's reader places in it.

        An object reaches the document through its owner chain
        (Altium's owner update); one with no owner, or owned by such an
        object, is in no container, so Altium neither shows nor saves it
        (Altium's additional warehouse reader even replaces an unowned Additional object
        with a null slot). Only the last document record's values remain in
        the document (each one is imported into the same document object), so
        earlier document records leave the object collection too. Detached
        objects stay in the physical vectors, so an unchanged stream is written
        back as stored. A FileHeader with no document record still loads into
        a document, whose properties are the empty record's.
        """
        attached: set[int] = {id(self.sheet)} if self.sheet is not None else set()
        for obj in (*self._fileheader_objects, *self._additional_objects):
            reference = self._normalized_owner_refs.get(id(obj))
            if reference is None or (
                isinstance(obj, _SchDocUnloadedRecord) and obj.slot != "opaque"
            ):
                continue
            owner = self._owner_object(reference)
            if self._is_document_slot(owner) or id(owner) in attached:
                attached.add(id(obj))
        detached = [obj for obj in self._objects if id(obj) not in attached]
        if detached:
            detached_ids = {id(obj) for obj in detached}
            retained = [obj for obj in self._objects if id(obj) not in detached_ids]
            self._objects.clear()
            self._objects.extend(retained)
            self._unloaded_objects.extend(detached)
        if self.sheet is None:
            sheet = AltiumSchSheet()
            sheet.parse_from_record({"RECORD": str(int(SchRecordType.SHEET))})
            _as_dynamic(sheet)._source_stream = "FileHeader"
            self.sheet = sheet
            self._font_manager = None
            self._objects.insert(0, sheet)

    @staticmethod
    def _is_valid_owner_target(obj: object) -> bool:
        record_type = getattr(obj, "record_type", None)
        return record_type in {
            SchRecordType.COMPONENT,
            SchRecordType.HARNESS_COMPONENT,
            SchRecordType.PIN,
            SchRecordType.SHEET_SYMBOL,
            SchRecordType.SHEET,
            SchRecordType.TEMPLATE,
            SchRecordType.PARAMETER_SET,
            SchRecordType.IMPLEMENTATION_LIST,
            SchRecordType.IMPLEMENTATION,
            SchRecordType.MAP_DEFINER_LIST,
            SchRecordType.IMPL_PARAMS,
            SchRecordType.PORT,
            SchRecordType.POWER_PORT,
            SchRecordType.SHEET_ENTRY,
            SchRecordType.HARNESS_CONNECTOR,
            SchRecordType.HARNESS_SPLICE,
            SchRecordType.HARNESS_LAYOUT_LABEL,
            SchRecordType.HARNESS_LAYOUT_CONNECTION_POINT,
            SchRecordType.HARNESS_BUNDLE,
            SchRecordType.HARNESS_LAYOUT_COVERING,
            SchRecordType.HARNESS_CAVITY_COMPONENT,
            SchRecordType.NOTE,
            # Altium's object definition is a data container.
            SchRecordType.OBJECT_DEFINITION,
        } or isinstance(obj, AltiumSchImageParameter)

    def _remember_object_definition(
        self,
        definition: AltiumSchObjectDefinition | None,
        children: list[dict[str, object]],
    ) -> None:
        if definition is None:
            return
        preserved_children = list(children)
        self._object_definition_records.append((definition, preserved_children))
        if definition.definition_id:
            self.object_definitions[definition.definition_id] = preserved_children

    def _parse_record(
        self, record: dict[str, object], code: int, stream: str, index: int
    ) -> object | None:
        """
        Import one FileHeader or Additional record, or return None when Altium's object
        by binary code creation has no object for its code (a null warehouse slot:
        Altium's base warehouse reader, Altium's additional warehouse reader). A
        document record imports into the document (Altium's imported-document lookup
        BinaryCode); the last one read holds the document's values.
        """
        if code != SchRecordType.SHEET and code not in ALTIUM_OBJECT_CODES:
            return None
        try:
            record_type = SchRecordType(code)
        except ValueError:
            return None
        obj: object | None
        if record_type == SchRecordType.SHEET:
            sheet = AltiumSchSheet()
            sheet.parse_from_record(record)
            _as_dynamic(sheet)._raw_record_index = index + 1
            self.sheet = sheet
            # The document's font table is the last document record's (Altium's file
            # format reader sets the serializer's font id translator on import).
            self._font_manager = None
            if sheet.fonts:
                self.font_manager.setup_in_translator(sheet.fonts)
            obj = sheet
        else:
            obj = create_record_from_record(record)
            if obj is None:
                return None
            self._parse_record_object(obj, record, stream, index)
            if record_type == SchRecordType.IMAGE:
                # The stored record classifies the image type.
                _as_dynamic(obj)._raw_record = record
        _as_dynamic(obj)._record_index = len(self._objects)
        _as_dynamic(obj)._source_stream = stream
        self._objects.append(obj)
        return obj

    def _parse_record_object(
        self, obj: object, record: dict[str, object], stream: str, index: int
    ) -> None:
        """
        Read an object's fields. The record readers read every field as Altium's file
        format reader does and raise only where Altium's reader throws (a byte field
        outside 0 to 255, Convert.ToByte), which refuses the file.
        """
        try:
            _as_dynamic(obj).parse_from_record(record, font_manager=self.font_manager)
        except SchDocContainerError:
            raise
        except ValueError as exc:
            raise SchDocContainerError(
                "malformed",
                f"{stream} record {index}: {exc}",
                stream=stream,
                record_index=index,
            ) from exc

    def _build_component_hierarchy(self, debug: bool = False) -> None:
        """
        Build component-child hierarchy using OwnerIndex.

        In SchDoc files, objects have an OwnerIndex field that points to
        their parent object's index. Components own their pins, graphics,
        labels, etc.

        This allows extracting complete symbols from schematics.
        """
        if debug:
            log.info("  Building component hierarchy...")

        for comp in self.components:
            comp.pins.clear()
            comp.parameters.clear()
            comp.graphics.clear()
            comp.children.clear()
        for obj in self.all_objects:
            if isinstance(obj, AltiumSchComponent):
                parent_comp = getattr(obj, "parent", None)
                if (
                    isinstance(obj, _AltiumSchHarnessCavityComponent)
                    and isinstance(parent_comp, AltiumSchComponent)
                    and obj not in parent_comp.children
                ):
                    parent_comp.children.append(obj)
                continue
            parent_comp = getattr(obj, "parent", None)
            if not isinstance(parent_comp, AltiumSchComponent):
                continue
            if _is_parent_bound_geometry_child(obj):
                continue
            if obj not in parent_comp.children:
                parent_comp.children.append(obj)
            if isinstance(obj, AltiumSchPin):
                parent_comp.pins.append(obj)
            elif isinstance(
                obj,
                (
                    AltiumSchParameter,
                    AltiumSchDesignator,
                    AltiumSchImplementationList,
                ),
            ):
                parent_comp.parameters.append(obj)
            elif isinstance(obj, COMPONENT_GRAPHIC_CHILD_TYPES):
                parent_comp.graphics.append(obj)

        if debug:
            for comp in self.components:
                log.info(
                    f"    {comp.lib_reference}: {len(comp.pins)} pins, "
                    f"{len(comp.parameters)} params"
                )

    def _hydrate_pin_state_parameters(self) -> None:
        _apply_pin_state_parameters(self.all_objects)

    def _build_parameterset_hierarchy(self, debug: bool = False) -> None:
        """
        Build ParameterSet-child hierarchy using OwnerIndex.

        ParameterSet records can have child Parameter records.
        These children are used for:
        - DifferentialPair detection: parameter with name="DifferentialPair", text="True"
        - Other directive-specific parameters

        Differential-pair detection depends on these child parameters being
        attached to the owning ParameterSet.
        """
        if debug:
            log.info("  Building ParameterSet hierarchy...")

        parameter_sets = list(self.parameter_sets)
        for parameter_set in parameter_sets:
            parameter_set.parameters.clear()

        if not parameter_sets:
            if debug:
                log.info("    No ParameterSets found")
            return

        # Iterate through all parameters and assign to ParameterSets
        assigned_count = 0
        for obj in self.all_objects:
            if not isinstance(obj, AltiumSchParameter):
                continue

            parent_ps = getattr(obj, "parent", None)
            if isinstance(parent_ps, AltiumSchParameterSet):
                parent_ps.parameters.append(obj)
                assigned_count += 1

        if debug:
            log.info(
                f"    Assigned {assigned_count} parameters to {len(parameter_sets)} ParameterSets"
            )
            for ps in parameter_sets:
                if ps.parameters:
                    param_names = [p.name for p in ps.parameters]
                    log.info(f"    ParameterSet '{ps.name}': {param_names}")

    def _build_implementation_hierarchy(self, debug: bool = False) -> None:
        """
        Build ImplementationList-child hierarchy using OwnerIndex.

        ImplementationList records own Implementation records.
        This is needed for SchComponentInfo.footprint to find the current footprint.

        This allows wrapper APIs to resolve the active footprint implementation.
        """
        if debug:
            log.info("  Building Implementation hierarchy...")

        implementation_lists: list[AltiumSchImplementationList] = []
        for obj in self.all_objects:
            if isinstance(obj, AltiumSchImplementationList):
                obj.children.clear()
                implementation_lists.append(obj)
            elif isinstance(obj, AltiumSchImplementation):
                obj.map = AltiumSchMapDefinerList()
                obj.map.parent = obj
                obj.children = [obj.map]
            elif isinstance(obj, AltiumSchMapDefinerList):
                obj.children.clear()

        if not implementation_lists:
            if debug:
                log.info("    No ImplementationLists found")
            return

        assigned_count = 0
        for obj in self.all_objects:
            parent = getattr(obj, "parent", None)
            if isinstance(obj, AltiumSchImplementation):
                if not isinstance(parent, AltiumSchImplementationList):
                    continue
                parent.children.append(obj)
                assigned_count += 1
                continue
            if isinstance(obj, AltiumSchMapDefinerList):
                if not isinstance(parent, AltiumSchImplementation):
                    continue
                previous = parent.map
                if previous in parent.children:
                    parent.children.remove(previous)
                previous.parent = None
                parent.map = obj
                parent.children.insert(0, obj)
                continue
            if isinstance(obj, AltiumSchMapDefiner):
                if isinstance(parent, AltiumSchMapDefinerList):
                    parent.add_map_definer(obj)
                continue
            if isinstance(obj, AltiumSchImplParams):
                if isinstance(parent, AltiumSchImplementation):
                    parent.children.append(obj)

        if debug:
            log.info(
                f"    Assigned {assigned_count} implementations to "
                f"{len(implementation_lists)} ImplementationLists"
            )

    @staticmethod
    def _set_runtime_parent(child: Any, parent: Any) -> None:
        """
        Attach a resolved runtime parent when the child exposes a `parent` attribute.
        """
        if hasattr(child, "parent"):
            _as_dynamic(child).parent = parent

    def _collect_harness_objects(self) -> list[Any]:
        """
        Return Additional-stream harness objects in file order.
        """
        return [
            obj
            for obj in self.all_objects
            if isinstance(
                obj,
                (
                    AltiumSchHarnessConnector,
                    AltiumSchHarnessEntry,
                    AltiumSchHarnessType,
                    AltiumSchSignalHarness,
                ),
            )
        ]

    @staticmethod
    def _build_harness_connector_index(
        harness_objects: list[Any],
    ) -> dict[int, AltiumSchHarnessConnector]:
        """
        Map Additional-stream indices to harness connectors.
        """
        return {
            index: obj
            for index, obj in enumerate(harness_objects)
            if isinstance(obj, AltiumSchHarnessConnector)
        }

    @staticmethod
    def _resolve_harness_parent(
        child: Any,
        current_connector: AltiumSchHarnessConnector | None,
        connector_by_index: dict[int, AltiumSchHarnessConnector],
    ) -> AltiumSchHarnessConnector | None:
        """
        Resolve the parent connector for a harness child.
        """
        owner_index = getattr(child, "owner_index", 0)
        uses_file_order = getattr(child, "owner_index_additional_list", False)
        if uses_file_order and owner_index == 0:
            return current_connector
        if owner_index > 0:
            return connector_by_index.get(owner_index)
        return None

    def _attach_harness_entry(
        self,
        entry: AltiumSchHarnessEntry,
        current_connector: AltiumSchHarnessConnector | None,
        connector_by_index: dict[int, AltiumSchHarnessConnector],
    ) -> None:
        """
        Attach a harness entry to its resolved harness connector.
        """
        parent = self._resolve_harness_parent(
            entry, current_connector, connector_by_index
        )
        if parent is None:
            return
        self._set_runtime_parent(entry, parent)
        parent.entries.append(entry)

    def _attach_harness_type(
        self,
        harness_type: AltiumSchHarnessType,
        current_connector: AltiumSchHarnessConnector | None,
        connector_by_index: dict[int, AltiumSchHarnessConnector],
    ) -> None:
        """
        Attach a harness type label to its resolved harness connector.
        """
        parent = self._resolve_harness_parent(
            harness_type, current_connector, connector_by_index
        )
        if parent is None:
            return
        parent.set_type_label(harness_type)

    def _build_harness_hierarchy(self) -> None:
        """
        Resolve harness connector ownership from the Additional stream.
        """
        for connector in self.harness_connectors:
            connector.entries.clear()
            default_field = connector.type_label
            if (
                default_field is not None
                and id(default_field) not in self._normalized_owner_refs
            ):
                # Managed import starts with an empty field, not the authoring
                # factory's visible placeholder. No persisted row is changed.
                default_field.text = ""
        for obj in self._additional_objects:
            parent = getattr(obj, "parent", None)
            if not isinstance(parent, AltiumSchHarnessConnector):
                continue
            if isinstance(obj, AltiumSchHarnessEntry):
                parent.entries.append(obj)
            elif isinstance(obj, AltiumSchHarnessType):
                # Import retains every raw child and normalized parent. The
                # authoring setter detaches replaced fields and is not a loader.
                parent.type_label = obj

    def _build_sheet_symbol_index(self) -> dict[int, AltiumSchSheetSymbol]:
        """
        Map persisted record indices to sheet symbols.
        """
        sheet_symbol_by_index: dict[int, AltiumSchSheetSymbol] = {}
        for symbol in self.sheet_symbols:
            record_index = getattr(symbol, "_record_index", None)
            if record_index is not None:
                sheet_symbol_by_index[record_index] = symbol
        return sheet_symbol_by_index

    @staticmethod
    def _resolve_indexed_parent(
        owner_index: int,
        parent_by_index: dict[int, Any],
    ) -> Any | None:
        """
        Resolve an explicit owner index to its parent object.
        """
        if owner_index < 0:
            return None
        return parent_by_index.get(owner_index)

    def _attach_sheet_entries(
        self,
        sheet_symbol_by_index: dict[int, AltiumSchSheetSymbol],
    ) -> None:
        """
        Attach sheet entries to their parent sheet symbols.
        """
        for entry in self.sheet_entries:
            parent = self._resolve_indexed_parent(
                getattr(entry, "owner_index", -1),
                sheet_symbol_by_index,
            )
            if parent is None:
                continue
            self._set_runtime_parent(entry, parent)
            parent.entries.append(entry)

    def _attach_sheet_names(
        self,
        sheet_symbol_by_index: dict[int, AltiumSchSheetSymbol],
    ) -> None:
        """
        Attach sheet-name records to their parent sheet symbols.
        """
        for name in self.sheet_names:
            parent = self._resolve_indexed_parent(
                getattr(name, "owner_index", -1),
                sheet_symbol_by_index,
            )
            if parent is None:
                continue
            self._set_runtime_parent(name, parent)
            parent.children.append(name)
            parent.sheet_name = name

    def _attach_sheet_file_names(
        self,
        sheet_symbol_by_index: dict[int, AltiumSchSheetSymbol],
    ) -> None:
        """
        Attach file-name records to their parent sheet symbols.
        """
        for file_name in self.file_names:
            parent = self._resolve_indexed_parent(
                getattr(file_name, "owner_index", -1),
                sheet_symbol_by_index,
            )
            if parent is None:
                continue
            self._set_runtime_parent(file_name, parent)
            parent.children.append(file_name)
            parent.file_name = file_name

    def _build_sheet_symbol_hierarchy(self) -> None:
        """
        Resolve sheet-symbol owned records from persisted OwnerIndex links.
        """
        for symbol in self.sheet_symbols:
            symbol.entries.clear()
            symbol.children.clear()
            symbol.sheet_name = None
            symbol.file_name = None
        for obj in self._fileheader_objects:
            parent = getattr(obj, "parent", None)
            if not isinstance(parent, AltiumSchSheetSymbol):
                continue
            if isinstance(obj, AltiumSchSheetEntry):
                parent.entries.append(obj)
                parent.children.append(obj)
            elif isinstance(obj, AltiumSchSheetName):
                parent.sheet_name = obj
                parent.children.append(obj)
            elif isinstance(obj, AltiumSchFileName):
                parent.file_name = obj
                parent.children.append(obj)

    def _build_harness_and_sheet_hierarchy(self, debug: bool = False) -> None:
        """
        Build parent-child relationships for harness connectors and sheet symbols.

        Harness connectors own harness entries and harness types.
        Sheet symbols own sheet entries.

        OWNERSHIP MODELS:
        1. Harness objects (in Additional stream):
           - Use file-order hierarchy with OwnerIndexAdditionalList=T flag
           - Entries/types with no OwnerIndex belong to immediately preceding connector
           - Entries/types with OwnerIndex > 0 reference a connector by its Additional stream index

        2. Sheet symbols (in FileHeader stream):
           - Use explicit OwnerIndex referencing parent's record index
        """
        if debug:
            log.info("  Building harness and sheet symbol hierarchy...")

        self._build_harness_hierarchy()
        self._build_sheet_symbol_hierarchy()

        if debug:
            for connector in self.harness_connectors:
                log.info(f"    HarnessConnector: {len(connector.entries)} entries")
            for symbol in self.sheet_symbols:
                log.info(f"    SheetSymbol: {len(symbol.entries)} entries")

    def _link_embedded_images(self, debug: bool = False) -> None:
        """
        Link IMAGE records with their embedded image data.
        """
        if not self.embedded_images or not self.images:
            return

        if debug:
            log.info("  Linking embedded images...")

        embedded = [img for img in self.images if img.embedded]
        resolved = resolve_embedded_image_group(
            self.embedded_images,
            ((img.filename, int(img.orientation)) for img in embedded),
        )
        for img, data in zip(embedded, resolved, strict=True):
            if data is not None:
                img.image_data = data
                img.detect_format()

        if debug:
            linked = sum(1 for img in self.images if img.image_data)
            log.info(f"    Linked {linked}/{len(self.images)} images")

    def _set_all_parent_references(self, debug: bool = False) -> None:
        """
        Set parent references for any remaining objects based on owner_index.

        This is a comprehensive pass that handles parent relationships not covered
        by the specific hierarchy assembly passes (Components, SheetSymbols, Harness).

        Handles:
        - Template -> children (polylines, labels, etc.)
        - PIN -> children (parameters)
        - ParameterSet -> children (parameters)
        - ImplementationList -> children (implementations)
        - Any other owner_index relationships

        This method is called after the specific hierarchy assembly passes, so it only
        sets parent for objects that don't already have one.
        """
        if debug:
            log.info("  Setting all parent references...")

        set_count = 0
        for obj in self.all_objects:
            parent = getattr(obj, "parent", None)
            if parent is None:
                continue
            parent_children = getattr(parent, "children", None)
            if isinstance(parent_children, list) and obj not in parent_children:
                parent_children.append(obj)
                set_count += 1

        self._apply_additional_child_order()

        if debug:
            log.info(f"    Set {set_count} additional parent references")

    def _hydrate_harness_physical_models(self) -> None:
        from ._sch_source_projection import (
            _document_source_parents,
            _parameter_source_exclusions,
        )

        admission = _SourceAdmission.prepare(self.all_objects)
        source_parents = _document_source_parents(self)
        admission = _SourceAdmission.from_projection(
            admission.source_objects,
            {id(source) for source in admission.source_objects} - admission.ignored_ids,
            source_parents,
            unattached_ids=_parameter_source_exclusions(
                admission.source_objects,
                source_parents,
                admission.ignored_ids,
            ),
        )
        by_owner: dict[int, list[AltiumSchImageParameter]] = {}
        removed_models: list[SchPrimitive] = []
        for obj in admission.admitted(tuple(self.all_objects)):
            if not isinstance(obj, AltiumSchImageParameter):
                continue
            parent = admission.parent(obj)
            if type(parent) in {
                AltiumSchHarnessComponent,
                AltiumSchHarnessLayoutConnectionPoint,
            }:
                removed_models.extend(
                    self._cleanup_harness_physical_model_after_import(obj, admission)
                )
                by_owner.setdefault(id(parent), []).append(obj)
        for parameters in by_owner.values():
            if parameters and not any(item.is_main_model for item in parameters):
                parameters[0].is_main_model = True
        self._remove_import_cleaned_physical_models(removed_models)

    @staticmethod
    def _cleanup_harness_physical_model_after_import(
        parameter: AltiumSchImageParameter,
        source_admission: _SourceAdmission = _SourceAdmission(),
    ) -> tuple[SchPrimitive, ...]:
        image_or_cavity: tuple[SchPrimitive, ...] = tuple(
            child
            for child in source_admission.children(parameter, parameter.children)
            if isinstance(child, (AltiumSchImage, _AltiumSchHarnessCavityComponent))
        )
        cavity = next(
            filter(
                lambda child: isinstance(child, _AltiumSchHarnessCavityComponent),
                image_or_cavity,
            ),
            None,
        )
        if len(image_or_cavity) <= 1 or cavity is None:
            return ()
        removed_ids = set(map(id, image_or_cavity)) - {id(cavity)}
        parameter.children[:] = list(
            filter(lambda child: id(child) not in removed_ids, parameter.children)
        )
        return tuple(child for child in image_or_cavity if id(child) in removed_ids)

    def _remove_import_cleaned_physical_models(
        self, removed_models: Collection[SchPrimitive]
    ) -> None:
        removed_ids = {id(model) for model in removed_models}
        if not removed_ids:
            return
        for model in removed_models:
            self._bounds_import_accessibility.pop(model, None)
        retained = [obj for obj in self._objects if id(obj) not in removed_ids]
        self._objects.clear()
        self._objects.extend(retained)
        self._fileheader_objects[:] = [
            obj for obj in self._fileheader_objects if id(obj) not in removed_ids
        ]
        self._additional_objects[:] = [
            obj for obj in self._additional_objects if id(obj) not in removed_ids
        ]

    @staticmethod
    def _refresh_harness_physical_model(parameter: AltiumSchImageParameter) -> None:
        # Retained as a compatibility hook; ``model`` is a live managed-style query.
        _ = parameter.model

    def _apply_additional_child_order(self) -> None:
        """Apply AD's semantic child ordering without changing physical vectors."""
        for obj in self._additional_objects:
            reference = self._normalized_owner_refs.get(id(obj))
            if reference is None or reference[0] != "FileHeader":
                continue
            parent = getattr(obj, "parent", None)
            children = getattr(parent, "children", None)
            if not isinstance(children, list) or obj not in children:
                continue
            raw_index = self._get_index_in_sheet(obj)
            index = 0 if raw_index is None else raw_index
            if index == -1:
                continue
            children.remove(obj)
            children.insert(max(0, min(index, len(children))), obj)

    def _get_index_in_sheet(self, obj: Any) -> int | None:
        """
        Get IndexInSheet from an object's raw record.
        """
        raw = getattr(obj, "_raw_record", None)
        if raw:
            idx = raw.get("IndexInSheet", raw.get("INDEXINSHEET"))
            if idx is not None:
                return int(idx)
        return None

    def _set_index_in_sheet(self, obj: Any, value: int) -> None:
        """
        Set IndexInSheet in an object (both OOP attribute and raw record).
        """
        # Update OOP attribute if present
        if hasattr(obj, "index_in_sheet"):
            obj.index_in_sheet = value

        # Update raw record if present
        raw = getattr(obj, "_raw_record", None)
        if raw is not None:
            if value == -2:
                raw.pop("IndexInSheet", None)
                raw.pop("INDEXINSHEET", None)
                return
            if "IndexInSheet" in raw:
                raw["IndexInSheet"] = str(value)
            elif "INDEXINSHEET" in raw:
                raw["INDEXINSHEET"] = str(value)
            elif value != 0:
                raw["IndexInSheet"] = str(value)

    def _recalculate_indices(self) -> None:
        """
        Recalculate OwnerIndex and IndexInSheet for all objects after modifications.

        This uses direct parent references when available instead of searching
        by stale record indices. That keeps indices consistent regardless of
        object order in all_objects.

        OwnerIndex is written as the warehouse position of the parent container,
        and IndexInSheet is written as the position in the parent's child list.

        Both are recalculated from scratch based on current object tree structure.
        This is called automatically before save operations.
        """
        warehouse_position = self._warehouse_positions()
        children_by_owner = self._recalculate_owner_indices(warehouse_position)
        self._recalculate_index_in_sheet(children_by_owner)
        self._update_record_indices(warehouse_position)

        log.info(f"  Recalculated indices for {len(self.all_objects)} objects")

    def _capture_local_sync_state(self) -> _SchLocalSyncSnapshot:
        states: list[_SchObjectSyncState] = []
        for target in self.all_objects:
            raw = getattr(target, "_raw_record", None)
            raw_copy = dict(raw) if isinstance(raw, dict) else None
            states.append(
                _SchObjectSyncState(
                    target=target,
                    owner_index=getattr(target, "owner_index", _MISSING_SYNC_VALUE),
                    index_in_sheet=getattr(
                        target, "index_in_sheet", _MISSING_SYNC_VALUE
                    ),
                    record_index=getattr(target, "_record_index", _MISSING_SYNC_VALUE),
                    owner_index_additional_list=getattr(
                        target,
                        "owner_index_additional_list",
                        _MISSING_SYNC_VALUE,
                    ),
                    not_auto_position=getattr(
                        target,
                        "not_auto_position",
                        _MISSING_SYNC_VALUE,
                    ),
                    source_stream=getattr(
                        target, "_source_stream", _MISSING_SYNC_VALUE
                    ),
                    raw_record=raw_copy,
                )
            )
        return _SchLocalSyncSnapshot(
            objects=tuple(states),
            file_weight=self._file_weight,
            preserve_loaded_indices=self._preserve_loaded_index_in_sheet,
            index_dirty=self._index_sync_dirty,
            dirty_index_owner_ids=frozenset(self._dirty_index_owner_ids),
            weight_dirty=frozenset(self._stream_weight_dirty),
        )

    def _restore_local_sync_state(self, snapshot: _SchLocalSyncSnapshot) -> None:
        for state in snapshot.objects:
            self._apply_object_sync_state(state.target, state)
        self._file_weight = snapshot.file_weight
        self._preserve_loaded_index_in_sheet = snapshot.preserve_loaded_indices
        self._index_sync_dirty = snapshot.index_dirty
        self._dirty_index_owner_ids = set(snapshot.dirty_index_owner_ids)
        self._stream_weight_dirty = set(snapshot.weight_dirty)

    @staticmethod
    def _apply_object_sync_state(
        target_object: object, state: _SchObjectSyncState
    ) -> None:
        target = _as_dynamic(target_object)
        for name, value in (
            ("owner_index", state.owner_index),
            ("index_in_sheet", state.index_in_sheet),
            ("_record_index", state.record_index),
            (
                "owner_index_additional_list",
                state.owner_index_additional_list,
            ),
            ("not_auto_position", state.not_auto_position),
            ("_source_stream", state.source_stream),
        ):
            if value is _MISSING_SYNC_VALUE:
                if hasattr(target, name):
                    delattr(target, name)
            else:
                setattr(target, name, value)
        if state.raw_record is not None:
            raw = getattr(target, "_raw_record", None)
            if isinstance(raw, dict):
                raw.clear()
                raw.update(state.raw_record)
            else:
                target._raw_record = dict(state.raw_record)

    def _finish_local_sync(self) -> None:
        self._preserve_loaded_index_in_sheet = True
        self._index_sync_dirty = False
        self._dirty_index_owner_ids.clear()
        self._stream_weight_dirty.clear()

    def _warehouse_positions(self) -> dict[int, int]:
        """
        Map object identity to its current warehouse position.
        """
        return {id(obj): pos for pos, obj in enumerate(self.all_objects)}

    @staticmethod
    def _raw_record_has_owner_index(raw_record: Any) -> bool:
        return raw_record is not None and (
            "OwnerIndex" in raw_record or "OWNERINDEX" in raw_record
        )

    @classmethod
    def _object_has_owner_reference(cls, obj: Any, raw_record: Any) -> bool:
        if getattr(obj, "parent", None) is not None:
            return True
        return cls._raw_record_has_owner_index(raw_record)

    @staticmethod
    def _set_owner_index_on_object(
        obj: Any,
        raw_record: Any,
        parent_pos: int,
    ) -> None:
        obj.owner_index = parent_pos
        if raw_record:
            if "OwnerIndex" in raw_record:
                raw_record["OwnerIndex"] = str(parent_pos)
            if "OWNERINDEX" in raw_record:
                raw_record["OWNERINDEX"] = str(parent_pos)

    @staticmethod
    def _append_owner_child(
        children_by_owner: dict[int, list[Any]],
        parent_pos: int,
        obj: Any,
    ) -> None:
        if parent_pos not in children_by_owner:
            children_by_owner[parent_pos] = []
        children_by_owner[parent_pos].append(obj)

    def _assign_owner_index_from_parent(
        self,
        obj: Any,
        raw_record: Any,
        warehouse_position: dict[int, int],
        children_by_owner: dict[int, list[Any]],
    ) -> bool:
        parent_obj = getattr(obj, "parent", None)
        if parent_obj is None:
            return False

        parent_pos = warehouse_position.get(id(parent_obj))
        if parent_pos is None:
            return False

        self._set_owner_index_on_object(obj, raw_record, parent_pos)
        self._append_owner_child(children_by_owner, parent_pos, obj)
        return True

    def _assign_owner_index_from_legacy_index(
        self,
        obj: Any,
        raw_record: Any,
        warehouse_position: dict[int, int],
        children_by_owner: dict[int, list[Any]],
    ) -> bool:
        old_owner = getattr(obj, "owner_index", None)
        if old_owner is None or old_owner <= 0:
            return False

        for potential_parent in self.all_objects:
            old_idx = getattr(potential_parent, "_record_index", None)
            if old_idx is None or old_idx != old_owner:
                continue
            parent_pos = warehouse_position.get(id(potential_parent))
            if parent_pos is None:
                return False
            self._set_owner_index_on_object(obj, raw_record, parent_pos)
            self._append_owner_child(children_by_owner, parent_pos, obj)
            return True

        log.debug(f"  Parent at old index {old_owner} not found for object")
        return False

    def _recalculate_owner_indices(
        self,
        warehouse_position: dict[int, int],
    ) -> dict[int, list[Any]]:
        children_by_owner: dict[int, list[Any]] = {}
        for obj in self.all_objects:
            raw_record = getattr(obj, "_raw_record", None)
            if not self._object_has_owner_reference(obj, raw_record):
                continue
            if self._assign_owner_index_from_parent(
                obj,
                raw_record,
                warehouse_position,
                children_by_owner,
            ):
                continue
            self._assign_owner_index_from_legacy_index(
                obj,
                raw_record,
                warehouse_position,
                children_by_owner,
            )
        return children_by_owner

    def _recalculate_index_in_sheet(
        self,
        children_by_owner: dict[int, list[Any]],
    ) -> None:
        # Parent links alone do not describe every managed subcollection. Rebuild
        # only root and the two owner collections modeled exactly by this API.
        del children_by_owner
        self._assign_index_in_sheet_sequence(
            self._top_level_sheet_children(),
            dirty=self._index_sync_dirty,
        )
        for owner in self.all_objects:
            if id(owner) not in self._dirty_index_owner_ids:
                continue
            if isinstance(owner, AltiumSchHarnessConnector):
                self._assign_index_in_sheet_sequence(list(owner.entries), dirty=True)
            elif isinstance(owner, AltiumSchSheetSymbol):
                self._assign_index_in_sheet_sequence(list(owner.entries), dirty=True)
            elif isinstance(owner, AltiumSchPin):
                pin_children = [
                    child
                    for child in self.all_objects
                    if getattr(child, "parent", None) is owner
                ]
                self._assign_index_in_sheet_sequence(pin_children, dirty=True)

    @staticmethod
    def _raw_record_has_index_in_sheet(raw_record: Any) -> bool:
        return raw_record is not None and (
            "IndexInSheet" in raw_record or "INDEXINSHEET" in raw_record
        )

    def _should_preserve_index_in_sheet(self, obj: Any) -> bool:
        current_index = getattr(obj, "index_in_sheet", None)
        if current_index is not None:
            try:
                current_index_int = int(current_index)
                if current_index_int == -2:
                    return True
                if current_index_int < 0:
                    return getattr(obj, "_raw_record", None) is not None
                return False
            except (TypeError, ValueError):
                return False

        raw_record = getattr(obj, "_raw_record", None)
        return raw_record is not None and not self._raw_record_has_index_in_sheet(
            raw_record
        )

    def _should_preserve_explicit_positive_index_in_sheet(self, obj: Any) -> bool:
        if not self._preserve_loaded_index_in_sheet:
            return False

        raw_record = getattr(obj, "_raw_record", None)
        if not self._raw_record_has_index_in_sheet(raw_record):
            return False

        current_index = getattr(obj, "index_in_sheet", None)
        if current_index is None:
            current_index = self._get_index_in_sheet(obj)
        if current_index is None:
            return False

        try:
            return int(current_index) >= 0
        except (TypeError, ValueError):
            return False

    def _assign_index_in_sheet_sequence(
        self,
        children: list[Any],
        *,
        dirty: bool,
    ) -> None:
        from .altium_sch_stream_sync import (
            _IndexDisposition,
            _IndexPlanEntry,
            _plan_index_updates,
        )

        entries: list[_IndexPlanEntry] = []
        children_by_token: dict[int, Any] = {}
        owner_position = 0
        for token, child in enumerate(children):
            current = _optional_int(getattr(child, "index_in_sheet", None))
            if current is None:
                current = self._get_index_in_sheet(child)
            if current is None:
                current = 0
            raw_record = getattr(child, "_raw_record", None)
            raw_present = self._raw_record_has_index_in_sheet(raw_record)
            if current < 0 and current != -2 and raw_record is not None:
                disposition = _IndexDisposition.preserve()
            elif owner_position == 0:
                disposition = _IndexDisposition.omit()
                owner_position += 1
            else:
                disposition = _IndexDisposition.assign(owner_position)
                owner_position += 1
            entries.append(_IndexPlanEntry(token, current, raw_present, disposition))
            children_by_token[token] = child

        updates = _plan_index_updates(entries, dirty=dirty)
        for update in updates:
            self._set_index_in_sheet(
                children_by_token[update.record_token], update.value
            )

    def _top_level_sheet_children(self) -> list[Any]:
        root_children: list[Any] = []
        for obj in self.all_objects:
            if obj is self.sheet:
                continue
            if getattr(obj, "parent", None) is not None:
                continue
            owner_index = getattr(obj, "owner_index", 0)
            if owner_index is None or int(owner_index) <= 0:
                root_children.append(obj)
        return root_children

    def _update_record_indices(
        self,
        warehouse_position: dict[int, int],
    ) -> None:
        for obj in self.all_objects:
            pos = warehouse_position.get(id(obj))
            if pos is not None and hasattr(obj, "_record_index"):
                _as_dynamic(obj)._record_index = pos

    # =========================================================================
    # Font Management
    # =========================================================================

    @property
    def font_manager(self) -> FontIDManager:
        """
        Get font manager for this document.

        The FontIDManager provides font lookup and creation:
        - get_or_create_font(name, size, ...) - Find or create font, returns ID
        - get_font_info(font_id) - Get font attributes by ID
        """
        from .altium_font_manager import FontIDManager

        if not hasattr(self, "_font_manager") or self._font_manager is None:
            # Records read before any document record translate their font
            # IDs through a default document's table.
            sheet = self.sheet if self.sheet is not None else AltiumSchSheet()
            self._font_manager = FontIDManager(sheet)
        return self._font_manager

    # =========================================================================
    # Object Management Methods
    # =========================================================================
    # Structural mutation happens through the authoritative object store only.
    # Typed convenience properties are read-only live query views over self.objects.
    # Indices (OwnerIndex, IndexInSheet) are recalculated automatically on save.

    def _invalidate_fileheader_weight(self, stream_type: str = "FileHeader") -> None:
        """
        Drop the preserved FileHeader Weight after structural mutations.

        Existing-file round-trip saves preserve the original Weight until the
        object inventory changes. Once records are added/removed/reordered, the
        native importer expects the FileHeader Weight to match the rebuilt
        FileHeader stream, so the preserved count is no longer valid.
        """
        if stream_type not in {"FileHeader", "Additional"}:
            raise ValueError(f"unsupported schematic stream {stream_type!r}")
        if stream_type == "FileHeader":
            self._file_weight = None
        self._stream_weight_dirty.add(stream_type)

    def _invalidate_index_sync(self, owner: object | None = None) -> None:
        """Mark owner-relative index plans dirty without changing Weight state."""
        if owner is None:
            self._index_sync_dirty = True
        else:
            self._dirty_index_owner_ids.add(id(owner))
        self._preserve_loaded_index_in_sheet = False

    def _invalidate_structural_sync(
        self,
        obj: object,
        *,
        root_index_dirty: bool = False,
        index_owner: object | None = None,
    ) -> None:
        """Dirty only the affected physical stream and explicit owner plan."""
        stream_type = (
            "Additional"
            if getattr(obj, "_source_stream", "FileHeader") == "Additional"
            else "FileHeader"
        )
        self._invalidate_fileheader_weight(stream_type)
        if root_index_dirty:
            self._invalidate_index_sync()
        elif index_owner is not None:
            self._invalidate_index_sync(index_owner)

    @staticmethod
    def _is_harness_child_object(obj: object) -> bool:
        return isinstance(obj, (AltiumSchHarnessEntry, AltiumSchHarnessType))

    @staticmethod
    def _is_sheet_symbol_child_object(obj: object) -> bool:
        return isinstance(
            obj,
            (AltiumSchSheetEntry, AltiumSchSheetName, AltiumSchFileName),
        )

    @staticmethod
    def _is_additional_stream_object(obj: object) -> bool:
        return isinstance(
            obj,
            (
                AltiumSchHarnessConnector,
                AltiumSchHarnessEntry,
                AltiumSchHarnessType,
                AltiumSchSignalHarness,
                AltiumSchBlanket,
            ),
        )

    def _mark_default_source_stream(self, obj: object) -> None:
        if not self._is_additional_stream_object(obj):
            return
        source_stream = getattr(obj, "_source_stream", None)
        if source_stream is None:
            _as_dynamic(obj)._source_stream = "Additional"

    @staticmethod
    def _prepare_record_for_schdoc(obj: object) -> None:
        if not isinstance(obj, AltiumSchPin):
            return
        obj._source_is_binary = False
        raw_record = getattr(obj, "_raw_record", None)
        if isinstance(raw_record, dict) and "__BINARY_DATA__" in raw_record:
            # Binary pin records belong to SchLib. A detached pin adopted by a
            # SchDoc must rebuild its record in the document's text encoding.
            obj._raw_record = None

    @staticmethod
    def _iter_harness_connector_children(
        connector: AltiumSchHarnessConnector,
    ) -> list[object]:
        children: list[object] = list(getattr(connector, "entries", []))
        type_label = getattr(connector, "type_label", None)
        if type_label is None:
            type_label = next(
                (
                    child
                    for child in getattr(connector, "children", [])
                    if isinstance(child, AltiumSchHarnessType)
                ),
                None,
            )
        if type_label is not None:
            children.append(type_label)
        return children

    @staticmethod
    def _iter_sheet_symbol_children(
        symbol: AltiumSchSheetSymbol,
    ) -> list[object]:
        children: list[object] = []
        seen_ids: set[int] = set()

        def _append_child(candidate: object | None) -> None:
            if candidate is None:
                return
            if not AltiumSchDoc._is_sheet_symbol_child_object(candidate):
                return
            candidate_id = id(candidate)
            if candidate_id in seen_ids:
                return
            seen_ids.add(candidate_id)
            children.append(candidate)

        for entry in list(getattr(symbol, "entries", [])):
            _append_child(entry)
        _append_child(getattr(symbol, "sheet_name", None))
        _append_child(getattr(symbol, "file_name", None))
        for child in list(getattr(symbol, "children", [])):
            _append_child(child)
        return children

    @staticmethod
    def _set_owned_object_owner_index(obj: object, owner_pos: int) -> None:
        if hasattr(obj, "owner_index"):
            _as_dynamic(obj).owner_index = owner_pos

        owner_index_text = str(owner_pos)
        raw_record = getattr(obj, "_raw_record", None)
        if raw_record is None:
            return

        if "OWNERINDEX" in raw_record:
            raw_record["OWNERINDEX"] = owner_index_text
        if "OwnerIndex" in raw_record or "OWNERINDEX" not in raw_record:
            raw_record["OwnerIndex"] = owner_index_text

    def _prepare_harness_connector_child(
        self,
        connector: AltiumSchHarnessConnector,
        child: object,
    ) -> None:
        self._mark_default_source_stream(child)
        self._bind_schematic_object(child)
        if hasattr(child, "parent"):
            _as_dynamic(child).parent = connector
        if isinstance(child, AltiumSchHarnessEntry):
            child.owner_index_additional_list = True
        elif isinstance(child, AltiumSchHarnessType):
            child.owner_index_additional_list = True
            if child not in connector.children:
                connector.children.append(child)
            connector.type_label = child

    def _prepare_sheet_symbol_child(
        self,
        symbol: AltiumSchSheetSymbol,
        child: object,
        *,
        owner_pos: int,
    ) -> None:
        self._bind_schematic_object(child)
        self._attach_to_owner_relationships(child, symbol)
        self._set_owned_object_owner_index(child, owner_pos)

    @staticmethod
    def _assign_default_sheet_symbol_child_indices(
        symbol: AltiumSchSheetSymbol,
    ) -> None:
        for index, entry in enumerate(getattr(symbol, "entries", [])):
            index_in_sheet = getattr(entry, "index_in_sheet", None)
            if index_in_sheet is None or int(index_in_sheet) < 0:
                entry.index_in_sheet = -2 if index == 0 else index

        for label in (
            getattr(symbol, "sheet_name", None),
            getattr(symbol, "file_name", None),
        ):
            if label is not None and getattr(label, "index_in_sheet", None) is None:
                label.index_in_sheet = -1

    def _sync_harness_connector_group_objects(
        self,
        connector: AltiumSchHarnessConnector,
    ) -> None:
        """
        Keep the internal object store aligned with a connector-owned harness group.
        """
        self._mark_default_source_stream(connector)
        self._bind_schematic_object(connector)

        for child in self._iter_harness_connector_children(connector):
            self._prepare_harness_connector_child(connector, child)

        if connector not in self.all_objects:
            return

        existing_children = [
            obj
            for obj in list(self.all_objects)
            if self._is_harness_child_object(obj)
            and getattr(obj, "parent", None) is connector
        ]
        for child in existing_children:
            self._objects.remove(child)
            self._uncategorize_object(child)

        insert_at = self.all_objects.index(connector) + 1
        for child in self._iter_harness_connector_children(connector):
            if child in self.all_objects:
                self._objects.remove(child)
                self._uncategorize_object(child)
            self._objects.insert(insert_at, child)
            self._categorize_object(child)
            insert_at += 1

        self._invalidate_structural_sync(connector, index_owner=connector)

    def _sync_sheet_symbol_group_objects(
        self,
        symbol: AltiumSchSheetSymbol,
    ) -> None:
        """
        Keep the internal object store aligned with a symbol-owned sheet group.
        """
        self._bind_schematic_object(symbol)
        if symbol not in self.all_objects:
            return

        owner_pos = self.all_objects.index(symbol)
        ordered_children = self._iter_sheet_symbol_children(symbol)
        for child in ordered_children:
            self._prepare_sheet_symbol_child(symbol, child, owner_pos=owner_pos)

        symbol.entries = [
            child
            for child in ordered_children
            if isinstance(child, AltiumSchSheetEntry)
        ]
        symbol.sheet_name = next(
            (
                child
                for child in ordered_children
                if isinstance(child, AltiumSchSheetName)
            ),
            None,
        )
        symbol.file_name = next(
            (
                child
                for child in ordered_children
                if isinstance(child, AltiumSchFileName)
            ),
            None,
        )
        symbol.children[:] = ordered_children
        self._assign_default_sheet_symbol_child_indices(symbol)

        ordered_child_ids = {id(child) for child in ordered_children}
        existing_children = [
            obj
            for obj in list(self.all_objects)
            if self._is_sheet_symbol_child_object(obj)
            and getattr(obj, "parent", None) is symbol
        ]
        for child in existing_children:
            self._objects.remove(child)
            self._uncategorize_object(child)
            if id(child) not in ordered_child_ids:
                self._detach_from_parent_relationships(child)
                self._discard_detached_object_state(child)

        insert_at = self.all_objects.index(symbol) + 1
        for child in ordered_children:
            if child in self.all_objects:
                self._objects.remove(child)
                self._uncategorize_object(child)
            self._objects.insert(insert_at, child)
            self._categorize_object(child)
            insert_at += 1

        self._invalidate_structural_sync(symbol, index_owner=symbol)

    def _iter_component_children(
        self,
        component: AltiumSchComponent,
    ) -> list[object]:
        children = list(getattr(component, "children", []))
        if children:
            return children
        return [
            obj for obj in self.all_objects if getattr(obj, "parent", None) is component
        ]

    def _build_owned_children_index(self) -> dict[int, list[object]]:
        owned: dict[int, list[object]] = {}
        for obj in self.all_objects:
            parent = getattr(obj, "parent", None)
            if parent is not None:
                owned.setdefault(id(parent), []).append(obj)
        return owned

    @staticmethod
    def _merged_direct_children(
        obj: object,
        owned: dict[int, list[object]],
    ) -> list[object]:
        merged: list[object] = []
        seen: set[int] = set()
        for child in getattr(obj, "children", None) or ():
            child_id = id(child)
            if child_id not in seen:
                seen.add(child_id)
                merged.append(child)
        for child in owned.get(id(obj), ()):
            child_id = id(child)
            if child_id not in seen:
                seen.add(child_id)
                merged.append(child)
        return merged

    def _is_additional_component_descendant(self, obj: object) -> bool:
        return getattr(
            obj, "_source_stream", "FileHeader"
        ) == "Additional" or self._is_additional_stream_object(obj)

    def _collect_component_group_streams(
        self,
        component: AltiumSchComponent,
    ) -> tuple[list[tuple[object, object]], set[int]]:
        """Return FileHeader DFS (child, parent) pairs and all reachable descendant IDs."""
        owned = self._build_owned_children_index()
        file_header_pairs: list[tuple[object, object]] = []
        all_group_ids: set[int] = set()
        visited: set[int] = {id(component)}

        def _walk(parent_obj: object, in_additional: bool) -> None:
            for child in self._merged_direct_children(parent_obj, owned):
                child_id = id(child)
                if child_id in visited:
                    continue
                visited.add(child_id)
                all_group_ids.add(child_id)
                child_additional = in_additional or (
                    self._is_additional_component_descendant(child)
                )
                if not child_additional:
                    file_header_pairs.append((child, parent_obj))
                _walk(child, child_additional)

        _walk(component, False)
        return file_header_pairs, all_group_ids

    def _iter_component_group_objects(
        self,
        component: AltiumSchComponent,
    ) -> list[object]:
        file_header_pairs, _ = self._collect_component_group_streams(component)
        return [child for child, _ in file_header_pairs]

    @staticmethod
    def _has_ancestor(obj: object, ancestor: object) -> bool:
        seen: set[int] = {id(obj)}
        parent = getattr(obj, "parent", None)
        while parent is not None:
            if parent is ancestor:
                return True
            parent_id = id(parent)
            if parent_id in seen:
                return False
            seen.add(parent_id)
            parent = getattr(parent, "parent", None)
        return False

    @staticmethod
    def _owning_component_for_object(obj: object | None) -> AltiumSchComponent | None:
        seen: set[int] = set()
        current = obj
        while current is not None:
            if isinstance(current, AltiumSchComponent):
                return current
            current_id = id(current)
            if current_id in seen:
                return None
            seen.add(current_id)
            current = getattr(current, "parent", None)
        return None

    def _remove_component_group_for_sync(
        self,
        component: AltiumSchComponent,
        file_header_ids: set[int],
        all_group_ids: set[int],
    ) -> None:
        existing_children = [
            obj for obj in list(self.all_objects) if self._has_ancestor(obj, component)
        ]
        for child in existing_children:
            child_id = id(child)
            if child_id in file_header_ids:
                self._objects.remove(child)
                self._uncategorize_object(child)
            elif child_id not in all_group_ids:
                self._objects.remove(child)
                self._uncategorize_object(child)
                self._detach_from_parent_relationships(child)
                self._discard_detached_object_state(child)

        # Also remove any FileHeader subtree member already in all_objects whose
        # parent link was not yet attached so component_pos stays valid.
        for obj in list(self.all_objects):
            if id(obj) in file_header_ids:
                self._objects.remove(obj)
                self._uncategorize_object(obj)

    def _sync_component_group_objects(
        self,
        component: AltiumSchComponent,
    ) -> None:
        """
        Keep the internal object store aligned with a component-owned subtree.
        """
        self._bind_schematic_object(component)
        if component not in self.all_objects:
            return

        file_header_pairs, all_group_ids = self._collect_component_group_streams(
            component
        )
        file_header_ids = {id(child) for child, _ in file_header_pairs}
        self._remove_component_group_for_sync(component, file_header_ids, all_group_ids)

        component_pos = self.all_objects.index(component)
        component_fh_pos = 0
        for index, obj in enumerate(self.all_objects):
            if index >= component_pos:
                break
            if not self._is_additional_component_descendant(obj):
                component_fh_pos += 1
        insert_at = component_pos + 1
        fh_pos = component_fh_pos + 1
        pos_by_id: dict[int, int] = {id(component): component_fh_pos}
        for child, immediate_parent in file_header_pairs:
            self._prepare_record_for_schdoc(child)
            self._bind_schematic_object(child)
            self._attach_to_owner_relationships(child, immediate_parent)
            self._set_owned_object_owner_index(child, pos_by_id[id(immediate_parent)])
            self._objects.insert(insert_at, child)
            self._categorize_object(child)
            pos_by_id[id(child)] = fh_pos
            insert_at += 1
            fh_pos += 1

        self._invalidate_structural_sync(component)

    @staticmethod
    def _set_parent_if_supported(obj: object, owner: object) -> None:
        if hasattr(obj, "parent"):
            _as_dynamic(obj).parent = owner

    @staticmethod
    def _append_unique(collection: object, obj: object) -> None:
        if isinstance(collection, list) and obj not in collection:
            collection.append(obj)

    @classmethod
    def _append_runtime_owner_child(cls, owner: object, obj: object) -> None:
        cls._append_unique(getattr(owner, "children", None), obj)

    @classmethod
    def _attach_component_child(cls, obj: object, owner: AltiumSchComponent) -> None:
        cls._set_parent_if_supported(obj, owner)
        cls._append_runtime_owner_child(owner, obj)
        if isinstance(obj, AltiumSchPin):
            cls._append_unique(owner.pins, obj)
            return
        if isinstance(
            obj,
            (AltiumSchParameter, AltiumSchDesignator, AltiumSchImplementationList),
        ):
            cls._append_unique(owner.parameters, obj)
            return
        if isinstance(obj, COMPONENT_GRAPHIC_CHILD_TYPES):
            cls._append_unique(owner.graphics, obj)

    @classmethod
    def _attach_simple_owner_child(cls, obj: object, owner: object) -> None:
        cls._set_parent_if_supported(obj, owner)
        cls._append_runtime_owner_child(owner, obj)

    @classmethod
    def _attach_implementation_child(
        cls,
        obj: object,
        owner: AltiumSchImplementation,
    ) -> None:
        cls._set_parent_if_supported(obj, owner)
        if isinstance(obj, AltiumSchMapDefinerList):
            previous = owner.map
            if previous is not obj:
                if previous in owner.children:
                    owner.children.remove(previous)
                previous.parent = None
                owner.map = obj
        cls._append_runtime_owner_child(owner, obj)

    @classmethod
    def _attach_implementation_map_child(
        cls,
        obj: object,
        owner: AltiumSchMapDefinerList,
    ) -> None:
        if isinstance(obj, AltiumSchMapDefiner):
            owner.add_map_definer(obj)
            return
        cls._attach_simple_owner_child(obj, owner)

    @staticmethod
    def _attach_harness_child(
        obj: object,
        owner: AltiumSchHarnessConnector,
    ) -> bool:
        if isinstance(obj, AltiumSchHarnessEntry):
            owner.add_entry(obj)
            return True
        if isinstance(obj, AltiumSchHarnessType):
            owner.set_type_label(obj)
            return True
        return False

    @classmethod
    def _attach_sheet_symbol_child(
        cls,
        obj: object,
        owner: AltiumSchSheetSymbol,
    ) -> None:
        cls._set_parent_if_supported(obj, owner)
        if isinstance(obj, AltiumSchSheetEntry):
            cls._append_unique(owner.entries, obj)
        if isinstance(obj, AltiumSchSheetName):
            owner.sheet_name = obj
        if isinstance(obj, AltiumSchFileName):
            owner.file_name = obj
        cls._append_runtime_owner_child(owner, obj)

    @classmethod
    def _attach_generic_owner_child(cls, obj: object, owner: object) -> None:
        cls._set_parent_if_supported(obj, owner)
        cls._append_runtime_owner_child(owner, obj)
        cls._append_unique(getattr(owner, "parameters", None), obj)
        if type(owner) is AltiumSchHarnessBundle:
            from .altium_sch_paint_order import _harness_bundle_field_role

            role = _harness_bundle_field_role(obj)
            if role is not None:
                _as_dynamic(obj)._harness_bundle_field_candidate_role = role
                _as_dynamic(obj)._harness_bundle_field_role = role
                if role == "length" and isinstance(obj, AltiumSchParameter):
                    obj.name = "Length"

    @classmethod
    def _attach_to_owner_relationships(cls, obj: object, owner: object) -> None:
        """
        Update in-memory parent/child links when an owner is supplied.
        """
        if isinstance(owner, AltiumSchComponent):
            cls._attach_component_child(obj, owner)
            return

        if isinstance(owner, AltiumSchImplementation):
            cls._attach_implementation_child(obj, owner)
            return

        if isinstance(owner, AltiumSchMapDefinerList):
            cls._attach_implementation_map_child(obj, owner)
            return

        if isinstance(owner, AltiumSchImplementationList):
            cls._attach_simple_owner_child(obj, owner)
            return

        if isinstance(owner, AltiumSchHarnessConnector) and cls._attach_harness_child(
            obj, owner
        ):
            return

        if isinstance(owner, AltiumSchSheetSymbol):
            cls._attach_sheet_symbol_child(obj, owner)
            return

        cls._attach_generic_owner_child(obj, owner)

    @staticmethod
    def _detach_component_child(obj: object, parent: AltiumSchComponent) -> None:
        if isinstance(obj, AltiumSchPin):
            try:
                parent.pins.remove(obj)
            except ValueError:
                pass
        elif isinstance(
            obj,
            (AltiumSchParameter, AltiumSchDesignator, AltiumSchImplementationList),
        ):
            try:
                parent.parameters.remove(obj)
            except ValueError:
                pass
        elif isinstance(obj, COMPONENT_GRAPHIC_CHILD_TYPES):
            try:
                parent.graphics.remove(obj)
            except ValueError:
                pass
        try:
            parent.children.remove(obj)
        except ValueError:
            pass

    @staticmethod
    def _detach_implementation_child(
        obj: object, parent: AltiumSchImplementation
    ) -> None:
        if not isinstance(obj, (AltiumSchMapDefinerList, AltiumSchImplParams)):
            return
        try:
            parent.children.remove(obj)
        except ValueError:
            pass
        if obj is parent.map:
            replacement = AltiumSchMapDefinerList()
            replacement.parent = parent
            parent.map = replacement
            parent.children.insert(0, replacement)

    @staticmethod
    def _detach_harness_child(obj: object, parent: AltiumSchHarnessConnector) -> None:
        if isinstance(obj, AltiumSchHarnessEntry) and obj in parent.entries:
            parent.entries.remove(obj)
        if isinstance(obj, AltiumSchHarnessType):
            if getattr(parent, "type_label", None) is obj:
                parent.type_label = None
            try:
                parent.children.remove(obj)
            except ValueError:
                pass
        AltiumSchDoc._detach_generic_parent_collections(obj, parent)

    @staticmethod
    def _detach_sheet_symbol_child(obj: object, parent: AltiumSchSheetSymbol) -> None:
        if isinstance(obj, AltiumSchSheetEntry) and obj in parent.entries:
            parent.entries.remove(obj)
        if isinstance(obj, AltiumSchSheetName) and parent.sheet_name is obj:
            parent.sheet_name = None
        if isinstance(obj, AltiumSchFileName) and parent.file_name is obj:
            parent.file_name = None
        AltiumSchDoc._detach_generic_parent_collections(obj, parent)

    @staticmethod
    def _detach_map_definer_child(obj: object, parent: AltiumSchMapDefinerList) -> None:
        if isinstance(obj, AltiumSchMapDefiner):
            parent.remove_map_definer(obj)

    @staticmethod
    def _detach_implementation_list_child(
        obj: object, parent: AltiumSchImplementationList
    ) -> None:
        if not isinstance(obj, AltiumSchImplementation):
            return
        try:
            parent.children.remove(obj)
        except ValueError:
            pass

    @staticmethod
    def _detach_generic_parent_collections(obj: object, parent: object) -> None:
        for attr_name in ("children", "parameters"):
            siblings = getattr(parent, attr_name, None)
            if not isinstance(siblings, list):
                continue
            try:
                siblings.remove(obj)
            except ValueError:
                pass

    @staticmethod
    def _detach_from_parent_relationships(obj: object) -> None:
        """Remove an object from any immediate in-memory parent collections."""
        parent = getattr(obj, "parent", None)
        if isinstance(parent, AltiumSchComponent):
            AltiumSchDoc._detach_component_child(obj, parent)
        elif isinstance(parent, AltiumSchMapDefinerList):
            AltiumSchDoc._detach_map_definer_child(obj, parent)
        elif isinstance(parent, AltiumSchImplementationList):
            AltiumSchDoc._detach_implementation_list_child(obj, parent)
        elif isinstance(parent, AltiumSchImplementation):
            AltiumSchDoc._detach_implementation_child(obj, parent)
        elif isinstance(parent, AltiumSchHarnessConnector):
            AltiumSchDoc._detach_harness_child(obj, parent)
        elif isinstance(parent, AltiumSchSheetSymbol):
            AltiumSchDoc._detach_sheet_symbol_child(obj, parent)
        elif parent is not None:
            AltiumSchDoc._detach_generic_parent_collections(obj, parent)

    def _discard_detached_object_state(self, obj: object) -> None:
        if isinstance(obj, SchPrimitive):
            self._bounds_import_accessibility.pop(obj, None)
        self._clear_detached_object_state(obj)

    @staticmethod
    def _clear_detached_object_state(obj: object) -> None:
        if hasattr(obj, "owner_index"):
            _as_dynamic(obj).owner_index = 0
        if hasattr(obj, "index_in_sheet"):
            _as_dynamic(obj).index_in_sheet = None
        if hasattr(obj, "parent"):
            _as_dynamic(obj).parent = None
        if hasattr(obj, "owner_index_additional_list"):
            _as_dynamic(obj).owner_index_additional_list = False
        if hasattr(obj, "_bound_schematic_context"):
            _as_dynamic(obj)._bound_schematic_context = None
        AltiumSchDoc._set_managed_unique_id_lock(obj, False)
        raw_record = getattr(obj, "_raw_record", None)
        if raw_record:
            raw_record.pop("OwnerIndex", None)
            raw_record.pop("OWNERINDEX", None)
            raw_record.pop("IndexInSheet", None)
            raw_record.pop("INDEXINSHEET", None)

    @staticmethod
    def _validate_top_level_add_object(
        obj: object,
        owner: object | None = None,
    ) -> None:
        """
        Reject connector-owned and symbol-owned child records as top-level
        document objects.
        """
        if isinstance(obj, (AltiumSchHarnessEntry, AltiumSchHarnessType)):
            raise ValueError(
                "Harness entries and harness type labels are connector-owned. "
                "Add them through the harness connector and then add the "
                "connector to the document with schdoc.add_object(connector)."
            )
        if owner is None and isinstance(
            obj,
            (AltiumSchSheetEntry, AltiumSchSheetName, AltiumSchFileName),
        ):
            raise ValueError(
                "Sheet entries, sheet name labels, and file name labels are "
                "symbol-owned. Add them through the sheet symbol and then add "
                "the sheet symbol to the document with "
                "schdoc.add_object(sheet_symbol)."
            )
        if owner is None and isinstance(
            obj,
            (
                AltiumSchPin,
                AltiumSchDesignator,
                AltiumSchImplementationList,
                AltiumSchImplementation,
                AltiumSchMapDefinerList,
                AltiumSchImplParams,
            ),
        ):
            raise ValueError(
                "Component-owned pin and implementation records must be added "
                "through a component-owned mutation API or with "
                "schdoc.add_object(child, owner=component)."
            )

    def _validate_object_attachment(
        self,
        obj: object,
        owner: object | None,
    ) -> None:
        """Validate exclusive document membership before changing object state."""
        if any(candidate is obj for candidate in self.all_objects):
            raise ValueError("object is already attached to this schematic document")

        context = getattr(obj, "_bound_schematic_context", None)
        bound_owner = getattr(context, "owner", None)
        if bound_owner is not None and bound_owner is not self:
            raise ValueError(
                "object is already attached to another schematic container"
            )

        parent = getattr(obj, "parent", None)
        if parent is not None and parent is not owner:
            raise ValueError("object is already attached to another owner")

        if owner is None:
            return
        if not any(candidate is owner for candidate in self.all_objects):
            raise ValueError(
                "owner must already be attached to this schematic document"
            )

    @staticmethod
    def _allows_duplicate_sheet_unique_id(obj: object) -> bool:
        return isinstance(obj, (AltiumSchComponent, AltiumSchSheetSymbol))

    @staticmethod
    def _set_managed_unique_id_lock(obj: object, locked: bool) -> None:
        if isinstance(obj, SchPrimitive):
            obj._set_unique_id_locked(locked)

    def _unique_id_is_in_use(self, unique_id: str, obj: object) -> bool:
        return any(
            other is not obj and getattr(other, "unique_id", "") == unique_id
            for other in self.all_objects
        )

    def _fix_object_unique_id_if_required(self, obj: object) -> None:
        if not isinstance(obj, SchPrimitive):
            return
        unique_id = obj.unique_id or ""
        conflicts = self._unique_id_is_in_use(unique_id, obj)
        if unique_id in {"", "$$$"} or (
            conflicts and not self._allows_duplicate_sheet_unique_id(obj)
        ):
            obj._update_unique_id(
                _generate_available_unique_id(
                    generate_sch_unique_id,
                    lambda candidate: self._unique_id_is_in_use(candidate, self),
                )
            )

    def add_object(self, obj: object, owner: object | None = None) -> None:
        """
        Add an object to the schematic.

        Adds the object to the document object store and sets owner_index
        when an owner is supplied.

        Args:
            obj: The object to add (OOP record instance)
            owner: Optional owner object (for setting OwnerIndex)
        """
        self._validate_object_attachment(obj, owner)
        self._validate_top_level_add_object(obj, owner)
        self._fix_object_unique_id_if_required(obj)
        self._mark_default_source_stream(obj)
        self._prepare_record_for_schdoc(obj)
        self._bind_schematic_object(obj)

        if owner is None and hasattr(obj, "owner_index"):
            owner_index = getattr(obj, "owner_index", None)
            if owner_index is None or int(owner_index) < 0:
                _as_dynamic(obj).owner_index = 0

        # Set ownership if owner specified
        if owner is not None:
            self._attach_to_owner_relationships(obj, owner)
            owner_pos = self._get_object_position(owner)
            if owner_pos is not None:
                # OwnerIndex is 0-based position in all_objects list
                # Reference file shows OwnerIndex=28 for children when parent is at position 28
                self._set_owned_object_owner_index(obj, owner_pos)

        # Add to all_objects
        self._objects.append(obj)
        self._set_managed_unique_id_lock(obj, True)
        self._invalidate_structural_sync(
            obj,
            root_index_dirty=owner is None,
            index_owner=(
                owner
                if isinstance(
                    owner,
                    (AltiumSchHarnessConnector, AltiumSchSheetSymbol, AltiumSchPin),
                )
                else None
            ),
        )

        # Typed query views recompute from self.objects automatically.
        self._categorize_object(obj)
        if isinstance(obj, AltiumSchParameter):
            # A pin's HiddenNetName or DefaultNet sets its state, as on load.
            _apply_pin_state_parameters((obj,))
        component_owner = self._owning_component_for_object(owner)
        if component_owner is None and isinstance(obj, AltiumSchComponent):
            component_owner = obj
        if component_owner is not None:
            self._sync_component_group_objects(component_owner)
        if isinstance(owner, AltiumSchHarnessConnector):
            self._sync_harness_connector_group_objects(owner)
        elif isinstance(obj, AltiumSchHarnessConnector):
            self._sync_harness_connector_group_objects(obj)
        if isinstance(owner, AltiumSchSheetSymbol):
            self._sync_sheet_symbol_group_objects(owner)
        elif isinstance(obj, AltiumSchSheetSymbol):
            self._sync_sheet_symbol_group_objects(obj)

    def insert_object(
        self, obj: object, index: int, owner: object | None = None
    ) -> None:
        """
        Insert an object at a specific position in the schematic.

        Indices are recalculated automatically on save.

        Args:
            obj: The object to insert
            index: Position in all_objects to insert at
            owner: Optional owner object (for setting OwnerIndex)
        """
        self._validate_object_attachment(obj, owner)
        self._validate_top_level_add_object(obj, owner)
        self._fix_object_unique_id_if_required(obj)
        self._mark_default_source_stream(obj)
        self._prepare_record_for_schdoc(obj)
        self._bind_schematic_object(obj)

        if owner is None and hasattr(obj, "owner_index"):
            owner_index = getattr(obj, "owner_index", None)
            if owner_index is None or int(owner_index) < 0:
                _as_dynamic(obj).owner_index = 0

        # Set ownership if owner specified
        if owner is not None:
            self._attach_to_owner_relationships(obj, owner)
            owner_pos = self._get_object_position(owner)
            if owner_pos is not None:
                # OwnerIndex is 0-based position (Issue #1 fix)
                self._set_owned_object_owner_index(obj, owner_pos)

        # Insert at position
        self._objects.insert(index, obj)
        self._set_managed_unique_id_lock(obj, True)
        self._invalidate_structural_sync(
            obj,
            root_index_dirty=owner is None,
            index_owner=(
                owner
                if isinstance(
                    owner,
                    (AltiumSchHarnessConnector, AltiumSchSheetSymbol, AltiumSchPin),
                )
                else None
            ),
        )

        # Typed query views recompute from self.objects automatically.
        self._categorize_object(obj)
        if isinstance(obj, AltiumSchParameter):
            # A pin's HiddenNetName or DefaultNet sets its state, as on load.
            _apply_pin_state_parameters((obj,))
        component_owner = self._owning_component_for_object(owner)
        if component_owner is None and isinstance(obj, AltiumSchComponent):
            component_owner = obj
        if component_owner is not None:
            self._sync_component_group_objects(component_owner)
        if isinstance(owner, AltiumSchHarnessConnector):
            self._sync_harness_connector_group_objects(owner)
        elif isinstance(obj, AltiumSchHarnessConnector):
            self._sync_harness_connector_group_objects(obj)
        if isinstance(owner, AltiumSchSheetSymbol):
            self._sync_sheet_symbol_group_objects(owner)
        elif isinstance(obj, AltiumSchSheetSymbol):
            self._sync_sheet_symbol_group_objects(obj)

    def remove_object(self, obj: object) -> bool:
        """
        Remove an object from the schematic.

        Removes the object from all_objects and clears ownership flags.

        Args:
            obj: The object to remove

        Returns:
            True if object was found and removed, False otherwise
        """
        parent = getattr(obj, "parent", None)
        refresh_pin_state = isinstance(obj, AltiumSchParameter) and isinstance(
            parent, AltiumSchPin
        )
        if isinstance(parent, AltiumSchHarnessConnector):
            if isinstance(obj, AltiumSchHarnessEntry):
                return parent.remove_entry(obj)
            if isinstance(obj, AltiumSchHarnessType):
                return parent.clear_type_label()

        if obj not in self.all_objects:
            return False

        if isinstance(
            obj,
            (
                AltiumSchComponent,
                AltiumSchImplementationList,
                AltiumSchImplementation,
                AltiumSchMapDefinerList,
                AltiumSchImplParams,
                AltiumSchPin,
                AltiumSchParameterSet,
                AltiumSchPort,
                AltiumSchNote,
            ),
        ):
            owned_children = [
                child
                for child in list(self.all_objects)
                if self._has_ancestor(child, obj)
            ]
            for child in owned_children:
                self._objects.remove(child)
                self._uncategorize_object(child)
                self._detach_from_parent_relationships(child)
                self._discard_detached_object_state(child)
        elif isinstance(obj, AltiumSchHarnessConnector):
            harness_children = [
                child
                for child in list(self.all_objects)
                if self._is_harness_child_object(child)
                and getattr(child, "parent", None) is obj
            ]
            for child in harness_children:
                self._objects.remove(child)
                self._uncategorize_object(child)
                self._detach_from_parent_relationships(child)
                self._discard_detached_object_state(child)
        elif isinstance(obj, AltiumSchSheetSymbol):
            sheet_symbol_children = [
                child
                for child in list(self.all_objects)
                if self._is_sheet_symbol_child_object(child)
                and getattr(child, "parent", None) is obj
            ]
            for child in sheet_symbol_children:
                self._objects.remove(child)
                self._uncategorize_object(child)
                self._detach_from_parent_relationships(child)
                self._discard_detached_object_state(child)

        # Remove from all_objects
        self._objects.remove(obj)
        self._invalidate_structural_sync(
            obj,
            root_index_dirty=parent is None,
            index_owner=(
                parent
                if isinstance(
                    parent,
                    (AltiumSchHarnessConnector, AltiumSchSheetSymbol, AltiumSchPin),
                )
                else None
            ),
        )

        # Typed query views recompute from self.objects automatically.
        self._uncategorize_object(obj)
        self._detach_from_parent_relationships(obj)

        # Clear ownership flags on the detached object.
        self._discard_detached_object_state(obj)

        if refresh_pin_state:
            self._hydrate_pin_state_parameters()

        return True

    def add_component(
        self,
        lib_reference: str,
        designator: str = "U?",
        x: int = 0,
        y: int = 0,
        library_path: str = "*",
        orientation: int = 0,
        is_mirrored: bool = False,
        part_id: int = 1,
        part_count: int | None = None,
        display_mode: int = 0,
        display_mode_count: int = 1,
        designator_x: int = 0,
        designator_y: int = 100,
        comment_x: int = 0,
        comment_y: int = -100,
    ) -> AltiumSchComponent:
        """
        Add a placed component and return the live component record.
        """
        from .altium_record_sch__parameter import AltiumSchParameter
        from .altium_sch_enums import Rotation90
        from .altium_symbol_transform import generate_unique_id

        resolved_part_id = int(part_id)
        if resolved_part_id < 1:
            raise ValueError("part_id must be >= 1")
        resolved_part_count = (
            max(1, resolved_part_id) if part_count is None else int(part_count)
        )
        if resolved_part_count < 1:
            raise ValueError("part_count must be >= 1")
        if resolved_part_id > resolved_part_count:
            raise ValueError(
                f"part_id {resolved_part_id} exceeds part_count {resolved_part_count}"
            )
        resolved_display_mode_count = int(display_mode_count)
        if resolved_display_mode_count < 1:
            raise ValueError("display_mode_count must be >= 1")

        resolved_orientation = Rotation90(int(orientation))
        snapshot = self._capture_authoring_mutation_state()
        try:
            component = AltiumSchComponent()
            component.lib_reference = lib_reference
            component.library_path = library_path
            component.source_library_name = (
                Path(library_path).name if library_path != "*" else "*"
            )
            component.location = CoordPoint.from_mils(x, y)
            component.orientation = resolved_orientation
            component.is_mirrored = is_mirrored
            component.current_part_id = resolved_part_id
            component.part_count = resolved_part_count
            component.display_mode = int(display_mode)
            component.display_mode_count = resolved_display_mode_count
            component.unique_id = generate_unique_id()
            component._has_part_count = True
            component._has_current_part_id = True
            component._has_display_mode_count = True

            self.add_object(component)

            designator_record = AltiumSchDesignator()
            designator_record.text = designator
            designator_record.location = CoordPoint.from_mils(
                x + designator_x,
                y + designator_y,
            )
            designator_record.font_id = self.font_manager.get_or_create_font(
                font_name="Arial",
                font_size=12,
                bold=True,
            )
            designator_record.unique_id = generate_unique_id()
            self.add_object(designator_record, owner=component)

            comment_record = AltiumSchParameter()
            comment_record.name = "Comment"
            comment_record.text = "=Value"
            comment_record.location = CoordPoint.from_mils(
                x + comment_x,
                y + comment_y,
            )
            comment_record.font_id = self.font_manager.get_or_create_font(
                font_name="Arial",
                font_size=10,
                bold=False,
            )
            comment_record.unique_id = generate_unique_id()
            self.add_object(comment_record, owner=component)

            component.index_in_sheet = self._get_object_position(component)
            return component
        except Exception:
            self._restore_authoring_mutation_state(snapshot)
            raise

    def _resolve_pin_unique_id_font(self) -> int:
        if self.font_manager.sheet.font_id_count >= 1:
            return 1
        return self.font_manager.get_or_create_font("Times New Roman", 10)

    @staticmethod
    def _allocate_fresh_unique_id(used_ids: set[str]) -> str:
        fresh = _generate_available_unique_id(
            generate_sch_unique_id,
            lambda candidate: candidate in used_ids,
        )
        used_ids.add(fresh)
        return fresh

    @classmethod
    def _ensure_pin_has_unique_id(
        cls,
        pin: AltiumSchPin,
        used_ids: set[str],
    ) -> str:
        pin_uid = pin.unique_id or ""
        if pin_uid in {"", "$$$"}:
            pin_uid = cls._allocate_fresh_unique_id(used_ids)
            pin._update_unique_id(pin_uid)
        else:
            used_ids.add(pin_uid)
        return pin_uid

    @staticmethod
    def _build_pin_unique_id_parameter(
        pin: AltiumSchPin,
        pin_uid: str,
        param_uid: str,
        font_id: int,
    ) -> AltiumSchParameter:
        param = AltiumSchParameter()
        param.owner_part_id = -1
        param.location = CoordPoint(
            pin.location.x,
            pin.location.y,
            pin.location.x_frac,
            pin.location.y_frac,
        )
        param.color = TEXT_COLOR
        param.font_id = font_id
        param.is_hidden = True
        param.read_only_state = ReadOnlyState.NONE
        param.name = "PinUniqueId"
        param.text = pin_uid
        param.unique_id = param_uid
        return param

    def _pins_missing_pin_unique_id(
        self,
        component: AltiumSchComponent,
    ) -> list[AltiumSchPin]:
        pins_with_uid = {
            id(obj.parent)
            for obj in self.all_objects
            if isinstance(obj, AltiumSchParameter)
            and isinstance(getattr(obj, "parent", None), AltiumSchPin)
            and obj.name.casefold() == "pinuniqueid"
        }
        return [
            obj
            for obj in self.all_objects
            if isinstance(obj, AltiumSchPin)
            and getattr(obj, "parent", None) is component
            and not self._is_additional_component_descendant(obj)
            and id(obj) not in pins_with_uid
        ]

    def _attach_pin_unique_id_batch(
        self,
        missing_pins: list[AltiumSchPin],
        repaired_pins: list[tuple[AltiumSchPin, str | None]],
    ) -> list[AltiumSchParameter]:
        font_id = self._resolve_pin_unique_id_font()
        used_ids = {
            uid
            for obj in self.all_objects
            if isinstance(uid := getattr(obj, "unique_id", None), str) and uid
        }
        created: list[AltiumSchParameter] = []
        for pin in missing_pins:
            original_pin_uid = pin.unique_id
            pin_uid = self._ensure_pin_has_unique_id(pin, used_ids)
            if pin.unique_id != original_pin_uid:
                repaired_pins.append((pin, original_pin_uid))
            param_uid = self._allocate_fresh_unique_id(used_ids)
            param = self._build_pin_unique_id_parameter(
                pin, pin_uid, param_uid, font_id
            )
            self._mark_default_source_stream(param)
            self._prepare_record_for_schdoc(param)
            self._bind_schematic_object(param)
            self._attach_to_owner_relationships(param, pin)
            self._objects.append(param)
            self._set_managed_unique_id_lock(param, True)
            self._invalidate_structural_sync(
                param,
                root_index_dirty=False,
                index_owner=pin,
            )
            self._categorize_object(param)
            created.append(param)
        return created

    @public_api
    def ensure_pin_unique_id_parameters(
        self,
        component: AltiumSchComponent,
    ) -> list[AltiumSchParameter]:
        """Ensure each pin of an attached component owns a hidden PinUniqueId parameter.

        Pins that already own a ``PinUniqueId`` parameter (matched
        case-insensitively) are skipped. Missing or sentinel pin ``UniqueID``
        values are repaired before populating each parameter's ``Text``.
        Returns the newly created parameter records in pin stream order.
        """
        if not isinstance(component, AltiumSchComponent) or not any(
            obj is component for obj in self.all_objects
        ):
            raise ValueError(
                "component must be an AltiumSchComponent attached to this schematic document"
            )
        missing_pins = self._pins_missing_pin_unique_id(component)
        if not missing_pins:
            return []

        snapshot = self._capture_authoring_mutation_state()
        repaired_pins: list[tuple[AltiumSchPin, str | None]] = []
        try:
            created = self._attach_pin_unique_id_batch(missing_pins, repaired_pins)
            self._sync_component_group_objects(component)
            return created
        except Exception:
            for pin, original_pin_uid in repaired_pins:
                if original_pin_uid is None:
                    pin.unique_id = None
                else:
                    pin._update_unique_id(original_pin_uid)
            self._restore_authoring_mutation_state(snapshot)
            raise

    def add_component_from_library(
        self,
        library_path: str | Path,
        symbol_name: str,
        designator: str,
        x: int,
        y: int,
        orientation: int = 0,
        is_mirrored: bool = False,
        part_id: int = 1,
        display_mode: int = 0,
        *,
        include_pin_unique_id_parameters: bool = False,
    ) -> AltiumSchComponent:
        """
        Place a component from a SchLib symbol and return the live component record.

        A multi-part symbol is placed the way Altium stores it: the component
        carries the bodies and pins of every part plus the part-zero children
        (OwnerPartId 0, common to all parts, such as power pins), ``part_id``
        selects the shown part (CurrentPartId), and the stored PartCount is
        the number of parts plus one (part zero). When
        ``include_pin_unique_id_parameters`` is True, a hidden ``PinUniqueId``
        parameter is also created under every placed pin in DFS order.
        """
        from .altium_symbol_transform import generate_unique_id

        library_path = Path(library_path)
        if not library_path.exists():
            raise FileNotFoundError(f"Library not found: {library_path}")

        schlib = load_or_cache_schlib(self._schlib_cache, library_path)
        symbol, resolved_part_id, resolved_part_count, resolved_orientation = (
            self._resolve_library_component_selection(
                schlib,
                library_path,
                symbol_name,
                part_id,
                orientation,
            )
        )
        snapshot = self._capture_authoring_mutation_state()
        try:
            font_id_map = merge_schlib_fonts(self.font_manager, schlib)
            component = AltiumSchComponent()
            component.lib_reference = symbol_name
            component.library_path = str(library_path)
            component.source_library_name = library_path.name
            component.location = CoordPoint.from_mils(x, y)
            component.orientation = resolved_orientation
            component.is_mirrored = is_mirrored
            # Stored PartCount counts part zero: parts are 1..PartCount-1.
            component.part_count = resolved_part_count + 1
            component.current_part_id = resolved_part_id
            component.display_mode = display_mode
            component.display_mode_count = int(
                getattr(symbol, "display_mode_count", 1) or 1
            )
            component.unique_id = generate_unique_id()
            if getattr(symbol, "description", ""):
                component.component_description = str(symbol.description)
                component._has_component_description = True
            component._has_part_count = True
            component._has_current_part_id = True
            component._has_display_mode_count = True

            cloned_children = clone_symbol_children(
                symbol,
                component,
                designator=designator,
                font_id_map=font_id_map,
                target_font_manager=self.font_manager,
            )

            self.add_object(component)
            for child in cloned_children.ordered_children:
                self.add_object(child, owner=component)

            component.index_in_sheet = self._get_object_position(component)
            component.all_pin_count = len(component.pins)
            component._has_all_pin_count = True
            if include_pin_unique_id_parameters:
                self.ensure_pin_unique_id_parameters(component)
            return component
        except Exception:
            self._restore_authoring_mutation_state(snapshot)
            raise

    @staticmethod
    def _resolve_library_component_selection(
        schlib: "AltiumSchLib",
        library_path: Path,
        symbol_name: str,
        part_id: int,
        orientation: int,
    ) -> tuple["AltiumSymbol", int, int, "Rotation90"]:
        from .altium_sch_enums import Rotation90

        symbol = schlib.get_symbol(symbol_name)
        if symbol is None:
            available = [record.name for record in schlib.symbols]
            raise ValueError(
                f"Symbol '{symbol_name}' not found in {library_path}. "
                f"Available symbols: {available}"
            )

        resolved_part_id = int(part_id)
        if resolved_part_id < 1:
            raise ValueError("part_id must be >= 1")
        resolved_part_count = int(getattr(symbol, "part_count", 1) or 1)
        if resolved_part_id > resolved_part_count:
            raise ValueError(
                f"part_id {resolved_part_id} exceeds symbol part_count {resolved_part_count}"
            )
        return (
            symbol,
            resolved_part_id,
            resolved_part_count,
            Rotation90(int(orientation)),
        )

    def _capture_authoring_mutation_state(self) -> _SchAuthoringMutationSnapshot:
        manager = self.font_manager
        return _SchAuthoringMutationSnapshot(
            bounds_import_accessibility=self._bounds_import_accessibility.copy(),
            objects=tuple(self.all_objects),
            local_sync=self._capture_local_sync_state(),
            fonts=deepcopy(manager.sheet.fonts),
            font_id_count=manager.sheet.font_id_count,
        )

    def _restore_authoring_mutation_state(
        self,
        snapshot: _SchAuthoringMutationSnapshot,
    ) -> None:
        retained_ids = {id(obj) for obj in snapshot.objects}
        for obj in self.all_objects:
            if id(obj) not in retained_ids:
                self._discard_detached_object_state(obj)
        self._objects.clear()
        self._objects.extend(snapshot.objects)
        self._bounds_import_accessibility = snapshot.bounds_import_accessibility.copy()
        self._restore_local_sync_state(snapshot.local_sync)
        manager = self.font_manager
        manager.sheet.fonts.clear()
        manager.sheet.fonts.update(deepcopy(snapshot.fonts))
        manager.sheet.font_id_count = snapshot.font_id_count

    def _get_object_position(self, obj: Any) -> int | None:
        """
        Get the current position of an object in all_objects.
        """
        try:
            return self.all_objects.index(obj)
        except ValueError:
            return None

    def _categorize_object(self, obj: Any) -> None:
        """
        No-op: objects are already in self.objects.

                Type-specific access is now provided via properties.
                This method preserves the existing call surface but does not
                append (the caller already appends to self.objects).
        """

    def _uncategorize_object(self, obj: Any) -> None:
        """
        Remove object from the collection.

                Since this uses a single ObjectCollection, this just removes
                from self.objects.
        """
        if obj in self._objects:
            self._objects.remove(obj)

    def get_parameter(self, name: str) -> str | None:
        """
        Get document parameter value by name (case-insensitive).

        Args:
            name: Parameter name to look up

        Returns:
            Parameter text value, or None if not found
        """
        name_lower = name.lower()
        for param in self._document_parameters():
            if hasattr(param, "name") and param.name.lower() == name_lower:
                return param.text if hasattr(param, "text") else None
        return None

    def _document_parameters(self) -> Iterable[AltiumSchParameter]:
        """Iterate parameters owned by the schematic sheet itself."""
        for param in self.parameters:
            parent = getattr(param, "parent", None)
            if parent is self.sheet:
                yield param
                continue
            if parent is not None:
                continue
            identity = id(param)
            if identity in self._normalized_owner_refs:
                if self._is_document_owner_ref(self._normalized_owner_refs[identity]):
                    yield param
                continue
            owner_index = getattr(param, "owner_index", 0)
            if owner_index is None or int(owner_index) == 0:
                yield param

    def get_parameter_dict(self) -> dict[str, str]:
        """
        Get all document parameters as a dictionary.

        Returns:
            Dict mapping parameter names to their values
        """
        result = {}
        for param in self._document_parameters():
            if hasattr(param, "name") and hasattr(param, "text"):
                result[param.name] = param.text
        return result

    def get_template(self) -> AltiumSchTemplate | None:
        """
        Get the template object from the document.

        Template is stored as a top-level object with record type 39 (eTemplate).
        Its children contain the actual template graphics (polylines, labels,
        text frames, images) which are rendered when ShowTemplateGraphics=True.

        Returns:
            The template object, or None if no template exists.
        """
        for obj in self.all_objects:
            if isinstance(obj, AltiumSchTemplate):
                return obj
        return None

    def _template_child_objects(self, template: AltiumSchTemplate) -> list[object]:
        """
        Return records currently owned by a template object.
        """
        template_owner_indexes = {
            index
            for index in (
                self._get_object_position(template),
                getattr(template, "_record_index", None),
            )
            if isinstance(index, int) and index >= 0
        }

        def is_template_child(obj: object) -> bool:
            if obj is template:
                return False
            if getattr(obj, "parent", None) is template:
                return True
            owner_index = getattr(obj, "owner_index", None)
            owner_index_int = _optional_int(owner_index)
            return (
                owner_index_int is not None
                and owner_index_int in template_owner_indexes
            )

        return [obj for obj in list(self.all_objects) if is_template_child(obj)]

    @staticmethod
    def _is_top_level_parameter(obj: object) -> bool:
        """
        Return whether a parameter is sheet/document-level instead of owned.
        """
        if not isinstance(obj, AltiumSchParameter):
            return False
        if getattr(obj, "parent", None) is not None:
            return False
        owner_index = getattr(obj, "owner_index", 0)
        try:
            return int(owner_index) <= 0
        except (TypeError, ValueError):
            return False

    @staticmethod
    def _clone_detached_schematic_object(obj: object) -> object:
        """
        Clone a source record and remove document-specific owner/index state.
        """
        cloned = deepcopy(obj)
        AltiumSchDoc._clear_detached_object_state(cloned)
        if hasattr(cloned, "_record_index"):
            _as_dynamic(cloned)._record_index = None
        if hasattr(cloned, "_raw_record_index"):
            _as_dynamic(cloned)._raw_record_index = None
        return cloned

    def _merge_template_fonts(self, template_doc: "AltiumSchDoc") -> dict[int, int]:
        """
        Merge template font table entries into this document and return ID map.
        """
        font_id_map: dict[int, int] = {}
        if self.sheet is None or template_doc.sheet is None:
            return font_id_map

        for source_id, font_data in template_doc.sheet.fonts.items():
            target_id = self.font_manager.get_or_create_font(
                font_name=font_data.get("name", "Times New Roman"),
                font_size=font_data.get("size", 10),
                bold=font_data.get("bold", False),
                italic=font_data.get("italic", False),
                rotation=font_data.get("rotation", 0),
                underline=font_data.get("underline", False),
                strikeout=font_data.get("strikeout", False),
            )
            font_id_map[int(source_id)] = target_id
        return font_id_map

    def _apply_template_visual_sheet_settings(
        self,
        template_doc: "AltiumSchDoc",
        font_id_map: dict[int, int],
    ) -> None:
        """
        Copy opt-in visual sheet context from a SchDot into this document.
        """
        if self.sheet is None:
            raise ValueError("apply_template requires a schematic sheet record")
        if template_doc.sheet is None:
            return

        source = template_doc.sheet
        target = self.sheet
        visual_attrs = (
            "sheet_style",
            "use_custom_sheet",
            "custom_x",
            "custom_y",
            "custom_x_zones",
            "custom_y_zones",
            "custom_margin_width",
            "border_on",
            "title_block_on",
            "reference_zones_on",
            "reference_zone_style",
            "document_border_style",
            "workspace_orientation",
            "display_unit",
            "snap_grid_on",
            "snap_grid_size",
            "visible_grid_on",
            "visible_grid_size",
            "hot_spot_grid_on",
            "hot_spot_grid_size",
            "hot_spot_grid_size_frac",
            "color",
            "area_color",
            "sheet_number_space_size",
        )
        for attr in visual_attrs:
            if hasattr(source, attr):
                setattr(target, attr, deepcopy(getattr(source, attr)))

        for flag in (
            "_has_custom_x_zones",
            "_has_custom_y_zones",
            "_has_custom_margin_width",
        ):
            setattr(target, flag, bool(getattr(source, flag, False)))

        source_system_font = int(getattr(source, "system_font", 0) or 0)
        if source_system_font in font_id_map:
            target.system_font = font_id_map[source_system_font]

    def _template_content_from_document(
        self,
        template_doc: "AltiumSchDoc",
        template_filename: str,
    ) -> tuple[AltiumSchTemplate, list[object], list[AltiumSchParameter]]:
        """
        Extract the container, visual children, and document parameters from SchDot.
        """
        source_template = template_doc.get_template()
        if source_template is None:
            template = AltiumSchTemplate()
            source_children = [
                obj
                for obj in template_doc.all_objects
                if obj is not template_doc.sheet
                and not isinstance(obj, AltiumSchParameter)
            ]
        else:
            cloned_template = self._clone_detached_schematic_object(source_template)
            if not isinstance(cloned_template, AltiumSchTemplate):
                raise TypeError("template clone did not produce an AltiumSchTemplate")
            template = cloned_template
            source_children = template_doc._template_child_objects(source_template)

        template.filename = template_filename
        template._has_filename = True

        child_objects: list[object] = []
        for source_child in source_children:
            child = self._clone_detached_schematic_object(source_child)
            if (
                isinstance(child, AltiumSchImage)
                and child.filename
                and not child.image_data
            ):
                child.image_data = template_doc.embedded_images.get(child.filename)
            child_objects.append(child)

        template_parameters: list[AltiumSchParameter] = []
        for obj in template_doc.all_objects:
            if not self._is_top_level_parameter(obj):
                continue
            parameter = self._clone_detached_schematic_object(obj)
            if not isinstance(parameter, AltiumSchParameter):
                raise TypeError("template parameter clone changed record type")
            template_parameters.append(parameter)
        return template, child_objects, template_parameters

    def _existing_top_level_parameter_names(self) -> set[str]:
        """
        Return lower-case sheet/document-level parameter names already present.
        """
        names: set[str] = set()
        for param in self.parameters:
            if not self._is_top_level_parameter(param):
                continue
            name = getattr(param, "name", "")
            if name:
                names.add(str(name).lower())
        return names

    def _merge_missing_template_parameters(
        self,
        source_parameters: list[AltiumSchParameter],
        font_id_map: dict[int, int],
    ) -> int:
        """
        Add missing SchDot document parameters without overwriting target values.
        """
        existing_names = self._existing_top_level_parameter_names()
        inserted_count = 0
        for source_param in source_parameters:
            name = str(getattr(source_param, "name", "") or "")
            if not name:
                continue
            key = name.lower()
            if key in existing_names:
                continue
            param = self._clone_detached_schematic_object(source_param)
            remap_font_ids(param, font_id_map)
            self.add_object(param)
            existing_names.add(key)
            inserted_count += 1
        return inserted_count

    def clear_template(self) -> int:
        """
        Remove the schematic template and all template-owned objects.

        This removes the `AltiumSchTemplate` record, child graphics/text/images
        whose owner is the template, and sheet-level template metadata such as
        `TemplateFileName` and `ShowTemplateGraphics`. Template-owned embedded
        image storage is resynchronized immediately after removal.

        Returns:
            Number of records removed, including the template record itself.
            Returns 0 when the document has no template record.
        """
        templates = [
            obj for obj in self.all_objects if isinstance(obj, AltiumSchTemplate)
        ]
        if not templates:
            if self.sheet is not None:
                self.sheet.clear_template_references()
            return 0

        template_children = {
            id(child): child
            for template in templates
            for child in self._template_child_objects(template)
        }

        removed_count = 0
        for obj in reversed(list(self.all_objects)):
            if id(obj) not in template_children:
                continue
            if self.remove_object(obj):
                removed_count += 1
        for template in reversed(templates):
            if template in self.all_objects and self.remove_object(template):
                removed_count += 1

        if self.sheet is not None:
            self.sheet.clear_template_references()
        self._sync_embedded_images_from_objects()
        return removed_count

    def apply_template(
        self,
        template_path: str | Path,
        *,
        clear_existing: bool = True,
        merge_parameters: bool = True,
        template_filename: str | Path | None = None,
        apply_visual_sheet_settings: bool = False,
    ) -> int:
        """
        Apply a schematic `.SchDot` template to this document.

        The `.SchDot` file is parsed as a normal schematic, because Altium uses
        the same binary format for `.SchDoc` and `.SchDot`. Existing template
        graphics are cleared by default, the new template content is inserted
        after the sheet record, template font IDs are remapped into this
        document's font table, and sheet-level template metadata is updated.

        Args:
            template_path: Path to the `.SchDot` template file.
            clear_existing: If True, clear the current template before applying.
            merge_parameters: If True, add missing document-level parameters
                from the template without overwriting existing target values.
            template_filename: Optional filename/path to store in the SchDoc
                template metadata. If omitted, stores ``template_path`` exactly
                as passed after normal ``Path`` string conversion.
            apply_visual_sheet_settings: If True, copy visual sheet settings
                such as sheet size/style, grids, colors, border/title-zone
                settings, display unit, and remapped system font from the
                template document.

        Returns:
            Number of records inserted, including the template container,
            template-owned children, and any newly added document parameters.
        """
        if self.sheet is None:
            raise ValueError("apply_template requires a schematic sheet record")

        resolved_template_path = Path(template_path)
        if not resolved_template_path.exists():
            raise FileNotFoundError(f"Template not found: {resolved_template_path}")

        template_doc = AltiumSchDoc(resolved_template_path)
        stored_template_filename = str(
            template_filename
            if template_filename is not None
            else resolved_template_path
        )
        prepared = self._template_content_from_document(
            template_doc,
            stored_template_filename,
        )
        existing_templates = [
            obj for obj in self.all_objects if isinstance(obj, AltiumSchTemplate)
        ]
        if not clear_existing and len(existing_templates) > 1:
            raise ValueError(
                "apply_template(clear_existing=False) requires at most one "
                "existing template container"
            )

        staged, object_map = self._clone_for_staging()
        inserted_count = staged._apply_prepared_template(
            template_doc,
            prepared,
            clear_existing=clear_existing,
            merge_parameters=merge_parameters,
            stored_template_filename=stored_template_filename,
            apply_visual_sheet_settings=apply_visual_sheet_settings,
        )
        self._commit_authoring_candidate(staged, object_map)
        return inserted_count

    def _apply_prepared_template(
        self,
        template_doc: "AltiumSchDoc",
        prepared: tuple[AltiumSchTemplate, list[object], list[AltiumSchParameter]],
        *,
        clear_existing: bool,
        merge_parameters: bool,
        stored_template_filename: str,
        apply_visual_sheet_settings: bool,
    ) -> int:
        """Apply fully loaded template content to a private candidate document."""
        sheet = self.sheet
        if sheet is None:
            raise ValueError("template candidate requires a schematic sheet record")
        if clear_existing:
            self.clear_template()

        existing_templates = [
            obj for obj in self.all_objects if isinstance(obj, AltiumSchTemplate)
        ]
        if len(existing_templates) > 1:
            raise ValueError("candidate contains multiple template containers")

        font_id_map = self._merge_template_fonts(template_doc)
        if apply_visual_sheet_settings:
            self._apply_template_visual_sheet_settings(template_doc, font_id_map)

        prepared_template, child_objects, source_parameters = prepared
        if existing_templates:
            template = existing_templates[0]
            template.filename = stored_template_filename
            template._has_filename = True
            current_children = self._template_child_objects(template)
            insert_index = (
                max(
                    [self.all_objects.index(template)]
                    + [self.all_objects.index(child) for child in current_children]
                )
                + 1
            )
            inserted_count = 0
        else:
            template = prepared_template
            insert_index = self.all_objects.index(self.sheet) + 1
            self.insert_object(template, insert_index)
            insert_index += 1
            inserted_count = 1

        for child in child_objects:
            remap_font_ids(child, font_id_map)
            self.insert_object(child, insert_index, owner=template)
            insert_index += 1
            inserted_count += 1

        if merge_parameters:
            inserted_count += self._merge_missing_template_parameters(
                source_parameters,
                font_id_map,
            )

        sheet.clear_template_references()
        sheet.show_template_graphics = True
        sheet.template_filename = stored_template_filename
        self._sync_embedded_images_from_objects()
        return inserted_count

    def extract_template(
        self,
        output_path: str | Path,
        *,
        include_parameters: bool = True,
    ) -> int:
        """
        Extract the embedded schematic template to a standalone `.SchDot` file.

        The output `.SchDot` is written as a normal schematic-template document:
        the sheet record is copied from the source schematic with template
        metadata cleared, template-owned visual objects are unwrapped back to
        top-level objects, and embedded image storage is copied from the image
        records. This is the inverse of `apply_template()` for template
        graphics.

        Args:
            output_path: Destination `.SchDot` path.
            include_parameters: If True, copy document-level parameters from
                the source schematic into the output template file.

        Returns:
            Number of records extracted, excluding the sheet record.

        Raises:
            ValueError: If the document has no sheet or no embedded template.
        """
        if self.sheet is None:
            raise ValueError("extract_template requires a schematic sheet record")

        template = self.get_template()
        if template is None:
            raise ValueError("extract_template requires an embedded template record")

        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)

        template_doc = AltiumSchDoc(create_sheet=False)
        sheet = deepcopy(self.sheet)
        sheet.clear_template_references()
        sheet.owner_index = 0
        sheet.index_in_sheet = -1
        sheet.parent = None
        if hasattr(sheet, "_bound_schematic_context"):
            sheet._bound_schematic_context = None
        template_doc.sheet = sheet
        template_doc._objects.append(sheet)
        template_doc._file_unique_id = self._file_unique_id

        extracted_count = 0
        if include_parameters:
            for source_param in self.all_objects:
                if not self._is_top_level_parameter(source_param):
                    continue
                param = self._clone_detached_schematic_object(source_param)
                template_doc.add_object(param)
                extracted_count += 1

        for source_child in self._template_child_objects(template):
            child = self._clone_detached_schematic_object(source_child)
            if (
                isinstance(child, AltiumSchImage)
                and child.filename
                and not child.image_data
            ):
                child.image_data = self.embedded_images.get(child.filename)
            template_doc.add_object(child)
            extracted_count += 1

        template_doc._sync_embedded_images_from_objects()
        template_doc.save(output_path)
        return extracted_count

    def get_summary(self) -> str:
        """
        Get a summary string of the schematic contents.

        Returns:
            Multi-line summary string
        """
        lines = []
        lines.append(
            f"SchDoc File: {self.filepath.name if self.filepath else 'Unknown'}"
        )

        if self.sheet:
            lines.append(f"  Sheet: {self.sheet.sheet_name or 'Unnamed'}")
            lines.append(
                f"  Size: {self.sheet.custom_x} x {self.sheet.custom_y} (style={self.sheet.sheet_style})"
            )
            lines.append(f"  Fonts: {self.sheet.font_id_count}")

        lines.append("\nObjects:")
        lines.append(f"  Components: {len(self.components)}")
        lines.append(f"  Wires: {len(self.wires)}")
        lines.append(f"  Buses: {len(self.buses)}")
        lines.append(f"  Net Labels: {len(self.net_labels)}")
        lines.append(f"  Power Ports: {len(self.power_ports)}")
        lines.append(f"  Cross-Sheet Connectors: {len(self.cross_sheet_connectors)}")
        lines.append(f"  Junctions: {len(self.junctions)}")
        lines.append(f"  Ports: {len(self.ports)}")
        lines.append(f"  Sheet Symbols: {len(self.sheet_symbols)}")
        lines.append(f"  Sheet Entries: {len(self.sheet_entries)}")
        lines.append(f"  Labels: {len(self.labels)}")
        lines.append(f"  Graphics: {len(self.graphics)}")
        lines.append(f"  Images: {len(self.images)}")
        lines.append(f"  Embedded Images: {len(self.embedded_images)}")
        lines.append(f"\nTotal Objects: {len(self.all_objects)}")

        return "\n".join(lines)

    def _source_object_index(self, source_object: object) -> int | None:
        # Use the authoritative store directly: the all_objects live view
        # re-filters the whole store on every len()/index access, which made
        # this per-record helper quadratic across a render (public issue 60).
        objects = self._objects
        cached_position = self._geometry_source_positions.get(id(source_object))
        if (
            cached_position is not None
            and 0 <= cached_position < len(objects)
            and objects[cached_position] is source_object
        ):
            return cached_position
        record_index = _optional_int(getattr(source_object, "_record_index", None))
        if (
            record_index is not None
            and 0 <= record_index < len(objects)
            and objects[record_index] is source_object
        ):
            return record_index
        return next(
            (
                position
                for position, candidate in enumerate(objects)
                if candidate is source_object
            ),
            None,
        )

    def _refresh_harness_bundle_field_identities(
        self, source_admission: _SourceAdmission = _SourceAdmission()
    ) -> None:
        from .altium_sch_paint_order import (
            _harness_bundle_field_role,
        )

        for source_object in source_admission.admitted(self.all_objects):
            if type(source_admission.parent(source_object)) is AltiumSchHarnessBundle:
                role = _harness_bundle_field_role(source_object)
                if role is not None:
                    _as_dynamic(
                        source_object
                    )._harness_bundle_field_candidate_role = role
        selected_fields = self._selected_harness_bundle_fields(
            tuple(source_admission.admitted(self.all_objects)), source_admission
        )
        selected_with_roles: list[tuple[object, str]] = []
        for field in selected_fields:
            role = _harness_bundle_field_role(field)
            if role is not None:
                selected_with_roles.append((field, role))
        for source_object in source_admission.admitted(self.all_objects):
            if hasattr(source_object, "_harness_bundle_field_role"):
                delattr(source_object, "_harness_bundle_field_role")
        for field, role in selected_with_roles:
            _as_dynamic(field)._harness_bundle_field_role = role
            if role == "length" and isinstance(field, AltiumSchParameter):
                field.name = "Length"

    @staticmethod
    def _selected_harness_bundle_fields(
        source_objects: Collection[object],
        source_admission: _SourceAdmission = _SourceAdmission(),
    ) -> tuple[object, ...]:
        from .altium_sch_paint_order import _harness_bundle_field_objects

        children_by_bundle: dict[int, list[object]] = {}
        for source_object in source_objects:
            parent = source_admission.parent(source_object)
            if type(parent) is AltiumSchHarnessBundle:
                children_by_bundle.setdefault(id(parent), []).append(source_object)
        selected: list[object] = []
        for children in children_by_bundle.values():
            selected.extend(_harness_bundle_field_objects(children))
        return tuple(selected)

    def _build_source_ownership_state(
        self, geometry_ctx: Any
    ) -> _SchSourceOwnershipState:
        """
        Collect ownership and multipart component metadata for geometry export.
        """
        from ._sch_source_projection import _logical_component_suffix_ids
        from itertools import chain

        template_obj = next(
            (
                obj
                for obj in geometry_ctx._source_admission.admitted(
                    geometry_ctx._source_admission.source_objects
                )
                if isinstance(obj, AltiumSchTemplate)
            ),
            None,
        )
        template_idx_raw = (
            getattr(template_obj, "_record_index", None)
            if template_obj is not None
            else None
        )
        try:
            template_idx = (
                int(template_idx_raw) if template_idx_raw is not None else None
            )
        except (TypeError, ValueError):
            template_idx = None

        show_template_graphics = bool(self.sheet and self.sheet.show_template_graphics)
        multipart_suffix_component_ids = _logical_component_suffix_ids(
            chain(
                geometry_ctx._source_admission.admitted(
                    geometry_ctx._source_admission.source_objects
                ),
                chain.from_iterable(
                    geometry_ctx._source_admission.admitted(
                        comp.children
                        or chain(comp.graphics, comp.pins, comp.parameters)
                    )
                    for comp in geometry_ctx._source_admission.admitted(self.components)
                ),
            ),
            geometry_ctx._source_admission.admitted(self.components),
        )

        component_owner_indexes: set[int] = set()
        pin_owner_indexes: set[int] = set()
        for index, obj in enumerate(
            geometry_ctx._source_admission.source_objects, start=1
        ):
            if isinstance(obj, AltiumSchComponent):
                component_owner_indexes.add(index)
                for attr_name in ("_record_index", "index_in_sheet"):
                    attr_value = getattr(obj, attr_name, None)
                    if attr_value is None:
                        continue
                    try:
                        component_owner_indexes.add(int(attr_value))
                    except (TypeError, ValueError):
                        continue
            elif isinstance(obj, AltiumSchPin):
                pin_owner_indexes.add(index)
                attr_value = getattr(obj, "_record_index", None)
                if attr_value is None:
                    continue
                try:
                    pin_owner_indexes.add(int(attr_value))
                except (TypeError, ValueError):
                    continue

        return _SchSourceOwnershipState(
            template_obj=template_obj,
            template_idx=template_idx,
            show_template_graphics=show_template_graphics,
            multipart_suffix_component_ids=multipart_suffix_component_ids,
            component_owner_indexes=component_owner_indexes,
            pin_owner_indexes=pin_owner_indexes,
            source_admission=geometry_ctx._source_admission,
        )

    @staticmethod
    def _component_render_parameters(
        component: AltiumSchComponent,
        admission: _SourceAdmission,
    ) -> list[AltiumSchParameter]:
        children = (
            component._projected_and_legacy_geometry_children(admission)
            if admission.parent_by_source_id is not None
            else component.children or component.parameters
        )
        return [
            child
            for child in admission.admitted(children)
            if isinstance(child, AltiumSchParameter)
        ]

    def _prepare_project_component_bounds(
        self,
        geometry_ctx: _PaintSourceContext,
        project_states: Mapping[int, _ComponentProjectRenderState],
    ) -> _PreparedProjectComponentBounds | None:
        if not any(state.variation_kind == 1 for state in project_states.values()):
            return None
        from functools import partial

        from ._altium_sch_bounds_accessibility import (
            _build_captured_bounds_accessibility_index,
        )
        from ._altium_sch_bounds_source_tree import _build_bounds_document_owner_index
        from ._altium_sch_bounds_traversal import _build_bounds_traversal_index
        from ._altium_sch_component_bounds import _portable_string_bounds
        from ._altium_sch_component_bounds_query import (
            _ComponentBoundsQueries,
        )

        sources = tuple(geometry_ctx._source_admission.source_objects)
        parents = geometry_ctx._source_admission.parent_by_source_id
        if parents is None:
            parents = {
                id(source): getattr(source, "parent", None) for source in sources
            }
        tree = _build_bounds_source_tree(sources, parents, max_sources=len(sources))
        traversal = _build_bounds_traversal_index(tree)
        accessibility = _build_captured_bounds_accessibility_index(
            tree, self._bounds_import_accessibility
        )
        labels, parameter_sets = self._project_bounds_text_captures(
            sources, geometry_ctx
        )
        document_states = self._project_bounds_document_states(sources)
        document_owners = _build_bounds_document_owner_index(
            tree,
            tree.parents,
            document_states,
            max_sources=len(sources),
        )
        query = _ComponentBoundsQueries(
            traversal,
            accessibility,
            document_owners=document_owners,
            label_text=labels,
            parameter_set_text=parameter_sets,
            measure_text=partial(_portable_string_bounds, geometry_ctx),
        )
        return _PreparedProjectComponentBounds(
            query,
            {id(source): index for index, source in enumerate(sources)},
        )

    @staticmethod
    def _project_bounds_text_captures(
        sources: tuple[object, ...],
        geometry_ctx: _PaintSourceContext,
    ) -> tuple[dict[int, _BoundsLabelText], dict[int, _BoundsParameterSetText]]:
        from ._altium_sch_component_bounds_query import (
            _BoundsLabelText,
            _BoundsParameterSetText,
        )

        labels = {
            index: _BoundsLabelText(
                source,
                geometry_ctx.substitute_parameters(source.text),
                int(source.font_id),
                None,
            )
            for index, source in enumerate(sources)
            if type(source) is AltiumSchLabel
        }
        parameter_sets = {
            index: _BoundsParameterSetText(
                source,
                source._get_display_string(geometry_ctx),
            )
            for index, source in enumerate(sources)
            if type(source) is AltiumSchParameterSet
        }
        return labels, parameter_sets

    def _project_bounds_document_states(
        self, sources: tuple[object, ...]
    ) -> dict[int, _BoundsDocumentOwnerState]:
        from ._altium_sch_bounds_source_tree import _BoundsDocumentOwnerState

        return {
            index: _BoundsDocumentOwnerState(source, True, True)
            for index, source in enumerate(sources)
            if source is self.sheet
        }

    def _apply_component_project_render_state(
        self,
        component: AltiumSchComponent,
        component_ctx: _PaintSourceContext,
        state: _ComponentProjectRenderState,
        bounds_state: _PreparedProjectComponentBounds | None,
    ) -> _PaintSourceContext:
        from ._altium_sch_component_overlay import (
            _ComponentDrawingColorState,
            _ComponentOverlayCapture,
            _component_overlay_palette,
        )
        from ._altium_sch_component_variant import _ComponentVariantCapture

        if state.source is not component:
            raise ValueError("component project state has a different source")
        prepared = component_ctx.copy()
        prepared._parameter_render_overrides = state.parameter_overrides
        if state.has_variant_component:
            alternate_context = prepared
            if state.alternate_document is not None:
                alternate_context = prepared.copy()
                alternate_context.font_manager = state.alternate_document.font_manager
                alternate_context._source_admission = (
                    state.alternate_document._prepare_render_source_admission()
                )
            prepared._component_variant_capture = _ComponentVariantCapture(
                source=component,
                has_variant_component=True,
                alternate=state.alternate,
                is_multi_variant_export=False,
                document_show_alternate_symbols=state.show_alternate_symbols,
                project_show_alternate_symbols=state.show_alternate_symbols,
                alternate_context=alternate_context,
            )
        if state.variation_kind != 1:
            return prepared
        if bounds_state is None:
            raise RuntimeError("not-fitted component bounds were not prepared")
        root = bounds_state.index_by_source_id.get(id(component))
        if root is None:
            raise ValueError("not-fitted component is outside the bounds source tree")
        colors, primitive_color = _component_overlay_palette(
            prepared,
            _ComponentDrawingColorState(
                owner_document_present=True,
                _draw_disabled=False,
                _draw_dimmed=False,
                _draw_compilation_masked=prepared.component_compile_masked is True,
                _draw_editable_in_current_view=True,
            ),
        )
        prepared._component_overlay_capture = _ComponentOverlayCapture(
            source=component,
            missing=False,
            variant_option_present=True,
            graphics="cross",
            use_text=False,
            bounds=bounds_state.query.calculate(root),
            colors=colors,
            primitive_color=primitive_color,
        )
        return prepared

    @staticmethod
    def _component_designator_record(
        source_parameters: Iterable[AltiumSchParameter],
    ) -> AltiumSchDesignator | None:
        return next(
            (
                parameter
                for parameter in source_parameters
                if isinstance(parameter, AltiumSchDesignator)
            ),
            None,
        )

    @staticmethod
    def _component_designator_override_keys(
        component: AltiumSchComponent,
        designator: AltiumSchDesignator,
    ) -> tuple[str, ...]:
        keys: list[str] = []
        if designator.unique_id:
            keys.append(str(designator.unique_id))
        if component.unique_id:
            keys.append(f"component:{component.unique_id}:designator")
        return tuple(keys)

    @staticmethod
    def _logical_designator_display(
        designator: AltiumSchDesignator,
        component_ctx: _PaintSourceContext,
        component_parameters: Mapping[str, str],
    ) -> str:
        from .altium_netlist_common import _evaluate_altium_expression

        display = str(designator.text or "")
        if not display.startswith("="):
            return display
        parameters = dict(component_ctx.project_parameters)
        parameters.update(component_parameters)
        return _evaluate_altium_expression(display[1:], parameters)

    @staticmethod
    def _managed_component_part_suffix(
        component: AltiumSchComponent,
        component_ctx: _PaintSourceContext,
        *,
        show_multipart_suffix: bool,
    ) -> str:
        from .altium_netlist_common import _component_part_alpha_suffix

        if not show_multipart_suffix or component.part_count <= 2:
            return ""
        method = component_ctx.options.multipart_naming_method
        if type(method) is not int or method not in (0, 1):
            raise ValueError("multipart naming method must be 0 or 1")
        separator = component_ctx.options.multipart_separator
        if not isinstance(separator, str):
            raise ValueError("multipart separator must be a string")
        if method != 0:
            return f"{separator}{component.current_part_id}"
        return _component_part_alpha_suffix(
            part_count=component.part_count - 1,
            current_part_id=component.current_part_id,
        )

    @classmethod
    def _with_component_designator_display(
        cls,
        component: AltiumSchComponent,
        component_ctx: _PaintSourceContext,
        source_parameters: list[AltiumSchParameter],
        component_parameters: Mapping[str, str],
        *,
        show_multipart_suffix: bool,
    ) -> _PaintSourceContext:
        designator = cls._component_designator_record(source_parameters)
        if designator is None:
            return component_ctx
        keys = cls._component_designator_override_keys(component, designator)
        override = _first_keyed(component_ctx.designator_text_overrides, keys)
        display = cls._logical_designator_display(
            designator, component_ctx, component_parameters
        ) + cls._managed_component_part_suffix(
            component,
            component_ctx,
            show_multipart_suffix=show_multipart_suffix,
        )
        superscript = cls._designator_superscript(
            component_ctx, keys, display, override
        )
        relabel = override is None and display != designator.text
        if not relabel and superscript is None:
            return component_ctx
        prepared = component_ctx.copy()
        if relabel:
            prepared.designator_text_overrides = dict(
                component_ctx.designator_text_overrides
            ) | {key: display for key in keys}
        if superscript is not None:
            prepared._designator_superscripts = dict(
                component_ctx._designator_superscripts
            ) | {key: superscript for key in keys}
        return prepared

    @staticmethod
    def _designator_superscript(
        component_ctx: _PaintSourceContext,
        keys: tuple[str, ...],
        logical_display: str,
        physical_display: str | None,
    ) -> str | None:
        """Return the other project view's designator, as Altium shows it.

        A physical page shows the logical designator. A logical sheet shows
        its part's physical designator, or the first one followed by ", ..."
        when the sheet is placed more than once.
        """
        shown = logical_display
        if component_ctx._designator_superscript_logical:
            candidate = logical_display
            shown = physical_display or logical_display
        else:
            texts = _first_keyed(component_ctx._designator_physical_texts, keys) or ()
            candidate = f"{texts[0]}, ..." if len(texts) > 1 else "".join(texts)
        # Altium's default Smart mode hides a superscript that matches the
        # displayed text, ignoring case.
        if not candidate or candidate.upper() == shown.upper():
            return None
        return candidate

    @staticmethod
    def _hierarchy_geometry_children(
        owner: AltiumSchHarnessConnector | AltiumSchSheetSymbol,
        admission: _SourceAdmission,
    ) -> list[object]:
        from ._sch_source_projection import _hierarchy_render_children

        return _hierarchy_render_children(owner, admission)

    @staticmethod
    def _eligible_harness_layout_source_objects(
        source_objects: Collection[object],
        eligible_source_ids: Collection[int] | None,
    ) -> tuple[object, ...]:
        if eligible_source_ids is None:
            return tuple(source_objects)
        eligible_ids = frozenset(eligible_source_ids)
        return tuple(
            source_object
            for source_object in source_objects
            if id(source_object) in eligible_ids
        )

    @staticmethod
    def _harness_bundle_children(
        source_objects: Collection[object],
    ) -> dict[int, tuple[object, ...]]:
        indexed = AltiumSchDoc._harness_layout_owner_children(source_objects)
        bundle_ids = {
            id(source_object)
            for source_object in source_objects
            if type(source_object) is AltiumSchHarnessBundle
        }
        return {
            owner_id: children
            for owner_id, children in indexed.items()
            if owner_id in bundle_ids
        }

    @staticmethod
    def _harness_layout_owner_children(
        source_objects: Collection[object],
        parent_by_source_id: Mapping[int, object | None] | None = None,
    ) -> dict[int, tuple[object, ...]]:
        from .altium_sch_paint_order import order_harness_layout_children_by_source

        owners = {
            id(source_object): source_object
            for source_object in source_objects
            if type(source_object)
            in (
                *HARNESS_LAYOUT_DRAW_WITH_CHILDREN_TYPES,
                *HARNESS_LAYOUT_CHILD_CONTAINER_TYPES,
            )
        }
        children: dict[int, list[object]] = {}
        for source_object in source_objects:
            parent = (
                parent_by_source_id[id(source_object)]
                if parent_by_source_id is not None
                and id(source_object) in parent_by_source_id
                else getattr(source_object, "parent", None)
            )
            parent_id = id(parent)
            owner = owners.get(parent_id)
            if AltiumSchDoc._is_modeled_harness_owner_child(owner, source_object):
                children.setdefault(parent_id, []).append(source_object)
        return {
            parent_id: tuple(
                order_harness_layout_children_by_source(
                    owners[parent_id], items, parent_by_source_id=parent_by_source_id
                )
            )
            for parent_id, items in children.items()
        }

    def _harness_layout_root_reachable_owners(
        self,
        source_objects: Collection[object],
        owner_children: Mapping[int, tuple[object, ...]],
    ) -> tuple[object, ...]:
        roots = [
            source_object
            for source_object in source_objects
            if type(source_object) in HARNESS_LAYOUT_DRAW_WITH_CHILDREN_TYPES
            and self._harness_layout_parent(source_object) is None
        ]
        ordered: list[object] = []
        seen: set[int] = set()
        stack = list(reversed(roots))
        while stack:
            owner = stack.pop()
            owner_id = id(owner)
            if owner_id in seen:
                continue
            seen.add(owner_id)
            ordered.append(owner)
            nested = [
                child
                for child in owner_children.get(owner_id, ())
                if type(child) in HARNESS_LAYOUT_DRAW_WITH_CHILDREN_TYPES
            ]
            stack.extend(reversed(nested))
        return tuple(ordered)

    def _harness_layout_parent(self, source_object: object) -> object | None:
        parent_by_id = self._geometry_parent_by_source_id
        if parent_by_id is not None and id(source_object) in parent_by_id:
            return parent_by_id[id(source_object)]
        return getattr(source_object, "parent", None)

    @staticmethod
    def _is_modeled_harness_owner_child(owner: object, child: object) -> bool:
        from .altium_sch_paint_order import _harness_named_owner_field_role

        if not isinstance(child, SchPrimitive):
            return False
        if type(owner) is AltiumSchHarnessConnector:
            return type(child) in (AltiumSchHarnessEntry, AltiumSchHarnessType)
        if type(owner) is AltiumSchSheetSymbol:
            return type(child) in (
                AltiumSchFileName,
                AltiumSchSheetEntry,
                AltiumSchSheetName,
            )
        if type(owner) not in HARNESS_LAYOUT_DRAW_WITH_CHILDREN_TYPES:
            return False
        if isinstance(child, AltiumSchImageParameter):
            return type(owner) is AltiumSchHarnessLayoutConnectionPoint
        return (
            child.record_type in HARNESS_LAYOUT_SPATIAL_CHILD_RECORD_TYPES
            or _harness_named_owner_field_role(owner, child) is not None
        )

    def _shadowed_harness_bundle_field_ids(
        self,
        source_objects: Collection[object],
    ) -> set[int]:
        from .altium_sch_paint_order import _harness_bundle_field_role

        selected_ids = {
            id(field)
            for field in self._selected_harness_bundle_fields_for_render(source_objects)
        }
        return {
            id(source_object)
            for source_object in source_objects
            if type(self._harness_layout_parent(source_object))
            is AltiumSchHarnessBundle
            and _harness_bundle_field_role(source_object) is not None
            and id(source_object) not in selected_ids
        }

    def _shadowed_harness_owner_field_ids(
        self,
        source_objects: Collection[object],
    ) -> set[int]:
        shadowed = self._shadowed_harness_bundle_field_ids(source_objects)
        children_by_owner: dict[int, list[object]] = {}
        for source_object in source_objects:
            parent = self._harness_layout_parent(source_object)
            if type(parent) in {
                AltiumSchHarnessConnector,
                AltiumSchHarnessLayoutConnectionPoint,
                AltiumSchHarnessLayoutCovering,
                AltiumSchHarnessLayoutLabel,
                AltiumSchHarnessSplice,
                AltiumSchSheetSymbol,
            }:
                children_by_owner.setdefault(id(parent), []).append(source_object)
        for children in children_by_owner.values():
            owner = self._harness_layout_parent(children[0])
            shadowed.update(
                self._shadowed_harness_fields_for_owner(
                    owner, children, self._geometry_parent_by_source_id
                )
            )
        return shadowed

    @staticmethod
    def _shadowed_harness_fields_for_owner(
        owner: object,
        children: Collection[object],
        parent_by_source_id: Mapping[int, object | None] | None = None,
    ) -> set[int]:
        from .altium_sch_paint_order import (
            _harness_named_owner_field_objects,
            _harness_named_owner_field_role,
            _is_owner_field_candidate,
            _owner_field_objects,
        )

        if isinstance(owner, (AltiumSchHarnessConnector, AltiumSchSheetSymbol)):
            selected = _owner_field_objects(
                owner, tuple(children), parent_by_source_id=parent_by_source_id
            )
            candidates = [
                child for child in children if _is_owner_field_candidate(owner, child)
            ]
        else:
            selected = _harness_named_owner_field_objects(owner, tuple(children))
            candidates = [
                child
                for child in children
                if _harness_named_owner_field_role(owner, child) is not None
            ]
        selected_ids = {id(field) for field in selected}
        return {
            id(candidate)
            for candidate in candidates
            if id(candidate) not in selected_ids
        }

    def _selected_harness_bundle_fields_for_render(
        self,
        source_objects: Collection[object],
    ) -> tuple[object, ...]:
        from .altium_sch_paint_order import _harness_bundle_field_objects

        children_by_bundle: dict[int, list[object]] = {}
        for source_object in source_objects:
            parent = self._harness_layout_parent(source_object)
            if type(parent) is AltiumSchHarnessBundle:
                children_by_bundle.setdefault(id(parent), []).append(source_object)
        return tuple(
            field
            for children in children_by_bundle.values()
            for field in _harness_bundle_field_objects(children)
        )

    @staticmethod
    def _harness_covering_render_context(
        geometry_ctx: _PaintSourceContext,
    ) -> _PaintSourceContext:
        render_geometry_ctx = geometry_ctx.copy()
        font_manager = geometry_ctx.font_manager
        if font_manager is not None:
            from .altium_font_manager import FontIDManager

            render_geometry_ctx.font_manager = FontIDManager.from_font_dict(
                font_manager.fonts
            )
        return render_geometry_ctx

    @staticmethod
    def _covering_autoposition_fields(
        fields: Collection[object],
    ) -> tuple[AltiumSchDesignator | None, AltiumSchParameter | None]:
        designator = next(
            (field for field in fields if type(field) is AltiumSchDesignator),
            None,
        )
        comment = next(
            (field for field in fields if type(field) is AltiumSchParameter),
            None,
        )
        return designator, comment

    @staticmethod
    def _harness_covering_comment_y_size(
        comment: AltiumSchParameter | None,
        geometry_ctx: _PaintSourceContext,
    ) -> int:
        if comment is None:
            return 0
        from .altium_text_metrics import measure_gdi_typographic_bounds

        display_text = comment._display_text(geometry_ctx)
        font_name, _, is_bold, is_italic, _ = geometry_ctx.get_font_info(
            comment.font_id
        )
        width_px, height_px = measure_gdi_typographic_bounds(
            _utf16_code_unit_prefix(display_text, 8192),
            geometry_ctx.get_font_size_for_width(comment.font_id),
            font_name,
            bold=is_bold,
            italic=is_italic,
        )
        del width_px
        return _abs_safe_i32(_float_to_i32(height_px * 100_000, rounded=True))

    @staticmethod
    def _set_harness_field_horizontal_font(
        field: AltiumSchDesignator | AltiumSchParameter,
        geometry_ctx: _PaintSourceContext,
    ) -> None:
        font_manager = geometry_ctx.font_manager
        if font_manager is None:
            return
        font = font_manager.get_font_info(field.font_id)
        if font is None:
            return
        field.font_id = font_manager.get_or_create_font(
            font_name=font["name"],
            font_size=font["size"],
            bold=font["bold"],
            italic=font["italic"],
            rotation=0,
            underline=font["underline"],
            strikeout=font["strikeout"],
        )

    @staticmethod
    def _harness_layout_owner_postorder(
        owners: Collection[object],
        owner_children: Mapping[int, tuple[object, ...]],
    ) -> tuple[object, ...]:
        ordered: list[object] = []
        completed: set[int] = set()
        active: set[int] = set()
        for root in owners:
            stack: list[tuple[object, bool]] = [(root, False)]
            while stack:
                owner, exiting = stack.pop()
                owner_id = id(owner)
                if exiting:
                    active.discard(owner_id)
                    if owner_id not in completed:
                        completed.add(owner_id)
                        ordered.append(owner)
                    continue
                if owner_id in completed:
                    continue
                if owner_id in active:
                    raise ValueError("cyclic harness-layout ownership")
                active.add(owner_id)
                stack.append((owner, True))
                nested = [
                    child
                    for child in owner_children.get(owner_id, ())
                    if type(child) in HARNESS_LAYOUT_DRAW_WITH_CHILDREN_TYPES
                ]
                stack.extend((child, False) for child in reversed(nested))
        return tuple(ordered)

    @staticmethod
    def _harness_physical_model_bounds(
        parameter: AltiumSchImageParameter,
        model: SchPrimitive | None,
        geometry_ctx: _PaintSourceContext,
    ) -> "_NativeSchBounds":
        from ._sch_native_bounds import _NativeSchBounds

        own_bounds = AltiumSchDoc._harness_graphical_own_bounds(
            model,
            geometry_ctx,
        )
        bounds = own_bounds
        stack = list(
            reversed(
                tuple(
                    geometry_ctx._source_admission.children(
                        parameter, parameter.children
                    )
                )
            )
        )
        seen: set[int] = {id(model)} if model is not None else set()
        while stack:
            child = stack.pop()
            child_id = id(child)
            if child_id in seen:
                continue
            seen.add(child_id)
            if not geometry_ctx._source_admission.admits(child):
                continue
            if isinstance(child, AltiumSchParameter):
                continue
            if bool(getattr(child, "is_hidden", False)):
                continue
            child_bounds = AltiumSchDoc._harness_graphical_own_bounds(
                child,
                geometry_ctx,
            )
            if child_bounds is not None:
                bounds = AltiumSchDoc._union_optional_harness_bounds(
                    bounds,
                    child_bounds,
                )
            if not isinstance(child, _AltiumSchHarnessCavityComponent):
                stack.extend(
                    reversed(
                        tuple(
                            geometry_ctx._source_admission.children(
                                child, getattr(child, "children", ())
                            )
                        )
                    )
                )
        if bounds is not None:
            return bounds
        if isinstance(model, _AltiumSchLineView):
            x, y = _harness_internal_location(parameter.location)
            return _NativeSchBounds(
                left=_unchecked_i32_offset(x, -500_000),
                top=_unchecked_i32_offset(y, 500_000),
                right=_unchecked_i32_offset(x, 500_000),
                bottom=_unchecked_i32_offset(y, -500_000),
            )
        return AltiumSchDoc._harness_parameter_text_bounds(parameter, geometry_ctx)

    @staticmethod
    def _union_optional_harness_bounds(
        first: "_NativeSchBounds | None",
        second: "_NativeSchBounds",
    ) -> "_NativeSchBounds":
        from ._sch_native_bounds import _NativeSchBounds

        if first is None:
            return second
        return _NativeSchBounds(
            left=min(first.left, second.left),
            top=max(first.top, second.top),
            right=max(first.right, second.right),
            bottom=min(first.bottom, second.bottom),
        )

    @staticmethod
    def _harness_graphical_own_bounds(
        graphical_object: object | None,
        geometry_ctx: _PaintSourceContext,
    ) -> "_NativeSchBounds | None":
        from ._sch_native_bounds import _NativeSchBounds

        if graphical_object is None or not geometry_ctx._source_admission.admits(
            graphical_object
        ):
            return None
        if isinstance(graphical_object, _AltiumSchHarnessCavityComponent):
            return graphical_object.own_bounds_internal(
                source_admission=geometry_ctx._source_admission
            )
        get_bounds = getattr(graphical_object, "own_bounds_internal", None)
        if callable(get_bounds):
            bounds = get_bounds()
            if bounds is None or isinstance(bounds, _NativeSchBounds):
                return bounds
        location = getattr(graphical_object, "location", None)
        if not isinstance(location, CoordPoint):
            return None
        location_x, location_y = _harness_internal_location(location)
        corner = getattr(graphical_object, "corner", None)
        if isinstance(corner, CoordPoint):
            corner_x, corner_y = _harness_internal_location(corner)
            return _NativeSchBounds(
                left=min(location_x, corner_x),
                top=max(location_y, corner_y),
                right=max(location_x, corner_x),
                bottom=min(location_y, corner_y),
            )
        return _NativeSchBounds(
            left=location_x - 5,
            top=location_y + 5,
            right=location_x + 5,
            bottom=location_y - 5,
        )

    @staticmethod
    def _harness_parameter_text_bounds(
        parameter: AltiumSchImageParameter,
        geometry_ctx: _PaintSourceContext,
    ) -> "_NativeSchBounds":
        from ._altium_sch_component_bounds import _label_own_bounds_from_size
        from .altium_text_metrics import measure_gdi_typographic_bounds

        display_text = parameter._display_text(geometry_ctx)
        font_name, _, is_bold, is_italic, _ = geometry_ctx.get_font_info(
            parameter.font_id
        )
        width_px, height_px = measure_gdi_typographic_bounds(
            _utf16_code_unit_prefix(display_text, 8192),
            geometry_ctx.get_font_size_for_width(parameter.font_id),
            font_name,
            bold=is_bold,
            italic=is_italic,
        )
        width = _abs_safe_i32(_float_to_i32(width_px * 100_000, rounded=True))
        height = _abs_safe_i32(_float_to_i32(height_px * 100_000, rounded=True))
        return _label_own_bounds_from_size(
            _harness_internal_location(parameter.location),
            width,
            height,
            parameter.justification.value,
            parameter.orientation.value,
        )

    def _harness_connection_image_parameters(
        self,
        source_objects: Collection[object],
    ) -> dict[int, list[AltiumSchImageParameter]]:
        candidates: dict[int, list[AltiumSchImageParameter]] = {}
        for source_object in source_objects:
            if not isinstance(source_object, AltiumSchImageParameter):
                continue
            parent = self._harness_layout_parent(source_object)
            if type(parent) is AltiumSchHarnessLayoutConnectionPoint:
                candidates.setdefault(id(parent), []).append(source_object)
        return candidates

    def _harness_physical_model_child_ids(
        self,
        source_objects: Collection[object],
        source_admission: _SourceAdmission = _SourceAdmission(),
    ) -> set[int]:
        result: set[int] = set()
        parameters = self._harness_connection_image_parameters(source_objects).values()
        stack = [
            child
            for owner_parameters in parameters
            for parameter in owner_parameters
            for child in reversed(
                tuple(source_admission.children(parameter, parameter.children))
            )
        ]
        seen: set[int] = set()
        while stack:
            source_object = stack.pop()
            source_id = id(source_object)
            if source_id in seen:
                continue
            seen.add(source_id)
            if isinstance(
                source_object,
                (
                    AltiumSchImage,
                    _AltiumSchLineView,
                    _AltiumSchHarnessCavity,
                    _AltiumSchHarnessCavityComponent,
                ),
            ):
                result.add(source_id)
            stack.extend(
                reversed(
                    tuple(
                        source_admission.children(
                            source_object, getattr(source_object, "children", ())
                        )
                    )
                )
            )
        return result

    @staticmethod
    def _visible_main_image_parameter(
        parameters: list[AltiumSchImageParameter],
    ) -> AltiumSchImageParameter | None:
        selected = next(
            (item for item in parameters if item.is_main_model),
            None,
        )
        return None if selected is None or selected.is_hidden else selected

    @staticmethod
    def _harness_connection_bundle_index(
        source_objects: Iterable[object],
        active_owners: Iterable[object] | None = None,
        parent_by_source_id: Mapping[int, object | None] | None = None,
    ) -> _HarnessConnectionBundleIndex | None:
        sources = tuple(source_objects)
        owners = sources if active_owners is None else active_owners
        needs_bundle_index = any(
            type(source_object) is AltiumSchHarnessLayoutConnectionPoint
            and source_object.style is HarnessLayoutConnectionPointStyle.INSULATOR
            and bool(source_object.connected_bundles_unique_ids)
            for source_object in owners
        )
        if not needs_bundle_index:
            return None
        return _HarnessConnectionBundleIndex(
            source_object
            for source_object in sources
            if type(source_object) is AltiumSchHarnessBundle
            and (
                parent_by_source_id.get(id(source_object))
                if parent_by_source_id is not None
                else getattr(source_object, "parent", None)
            )
            is None
        )

    @staticmethod
    def _harness_component_index(
        source_objects: Iterable[object],
        active_owners: Iterable[object],
        parent_by_source_id: Mapping[int, object | None] | None = None,
        source_admission: _SourceAdmission | None = None,
    ) -> _HarnessComponentIndex | None:
        if not any(
            type(owner) is AltiumSchHarnessLayoutConnectionPoint
            and bool(owner.connectors)
            for owner in active_owners
        ):
            return None
        return _HarnessComponentIndex(
            (
                source_object
                for source_object in source_objects
                if type(source_object) is AltiumSchHarnessComponent
                and (
                    parent_by_source_id.get(id(source_object))
                    if parent_by_source_id is not None
                    else getattr(source_object, "parent", None)
                )
                is None
            ),
            source_admission,
        )

    @staticmethod
    def _harness_covering_topology_index(
        source_objects: Collection[object],
        active_owners: Iterable[object],
        parent_by_source_id: Mapping[int, object | None] | None = None,
    ) -> _HarnessCoveringTopologyIndex | None:
        if not any(
            type(owner) is AltiumSchHarnessLayoutCovering
            and bool(getattr(owner, "covered_items", ()))
            and getattr(owner, "_covering_update_count", 0) == 0
            and AltiumSchDoc._harness_owner_chain_is_enabled(
                owner,
                parent_by_source_id,
            )
            for owner in active_owners
        ):
            return None
        return _HarnessCoveringTopologyIndex(
            source_object
            for source_object in source_objects
            if (
                parent_by_source_id.get(id(source_object))
                if parent_by_source_id is not None
                else getattr(source_object, "parent", None)
            )
            is None
        )

    @staticmethod
    def _harness_owner_chain_is_enabled(
        owner: object,
        parent_by_source_id: Mapping[int, object | None] | None = None,
    ) -> bool:
        current: object | None = owner
        while type(current) in HARNESS_LAYOUT_DRAW_WITH_CHILDREN_TYPES:
            if not bool(getattr(current, "enable_draw", True)):
                return False
            current = (
                parent_by_source_id.get(id(current))
                if parent_by_source_id is not None
                else getattr(current, "parent", None)
            )
        return True

    @staticmethod
    def _harness_compile_mask_index(
        source_objects: Collection[object],
        active_owners: Iterable[object] | None = None,
    ) -> _HarnessCompileMaskIndex | None:
        owners = source_objects if active_owners is None else active_owners
        if not any(
            type(source_object) is AltiumSchHarnessBundle for source_object in owners
        ):
            return None

        def compile_masks() -> Iterable[tuple[int, int, int, int]]:
            for source_object in source_objects:
                if (
                    isinstance(source_object, AltiumSchCompileMask)
                    and not source_object.is_collapsed
                ):
                    location = _harness_internal_location(source_object.location)
                    corner = _harness_internal_location(source_object.corner)
                    yield (*location, *corner)

        return _HarnessCompileMaskIndex(compile_masks())

    @staticmethod
    def _is_document_parameter_source(
        parameter: AltiumSchParameter, source_admission: _SourceAdmission
    ) -> bool:
        parents = source_admission.parent_by_source_id
        parent = source_admission.parent(parameter)
        if parents is not None and id(parameter) in parents:
            return parent is None
        return not isinstance(
            parent, (AltiumSchComponent, AltiumSchPin, AltiumSchTemplate)
        )

    def _collect_top_level_geometry_parameters(
        self, source_admission: _SourceAdmission = _SourceAdmission()
    ) -> dict[str, str]:
        """
        Collect top-level schematic parameters for geometry rendering.
        """
        param_dict: dict[str, str] = {}
        for param in source_admission.admitted(self.parameters):
            if not hasattr(param, "name") or not hasattr(param, "text"):
                continue
            if not self._is_document_parameter_source(param, source_admission):
                continue
            param_dict[param.name] = param.text
        return param_dict

    def _build_runtime_image_hrefs(
        self,
        geometry_ctx: Any,
        *,
        doc_unique_id: str,
    ) -> dict[str, str]:
        """
        Build runtime image data URIs for image-backed geometry records.
        """
        import base64

        runtime_image_hrefs: dict[str, str] = {}
        for image in geometry_ctx._source_admission.admitted(self.all_objects):
            if not isinstance(image, AltiumSchImage) or not getattr(
                image, "image_data", None
            ):
                continue
            runtime_payload = image._runtime_image_payload(
                document_path=str(self.filepath) if self.filepath else None,
            )
            if runtime_payload is None:
                continue
            mime_type, image_data = runtime_payload
            runtime_key = (
                image.runtime_image_key(doc_unique_id)
                if hasattr(image, "runtime_image_key")
                else str(getattr(image, "unique_id", "") or "")
            )
            runtime_image_hrefs[runtime_key] = (
                f"data:{mime_type};base64,"
                # codec: base64 text is ASCII
                + base64.b64encode(image_data).decode("ascii")
            )
        return runtime_image_hrefs

    def _prepare_render_source_admission(self) -> _SourceAdmission:
        from ._sch_source_projection import _document_source_parents

        return _SourceAdmission.for_rendering(
            self.all_objects,
            parents=_document_source_parents(self),
            document_root=self.sheet,
        )

    def _ordinary_paint_requests(
        self,
        project_parameters: dict[str, str] | None = None,
    ) -> tuple[
        PublicOrdinaryParameters,
        SheetOwnerRequest,
        EffectiveJunctionSettings,
        EffectiveJunctionColors,
    ]:
        """Prepare deterministic fresh on-screen inputs from native defaults."""
        from ._sch_paint_source_context import _PaintSourceSettings
        from .sch_paint_ir._producer_parameters import PublicOrdinaryParameters
        from .sch_paint_ir._producer_pin import solid_brush
        from .sch_paint_ir._producer_sheetowners import SheetOwnerRequest
        from .sch_paint_ir._producer_wires import (
            EffectiveJunctionColors,
            EffectiveJunctionSettings,
        )

        # Altium's default preferences and Altium's painter defaults: a
        # fresh unfiltered owner sheet leaves both constructor colors unchanged.
        # A masked child does not select the owner's compilation-mask branch.
        color = solid_brush(8_388_608).color
        colors = EffectiveJunctionColors(color, color)
        settings = EffectiveJunctionSettings(True, True, 200_000, 300_000)
        parameters = None if project_parameters is None else dict(project_parameters)
        return (
            PublicOrdinaryParameters(
                _PaintSourceSettings(),
                parameters,
                str(self.filepath) if self.filepath else None,
            ),
            # Fresh imported objects are unfiltered and editable without an
            # active server view. Altium's sheet symbol drawing then draws opaque
            # full-color artwork, including offline physical display.
            SheetOwnerRequest(
                True,
                True,
                colors,
                False,
                False,
                recycle_image_opacity=1.0,
                recycle_image_grayscale=False,
            ),
            settings,
            colors,
        )

    def to_paint_ir(
        self,
        project_parameters: dict[str, str] | None = None,
        *,
        designator_text_overrides: dict[str, str] | None = None,
        view: "SchPaintView | None" = None,
        title_block_document_path: str | None = None,
        modified_date: str | None = None,
        document_path: str | None = None,
        current_date: str | None = None,
        current_time: str | None = None,
    ) -> "SchPaintIR":
        """Build ordered schematic Paint IR in mils for a static or editor view.

        Strict output: raises the first object left out. A supplied
        title-block document path follows the managed display shortening rule
        and keeps relocated source files reproducible. ``document_path`` sets
        the displayed document path, ``=DocumentFullPathAndName`` and the
        title-block File field; None uses the path the document was opened
        from. ``current_date`` (M/D/YYYY) and ``current_time`` pin the
        displayed CurrentDate and CurrentTime; None uses the system clock.
        """
        return self.to_paint_ir_report(
            project_parameters,
            designator_text_overrides=designator_text_overrides,
            view=view,
            title_block_document_path=title_block_document_path,
            modified_date=modified_date,
            document_path=document_path,
            current_date=current_date,
            current_time=current_time,
        ).strict()

    def to_paint_ir_report(
        self,
        project_parameters: dict[str, str] | None = None,
        *,
        designator_text_overrides: dict[str, str] | None = None,
        view: "SchPaintView | None" = None,
        title_block_document_path: str | None = None,
        modified_date: str | None = None,
        document_path: str | None = None,
        current_date: str | None = None,
        current_time: str | None = None,
    ) -> "SchPaintReport":
        """Build Paint IR and the diagnostics reported while drawing it.

        An object that cannot be drawn is left out with an error diagnostic;
        diagnostics travel beside the Paint IR, never inside it.
        ``modified_date`` pins the displayed ModifiedDate; None uses Altium's
        rule, the source file's UTC last-write date. ``document_path`` sets the
        displayed document path (``=DocumentFullPathAndName`` and the
        title-block File field); None uses the path the document was opened
        from. ``current_date`` (M/D/YYYY) and ``current_time`` pin the
        displayed CurrentDate and CurrentTime, as the same parameter rows
        would; None uses the system clock, as Altium does.
        """
        from .sch_paint_ir import SchPaintReport, SchPaintView

        if view is not None and not isinstance(view, SchPaintView):
            raise TypeError("view must be a SchPaintView")
        for name, value in (
            ("current_date", current_date),
            ("current_time", current_time),
        ):
            if value is not None and not isinstance(value, str):
                raise TypeError(f"{name} must be a string or None")
        if current_date is not None or current_time is not None:
            project_parameters = dict(project_parameters or {})
            if current_date is not None:
                project_parameters["CurrentDate"] = current_date
            if current_time is not None:
                project_parameters["CurrentTime"] = current_time
        if title_block_document_path is not None and not isinstance(
            title_block_document_path, str
        ):
            raise TypeError("title_block_document_path must be a string or None")
        if project_parameters is not None and "CurrentDate" in project_parameters:
            import datetime

            capture_date = project_parameters["CurrentDate"]
            if not isinstance(capture_date, str):
                raise TypeError("CurrentDate must be a string")
            try:
                datetime.datetime.strptime(capture_date, "%m/%d/%Y")
            except ValueError as error:
                raise ValueError("CurrentDate must use M/D/YYYY format") from error
        from .sch_paint_ir._producer_connectors import _standalone_port_settings
        from .sch_paint_ir._producer_harness import (
            _standalone_harness_crossovers_display,
        )
        from .sch_paint_ir._producer_schdoc import produce_document

        parameters, owners, junctions, colors = self._ordinary_paint_requests(
            project_parameters
        )
        if modified_date is not None:
            from ._prepared_graphics_metadata import CapturedModifiedDate

            parameters = replace(
                parameters, modified_date=CapturedModifiedDate(modified_date)
            )
        if document_path is not None:
            parameters = replace(parameters, document_path=document_path)
            title_block_document_path = document_path
        result = produce_document(
            self,
            view=view,
            project_parameters=project_parameters,
            title_block_document_path=title_block_document_path,
            parameter_request=parameters,
            sheet_owner_request=owners,
            include_border=True,
            sheet_watermarks=self._paint_sheet_watermarks(),
            _junction_settings=junctions,
            _junction_colors=colors,
            _designator_text_overrides=designator_text_overrides,
            # Altium's default preferences: fresh ordinary unresolved text.
            _empty_value_text_color=8_421_504,
            _harness_crossovers_display=_standalone_harness_crossovers_display(),
            _port_settings=replace(
                _standalone_port_settings(),
                unconnected_left_to_right=(
                    view or SchPaintView()
                ).unconnected_ports_left_to_right,
            ),
        )
        return SchPaintReport(result.document, result.diagnostics)

    def _build_paint_ir(
        self,
        *,
        include_border: bool,
        project_parameters: dict[str, str] | None,
        designator_text_overrides: dict[str, str] | None = None,
        view: "SchPaintView | None" = None,
        title_block_document_path: str | None = None,
        sheet_watermarks: "tuple[SheetWatermark, ...] | None" = None,
        _project_request: _LogicalPaintRequest | _PhysicalPaintRequest | None = None,
        _svg_diagnostics: "list[SchPaintDiagnostic] | None" = None,
        modified_date: str | None = None,
        document_path: str | None = None,
    ) -> "SchPaintIR":
        from ._prepared_graphics_metadata import CapturedModifiedDate

        return self._build_paint_ir_result(
            include_border=include_border,
            project_parameters=project_parameters,
            designator_text_overrides=designator_text_overrides,
            view=view,
            title_block_document_path=title_block_document_path,
            sheet_watermarks=sheet_watermarks,
            _project_request=_project_request,
            _svg_diagnostics=_svg_diagnostics,
            _prepared_modified_date=None
            if modified_date is None
            else CapturedModifiedDate(modified_date),
            _caller_document_path=document_path,
        ).document

    def _build_paint_ir_result(
        self,
        *,
        include_border: bool,
        project_parameters: dict[str, str] | None,
        designator_text_overrides: dict[str, str] | None = None,
        view: "SchPaintView | None" = None,
        title_block_document_path: str | None = None,
        sheet_watermarks: "tuple[SheetWatermark, ...] | None" = None,
        _project_request: _LogicalPaintRequest | _PhysicalPaintRequest | None = None,
        _svg_diagnostics: "list[SchPaintDiagnostic] | None" = None,
        _prepared_modified_date: CapturedModifiedDate | None = None,
        _prepared_document_path: str | None = None,
        _source_kind: Literal["schdoc", "physical_page"] = "schdoc",
        _caller_document_path: str | None = None,
    ) -> DirectDocumentResult:
        from .sch_paint_ir import SchPaintView
        from .sch_paint_ir._producer_connectors import _standalone_port_settings
        from .sch_paint_ir._producer_harness import (
            _standalone_harness_crossovers_display,
        )
        from .sch_paint_ir._producer_schdoc import produce_document

        if view is not None and not isinstance(view, SchPaintView):
            raise TypeError("view must be a SchPaintView")
        resolved_view = view or SchPaintView()
        parameters, owners, junctions, colors = self._ordinary_paint_requests(
            project_parameters
        )
        if _prepared_modified_date is not None:
            parameters = replace(parameters, modified_date=_prepared_modified_date)
        if _prepared_document_path is not None:
            parameters = replace(parameters, document_path=_prepared_document_path)
        if _caller_document_path is not None:
            parameters = replace(parameters, document_path=_caller_document_path)
            title_block_document_path = _caller_document_path
        if _project_request is not None:
            # Altium's default preferences supplies the manual status pass's
            # independent display flag, Zero size and navy color.
            junctions = replace(
                junctions,
                manual_display=True,
                manual_radius=200_000,
                manual_color=colors.wire_color,
            )
        if sheet_watermarks is None:
            sheet_watermarks = self._paint_sheet_watermarks()
        return produce_document(
            self,
            view=resolved_view,
            project_parameters=project_parameters,
            title_block_document_path=title_block_document_path,
            parameter_request=parameters,
            sheet_owner_request=owners,
            include_border=include_border,
            _source_kind=_source_kind,
            sheet_watermarks=sheet_watermarks,
            _project_request=_project_request,
            _junction_settings=junctions,
            _junction_colors=colors,
            _port_settings=replace(
                _standalone_port_settings(),
                unconnected_left_to_right=(
                    resolved_view.unconnected_ports_left_to_right
                ),
            ),
            _designator_text_overrides=designator_text_overrides,
            _empty_value_text_color=8_421_504,
            _svg_diagnostics=_svg_diagnostics,
            _svg_context=str(self.filepath),
            # Display Cross-Overs is an application preference, not a project
            # setting, so a compiled page draws with the same default (off).
            _harness_crossovers_display=_standalone_harness_crossovers_display(),
        )

    def _paint_sheet_watermarks(
        self, *, device_sheet: bool = False, editable: bool = True
    ) -> "tuple[SheetWatermark, ...]":
        """Return the watermark layers the editor paints over this sheet.

        Only a project knows whether a sheet is a read-only device sheet; an
        ``AutoGenerated`` sheet parameter marks a sheet on its own.
        """
        from .sch_paint_ir._artwork import sheet_watermarks

        auto_generated = any(
            str(getattr(param, "name", "")).lower() == "autogenerated"
            for param in self._document_parameters()
        )
        return sheet_watermarks(
            device_sheet=device_sheet,
            editable=editable,
            auto_generated=auto_generated,
        )

    def to_paint_png(
        self,
        project_parameters: dict[str, str] | None = None,
        *,
        png_options: SchPaintPngOptions | None = None,
        view: SchPaintView | None = None,
    ) -> bytes:
        """Render an output view of this document's Paint IR to PNG."""
        from .sch_paint_ir import SchPaintPngRenderer

        document = self.to_paint_ir(project_parameters, view=view)
        return SchPaintPngRenderer(png_options).render(document)

    def to_svg(
        self,
        include_border: bool = True,
        scale: float = 1.0,
        options: "SchPaintSvgOptions | None" = None,
        project_parameters: dict[str, str] | None = None,
        wrap_components: bool = False,
        *,
        view: "SchPaintView | None" = None,
    ) -> str:
        """Render one ordinary source document through schematic Paint IR."""
        from .sch_paint_ir import SchPaintSvgOptions, SchPaintSvgRenderer
        from .sch_paint_ir._svg import _mark_svg_incomplete

        if (
            not isinstance(scale, (int, float))
            or isinstance(scale, bool)
            or not math.isclose(scale, 1.0, rel_tol=0.0, abs_tol=1e-9)
        ):
            raise ValueError(
                "Schematic Paint IR rendering currently requires scale=1.0"
            )
        if options is not None and not isinstance(options, SchPaintSvgOptions):
            raise TypeError("options must be a SchPaintSvgOptions")
        resolved = options or SchPaintSvgOptions()
        if wrap_components and not resolved.wrap_components:
            if options is not None:
                raise ValueError(
                    "wrap_components conflicts with options.wrap_components"
                )
            resolved = replace(resolved, wrap_components=True)
        diagnostics: list[SchPaintDiagnostic] = []
        document = self._build_paint_ir(
            include_border=include_border,
            project_parameters=project_parameters,
            view=view,
            _svg_diagnostics=diagnostics,
        )
        svg = SchPaintSvgRenderer(resolved)._render(
            document, _svg_diagnostics=diagnostics
        )
        return _mark_svg_incomplete(
            svg, sum(1 for item in diagnostics if item.severity == "error")
        )

    def _collect_compile_mask_bounds(self) -> list[tuple[int, int, int, int]]:
        """Collect expanded compile-mask bounds in Altium coordinates."""
        from ._sch_source_projection import _source_compile_mask_bounds

        return _source_compile_mask_bounds(self.all_objects, precise=False)

    def _collect_compile_mask_precise_bounds(
        self,
    ) -> list[tuple[int, int, int, int]]:
        """Collect expanded compile-mask bounds as fixed-point numerators."""
        from ._sch_source_projection import _source_compile_mask_bounds

        return _source_compile_mask_bounds(self.all_objects, precise=True)

    def _collect_wire_segments(
        self, source_admission: _SourceAdmission = _SourceAdmission()
    ) -> list[tuple[int, int, int, int]]:
        """
        Collect all wire segments in Altium coordinates.
        """
        segments: list[tuple[int, int, int, int]] = []

        for wire in source_admission.admitted(self.wires):
            for start, end in zip(wire.points, wire.points[1:], strict=False):
                segments.append((start.x, start.y, end.x, end.y))

        return segments

    @staticmethod
    def _point_in_compile_mask(
        bounds: list[tuple[int, int, int, int]],
        x: int,
        y: int,
    ) -> bool:
        return any(
            min_x < x < max_x and min_y < y < max_y
            for min_x, min_y, max_x, max_y in bounds
        )

    @staticmethod
    def _point_on_segment_inclusive(
        px: int,
        py: int,
        x1: int,
        y1: int,
        x2: int,
        y2: int,
    ) -> bool:
        """
        Return True when a point touches a segment endpoint or interior.
        """
        cross = (py - y1) * (x2 - x1) - (px - x1) * (y2 - y1)
        if abs(cross) > 1:
            return False

        if x1 == x2 and y1 == y2:
            return px == x1 and py == y1
        if x1 != x2:
            t = (px - x1) / (x2 - x1)
        else:
            t = (py - y1) / (y2 - y1)
        return -0.01 <= t <= 1.01

    @staticmethod
    def _port_is_vertical(port: object) -> bool:
        style = getattr(port, "style", 0)
        try:
            port_style = PortStyle(int(style))
        except (TypeError, ValueError):
            return False
        return port_style in {
            PortStyle.NONE_VERTICAL,
            PortStyle.TOP,
            PortStyle.BOTTOM,
            PortStyle.TOP_BOTTOM,
        }

    def _port_connection_endpoints(
        self, port: object
    ) -> tuple[tuple[int, int], tuple[int, int]]:
        location = getattr(port, "location", None)
        if location is None:
            return ((0, 0), (0, 0))

        x = int(getattr(location, "x", 0))
        y = int(getattr(location, "y", 0))
        width = int(getattr(port, "width", 0) or 0)
        if self._port_is_vertical(port):
            return ((x, y), (x, y + width))
        return ((x, y), (x + width, y))

    def _compute_signal_harness_port_colors(
        self, source_admission: _SourceAdmission = _SourceAdmission()
    ) -> dict[str, int]:
        """
        Map page-port IDs to the signal-harness color that makes them render
        as compiled harness objects.
        """
        harness_port_colors: dict[str, int] = {}
        signal_harnesses = list(source_admission.admitted(self.signal_harnesses))
        if not signal_harnesses:
            return harness_port_colors

        for port in source_admission.admitted(self.ports):
            port_id = str(getattr(port, "unique_id", "") or "")
            if not port_id:
                continue
            endpoints = self._port_connection_endpoints(port)
            for signal_harness in signal_harnesses:
                points = list(getattr(signal_harness, "points", []) or [])
                if len(points) < 2:
                    continue
                for start, end in zip(points, points[1:], strict=False):
                    if any(
                        self._point_on_segment_inclusive(
                            endpoint_x,
                            endpoint_y,
                            int(start.x),
                            int(start.y),
                            int(end.x),
                            int(end.y),
                        )
                        for endpoint_x, endpoint_y in endpoints
                    ):
                        harness_port_colors[port_id] = int(
                            getattr(signal_harness, "color", None) or 0
                        )
                        break
                if port_id in harness_port_colors:
                    break

        return harness_port_colors

    @staticmethod
    def _sheet_entry_connection_point(
        sheet_symbol: object,
        entry: object,
    ) -> tuple[int, int]:
        side = int(getattr(entry, "side", 0) or 0)
        distance_from_top = getattr(entry, "_distance_from_top_native_units", None)
        offset = (
            _optional_float(distance_from_top())
            if callable(distance_from_top)
            else None
        )
        if offset is None:
            offset = 0.0
        location = getattr(sheet_symbol, "location", None)
        parent_x = int(getattr(location, "x", 0)) if location is not None else 0
        parent_y = int(getattr(location, "y", 0)) if location is not None else 0
        parent_width = int(getattr(sheet_symbol, "x_size", 0) or 0)
        parent_height = int(getattr(sheet_symbol, "y_size", 0) or 0)

        if side == 1:
            return (parent_x + parent_width, int(round(parent_y - offset)))
        if side == 2:
            return (int(round(parent_x + offset)), parent_y)
        if side == 3:
            return (int(round(parent_x + offset)), parent_y - parent_height)
        return (parent_x, int(round(parent_y - offset)))

    def _compute_signal_harness_sheet_entry_colors(
        self, source_admission: _SourceAdmission = _SourceAdmission()
    ) -> dict[str, int]:
        """
        Map sheet-entry IDs to connected signal-harness colors.
        """
        harness_entry_colors: dict[str, int] = {}
        signal_harnesses = list(source_admission.admitted(self.signal_harnesses))
        if not signal_harnesses:
            return harness_entry_colors

        for sheet_symbol in source_admission.admitted(self.sheet_symbols):
            for entry in source_admission.admitted(
                getattr(sheet_symbol, "entries", [])
            ):
                entry_id = str(getattr(entry, "unique_id", "") or "")
                if not entry_id:
                    continue
                endpoint_x, endpoint_y = self._sheet_entry_connection_point(
                    sheet_symbol,
                    entry,
                )
                for signal_harness in signal_harnesses:
                    points = list(getattr(signal_harness, "points", []) or [])
                    if len(points) < 2:
                        continue
                    for start, end in zip(points, points[1:], strict=False):
                        if self._point_on_segment_inclusive(
                            endpoint_x,
                            endpoint_y,
                            int(start.x),
                            int(start.y),
                            int(end.x),
                            int(end.y),
                        ):
                            harness_entry_colors[entry_id] = int(
                                getattr(signal_harness, "color", None) or 0
                            )
                            break
                    if entry_id in harness_entry_colors:
                        break

        return harness_entry_colors

    def _component_is_compile_masked(
        self,
        comp: AltiumSchComponent,
        compile_mask_bounds: list[tuple[int, int, int, int]],
    ) -> bool:
        """
        Approximate the component-level compilation-masked state for SVG rendering.

        Components are treated as masked only when the placement location and all
        rendered pin endpoints/hotspots fall inside compile masks. This preserves
        the observed native distinction between fully-contained components and
        straddling ones.
        """
        if not compile_mask_bounds:
            return False

        relevant_pins = [
            pin
            for pin in comp.pins
            if pin_belongs_to_component_view(pin, comp)
            and pin_is_managed_part_member(pin)
            and not pin_is_runtime_hidden(pin, comp)
        ]
        points = [comp.location, *(pin.get_hot_spot() for pin in relevant_pins)]
        return any(
            all(min_x < point.x < max_x and min_y < point.y < max_y for point in points)
            for min_x, min_y, max_x, max_y in compile_mask_bounds
        )

    def _compute_port_connected_ends(
        self, source_admission: _SourceAdmission = _SourceAdmission()
    ) -> None:
        """
        Compute which end of each port is connected to a wire.

        Port endpoint mapping behavior:
          Origin is the record location.
          Extremity is ``Location + Width`` along the port's rendered axis.

        Sets _computed_connected_end on each port:
          0 = None (not connected to any wire/bus endpoint)
          1 = Origin has wire/bus endpoint
          2 = Extremity has wire/bus endpoint
          3 = Both ends connected
        """
        # Managed ConnectedEnd also counts a pin touching a port directly.
        wire_endpoints: set[tuple[int, int]] = set()
        for wire in source_admission.admitted(self.wires):
            for pt in wire.points:
                wire_endpoints.add((pt.x, pt.y))
        for bus in source_admission.admitted(self.buses):
            for pt in bus.points:
                wire_endpoints.add((pt.x, pt.y))
        for source in source_admission.admitted(self.all_objects):
            if not isinstance(source, AltiumSchPin):
                continue
            parent = source_admission.parent(source)
            if isinstance(parent, AltiumSchComponent) and (
                not pin_belongs_to_component_view(source, parent)
                or pin_is_runtime_hidden(source, parent)
            ):
                continue
            point = source.get_hot_spot()
            wire_endpoints.add((point.x, point.y))

        for port in source_admission.admitted(self.ports):
            origin, extremity = self._port_connection_endpoints(port)
            has_origin = origin in wire_endpoints
            has_extremity = extremity in wire_endpoints

            if has_origin and has_extremity:
                _as_dynamic(port)._computed_connected_end = 3
            elif has_origin:
                _as_dynamic(port)._computed_connected_end = 1
            elif has_extremity:
                _as_dynamic(port)._computed_connected_end = 2
            else:
                _as_dynamic(port)._computed_connected_end = 0

    def _connection_point_terminals(
        self, source_admission: _SourceAdmission
    ) -> tuple[tuple[int, int], ...]:
        def terminal_visible(item: AltiumSchPin | AltiumSchPowerPort) -> bool:
            if isinstance(item, AltiumSchPowerPort):
                return True
            parent = source_admission.parent(item)
            if not isinstance(parent, AltiumSchComponent):
                return True
            return pin_belongs_to_component_view(item, parent) and (
                not item.is_hidden or parent.show_hidden_pins
            )

        terminals = tuple(
            (point.x, point.y)
            for item in source_admission.admitted(self.all_objects)
            if isinstance(item, (AltiumSchPin, AltiumSchPowerPort))
            and terminal_visible(item)
            for point in (
                item.get_hot_spot()
                if isinstance(item, AltiumSchPin)
                else item.location,
            )
        )
        return terminals + tuple(
            point
            for port in source_admission.admitted(self.ports)
            for point in self._port_connection_endpoints(port)
        )

    def _compute_connection_points(
        self,
        *,
        source_admission: _SourceAdmission = _SourceAdmission(),
        include_explicit_junctions: bool = True,
        include_terminals: bool = False,
    ) -> set[tuple[int, int]]:
        """
        Compute all connection points where junctions should be rendered.

        Uses Altium's junction rule, three or more segment ends at a point:
        - 3+ wire/bus endpoints meeting at same point -> render junction
        - Wire endpoint lying on another wire's segment (T-junction) -> render junction
        - 2 wire endpoints meeting (L-junction or continuation) -> no junction

        The key insight is that native Altium counts a wire passing through a point
        as 2 objects (segments before and after), while endpoints count as 1 each.

        Returns:
            Set of (x, y) tuples in Altium coordinates where junctions render
        """
        from collections import Counter

        wires = tuple(source_admission.admitted(self.wires))
        buses = tuple(source_admission.admitted(self.buses))
        signal_harnesses = tuple(source_admission.admitted(self.signal_harnesses))
        junctions = tuple(source_admission.admitted(self.junctions))

        terminals = (
            self._connection_point_terminals(source_admission)
            if include_terminals
            else ()
        )

        def object_points_signature(
            objects: Iterable[object],
        ) -> tuple[tuple[tuple[int, int], ...], ...]:
            return tuple(
                tuple(
                    (int(point.x), int(point.y)) for point in getattr(obj, "points", ())
                )
                for obj in objects
            )

        connectable_signature = (
            *object_points_signature(wires),
            *object_points_signature(buses),
            *object_points_signature(signal_harnesses),
        )
        explicit_junction_signature = (
            tuple(
                (int(junction.location.x), int(junction.location.y))
                for junction in junctions
            )
            if include_explicit_junctions
            else ()
        )
        cache_key = (
            include_explicit_junctions,
            connectable_signature,
            explicit_junction_signature,
            terminals,
        )
        cached = self._connection_points_cache.get(cache_key)
        if cached is not None:
            return set(cached)

        def point_on_segment(
            px: int, py: int, x1: int, y1: int, x2: int, y2: int
        ) -> bool:
            """
            Check if point (px, py) lies strictly BETWEEN segment endpoints.
            """
            # Check if point is collinear with segment
            cross = (py - y1) * (x2 - x1) - (px - x1) * (y2 - y1)
            if abs(cross) > 1:  # Allow small tolerance for rounding
                return False

            # Check if point is within segment bounds
            if x1 != x2:
                t = (px - x1) / (x2 - x1)
            elif y1 != y2:
                t = (py - y1) / (y2 - y1)
            else:
                return False  # Degenerate segment (zero length)

            # Point must be strictly BETWEEN endpoints (not at endpoints)
            # This ensures we only detect T-junctions, not endpoint meetings
            return 0.01 < t < 0.99

        # Count wire SEGMENTS at each point, not wire objects
        # - Endpoint (first/last vertex): contributes 1 segment
        # - Corner (intermediate vertex): contributes 2 segments (end of one, start of next)
        # This matches Altium's junction count, which counts segments, not objects
        point_counts: Counter[tuple[int, int]] = Counter()

        # Collect all wire/bus/harness objects for segment checking
        all_connectable = [
            obj
            for obj in (list(wires) + list(buses) + list(signal_harnesses))
            if isinstance(obj, AltiumSchWire)
        ]

        def count_object_points(obj: AltiumSchWire) -> None:
            """
            Count points from a wire/bus/harness object.
            """
            if len(obj.points) == 0:
                return
            elif len(obj.points) == 1:
                # Single point - counts as 1
                pt = obj.points[0]
                point_counts[(pt.x, pt.y)] += 1
            else:
                # Multi-point: endpoints count 1, intermediate points count 2
                for i, pt in enumerate(obj.points):
                    if i == 0 or i == len(obj.points) - 1:
                        # Endpoint: 1 segment
                        point_counts[(pt.x, pt.y)] += 1
                    else:
                        # Intermediate/corner: 2 segments (end of one, start of next)
                        point_counts[(pt.x, pt.y)] += 2

        # Collect points from wires
        for wire in wires:
            count_object_points(wire)

        # Collect points from buses
        for bus in buses:
            count_object_points(bus)

        # Collect points from signal harnesses
        for harness in signal_harnesses:
            count_object_points(harness)

        # A pin or power symbol at a wire vertex contributes one more
        # connection object, including at intermediate polyline vertices.
        for terminal in terminals:
            point_counts[terminal] += 1

        # Find T-junctions: wire/bus endpoint lies ON another object's segment
        # These count as 3+ objects in native Altium (endpoint + 2 segment halves)
        t_junctions: set[tuple[int, int]] = set()
        vertical_segments: dict[int, list[tuple[object, int, int, int, int]]] = {}
        horizontal_segments: dict[int, list[tuple[object, int, int, int, int]]] = {}
        diagonal_segments: list[tuple[object, int, int, int, int]] = []

        for other in all_connectable:
            if len(other.points) < 2:
                continue
            for i in range(len(other.points) - 1):
                p1 = other.points[i]
                p2 = other.points[i + 1]
                segment = (other, p1.x, p1.y, p2.x, p2.y)
                if p1.x == p2.x:
                    vertical_segments.setdefault(p1.x, []).append(segment)
                elif p1.y == p2.y:
                    horizontal_segments.setdefault(p1.y, []).append(segment)
                else:
                    diagonal_segments.append(segment)

        def any_indexed_segment_contains_point(
            obj: object,
            px: int,
            py: int,
        ) -> bool:
            for other, x1, y1, x2, y2 in vertical_segments.get(px, ()):
                if other is obj:
                    continue
                if point_on_segment(px, py, x1, y1, x2, y2):
                    return True
            for other, x1, y1, x2, y2 in horizontal_segments.get(py, ()):
                if other is obj:
                    continue
                if point_on_segment(px, py, x1, y1, x2, y2):
                    return True
            for other, x1, y1, x2, y2 in diagonal_segments:
                if other is obj:
                    continue
                if point_on_segment(px, py, x1, y1, x2, y2):
                    return True
            return False

        for obj in all_connectable:
            if len(obj.points) < 1:
                continue
            # Check each endpoint of this object
            for pt in obj.points:
                px, py = pt.x, pt.y
                if any_indexed_segment_contains_point(obj, px, py):
                    t_junctions.add((px, py))

        # Connection points where junctions render:
        # 1. Points with 3+ endpoints (star junctions)
        # 2. T-junctions (endpoint on another's segment)
        # 3. Explicit junction records
        connection_points = {pt for pt, count in point_counts.items() if count >= 3}
        connection_points.update(t_junctions)

        # Add explicit junction locations (manual junctions always render)
        if include_explicit_junctions:
            for junction in junctions:
                connection_points.add((junction.location.x, junction.location.y))

        self._connection_points_cache[cache_key] = frozenset(connection_points)
        return connection_points

    def _build_native_manual_junction_status_render_hints(
        self,
        *,
        source_admission: _SourceAdmission = _SourceAdmission(),
        sheet_height_px: int,
    ) -> list[dict[str, float | str]]:
        """
        Build native SVG manual-junction-status overlays.

        Native Altium emits an extra document-level junction pass before
        ``DocumentItemsGroup`` for persisted manual junction records that are
        also active connection points. Imported/grid-generated junction dots are
        serialized as transient ``IndexInSheet=-1`` records and do not participate in
        this pass. The dots use the painter's manual-junction preference color
        (``0x800000`` -> ``#000080``) in stored BGR byte order, not the junction record
        color.
        """
        if sheet_height_px <= 0:
            return []

        from .altium_record_types import color_to_hex

        connection_points = self._compute_connection_points(
            include_explicit_junctions=False, source_admission=source_admission
        )
        overlays: list[dict[str, float | str]] = []
        seen: set[tuple[int, int]] = set()
        manual_junction_color_hex = color_to_hex(0x800000)

        for junction in source_admission.admitted(self.junctions):
            junction_index = getattr(junction, "index_in_sheet", None)
            if junction_index is None or int(junction_index) < 0:
                continue
            center = (junction.location.x, junction.location.y)
            if center not in connection_points or center in seen:
                continue
            seen.add(center)
            overlays.append(
                {
                    "x": float(junction.location.x - 2),
                    "y": float(sheet_height_px - junction.location.y - 2),
                    "width": 4.0,
                    "height": 4.0,
                    "rx": 2.0,
                    "ry": 2.0,
                    "fill": manual_junction_color_hex,
                    "stroke": manual_junction_color_hex,
                }
            )

        return overlays

    def _compute_harness_junction_points(
        self, source_admission: _SourceAdmission = _SourceAdmission()
    ) -> set[tuple[int, int]]:
        """
        Compute signal harness junction points (T-junctions).

        A harness junction is rendered when one harness's START point lies
        geometrically on another harness's line segment. This creates a T-junction
        where the "stem" harness connects to the "cross" harness.

        Unlike wire/bus junctions (which require explicit vertex sharing),
        signal harness junctions are determined by geometric intersection.

        Returns:
            Set of (x, y) tuples in Altium coordinates where junctions should render
        """
        signal_harnesses = tuple(source_admission.admitted(self.signal_harnesses))
        if len(signal_harnesses) < 2:
            return set()

        junction_points: set[tuple[int, int]] = set()

        def point_on_segment(
            px: int, py: int, x1: int, y1: int, x2: int, y2: int
        ) -> bool:
            """
            Check if point (px, py) lies on line segment (x1,y1)-(x2,y2).
            """
            # Check if point is collinear with segment
            cross = (py - y1) * (x2 - x1) - (px - x1) * (y2 - y1)
            if abs(cross) > 1:  # Allow small tolerance
                return False

            # Check if point is within segment bounds
            if x1 != x2:
                t = (px - x1) / (x2 - x1)
            elif y1 != y2:
                t = (py - y1) / (y2 - y1)
            else:
                return px == x1 and py == y1  # Degenerate segment

            # Point must be strictly BETWEEN endpoints (not at endpoints)
            return 0.01 < t < 0.99

        # For each harness, check if its start point lies on any other harness's segment
        for harness in signal_harnesses:
            if len(harness.points) < 1:
                continue
            start_pt = harness.points[0]
            start_x, start_y = start_pt.x, start_pt.y

            for other in signal_harnesses:
                if other is harness:
                    continue
                # Check each segment of the other harness
                for i in range(len(other.points) - 1):
                    p1 = other.points[i]
                    p2 = other.points[i + 1]
                    if point_on_segment(start_x, start_y, p1.x, p1.y, p2.x, p2.y):
                        junction_points.add((start_x, start_y))
                        break

        return junction_points

    def _save_roundtrip(self, filepath: Path, debug: bool = False) -> bool:
        """
        Save SchDoc to file (round-trip support).

        Uses OleWriter (same approach as SchLibCleaner) to write modified OLE file.

        Args:
            filepath: Output path (defaults to self.filepath)
            debug: Enable debug output

        Returns:
            True if save was successful, False otherwise
        """
        if filepath is None:
            filepath = self.filepath

        if filepath is None:
            raise ValueError("No filepath specified for save")

        filepath = Path(filepath)
        log.info(f"Saving SchDoc to: {filepath}")
        try:
            staged, object_map = self._clone_for_staging()
            ole_writer = staged._stage_roundtrip_writer(debug=debug)
            commit_plan = self._prepare_commit_plan(
                staged, ole_writer, filepath, object_map=object_map
            )
            staged._write_staged_container(ole_writer, filepath)
            self._apply_commit_plan(commit_plan)
            log.info(f"  Saved successfully: {len(self.all_objects)} objects")
            return True

        except Exception as e:
            log.error(f"  Error saving {filepath.name}: {e}")
            if debug:
                import traceback

                traceback.print_exc()
            return False

    def _clone_for_staging(self) -> tuple["AltiumSchDoc", dict[int, object]]:
        live_objects = [
            *self.all_objects,
            *self._object_definition_objects,
            *self._unloaded_objects,
        ]
        staged = deepcopy(self)
        staged_objects = [
            *staged.all_objects,
            *staged._object_definition_objects,
            *staged._unloaded_objects,
        ]
        if len(live_objects) != len(staged_objects):
            raise SchDocContainerError(
                "malformed", "staged SchDoc object inventory changed during cloning"
            )
        live_to_staged_id = {
            id(live_object): id(staged_object)
            for staged_object, live_object in zip(
                staged_objects, live_objects, strict=True
            )
        }
        staged._dirty_index_owner_ids = {
            live_to_staged_id[owner_id]
            for owner_id in self._dirty_index_owner_ids
            if owner_id in live_to_staged_id
        }
        return staged, {
            id(staged_object): live_object
            for staged_object, live_object in zip(
                staged_objects, live_objects, strict=True
            )
        }

    def _commit_authoring_candidate(
        self,
        staged: "AltiumSchDoc",
        object_map: dict[int, object],
    ) -> None:
        """Commit a fully validated candidate while preserving live identities."""
        staged_objects = [
            *staged.all_objects,
            *staged._object_definition_objects,
        ]
        memo = dict(object_map)
        candidate_state = deepcopy(vars(staged), memo)

        for staged_object in staged_objects:
            live_object = object_map.get(id(staged_object))
            if live_object is None:
                continue
            live_state = deepcopy(vars(staged_object), memo)
            vars(live_object).clear()
            vars(live_object).update(live_state)

        live_collection = self._objects
        candidate_objects = list(candidate_state["_objects"])
        live_collection.clear()
        live_collection.extend(candidate_objects)
        candidate_state["_objects"] = live_collection

        live_font_manager = getattr(self, "_font_manager", None)
        candidate_font_manager = candidate_state.get("_font_manager")
        if live_font_manager is not None and candidate_font_manager is not None:
            vars(live_font_manager).clear()
            vars(live_font_manager).update(vars(candidate_font_manager))
            candidate_state["_font_manager"] = live_font_manager

        candidate_state["_dirty_index_owner_ids"] = {
            id(memo[owner_id])
            for owner_id in candidate_state.get("_dirty_index_owner_ids", ())
            if owner_id in memo
        }
        vars(self).clear()
        vars(self).update(candidate_state)
        vars(self).pop("_schematic_binding_context", None)
        self._bind_all_objects_to_context()

    def _stage_roundtrip_writer(self, *, debug: bool) -> AltiumOleWriter:
        """Build a complete SchDoc writer using only staged object state."""
        from .altium_ole import AltiumOleWriter

        self._bind_all_objects_to_context()
        source_images = dict(self.embedded_images)
        self._sync_embedded_images_from_objects()
        storage_dirty = self._embedded_images_changed_from(source_images)
        indices_recalculated = bool(
            self._index_sync_dirty
            or self._dirty_index_owner_ids
            or self._stream_weight_dirty
        )
        if indices_recalculated:
            self._recalculate_indices()

        writer = AltiumOleWriter()
        for storage in self._source_storages:
            writer.addEntry(storage, storage=True)
        for path, payload in self._source_streams.items():
            writer.add_stream(path, payload)

        fileheader_objects = self._objects_for_stream("FileHeader")
        additional_objects = self._objects_for_stream("Additional")
        if indices_recalculated:
            self._sync_dirty_stream_owner_indices(
                fileheader_objects,
                "FileHeader",
                base_objects=fileheader_objects,
            )
            self._sync_dirty_stream_owner_indices(
                additional_objects,
                "Additional",
                base_objects=fileheader_objects,
            )
        self._fileheader_objects = list(fileheader_objects)
        self._additional_objects = list(additional_objects)
        fileheader_data = self._build_stream_data(
            fileheader_objects, "FileHeader", debug
        )
        self._edit_writer_root_stream(
            writer,
            "FileHeader",
            data=self._reuse_context_stream_if_unchanged("FileHeader", fileheader_data),
        )
        self._stage_additional_stream(writer, additional_objects, debug=debug)

        self._refresh_staged_owner_map()
        self._stage_object_definitions_stream(writer)
        self._stage_storage_stream(writer, storage_dirty=storage_dirty, debug=debug)
        self._stage_harness_connection_point_stream(writer, fileheader_objects)
        self._validate_staged_writer(writer)
        return writer

    def _embedded_images_changed_from(self, source_images: dict[str, bytes]) -> bool:
        """
        Whether the images objects name differ from the ones read.

        Altium loads only the Storage entries an image names
        (Altium's imported extended warehouse processing), so an entry
        no image names does not make an unchanged Storage stream dirty.
        """
        return self.embedded_images != {
            name: source_images[name]
            for name in self.embedded_images
            if name in source_images
        }

    def _stage_additional_stream(
        self,
        writer: AltiumOleWriter,
        additional_objects: list[object],
        *,
        debug: bool,
    ) -> None:
        """Write the Additional stream when it has objects or the source had one."""
        has_stream = self._writer_has_root_stream(writer, "Additional")
        if not additional_objects and not has_stream:
            return
        data = self._reuse_context_stream_if_unchanged(
            "Additional",
            self._build_stream_data(additional_objects, "Additional", debug),
        )
        if has_stream:
            self._edit_writer_root_stream(writer, "Additional", data=data)
        else:
            writer.addEntry("Additional", data=data)

    @staticmethod
    def _stage_harness_connection_point_stream(
        writer: AltiumOleWriter,
        fileheader_objects: Iterable[object],
    ) -> None:
        points = [
            obj
            for obj in fileheader_objects
            if type(obj) is AltiumSchHarnessLayoutConnectionPoint
        ]
        path = _root_stream_path(writer._streams, "HarnessConnectionPointConnector")
        if not points:
            if path is not None:
                writer._remove_stream(path)
            return
        rows = tuple(
            HarnessConnectionPointData(
                connection_point_id=str(point.unique_id or ""),
                connectors=tuple(
                    HarnessConnectionPointConnectorData(
                        connector_id=connector.connector_id,
                        pin_ids=tuple(connector.pins),
                    )
                    for connector in point.connectors
                ),
            )
            for point in points
        )
        data = encode_harness_connection_point_stream(rows)
        if path is None:
            writer.addEntry("HarnessConnectionPointConnector", data=data)
        else:
            writer.editEntry(path, data=data)

    def _stage_storage_stream(
        self, writer: AltiumOleWriter, *, storage_dirty: bool, debug: bool
    ) -> None:
        source_storage = _root_stream(self._source_streams, "Storage")
        storage_weight_stale = source_storage is not None and _storage_weight_is_stale(
            source_storage
        )
        storage_missing = not self._writer_has_root_stream(writer, "Storage")
        if not (
            storage_dirty
            or storage_weight_stale
            or self.embedded_images
            and storage_missing
        ):
            return
        storage_data = self._build_storage_stream(debug)
        if storage_missing:
            writer.addEntry("Storage", data=storage_data)
            return
        self._edit_writer_root_stream(writer, "Storage", data=storage_data)

    def _stage_object_definitions_stream(self, writer: AltiumOleWriter) -> None:
        """
        Keep the stored ObjectDefinitions stream.

        Its records are written back as stored, so its stored Weight stays
        with them, as for any stream whose record count is unchanged (see
        `_build_stream_data`).
        """
        del writer
        source = _root_stream(self._source_streams, "ObjectDefinitions")
        if source is None:
            return
        warehouse = _parse_warehouse(source, "ObjectDefinitions")
        self._object_definitions_header = warehouse.header

    @staticmethod
    def _writer_has_root_stream(writer: AltiumOleWriter, name: str) -> bool:
        return _root_stream_path(writer._streams, name) is not None

    @staticmethod
    def _edit_writer_root_stream(
        writer: AltiumOleWriter, name: str, *, data: bytes
    ) -> None:
        path = _root_stream_path(writer._streams, name)
        writer.editEntry(path or name, data=data)

    def _refresh_staged_owner_map(self) -> None:
        self._fileheader_raw_records = self._raw_records_for_objects(
            self._fileheader_objects
        )
        self._additional_raw_records = self._raw_records_for_objects(
            self._additional_objects
        )
        self._validate_and_assign_owner_refs()

    def _reuse_context_stream_if_unchanged(
        self, stream: str, candidate: bytes
    ) -> bytes:
        """Write each record that reads the same as a stored one as stored."""
        source = _root_stream(self._source_streams, stream)
        if source is None:
            return candidate
        return _reuse_stored_records(source, candidate, stream)

    @staticmethod
    def _replace_first_frame(source: bytes, candidate: bytes) -> bytes:
        source_end = 4 + int.from_bytes(source[:4], "little")
        candidate_end = 4 + int.from_bytes(candidate[:4], "little")
        return candidate[:candidate_end] + source[source_end:]

    def _objects_for_stream(self, stream: str) -> list[object]:
        """Return the staged physical vector without collapsing stream partitions."""
        if not self._index_sync_dirty and stream not in self._stream_weight_dirty:
            return list(
                self._fileheader_objects
                if stream == "FileHeader"
                else self._additional_objects
            )
        objects = [
            obj
            for obj in self.all_objects
            if getattr(obj, "_source_stream", "FileHeader") == stream
        ]
        self._sync_dirty_stream_owner_indices(
            objects,
            stream,
            base_objects=self._fileheader_objects,
        )
        return objects

    def _sync_dirty_stream_owner_indices(
        self,
        objects: list[object],
        stream: str,
        *,
        base_objects: Collection[object],
    ) -> None:
        """Apply owner positions within one selected physical stream vector."""
        # OwnerIndex counts warehouse slots (`_warehouse_slots`).
        local_positions = {
            id(obj): index for index, obj in enumerate(_warehouse_slots(objects))
        }
        base_positions = {
            id(obj): index for index, obj in enumerate(_warehouse_slots(base_objects))
        }
        for obj in objects:
            parent = getattr(obj, "parent", None)
            if parent is None:
                continue
            owner = local_positions.get(id(parent))
            uses_additional = stream == "Additional" and owner is not None
            if owner is None and stream == "Additional":
                owner = base_positions.get(id(parent))
            if owner is None:
                continue
            self._set_owned_object_owner_index(obj, owner)
            if hasattr(obj, "owner_index_additional_list"):
                _as_dynamic(obj).owner_index_additional_list = uses_additional

    def _validate_staged_writer(self, writer: AltiumOleWriter) -> None:
        fileheader_data = _root_stream(writer._streams, "FileHeader")
        if fileheader_data is None:
            raise SchDocContainerError(
                "missing", "output is missing FileHeader", stream="FileHeader"
            )
        _require_schdoc_file_kind(
            _parse_warehouse(fileheader_data, "FileHeader").header
        )
        additional_data = _root_stream(writer._streams, "Additional")
        if additional_data is not None:
            _parse_warehouse(additional_data, "Additional")
        definitions_data = _root_stream(writer._streams, "ObjectDefinitions")
        if definitions_data is not None:
            _parse_warehouse(definitions_data, "ObjectDefinitions")
        _parse_storage(_root_stream(writer._streams, "Storage"))

    def _write_staged_container(self, writer: AltiumOleWriter, filepath: Path) -> None:
        filepath.parent.mkdir(parents=True, exist_ok=True)
        handle, temporary_name = tempfile.mkstemp(
            prefix=f".{filepath.name}.", suffix=".tmp", dir=filepath.parent
        )
        os.close(handle)
        temporary = Path(temporary_name)
        try:
            writer.write(temporary)
            AltiumSchDoc(temporary)
            os.replace(temporary, filepath)
        finally:
            temporary.unlink(missing_ok=True)

    def _prepare_commit_plan(
        self,
        staged: "AltiumSchDoc",
        writer: AltiumOleWriter,
        filepath: Path,
        *,
        object_map: dict[int, object],
    ) -> _SchDocCommitPlan:
        source_streams = dict(writer._streams)
        return _SchDocCommitPlan(
            object_states=self._mapped_commit_states(staged, object_map),
            objects=ObjectCollection(self._mapped_objects(staged.objects, object_map)),
            sheet=self._mapped_object(staged.sheet, object_map),
            fileheader_objects=self._mapped_objects(
                staged._fileheader_objects, object_map
            ),
            additional_objects=self._mapped_objects(
                staged._additional_objects, object_map
            ),
            definition_objects=self._mapped_objects(
                staged._object_definition_objects, object_map
            ),
            fileheader_raw_records=self._raw_records_for_objects(
                list(staged._fileheader_objects)
            ),
            additional_raw_records=self._raw_records_for_objects(
                list(staged._additional_objects)
            ),
            normalized_owner_refs={
                id(object_map[staged_id]): reference
                for staged_id, reference in staged._normalized_owner_refs.items()
                if staged_id in object_map
            },
            fileheader_header=self._copy_optional_header(staged._fileheader_header),
            additional_header=self._copy_optional_header(staged._additional_header),
            object_definitions_header=self._copy_optional_header(
                staged._object_definitions_header
            ),
            file_weight=staged._file_weight,
            embedded_images=dict(staged.embedded_images),
            source_streams=source_streams,
            source_storages=tuple(sorted(writer._storages)),
            raw_storage_entries=self._prepared_raw_storage_entries(source_streams),
            filepath=filepath,
        )

    @staticmethod
    def _mapped_object(target: object, object_map: dict[int, object]) -> object:
        live = object_map.get(id(target))
        if live is None:
            raise SchDocContainerError(
                "malformed", "staged SchDoc object has no live counterpart"
            )
        return live

    def _mapped_objects(
        self, targets: Iterable[object], object_map: dict[int, object]
    ) -> list[object]:
        return [self._mapped_object(target, object_map) for target in targets]

    def _mapped_commit_states(
        self, staged: "AltiumSchDoc", object_map: dict[int, object]
    ) -> tuple[_SchObjectSyncState, ...]:
        states = staged._capture_local_sync_state().objects
        return tuple(
            replace(state, target=self._mapped_object(state.target, object_map))
            for state in states
        )

    @staticmethod
    def _copy_optional_header(
        header: dict[str, object] | None,
    ) -> dict[str, object] | None:
        return dict(header) if header is not None else None

    def _prepared_raw_storage_entries(
        self, source_streams: dict[str, bytes]
    ) -> dict[str, tuple[bytes, bytes]]:
        entries = _parse_storage(_root_stream(source_streams, "Storage"))
        return {
            entry.name: (entry.binary_header, entry.compressed_data)
            for entry in entries
        }

    def _apply_commit_plan(self, plan: _SchDocCommitPlan) -> None:
        for state in plan.object_states:
            self._apply_object_sync_state(state.target, state)
        self._objects.clear()
        self._objects.extend(plan.objects)
        self.sheet = cast(AltiumSchSheet, plan.sheet)
        self._fileheader_objects = plan.fileheader_objects
        self._additional_objects = plan.additional_objects
        self._object_definition_objects = plan.definition_objects
        self._fileheader_raw_records = plan.fileheader_raw_records
        self._additional_raw_records = plan.additional_raw_records
        self._normalized_owner_refs = plan.normalized_owner_refs
        self._fileheader_header = plan.fileheader_header
        self._additional_header = plan.additional_header
        self._object_definitions_header = plan.object_definitions_header
        self._file_weight = plan.file_weight
        self.embedded_images = plan.embedded_images
        self._source_streams = plan.source_streams
        self._source_storages = plan.source_storages
        self._raw_storage_entries = plan.raw_storage_entries
        self.filepath = plan.filepath
        self._finish_local_sync()

    @staticmethod
    def _raw_records_for_objects(objects: list[object]) -> list[dict[str, object]]:
        records: list[dict[str, object]] = []
        for obj in objects:
            raw = getattr(obj, "_raw_record", None)
            if not isinstance(raw, dict):
                raise SchDocContainerError(
                    "malformed", "staged SchDoc object is missing its raw record"
                )
            records.append(dict(raw))
        return records

    def to_schdoc(self, filepath: Path | str, debug: bool = False) -> bool:
        """
        Write SchDoc to file.

        This is the single API for saving SchDoc files to disk.

        Behavior:
            - If loaded from an existing file via the constructor, uses round-trip mode
              to preserve the original OLE structure as much as possible.
            - If created fresh via `AltiumSchDoc()`, creates a new OLE file
              from scratch with proper FileHeader and Storage streams.

        Args:
            filepath: Output path for .SchDoc file
            debug: Enable debug output

        Returns:
            True if save was successful, False otherwise

        Raises:
            ValueError: If SchDoc doesn't meet minimum requirements (no Sheet)
        """
        # Validate minimum requirements
        if self.sheet is None:
            raise ValueError(
                "SchDoc must have a Sheet record. Use AltiumSchDoc() constructor to auto-create one."
            )

        filepath = Path(filepath)

        # Auto-detect mode: use round-trip if we have an original file
        if self.filepath and Path(self.filepath).exists():
            log.info(f"Saving SchDoc (round-trip mode): {filepath}")
            return self._save_roundtrip(filepath, debug)
        else:
            log.info(f"Creating SchDoc (from scratch): {filepath}")
            return self._create_new(filepath, debug)

    def save(self, filepath: Path | str, debug: bool = False) -> bool:
        """
        Save to binary SchDoc format.

        This is the canonical public write path. Prefer `save()` over
        format-specific helpers such as `to_schdoc()`.

                Args:
                    filepath: Output file path.
                    debug: Enable debug output.

                Returns:
                    True if successful.
        """
        return self.to_schdoc(Path(filepath), debug=debug)

    def _create_new(self, filepath: Path, debug: bool = False) -> bool:
        """
        Create new SchDoc from scratch (internal method).

        Called by to_schdoc() when no original file exists.

        Harness objects (RECORD 215-218) are written to the Additional stream,
        all other objects go to FileHeader stream. This is required for proper
        parent-child linking via OwnerIndexAdditionalList.
        """
        try:
            staged, object_map = self._clone_for_staging()
            ole_writer = staged._stage_new_writer(debug=debug)
            commit_plan = self._prepare_commit_plan(
                staged, ole_writer, filepath, object_map=object_map
            )
            staged._write_staged_container(ole_writer, filepath)
            self._apply_commit_plan(commit_plan)
            log.info(
                f"  Created successfully: {len(self.all_objects)} objects "
                f"(FileHeader: {len(staged._objects_for_stream('FileHeader'))}, "
                f"Additional: {len(staged._objects_for_stream('Additional'))})"
            )
            return True

        except Exception as e:
            log.error(f"  Error creating {filepath.name}: {e}")
            if debug:
                import traceback

                traceback.print_exc()
            return False

    def _stage_new_writer(self, *, debug: bool) -> AltiumOleWriter:
        from .altium_ole import AltiumOleWriter
        from .altium_utilities import encode_altium_record

        self._bind_all_objects_to_context()
        self._sync_embedded_images_from_objects()
        self._recalculate_indices()
        fileheader_objects = self._objects_for_stream("FileHeader")
        self._fileheader_objects = list(fileheader_objects)
        additional_objects = self._objects_for_stream("Additional")
        self._additional_objects = list(additional_objects)
        writer = AltiumOleWriter()
        writer.addEntry(
            "FileHeader",
            data=self._build_stream_data(fileheader_objects, "FileHeader", debug),
        )
        writer.addEntry(
            "Additional",
            data=self._build_stream_data(additional_objects, "Additional", debug),
        )
        self._refresh_staged_owner_map()
        storage_data = (
            self._build_storage_stream(debug)
            if self.embedded_images
            else encode_altium_record({"HEADER": "Icon storage"}, utf8_sidecars=True)
        )
        writer.addEntry("Storage", data=storage_data)
        self._stage_harness_connection_point_stream(writer, fileheader_objects)
        self._validate_staged_writer(writer)
        return writer

    def _build_stream_data(
        self,
        objects: list[Any],
        stream_type: str,
        debug: bool = False,
    ) -> bytes:
        """
        Build stream data for either FileHeader or Additional stream.

        Args:
            objects: List of objects to serialize
            stream_type: 'FileHeader' or 'Additional'
            debug: Enable debug output

        Returns:
            Bytes for the stream
        """
        from .altium_utilities import encode_altium_record

        from .altium_sch_stream_sync import _derive_stream_weight

        _derive_stream_weight(len(objects))
        self._refresh_harness_bundle_field_identities()
        staged_records = self._stage_stream_records(objects)
        record_count = _derive_stream_weight(
            len(staged_records) - _unread_tail_length(objects)
        )
        source = _root_stream(self._source_streams, stream_type)
        records_data: list[bytes] = []
        if source is not None and _records_read_as_stored(
            source, stream_type, staged_records
        ):
            # Every record reads as stored: the stored header, Weight
            # included, stays as stored, so the document reads in Altium as
            # before (Altium's importer document V5 reads i < Weight).
            records_data.append(_first_frame(source))
        else:
            # Altium writes the number of objects it exports
            # (Altium's exporter base V5); records Monkey keeps but Altium never
            # read, after the stored Weight, stay after the count.
            header_record = self._stream_header_with_weight(stream_type, record_count)
            records_data.append(encode_altium_record(header_record, utf8_sidecars=True))
            if stream_type == "FileHeader":
                self._file_weight = record_count
        records_data.extend(staged_records)
        self._stream_weight_dirty.discard(stream_type)
        return b"".join(records_data)

    def _stream_header_with_weight(
        self, stream_type: str, weight: int
    ) -> dict[str, object]:
        source = (
            self._fileheader_header
            if stream_type == "FileHeader"
            else self._additional_header
        )
        header = (
            self._new_stream_header(stream_type, weight)
            if source is None
            else self._updated_stream_header(source, stream_type, weight)
        )
        if stream_type == "FileHeader":
            self._fileheader_header = header
        else:
            self._additional_header = header
        return header

    def _new_stream_header(self, stream_type: str, weight: int) -> dict[str, object]:
        header: dict[str, object] = {
            "HEADER": "Protel for Windows - Schematic Capture Binary File Version 5.0"
        }
        if stream_type == "FileHeader":
            header.update(
                {
                    "Weight": str(weight),
                    "MinorVersion": "13",
                    "UniqueID": self._file_unique_id or "AAAAAAAA",
                }
            )
        elif weight:
            header["Weight"] = str(weight)
        return header

    @staticmethod
    def _updated_stream_header(
        source: dict[str, object], stream_type: str, weight: int
    ) -> dict[str, object]:
        header = dict(source)
        weight_key = next((key for key in header if key.casefold() == "weight"), None)
        if weight_key is not None:
            # A stored Weight that reads as this count (the integer read) keeps its
            # text.
            if _read_int(header[weight_key]) != weight:
                header[weight_key] = str(weight)
        elif stream_type == "FileHeader" or weight:
            header["Weight"] = str(weight)
        return header

    @staticmethod
    def _stage_stream_records(objects: list[object]) -> tuple[bytes, ...]:
        """Serialize every physical record before Weight or header state changes."""
        from .altium_utilities import encode_altium_record

        staged: list[bytes] = []
        for index, obj in enumerate(objects):
            serialize_to_record = getattr(obj, "serialize_to_record", None)
            if callable(serialize_to_record):
                record_obj = serialize_to_record()
                if not isinstance(record_obj, dict):
                    raise TypeError(
                        f"record {index} serialize_to_record() did not return a dict"
                    )
                record = {str(key): value for key, value in record_obj.items()}
            elif isinstance(obj, dict):
                record = obj
            else:
                raise TypeError(f"record {index} has no supported serializer")
            record = AltiumSchDoc._collapse_equivalent_field_duplicates(record)
            if getattr(obj, "_harness_bundle_field_role", None) == "length":
                name_key = next(
                    (key for key in record if key.casefold() == "name"), "Name"
                )
                record[name_key] = "LengthParameter"
            if not isinstance(obj, dict):
                _as_dynamic(obj)._raw_record = dict(record)
            staged.append(encode_altium_record(record, utf8_sidecars=True))
        return tuple(staged)

    @staticmethod
    def _collapse_equivalent_field_duplicates(
        record: dict[str, object],
    ) -> dict[str, object]:
        """Retain the first spelling of equal case-insensitive output fields."""
        result: dict[str, object] = {}
        seen: dict[str, object] = {}
        for key, value in record.items():
            folded = key.casefold()
            if folded not in seen:
                seen[folded] = value
                result[key] = value
                continue
            if seen[folded] != value:
                raise SchDocContainerError(
                    "duplicate", f"conflicting output field {key}"
                )
        return result

    def _build_additional_stream_objects(self) -> list[Any]:
        """
        Build the canonical Additional-stream object order from connector-owned state.
        """
        additional_objects: list[Any] = []
        top_level_additional = [
            obj
            for obj in self.all_objects
            if isinstance(obj, (AltiumSchHarnessConnector, AltiumSchSignalHarness))
        ]

        for obj in top_level_additional:
            self._mark_default_source_stream(obj)
            if isinstance(obj, AltiumSchSignalHarness):
                additional_objects.append(obj)
                continue

            connector_index = len(additional_objects)
            additional_objects.append(obj)

            for entry in list(getattr(obj, "entries", [])):
                self._prepare_harness_connector_child(obj, entry)
                entry.owner_index = connector_index if connector_index > 0 else 0
                entry.owner_index_additional_list = True
                additional_objects.append(entry)

            type_label = getattr(obj, "type_label", None)
            if type_label is not None:
                self._prepare_harness_connector_child(obj, type_label)
                type_label.owner_index = connector_index if connector_index > 0 else 0
                type_label.owner_index_additional_list = True
                type_label.not_auto_position = True
                additional_objects.append(type_label)

        return additional_objects

    def _build_additional_stream(self, debug: bool = False) -> bytes:
        """
        Build the Additional stream from current harness and signal-harness objects.
        """
        additional_objects = self._build_additional_stream_objects()
        if additional_objects:
            return self._build_stream_data(additional_objects, "Additional", debug)

        from .altium_utilities import encode_altium_record

        additional_header = {
            "HEADER": "Protel for Windows - Schematic Capture Binary File Version 5.0"
        }
        return encode_altium_record(additional_header, utf8_sidecars=True)

    def _build_fileheader_stream(self, debug: bool = False) -> bytes:
        """
        Build the FileHeader stream from all_objects.

        Note: This method is used for round-trip mode where the Additional stream
        is preserved from the original file. Only objects originally from FileHeader
        should be included here.

        Returns:
            Bytes for FileHeader stream
        """
        # Exclude objects that came from Additional stream (they're preserved separately)
        fileheader_objects = [
            obj
            for obj in self.all_objects
            if getattr(obj, "_source_stream", "FileHeader") != "Additional"
        ]
        return self._build_stream_data(fileheader_objects, "FileHeader", debug)

    def _build_storage_stream(self, debug: bool = False) -> bytes:
        """
        Build the Storage stream from embedded_images.

        Uses raw storage entries if available (byte-perfect round-trip),
        otherwise falls back to recompressing image data.

        Storage stream format used by Altium schematic image storage:
        - Header record: 4-byte length + "|HEADER=Icon storage|Weight=N"
        - For each embedded object:
            - 4 bytes: binary header (record_size | 0x01000000)
            - 1 byte: 0xD0 (208) - BINARY marker
            - 1 byte: filename length
            - N bytes: filename (full path, UTF-8)
            - 4 bytes: compressed data length (uint32 LE)
            - M bytes: zlib-compressed image data

        Returns:
            Bytes for Storage stream
        """
        from .altium_utilities import create_storage_stream

        return create_storage_stream(
            self.embedded_images,
            raw_entries=self._raw_storage_entries,
        )

    def to_json(self, filepath: Path | str | None = None) -> dict:
        """
        Export SchDoc to JSON format for interoperability testing.

        Creates a JSON structure compatible with the Altium JSON comparison tests.
        Format:
            {
                "Header": {
                    "Filename": "schematic.SchDoc",
                    "ObjectCount": N,
                },
                "Sheet": {...},  # Sheet properties
                "Objects": [...]  # All records as JSON
            }

        Args:
            filepath: Optional path to write JSON file.
                     If provided, writes to file and returns dict.
                     If None, just returns the dict.

        Returns:
            JSON-serializable dict of the schematic structure
        """
        result: dict[str, object] = {
            "Header": {
                "Filename": self.filepath.name
                if self.filepath
                else self._json_filename,
                "ObjectCount": len(self.all_objects),
                "ComponentCount": len(self.components),
                "WireCount": len(self.wires),
                "BusCount": len(self.buses),
                "NetLabelCount": len(self.net_labels),
                "PowerPortCount": len(self.power_ports),
                "CrossSheetConnectorCount": len(self.cross_sheet_connectors),
                "JunctionCount": len(self.junctions),
                "PortCount": len(self.ports),
                "SheetSymbolCount": len(self.sheet_symbols),
                "ImageCount": len(self.images),
                "EmbeddedImageCount": (
                    len(self.embedded_images)
                    if self.embedded_images or self.filepath is not None
                    else self._json_embedded_image_count
                ),
            },
            "Objects": [],
        }

        # Add font table if present
        header = cast(dict[str, object], result["Header"])
        if self.sheet and self.font_manager.fonts:
            header["FontCount"] = len(self.font_manager.fonts)
            header["Fonts"] = _schdoc_json_fonts(self.font_manager.fonts)

        # Export all objects in order
        for i, obj in enumerate(self.all_objects):
            json_obj = _schdoc_json_object(obj, i)
            if json_obj:
                cast(list[dict[str, object]], result["Objects"]).append(json_obj)

        # Write to file if path provided
        if filepath is not None:
            output_path = Path(filepath)
            with output_path.open("w", encoding="utf-8") as stream:
                json.dump(result, stream, indent=2, ensure_ascii=False)
            log.info("Exported SchDoc to JSON: %s", output_path)

        return result

    def to_tagged_json(self, filepath: Path | str | None = None) -> dict[str, object]:
        """Export the explicit versioned SchDoc interoperability envelope."""
        from .altium_sch_interop_contract import SCHDOC_INTEROP_SCHEMA

        result: dict[str, object] = {
            "schema": SCHDOC_INTEROP_SCHEMA,
            "document": self.to_json(),
        }
        if filepath is not None:
            output_path = Path(filepath)
            with output_path.open("w", encoding="utf-8") as stream:
                json.dump(result, stream, indent=2, ensure_ascii=False)
            log.info("Exported tagged SchDoc JSON: %s", output_path)
        return result

    @classmethod
    def from_json(
        cls,
        source: Path | str | dict,
    ) -> AltiumSchDoc:
        """
        Create a new SchDoc from JSON data.

                This is the public alternate-format ingest path. The returned document
                is reconstructed from the JSON payload without requiring a binary
                template file.
                To mutate an existing binary-backed document or template, instantiate
                ``AltiumSchDoc`` first and then call ``apply_json()``.

                Args:
                    source: JSON file path (Path or str) or parsed dict.

                Returns:
                    AltiumSchDoc instance with data loaded from JSON.
        """
        data = cls._load_json_source(source)
        instance = cls(create_sheet=False)
        instance._load_from_json_document(data)
        instance._validate_json_staged()
        return instance

    @staticmethod
    def _load_json_source(source: Path | str | dict) -> dict:
        """
        Load and validate a SchDoc JSON payload.
        """
        from .altium_sch_interop_contract import _unwrap_schdoc_interop_json

        data = load_bounded_json_source(source, limits=_SchJsonLimits())
        data = _unwrap_schdoc_interop_json(data)
        unexpected = set(data).difference({"Header", "Objects"})
        if unexpected:
            raise ValueError(
                f"Invalid JSON format: unexpected root key {min(unexpected)!r}"
            )
        if "Header" not in data:
            raise ValueError("Invalid JSON format: missing 'Header' key")
        if "Objects" not in data:
            raise ValueError("Invalid JSON format: missing 'Objects' key")

        return data

    def _validate_json_staged(self) -> None:
        """Serialize and reopen the complete candidate before JSON commit."""
        validation = deepcopy(self)
        writer = (
            validation._stage_roundtrip_writer(debug=False)
            if validation._source_streams
            else validation._stage_new_writer(debug=False)
        )
        with tempfile.TemporaryDirectory(prefix="altium-monkey-json-") as directory:
            validation._write_staged_container(
                writer, Path(directory) / "candidate.SchDoc"
            )

    def _load_from_json_document(
        self, data: dict, *, embedded_image_count: int | None = None
    ) -> None:
        """
        Rebuild this SchDoc from JSON without requiring a binary template.
        """
        self._reset_json_document_state()
        header = data["Header"]
        self._apply_json_document_header(header)
        rows = json_object_rows(
            data["Objects"],
            context="Objects",
            max_rows=self._json_limits.max_total_records_per_document,
        )
        if embedded_image_count is None:
            self._reject_unrepresentable_scratch_images(header, rows)
        self._validate_json_root_rows(rows)
        self._validate_json_declared_count(header, "ObjectCount", len(rows))
        records = self._json_document_records(data["Objects"])
        self._parse_json_document_records(records)
        self._finish_json_document_rebuild()
        self._validate_json_document_header(
            header, embedded_image_count=embedded_image_count
        )

    def _reset_json_document_state(self) -> None:
        self.filepath = None
        self.sheet = None
        self._objects = ObjectCollection()
        self.embedded_images = {}
        self._raw_storage_entries = {}
        self.object_definitions = {}
        self._object_definition_records = []
        self._fileheader_objects = []
        self._additional_objects = []
        self._unloaded_objects = []
        self._fileheader_raw_records = []
        self._additional_raw_records = []
        self._normalized_owner_refs = {}
        self._bounds_import_accessibility = {}
        self._font_manager = None

    def _apply_json_document_header(self, header: object) -> None:
        if not isinstance(header, Mapping):
            raise ValueError("SchDoc JSON Header must be an object")
        allowed = {
            "Filename",
            "ObjectCount",
            "ComponentCount",
            "WireCount",
            "BusCount",
            "NetLabelCount",
            "PowerPortCount",
            "CrossSheetConnectorCount",
            "JunctionCount",
            "PortCount",
            "SheetSymbolCount",
            "ImageCount",
            "EmbeddedImageCount",
            "FontCount",
            "Fonts",
            "UniqueID",
            "Weight",
        }
        unexpected = set(header).difference(allowed)
        if unexpected:
            raise ValueError(
                f"SchDoc JSON Header has unexpected field {min(unexpected)!r}"
            )
        filename = header.get("Filename")
        if not isinstance(filename, str) or not filename:
            raise ValueError("SchDoc JSON Header.Filename must be a non-empty string")
        self._json_filename = filename
        embedded_count = header.get("EmbeddedImageCount")
        if (
            isinstance(embedded_count, bool)
            or not isinstance(embedded_count, int)
            or embedded_count < 0
        ):
            raise ValueError(
                "SchDoc JSON Header.EmbeddedImageCount must be a non-negative integer"
            )
        self._json_embedded_image_count = embedded_count
        self._file_unique_id = None
        if "UniqueID" in header:
            unique_id = header["UniqueID"]
            if not isinstance(unique_id, str):
                raise ValueError("SchDoc JSON Header.UniqueID must be a string")
            self._file_unique_id = unique_id
        self._file_weight = None
        if "Weight" in header:
            weight_value = header["Weight"]
            if (
                isinstance(weight_value, bool)
                or not isinstance(weight_value, int)
                or not 0 <= weight_value <= 2**63 - 1
            ):
                raise ValueError(
                    "SchDoc JSON Header.Weight must be a bounded non-negative integer"
                )
            self._file_weight = weight_value

    @staticmethod
    def _reject_unrepresentable_scratch_images(
        header: Mapping[str, object],
        rows: tuple[Mapping[str, object], ...],
    ) -> None:
        if header.get("EmbeddedImageCount") != 0:
            raise ValueError("SchDoc scratch JSON cannot carry embedded image payloads")
        for index, row in enumerate(rows):
            if row.get("ObjectType") != SchJsonObjectType.IMAGE.value:
                continue
            value = _json_casefold_value(row, "EmbedImage", False)
            if (
                value is True
                or value == 1
                or (isinstance(value, str) and value.casefold() in {"t", "true", "1"})
            ):
                raise ValueError(
                    f"Objects[{index}] embeds an image but scratch JSON has no payload"
                )

    @staticmethod
    def _validate_json_root_rows(
        rows: tuple[Mapping[str, object], ...],
    ) -> None:
        if any(
            row.get("ObjectType") == SchJsonObjectType.FILE_HEADER.value for row in rows
        ):
            raise ValueError(
                "SchDoc JSON Objects cannot contain FileHeader pseudo-rows"
            )
        sheet_count = sum(
            row.get("ObjectType") == SchJsonObjectType.SHEET.value for row in rows
        )
        if (
            sheet_count != 1
            or not rows
            or rows[0].get("ObjectType") != SchJsonObjectType.SHEET.value
        ):
            raise ValueError(
                "SchDoc JSON must contain exactly one Sheet object at index zero"
            )

    @staticmethod
    def _validate_json_declared_count(header: object, field: str, actual: int) -> None:
        if not isinstance(header, Mapping):
            raise ValueError("SchDoc JSON Header must be an object")
        if field not in header:
            raise ValueError(f"SchDoc JSON Header.{field} is required")
        declared = header[field]
        if (
            isinstance(declared, bool)
            or not isinstance(declared, int)
            or declared != actual
        ):
            raise ValueError(f"SchDoc JSON Header.{field} is inconsistent")

    def _validate_json_document_header(
        self, header: object, *, embedded_image_count: int | None
    ) -> None:
        if not isinstance(header, Mapping):
            raise ValueError("SchDoc JSON Header must be an object")
        counts = {
            "ComponentCount": len(self.components),
            "WireCount": len(self.wires),
            "BusCount": len(self.buses),
            "NetLabelCount": len(self.net_labels),
            "PowerPortCount": len(self.power_ports),
            "CrossSheetConnectorCount": len(self.cross_sheet_connectors),
            "JunctionCount": len(self.junctions),
            "PortCount": len(self.ports),
            "SheetSymbolCount": len(self.sheet_symbols),
            "ImageCount": len(self.images),
            "EmbeddedImageCount": (
                self._json_embedded_image_count
                if embedded_image_count is None
                else embedded_image_count
            ),
        }
        for field, actual in counts.items():
            self._validate_json_declared_count(header, field, actual)
        self._validate_json_fonts(header)

    def _validate_json_fonts(self, header: Mapping[str, object]) -> None:
        fonts_value = header.get("Fonts")
        count_value = header.get("FontCount")
        if fonts_value is None and count_value is None:
            if self.font_manager.fonts:
                raise ValueError("SchDoc JSON Header font table is missing")
            return
        font_rows = self._validated_json_font_rows(fonts_value, count_value)
        seen_ids: set[int] = set()
        for index, value in enumerate(font_rows):
            font_id, expected = self._validate_json_font_row(value, index)
            if font_id in seen_ids:
                raise ValueError("SchDoc JSON Header.Fonts has a duplicate FontID")
            self._validate_json_font_match(font_id, expected)
            seen_ids.add(font_id)

    def _validated_json_font_rows(
        self, fonts_value: object, count_value: object
    ) -> list[object]:
        if isinstance(count_value, bool) or not isinstance(count_value, int):
            raise ValueError("SchDoc JSON Header.FontCount must be an integer")
        if not isinstance(fonts_value, list):
            raise ValueError("SchDoc JSON Header.Fonts must be a list")
        if count_value != len(fonts_value):
            raise ValueError("SchDoc JSON Header.FontCount is inconsistent")
        if count_value != len(self.font_manager.fonts):
            raise ValueError("SchDoc JSON Header font table is inconsistent")
        return fonts_value

    @staticmethod
    def _validate_json_font_row(
        value: object, index: int
    ) -> tuple[int, dict[str, object]]:
        context = f"SchDoc JSON Header.Fonts[{index}]"
        if not isinstance(value, Mapping):
            raise ValueError(f"{context} must be an object")
        unexpected = set(value).difference(
            {"FontID", "FontName", "FontSize", "Bold", "Italic"}
        )
        if unexpected:
            raise ValueError(f"{context} has unexpected field {min(unexpected)!r}")
        font_id = value.get("FontID")
        font_name = value.get("FontName")
        font_size = value.get("FontSize")
        if isinstance(font_id, bool) or not isinstance(font_id, int):
            raise ValueError(f"{context}.FontID is invalid")
        if font_id != index + 1:
            raise ValueError("SchDoc JSON Header.Fonts must use dense FontID values")
        if not isinstance(font_name, str) or not font_name:
            raise ValueError(f"{context}.FontName is invalid")
        if isinstance(font_size, bool) or not isinstance(font_size, int):
            raise ValueError(f"{context}.FontSize is invalid")
        AltiumSchDoc._validate_optional_json_bool_fields(value, context)
        return font_id, {
            "name": font_name,
            "size": font_size,
            "bold": value.get("Bold", False),
            "italic": value.get("Italic", False),
        }

    def _validate_json_font_match(
        self, font_id: int, expected: dict[str, object]
    ) -> None:
        actual = self.font_manager.fonts.get(font_id)
        normalized_actual = None
        if actual is not None:
            normalized_actual = {
                "name": actual.get("name"),
                "size": actual.get("size"),
                "bold": actual.get("bold", False),
                "italic": actual.get("italic", False),
            }
        if normalized_actual != expected:
            raise ValueError("SchDoc JSON Header font table is inconsistent")

    @staticmethod
    def _validate_optional_json_bool_fields(
        value: Mapping[str, object], context: str
    ) -> None:
        for field in ("Bold", "Italic"):
            if field in value and not isinstance(value[field], bool):
                raise ValueError(f"{context}.{field} must be a boolean")

    def _json_document_records(self, value: object) -> list[dict[str, object]]:
        rows = json_object_rows(
            value,
            context="Objects",
            max_rows=self._json_limits.max_total_records_per_document,
        )
        records: list[dict[str, Any]] = []
        blob_budget = JsonBlobBudget(
            self._json_limits.max_total_decompressed_blob_bytes
        )
        for index, json_obj in enumerate(rows):
            records.append(
                json_record_from_object(
                    json_obj,
                    context=f"Objects[{index}]",
                    max_binary_bytes=self._json_limits.max_record_bytes,
                    blob_budget=blob_budget,
                )
            )
        return records

    def _parse_json_document_records(self, records: list[dict[str, object]]) -> None:
        additional_types = {
            SchRecordType.HARNESS_CONNECTOR.value,
            SchRecordType.HARNESS_ENTRY.value,
            SchRecordType.HARNESS_TYPE.value,
            SchRecordType.SIGNAL_HARNESS.value,
            SchRecordType.BLANKET.value,
        }
        first_additional = next(
            (
                index
                for index, record in enumerate(records)
                if self._json_record_number(record) in additional_types
            ),
            len(records),
        )
        if any(
            self._json_record_number(record) not in additional_types
            for record in records[first_additional:]
        ):
            raise ValueError(
                "SchDoc JSON Additional-stream records must form a final block"
            )
        for stream, stream_records in (
            ("FileHeader", records[:first_additional]),
            ("Additional", records[first_additional:]),
        ):
            for index, record in enumerate(stream_records):
                self._parse_json_record(record, stream, index)

    def _parse_json_record(
        self, record: dict[str, object], stream: str, index: int
    ) -> None:
        # JSON rows are objects Monkey wrote, so each must import as an object;
        # there is no null warehouse slot to keep, unlike a binary stream.
        code = _record_code(record, stream)
        if self._parse_record(record, code, stream, index) is None:
            raise SchDocContainerError(
                "unsupported",
                f"unsupported SchDoc RECORD {code}",
                stream=stream,
                record_index=index,
            )

    @staticmethod
    def _json_record_number(record: Mapping[str, object]) -> int:
        value = record.get("RECORD")
        if isinstance(value, bool) or not isinstance(value, int | str):
            raise ValueError("SchDoc JSON object has an invalid record type")
        try:
            return int(value)
        except ValueError as exc:
            raise ValueError("SchDoc JSON object has an invalid record type") from exc

    def _finish_json_document_rebuild(self) -> None:
        if len(self._object_view(lambda obj: isinstance(obj, AltiumSchSheet))) != 1:
            raise ValueError("SchDoc JSON must contain exactly one Sheet object")
        self._rebuild_json_runtime_context()
        self._bind_all_objects_to_context()
        self._lock_loaded_object_identities()
        self._preserve_loaded_index_in_sheet = True

    def _rebuild_json_runtime_context(self) -> None:
        for obj in self.all_objects:
            if hasattr(obj, "parent"):
                _as_dynamic(obj).parent = None
        self._refresh_json_raw_record_context()
        self._validate_and_assign_owner_refs()
        self._capture_base_bounds_accessibility()
        self._build_component_hierarchy()
        self._build_parameterset_hierarchy()
        self._build_implementation_hierarchy()
        self._build_harness_and_sheet_hierarchy()
        self._link_embedded_images()
        self._set_all_parent_references()
        self._hydrate_harness_physical_models()

    def _update_from_json(self, data: dict) -> None:
        """
        Build and validate a complete replacement document from JSON.
        """
        rows = json_object_rows(
            data.get("Objects"),
            context="Objects",
            max_rows=self._json_limits.max_total_records_per_document,
        )
        if len(rows) != len(self.all_objects):
            raise ValueError(
                f"SchDoc JSON object count {len(rows)} does not match "
                f"template count {len(self.all_objects)}"
            )

        rebuilt = type(self)(create_sheet=False)
        rebuilt._json_limits = self._json_limits
        rebuilt._load_from_json_document(
            data, embedded_image_count=len(self.embedded_images)
        )
        if len(rebuilt.all_objects) != len(self.all_objects):
            raise ValueError("SchDoc JSON changes the template object inventory")
        self._validate_json_object_type_order(rebuilt)
        header = data["Header"]
        if not isinstance(header, Mapping):
            raise ValueError("SchDoc JSON Header must be an object")
        if "UniqueID" in header:
            self._file_unique_id = rebuilt._file_unique_id
        if "Weight" in header:
            self._file_weight = rebuilt._file_weight
        self._json_filename = rebuilt._json_filename
        self._apply_json_object_rows(rows)
        self._preserve_loaded_index_in_sheet = True
        self._rebuild_json_runtime_context()

    def _validate_json_object_type_order(self, rebuilt: AltiumSchDoc) -> None:
        for index, (current, replacement) in enumerate(
            zip(self.all_objects, rebuilt.all_objects, strict=True)
        ):
            if type(current) is not type(replacement):
                raise ValueError(f"SchDoc JSON changes object type at index {index}")

    def _apply_json_object_rows(self, rows: tuple[Mapping[str, object], ...]) -> None:
        blob_budget = JsonBlobBudget(
            self._json_limits.max_total_decompressed_blob_bytes
        )
        for index, (obj, row) in enumerate(zip(self.all_objects, rows, strict=True)):
            record = json_record_from_object(
                row,
                context=f"Objects[{index}]",
                max_binary_bytes=self._json_limits.max_record_bytes,
                blob_budget=blob_budget,
            )
            parser = getattr(obj, "parse_from_record", None)
            if not callable(parser):
                raise ValueError(f"SchDoc object at index {index} is not JSON mutable")
            parser(record, font_manager=self.font_manager)

    def _refresh_json_raw_record_context(self) -> None:
        self._fileheader_objects = self._objects_for_stream("FileHeader")
        self._additional_objects = self._objects_for_stream("Additional")
        self._fileheader_raw_records = self._raw_records_for_objects(
            self._fileheader_objects
        )
        self._additional_raw_records = self._raw_records_for_objects(
            self._additional_objects
        )
        self._link_embedded_images()

    def _commit_json_update(self, staged: object) -> None:
        if not isinstance(staged, AltiumSchDoc):
            raise TypeError("staged JSON update must be an AltiumSchDoc")
        self._adopt_json_state(staged)

    def _adopt_json_state(self, staged: AltiumSchDoc) -> None:
        old_objects = list(self._objects)
        staged_objects = list(staged._objects)
        for obj in old_objects:
            self._set_managed_unique_id_lock(obj, False)
            if hasattr(obj, "_bound_schematic_context"):
                _as_dynamic(obj)._bound_schematic_context = None
        for name, value in staged.__dict__.items():
            if name not in {"_objects", "_schematic_binding_context"}:
                setattr(self, name, value)
        self._objects.clear()
        self._objects.extend(staged_objects)
        self._schematic_binding_context = SchematicBindingContext(self, kind="schdoc")
        self._bind_all_objects_to_context()
        self._lock_loaded_object_identities()

    def _json_object_type_to_record_num(self, object_type: str) -> int:
        """
        Convert ObjectType string back to RECORD number.
        """
        record_type = sch_record_type_from_json_object_type(object_type)
        if record_type is None:
            return 0
        return record_type.value

    def extract_symbols(
        self,
        output_dir: Path,
        combined_schlib: bool = False,
        split_schlibs: bool = True,
        debug: bool = False,
        strip_parameters: bool = True,
        strip_implementations: bool = True,
    ) -> dict[str, bool]:
        """
        Extract symbols from placed components in this schematic.

        This implements Altium's "Make SchLib" functionality - extracting the
        embedded symbol definitions from placed component instances.

        Args:
            output_dir: Directory to save extracted SchLib files
            combined_schlib: If True, create a single multi-symbol SchLib file
                            named after the schematic (e.g., myschematic.SchLib)
            split_schlibs: If True, create individual SchLib files for each symbol
            debug: Enable debug output
            strip_parameters: If True (default), omit component PARAMETER records
                              from the extracted symbols. Use False when the
                              extracted SchLib should preserve source metadata.
            strip_implementations: If True (default), omit implementation/model
                                   records from the extracted symbols. Use False
                                   when the extracted SchLib should preserve
                                   footprint/model links.

        Returns:
            Dict mapping symbol name -> success status

        Notes:
            - Uses DesignItemId (actual part number) over LibReference (symbol name)
              for database library components
            - Emits one symbol per DesignItemId/LibReference. Multiple placed
              components with the same identifier share one extracted symbol even
              if raw Comment expressions, source library metadata, or extra
              parameters differ. Altium's interactive exporter may optionally emit
              suffixed duplicate variants for those cases; this API currently
              treats them as one functional symbol.
            - Handles coordinate translation and rotation un-rotation
            - Preserves multipart symbol structure (PartCount)
            - Embedded images from symbols are extracted to the SchLib files
        """
        from .altium_schdoc_symbol_extractor import write_extracted_symbols

        if self.filepath is None:
            raise ValueError("Cannot extract symbols: SchDoc has no filepath")
        log.info(f"Extracting symbols from: {self.filepath.name}")
        return write_extracted_symbols(
            self,
            Path(output_dir),
            combined_schlib=combined_schlib,
            split_schlibs=split_schlibs,
            debug=debug,
            strip_parameters=strip_parameters,
            strip_implementations=strip_implementations,
        )

    def extract_schlib(
        self,
        debug: bool = False,
        strip_parameters: bool = True,
        strip_implementations: bool = True,
    ) -> "AltiumSchLib":
        """
        Extract placed component symbols into an in-memory SchLib.

        This is the non-writing counterpart to `extract_symbols(...)`.
        """
        from .altium_schdoc_symbol_extractor import extract_schlib_from_schdoc

        return extract_schlib_from_schdoc(
            self,
            debug=debug,
            strip_parameters=strip_parameters,
            strip_implementations=strip_implementations,
        )

    def _symbol_asset_summaries(self) -> tuple[AltiumAssetSummary, ...]:
        """
        Return extractable SchDoc symbol summaries in extractor grouping order.
        """
        from .altium_schdoc_symbol_extractor import (
            _group_components_by_symbol,
            _get_actual_part_count,
            _sanitize_filename,
            _select_best_instance,
            _symbol_display_name,
            _symbol_storage_name,
        )

        source_path = str(self.filepath) if self.filepath is not None else None
        source_instance_id = source_instance_id_for(self, source_path)
        summaries: list[AltiumAssetSummary] = []
        for index, (symbol_key, instances) in enumerate(
            _group_components_by_symbol(self.components).items()
        ):
            template = _select_best_instance(instances)
            display_name = _symbol_display_name(symbol_key, template)
            storage_name = _symbol_storage_name(display_name)
            safe_name = _sanitize_filename(storage_name)
            kind = "sch_symbol"
            summaries.append(
                AltiumAssetSummary(
                    ref=AltiumAssetRef(
                        source_kind="schdoc",
                        source_path=source_path,
                        kind=kind,
                        key=semantic_asset_key(kind, symbol_key),
                        index=index,
                        name=symbol_key,
                        source_instance_id=source_instance_id,
                    ),
                    kind=kind,
                    name=symbol_key,
                    extraction_filename=f"{safe_name}.SchLib",
                    native_extension="SchLib",
                    can_extract=True,
                    payload_available=False,
                    details=SchSymbolAssetDetails(
                        display_name=display_name,
                        safe_name=safe_name,
                        component_count=len(instances),
                        component_designators=tuple(
                            self._component_designator_text(comp) for comp in instances
                        ),
                        selected_designator=self._component_designator_text(template),
                        lib_reference=str(getattr(template, "lib_reference", "") or ""),
                        design_item_id=str(
                            getattr(template, "design_item_id", "") or ""
                        ),
                        original_name=symbol_key,
                        pin_count=len(getattr(template, "pins", []) or []),
                        object_count=self._component_symbol_inventory_object_count(
                            template
                        ),
                        part_count=_get_actual_part_count(template),
                    ),
                )
            )
        return tuple(summaries)

    @staticmethod
    def _component_symbol_inventory_object_count(component: object) -> int:
        """
        Return the default extracted-symbol object count for inventory display.

        The default symbol extractor strips ordinary parameters and
        implementation/model records but retains pins, designators, and
        geometry. Match that public extraction profile so the inventory count
        is stable across Python and C++.
        """
        count = 1
        for child in getattr(component, "children", []) or []:
            if isinstance(child, AltiumSchParameter) and not isinstance(
                child, AltiumSchDesignator
            ):
                continue
            if isinstance(
                child,
                (
                    AltiumSchImplementationList,
                    AltiumSchImplementation,
                    AltiumSchMapDefiner,
                    AltiumSchMapDefinerList,
                    AltiumSchImplParams,
                ),
            ):
                continue
            count += 1
        return count

    @staticmethod
    def _component_designator_text(component: object) -> str:
        finder = getattr(component, "_find_designator_record", None)
        if callable(finder):
            designator = finder()
            if designator is not None:
                return str(getattr(designator, "text", "") or "")
        return str(getattr(component, "designator", "") or "")

    def asset_inventory(self, *, include_hashes: bool = False) -> AltiumAssetInventory:
        """
        Return extractable asset inventory for this SchDoc.
        """
        _ = include_hashes
        source_path = str(self.filepath) if self.filepath is not None else None
        return AltiumAssetInventory(
            source_kind="schdoc",
            source_path=source_path,
            assets=self._symbol_asset_summaries(),
        )

    def extract_symbol(
        self,
        ref_or_name_or_index: object,
        *,
        strip_parameters: bool = True,
        strip_implementations: bool = True,
        debug: bool = False,
    ) -> "AltiumSchLib":
        """
        Extract one placed SchDoc symbol as a single-symbol SchLib.
        """
        from .altium_schdoc_symbol_extractor import (
            _create_schlib_symbol_from_template,
            _first_instance_current_part_id,
            _group_components_by_symbol,
            _select_best_instance,
        )

        groups = list(_group_components_by_symbol(self.components).items())
        summaries = self._symbol_asset_summaries()
        index = selected_asset_index(
            ref_or_name_or_index,
            summaries=summaries,
            expected_source_kind="schdoc",
            expected_kind="sch_symbol",
        )
        symbol_key, instances = groups[index]
        template = _select_best_instance(instances)
        schlib, _safe_name, _symbol = _create_schlib_symbol_from_template(
            symbol_key,
            template,
            self,
            current_part_id=_first_instance_current_part_id(instances),
            strip_parameters=strip_parameters,
            strip_implementations=strip_implementations,
            debug=debug,
        )
        return schlib

    def extract_asset(self, ref: AltiumAssetRef) -> AltiumExtractedAsset:
        """
        Extract one asset selected from `asset_inventory()`.
        """
        if ref.source_kind != "schdoc":
            raise ValueError(
                f"asset reference source mismatch: expected schdoc, got {ref.source_kind}"
            )
        if ref.kind != "sch_symbol":
            raise ValueError(f"unsupported SchDoc extractable asset kind: {ref.kind}")

        summaries = self._symbol_asset_summaries()
        index = selected_asset_index(
            ref,
            summaries=summaries,
            expected_source_kind="schdoc",
            expected_kind="sch_symbol",
        )
        return AltiumExtractedAsset(
            ref=ref,
            filename=summaries[index].extraction_filename
            or f"symbol_{index:03d}.SchLib",
            schlib=self.extract_symbol(ref),
        )

    # Clean SchDoc API - user-friendly access methods

    # Component access

    def get_components(self) -> list[SchComponentInfo]:
        """
        Get all components with resolved children.

                Returns:
                    List of SchComponentInfo wrappers with designator, pins,
                    parameters, and footprint pre-resolved.
        """
        return [SchComponentInfo(record=comp) for comp in self.components]

    def get_component(self, designator: str) -> SchComponentInfo | None:
        """
        Find component by designator.

                Args:
                    designator: Component designator (e.g., "U1", "R1")

                Returns:
                    SchComponentInfo if found, None otherwise.
        """
        for comp in self.get_components():
            if comp.designator == designator:
                return comp
        return None

    # Pin access

    def get_all_pins(self) -> list[SchPinInfo]:
        """
        Get all pins across all components with component context.

                Returns:
                    List of SchPinInfo with pin data and parent component context.
        """
        result = []
        for comp_info in self.get_components():
            for pin in comp_info.pins:
                result.append(SchPinInfo(pin=pin, component=comp_info))
        return result

    def get_pins_for_component(self, designator: str) -> list[AltiumSchPin]:
        """
        Get pins for a specific component.

                Args:
                    designator: Component designator

                Returns:
                    List of AltiumSchPin records, empty if component not found.
        """
        comp = self.get_component(designator)
        return comp.pins if comp else []

    # Connectivity objects

    def get_wires(self) -> list[AltiumSchWire]:
        """
        Get all wire segments.
        """
        return list(self.wires)

    def get_net_labels(self) -> list[SchNetLabelInfo]:
        """
        Get all net labels with connection points.
        """
        return [SchNetLabelInfo(record=nl) for nl in self.net_labels]

    def get_power_ports(self) -> list[SchPowerPortInfo]:
        """
        Get all power port symbols with connection points.
        """
        return [SchPowerPortInfo(record=pp) for pp in self.power_ports]

    def get_cross_sheet_connectors(self) -> list[SchCrossSheetConnectorInfo]:
        """
        Get all off-sheet connectors with connection points.
        """
        return [
            SchCrossSheetConnectorInfo(record=connector)
            for connector in self.cross_sheet_connectors
        ]

    def get_ports(self) -> list[SchPortInfo]:
        """
        Get all sheet ports with connection points.
        """
        return [SchPortInfo(record=p) for p in self.ports]

    def get_junctions(self) -> list[AltiumSchJunction]:
        """
        Get all junction points.
        """
        return list(self.junctions)

    def get_buses(self) -> list[AltiumSchBus]:
        """
        Get all buses.
        """
        return list(self.buses)

    # Harness objects

    def get_harness_connectors(self) -> list[SchHarnessInfo]:
        """
        Get all harness connectors with their entries.
        """
        result = []
        for hc in self.harness_connectors:
            info = SchHarnessInfo(record=hc, entries=list(getattr(hc, "entries", [])))
            result.append(info)
        return result

    def get_signal_harnesses(self) -> list[AltiumSchSignalHarness]:
        """
        Get all signal harness wires.
        """
        return list(self.signal_harnesses)

    # -----------------------------------------------------------------
    # Hierarchy Objects
    # -----------------------------------------------------------------

    def get_sheet_symbols(self) -> list[SchSheetSymbolInfo]:
        """
        Get all sheet symbols with resolved entries.
        """
        result = []
        for ss in self.sheet_symbols:
            info = SchSheetSymbolInfo(
                record=ss, entries=list(getattr(ss, "entries", []))
            )
            result.append(info)
        return result

    # -----------------------------------------------------------------
    # Graphics Objects
    # -----------------------------------------------------------------

    def get_labels(self) -> list[AltiumSchLabel]:
        """
        Get all text labels (sheet-level only).
        """
        return list(self.labels)

    def get_rectangles(self) -> list[AltiumSchRectangle]:
        """
        Get all rectangles (sheet-level).
        """
        return [obj for obj in self.graphics if isinstance(obj, AltiumSchRectangle)]

    def get_lines(self) -> list[AltiumSchLine]:
        """
        Get all lines (sheet-level).
        """
        return [obj for obj in self.graphics if isinstance(obj, AltiumSchLine)]

    def __repr__(self) -> str:
        return f"<AltiumSchDoc {self.filepath.name if self.filepath else 'Unknown'}: {len(self.all_objects)} objects>"
