"""Internal parsers and validation helpers for ``AltiumMbaDoc``."""

from __future__ import annotations

import json
import math
import struct
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING

from ._altium_mbsdoc_zip import MbsZipError, ZipArchive, ZipEntry
from ._altium_multiboard_diagnostics import (
    MultiboardDiagnostic,
    MultiboardDiagnosticCode,
    MultiboardDiagnosticSeverity,
)

if TYPE_CHECKING:
    from .altium_mbadoc import (
        MbaComponentPlacement,
        MbaEngineFamily,
        MbaMate,
        MbaPart,
        MbaPartType,
        MbaSettings,
        MbaTransform,
        MbaTreeNode,
    )

MATRIX_FIELDS: tuple[str, ...] = tuple(
    f"M{r}{c}" for r in range(1, 5) for c in range(1, 5)
)
IDENTITY_ELEMENTS: tuple[float, ...] = tuple(float(i % 5 == 0) for i in range(16))
_DERIVED_TOL = 1e-5


def float32(value: float) -> float:
    """Round a numeric value to IEEE-754 single precision, preserving +0.0."""
    try:
        packed = struct.unpack("<f", struct.pack("<f", float(value)))[0]
    except OverflowError:
        return math.copysign(math.inf, value)
    return 0.0 if packed == 0.0 else packed


def f32_json_number(value: float) -> float:
    """Return a Python float whose JSON text matches concise float32 formatting."""
    f = float32(value)
    if f == 0.0:
        return 0.0
    for digits in range(1, 10):
        candidate = float(f"{f:.{digits}g}")
        if float32(candidate) == f:
            return candidate
    return f


def decode_json_object(
    payload: bytes,
    member_name: str,
    diagnostics: list[MultiboardDiagnostic],
) -> dict[str, object] | None:
    """Decode UTF-8 (with optional BOM) JSON object, recording diagnostics on error."""
    try:
        text = payload.decode("utf-8-sig")
        parsed = json.loads(text)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        diagnostics.append(
            MultiboardDiagnostic.create(
                MultiboardDiagnosticCode.JSON_MALFORMED,
                f"Malformed JSON in {member_name}: {exc}",
                severity=MultiboardDiagnosticSeverity.ERROR,
                section=member_name,
            )
        )
        return None
    if not isinstance(parsed, dict):
        diagnostics.append(
            MultiboardDiagnostic.create(
                MultiboardDiagnosticCode.JSON_MALFORMED,
                f"Expected a JSON object in {member_name}",
                severity=MultiboardDiagnosticSeverity.ERROR,
                section=member_name,
            )
        )
        return None
    return parsed


def _as_opt_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    return None


def _as_opt_float(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and math.isfinite(float(value)):
        return float(value)
    return None


def _as_opt_str(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _as_bool(value: object, default: bool) -> bool:
    return value if isinstance(value, bool) else default


def _parse_int_xyz(value: object) -> tuple[int, int, int] | None:
    if not isinstance(value, Mapping):
        return None
    x, y, z = _as_opt_int(value.get("X")), _as_opt_int(value.get("Y")), _as_opt_int(value.get("Z"))
    if x is None or y is None or z is None:
        return None
    return (x, y, z)


def _norm_key(name: str) -> str:
    return name.replace("/", "\\").lower()


def find_root_entry(archive: ZipArchive, target_name: str) -> ZipEntry | None:
    """Find a root-level archive member case-insensitively."""
    wanted = target_name.lower()
    for entry in archive.entries:
        if "\\" not in entry.raw_name and "/" not in entry.raw_name:
            if entry.raw_name.lower() == wanted:
                return entry
    return None


def read_entry_safe(
    archive: ZipArchive,
    entry: ZipEntry,
    diagnostics: list[MultiboardDiagnostic],
) -> bytes | None:
    """Read an archive entry, recording a warning diagnostic if unreadable."""
    try:
        return archive.read(entry)
    except MbsZipError as exc:
        diagnostics.append(
            MultiboardDiagnostic.create(
                MultiboardDiagnosticCode.CONTAINER_MEMBER_UNREADABLE,
                f"Could not read member {entry.raw_name}: {exc}",
                severity=MultiboardDiagnosticSeverity.WARNING,
                section=entry.raw_name,
            )
        )
        return None


def _vector_matches(
    actual: object, expected: Sequence[float], axes: str
) -> bool:
    if not isinstance(actual, Mapping):
        return False
    for axis, exp in zip(axes, expected, strict=True):
        raw = _as_opt_float(actual.get(axis))
        if raw is None:
            return False
        if abs(float32(raw) - float32(exp)) > _DERIVED_TOL:
            return False
    return True


def _derived_vector_checks(
    pose: tuple[float, ...],
) -> list[tuple[str, Sequence[float], str]]:
    rows = [pose[i : i + 4] for i in range(0, 16, 4)]
    checks: list[tuple[str, Sequence[float], str]] = []
    for i, row in enumerate(rows):
        checks.append((f"Row{i + 1}", row, "XYZW"))
        checks.append((f"Column{i + 1}", pose[i::4], "XYZW"))
    for i, (pos_key, neg_key) in enumerate(
        (("Right", "Left"), ("Up", "Down"), ("Backward", "Forward"))
    ):
        checks.append((pos_key, rows[i][:3], "XYZ"))
        checks.append((neg_key, tuple(-v for v in rows[i][:3]), "XYZ"))
    checks.append(("TranslationVector", rows[3][:3], "XYZ"))
    checks.append(("ScaleVector", (pose[0], pose[5], pose[10]), "XYZ"))
    return checks


def _emit_field_mismatch(
    diagnostics: list[MultiboardDiagnostic] | None,
    message: str,
    member_name: str,
    detail: str,
) -> None:
    if diagnostics is not None:
        diagnostics.append(
            MultiboardDiagnostic.create(
                MultiboardDiagnosticCode.FIELD_TYPE_MISMATCH,
                message,
                section=member_name,
                detail=detail,
            )
        )


def check_sharpdx_derived(
    matrix: Mapping[str, object],
    pose: tuple[float, ...],
    member_name: str,
    diagnostics: list[MultiboardDiagnostic],
) -> None:
    """Report diagnostics when SharpDX derived matrix keys disagree with M11..M44."""
    for key, expected, axes in _derived_vector_checks(pose):
        actual = matrix.get(key)
        if actual is not None and not _vector_matches(actual, expected, axes):
            _emit_field_mismatch(
                diagnostics,
                f"Transform derived property '{key}' disagrees with M11..M44",
                member_name,
                key,
            )

    if isinstance(matrix.get("IsIdentity"), bool):
        expected_id = all(
            abs(float32(a - b)) < float32(1e-6)
            for a, b in zip(pose, IDENTITY_ELEMENTS, strict=True)
        )
        if matrix["IsIdentity"] != expected_id:
            _emit_field_mismatch(
                diagnostics,
                "Transform derived property 'IsIdentity' disagrees with M11..M44",
                member_name,
                "IsIdentity",
            )


def _read_matrix_scalar(
    matrix: Mapping[str, object],
    key: str,
    member_name: str,
    diagnostics: list[MultiboardDiagnostic] | None,
) -> float | None:
    num = _as_opt_float(matrix[key])
    if num is None:
        _emit_field_mismatch(
            diagnostics,
            f"Transform.{key} in {member_name} must be a finite number",
            member_name,
            f"Transform.{key}",
        )
        return None
    f = float32(num)
    if not math.isfinite(f):
        _emit_field_mismatch(
            diagnostics,
            f"Transform.{key} in {member_name} overflows float32",
            member_name,
            f"Transform.{key}",
        )
        return None
    return f


def extract_matrix_elements(
    matrix: object,
    member_name: str,
    diagnostics: list[MultiboardDiagnostic] | None,
) -> tuple[float, ...] | None:
    """Extract 16 float32 elements from a SharpDX Transform JSON object."""
    if matrix is None:
        return None
    if not isinstance(matrix, Mapping):
        _emit_field_mismatch(
            diagnostics,
            f"Transform in {member_name} must be a JSON object",
            member_name,
            "Transform",
        )
        return None
    if not all(key in matrix for key in MATRIX_FIELDS):
        return None
    values: list[float] = []
    for key in MATRIX_FIELDS:
        val = _read_matrix_scalar(matrix, key, member_name, diagnostics)
        if val is None:
            return None
        values.append(val)
    pose = tuple(values)
    if diagnostics is not None:
        check_sharpdx_derived(matrix, pose, member_name, diagnostics)
    return pose


def parse_settings(
    archive: ZipArchive,
    diagnostics: list[MultiboardDiagnostic],
    settings_cls: type[MbaSettings],
    engine_cls: type[MbaEngineFamily],
) -> MbaSettings | None:
    """Parse root ``settings.json`` when present."""
    entry = find_root_entry(archive, "settings.json")
    if entry is None:
        return None
    payload = read_entry_safe(archive, entry, diagnostics)
    if payload is None:
        return None
    obj = decode_json_object(payload, entry.raw_name, diagnostics)
    if obj is None:
        return None
    doc_ver = obj.get("DocumentVersion")
    version = _as_opt_int(doc_ver.get("Version")) if isinstance(doc_ver, Mapping) else None
    subversion = _as_opt_int(doc_ver.get("Subversion")) if isinstance(doc_ver, Mapping) else None
    if version is None:
        engine = engine_cls.UNKNOWN
    elif version >= 3:
        engine = engine_cls.OCC
    else:
        engine = engine_cls.C3D
    return settings_cls(
        version=version,
        subversion=subversion,
        engine_family=engine,
        measurement_system=_as_opt_int(obj.get("MeasurementSystem")),
    )


def parse_docdata_uid(
    archive: ZipArchive, diagnostics: list[MultiboardDiagnostic]
) -> str | None:
    """Parse ``UniqueId`` from root ``docdata.json`` when present."""
    entry = find_root_entry(archive, "docdata.json")
    if entry is None:
        return None
    payload = read_entry_safe(archive, entry, diagnostics)
    if payload is None:
        return None
    obj = decode_json_object(payload, entry.raw_name, diagnostics)
    if obj is None:
        return None
    return _as_opt_str(obj.get("UniqueId"))


def parse_projection_type(
    archive: ZipArchive, diagnostics: list[MultiboardDiagnostic]
) -> int | None:
    """Parse ``View3DOptions.ProjectionType`` from root ``view.configjson``."""
    entry = find_root_entry(archive, "view.configjson")
    if entry is None:
        return None
    payload = read_entry_safe(archive, entry, diagnostics)
    if payload is None:
        return None
    obj = decode_json_object(payload, entry.raw_name, diagnostics)
    if obj is None:
        return None
    opts = obj.get("View3DOptions")
    if isinstance(opts, Mapping):
        return _as_opt_int(opts.get("ProjectionType"))
    return None


def _build_tree_node(
    raw: object,
    tree_cls: type[MbaTreeNode],
    member_name: str,
    diagnostics: list[MultiboardDiagnostic],
) -> MbaTreeNode | None:
    if not isinstance(raw, Mapping):
        diagnostics.append(
            MultiboardDiagnostic.create(
                MultiboardDiagnosticCode.FIELD_TYPE_MISMATCH,
                f"Expected object for tree node in {member_name}",
                section=member_name,
                detail="Children",
            )
        )
        return None
    raw_children = raw.get("Children")
    children: list[MbaTreeNode] = []
    if isinstance(raw_children, list):
        for child in raw_children:
            node = _build_tree_node(child, tree_cls, member_name, diagnostics)
            if node is not None:
                children.append(node)
    elif raw_children is not None:
        diagnostics.append(
            MultiboardDiagnostic.create(
                MultiboardDiagnosticCode.FIELD_TYPE_MISMATCH,
                f"Children in {member_name} must be a list",
                section=member_name,
                detail="Children",
            )
        )
    return tree_cls(
        uid=_as_opt_str(raw.get("DataModelUniqueId")),
        name=_as_opt_str(raw.get("Name")),
        designator=_as_opt_str(raw.get("Designator")),
        title=_as_opt_str(raw.get("Title")),
        children=tuple(children),
    )


def parse_tree(
    archive: ZipArchive,
    diagnostics: list[MultiboardDiagnostic],
    tree_cls: type[MbaTreeNode],
) -> MbaTreeNode | None:
    """Parse root ``tree.treejson`` when present."""
    entry = find_root_entry(archive, "tree.treejson")
    if entry is None:
        return None
    payload = read_entry_safe(archive, entry, diagnostics)
    if payload is None:
        return None
    obj = decode_json_object(payload, entry.raw_name, diagnostics)
    if obj is None:
        return None
    return _build_tree_node(obj, tree_cls, entry.raw_name, diagnostics)


def parse_mates(
    archive: ZipArchive,
    internal_to_source: Mapping[int, str],
    diagnostics: list[MultiboardDiagnostic],
    mate_cls: type[MbaMate],
) -> tuple[MbaMate, ...]:
    """Parse root ``mates.matesjson`` when present."""
    entry = find_root_entry(archive, "mates.matesjson")
    if entry is None:
        return ()
    payload = read_entry_safe(archive, entry, diagnostics)
    if payload is None:
        return ()
    obj = decode_json_object(payload, entry.raw_name, diagnostics)
    if obj is None:
        return ()
    pairs = obj.get("MatingPairs")
    if pairs is None:
        return ()
    if not isinstance(pairs, list):
        diagnostics.append(
            MultiboardDiagnostic.create(
                MultiboardDiagnosticCode.FIELD_TYPE_MISMATCH,
                f"MatingPairs in {entry.raw_name} must be a list",
                section=entry.raw_name,
                detail="MatingPairs",
            )
        )
        return ()
    result: list[MbaMate] = []
    for raw in pairs:
        if not isinstance(raw, Mapping):
            diagnostics.append(
                MultiboardDiagnostic.create(
                    MultiboardDiagnosticCode.FIELD_TYPE_MISMATCH,
                    f"MatingPairs item in {entry.raw_name} must be an object",
                    section=entry.raw_name,
                    detail="MatingPairs",
                )
            )
            continue
        result.append(_build_mate(raw, internal_to_source, mate_cls))
    return tuple(result)


def _as_mapping(value: object) -> Mapping[str, object]:
    return value if isinstance(value, Mapping) else {}


def _build_mate(
    raw: Mapping[str, object],
    internal_to_source: Mapping[int, str],
    mate_cls: type[MbaMate],
) -> MbaMate:
    item_a = _as_mapping(raw.get("ItemA"))
    item_b = _as_mapping(raw.get("ItemB"))
    settings = _as_mapping(raw.get("Settings"))
    part_a_int = _as_opt_int(item_a.get("SuperassemblyUID"))
    part_b_int = _as_opt_int(item_b.get("SuperassemblyUID"))
    xo = _as_opt_float(settings.get("XOffset")) or 0.0
    yo = _as_opt_float(settings.get("YOffset")) or 0.0
    zo = _as_opt_float(settings.get("ZOffset")) or 0.0
    rot = _as_opt_float(settings.get("Rotation")) or 0.0
    return mate_cls(
        mate_id=_as_opt_int(raw.get("MateID")),
        uiid=_as_opt_str(raw.get("UIID")),
        environment=_as_opt_int(raw.get("Environment")),
        mate_type=_as_opt_int(raw.get("Type")),
        orientation=_as_opt_int(raw.get("Orientation")),
        part_a_internal_uid=part_a_int,
        part_b_internal_uid=part_b_int,
        part_a_uid=internal_to_source.get(part_a_int) if part_a_int is not None else None,
        part_b_uid=internal_to_source.get(part_b_int) if part_b_int is not None else None,
        component_a_uid=_as_opt_int(item_a.get("ComponentUID")),
        component_b_uid=_as_opt_int(item_b.get("ComponentUID")),
        offsets_mm=(xo, yo, zo),
        rotation_rad=rot,
        parent_mba_unique_id=_as_opt_str(raw.get("ParentMBAUniqueID")),
    )


def folder_of(member_name: str) -> str:
    """Return the leading folder name of a ZIP member path, or empty string."""
    normalized = member_name.replace("/", "\\")
    idx = normalized.find("\\")
    return normalized[:idx] if idx >= 0 else ""


def parse_part(
    member_name: str,
    payload: bytes,
    diagnostics: list[MultiboardDiagnostic],
    part_cls: type[MbaPart],
    part_type_cls: type[MbaPartType],
    transform_cls: type[MbaTransform],
) -> MbaPart:
    """Decode one ``general.partjson`` payload leniently into an ``MbaPart``."""
    data = decode_json_object(payload, member_name, diagnostics)
    folder = folder_of(member_name)
    if data is None:
        return part_cls(
            member_name=member_name,
            folder_name=folder,
            source_uid=None,
            designator=None,
            part_type=part_type_cls.UNKNOWN,
            internal_uid=None,
            design_file_name=None,
            document_path=None,
            parent_mba_unique_id=None,
            title=None,
            is_locked=False,
            is_visible=True,
            is_transparent=False,
            unit=None,
            pcb_initial_offset_iu=None,
            transform=None,
        )
    eco = data.get("EcoProps")
    if eco is not None and not isinstance(eco, Mapping):
        diagnostics.append(
            MultiboardDiagnostic.create(
                MultiboardDiagnosticCode.FIELD_TYPE_MISMATCH,
                f"EcoProps in {member_name} must be an object",
                section=member_name,
                detail="EcoProps",
            )
        )
        eco = {}
    eco_map: Mapping[str, object] = eco if isinstance(eco, Mapping) else {}
    raw_pt = _as_opt_int(data.get("PartType"))
    try:
        part_type = part_type_cls(raw_pt) if raw_pt is not None else part_type_cls.UNKNOWN
    except ValueError:
        part_type = part_type_cls.UNKNOWN
    elements = extract_matrix_elements(data.get("Transform"), member_name, diagnostics)
    transform = transform_cls.from_raw_matrix(elements) if elements is not None else None
    return part_cls(
        member_name=member_name,
        folder_name=folder,
        source_uid=_as_opt_str(eco_map.get("SourceUniqueID")),
        designator=_as_opt_str(eco_map.get("Designator")),
        part_type=part_type,
        internal_uid=_as_opt_int(data.get("InternalUID")),
        design_file_name=_as_opt_str(data.get("DesignFileName")),
        document_path=_as_opt_str(data.get("DocumentPath")),
        parent_mba_unique_id=_as_opt_str(data.get("ParentMBAUniqueID")),
        title=_as_opt_str(data.get("Title")),
        is_locked=_as_bool(data.get("IsLocked"), False),
        is_visible=_as_bool(data.get("IsVisible"), True),
        is_transparent=_as_bool(data.get("IsTransparent"), False),
        unit=_as_opt_int(data.get("Unit")),
        pcb_initial_offset_iu=_parse_int_xyz(data.get("PCBInitialOffset")),
        transform=transform,
    )


def check_c3d_required_members(
    parts: Sequence[MbaPart],
    member_names: Sequence[str],
    settings: MbaSettings | None,
    engine_cls: type[MbaEngineFamily],
    diagnostics: list[MultiboardDiagnostic],
) -> None:
    """Report missing ``geometry.bin`` or ``STEP\\version.txt`` on C3D parts."""
    if settings is not None and settings.engine_family is engine_cls.OCC:
        return
    known = {_norm_key(name) for name in member_names}
    for part in parts:
        if not part.folder_name:
            continue
        for suffix in ("geometry.bin", "STEP\\version.txt"):
            expected = f"{part.folder_name}\\{suffix}"
            if _norm_key(expected) not in known:
                diagnostics.append(
                    MultiboardDiagnostic.create(
                        MultiboardDiagnosticCode.CONTAINER_MEMBER_MISSING,
                        f"Missing required C3D part member {expected}",
                        severity=MultiboardDiagnosticSeverity.WARNING,
                        section=part.member_name,
                        detail=expected,
                    )
                )


def _extract_model_ids(raw_gens: object) -> tuple[int, ...]:
    if not isinstance(raw_gens, list):
        return ()
    ids: list[int] = []
    for gen in raw_gens:
        if isinstance(gen, Mapping):
            mid = _as_opt_int(gen.get("ModelID"))
            if mid is not None:
                ids.append(mid)
    return tuple(ids)


def parse_part_components(
    payload: bytes,
    member_name: str,
    comp_cls: type[MbaComponentPlacement],
    transform_cls: type[MbaTransform],
) -> tuple[MbaComponentPlacement, ...]:
    """Lazily parse ``Components[]`` from one ``general.partjson`` payload."""
    diags: list[MultiboardDiagnostic] = []
    data = decode_json_object(payload, member_name, diags)
    raw_comps = data.get("Components") if data is not None else None
    if not isinstance(raw_comps, list):
        return ()
    out: list[MbaComponentPlacement] = []
    for item in raw_comps:
        if not isinstance(item, Mapping):
            continue
        elements = extract_matrix_elements(item.get("Transform"), member_name, None)
        transform = transform_cls.from_raw_matrix(elements) if elements is not None else None
        raw_source_uid = _as_opt_str(item.get("SourceUniqueId"))
        source_uid = (
            raw_source_uid
            if raw_source_uid is not None
            else _as_opt_str(item.get("SourceUniqueID"))
        )
        out.append(
            comp_cls(
                designator=_as_opt_str(item.get("Designator")),
                source_unique_id=source_uid,
                internal_uid=_as_opt_int(item.get("InternalUID")),
                transform=transform,
                model_ids=_extract_model_ids(item.get("Generics")),
            )
        )
    return tuple(out)
