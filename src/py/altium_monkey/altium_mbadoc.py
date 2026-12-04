"""Read multi-board assemblies (.MbaDoc) and write targeted part pose edits."""

from __future__ import annotations

import json
import math
import os
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import IntEnum, StrEnum
from pathlib import Path
from typing import Self

from ._altium_mbadoc_parse import (
    IDENTITY_ELEMENTS,
    MATRIX_FIELDS,
    check_c3d_required_members,
    f32_json_number,
    float32,
    parse_docdata_uid,
    parse_mates,
    parse_part,
    parse_part_components,
    parse_projection_type,
    parse_settings,
    parse_tree,
    read_entry_safe,
)
from ._altium_mbadoc_zip import rewrite_zip_members
from ._altium_mbsdoc_zip import ZipArchive
from ._altium_multiboard_diagnostics import MultiboardDiagnostic

_AFFINE_TOL = 1e-4
_RIGID_TOL = 1e-4
_DET_MIN = 1e-6


class MbaPartType(IntEnum):
    """Part kind stored in ``PartType`` of ``general.partjson``."""

    PCB = 0
    MBA = 1
    STEP = 2
    UNKNOWN = -1


class MbaEngineFamily(StrEnum):
    """3D geometry engine family derived from ``settings.json`` version."""

    C3D = "c3d"
    OCC = "occ"
    UNKNOWN = "unknown"


def _det3(
    r00: float,
    r01: float,
    r02: float,
    r10: float,
    r11: float,
    r12: float,
    r20: float,
    r21: float,
    r22: float,
) -> float:
    return (
        r00 * (r11 * r22 - r12 * r21)
        - r01 * (r10 * r22 - r12 * r20)
        + r02 * (r10 * r21 - r11 * r20)
    )


def _validate_raw_elements(values: Sequence[float]) -> tuple[float, ...]:
    if len(values) != 16:
        raise ValueError("A part transform requires 16 row-major matrix elements")
    out: list[float] = []
    for raw in values:
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            raise ValueError("Transform elements must be finite float32 values")
        f = float32(float(raw))
        if not math.isfinite(f):
            raise ValueError("Transform elements must be finite float32 values")
        out.append(f)
    return tuple(out)


def _validate_affine_row_major(elements: tuple[float, ...]) -> None:
    if (
        abs(elements[3]) > _AFFINE_TOL
        or abs(elements[7]) > _AFFINE_TOL
        or abs(elements[11]) > _AFFINE_TOL
        or abs(elements[15] - 1.0) > _AFFINE_TOL
    ):
        raise ValueError(
            "Transform is not an affine row-vector matrix (expected M14=M24=M34=0, M44=1); "
            "use MbaTransform.from_raw_matrix for non-affine matrices"
        )
    det = _det3(
        elements[0],
        elements[1],
        elements[2],
        elements[4],
        elements[5],
        elements[6],
        elements[8],
        elements[9],
        elements[10],
    )
    if det <= _DET_MIN:
        raise ValueError(
            "Transform 3x3 block must be non-singular with positive determinant; "
            "use MbaTransform.from_raw_matrix for reflected or singular matrices"
        )


def _eliminate_column(aug: list[list[float]], col: int) -> None:
    pivot_row = max(range(col, 4), key=lambda r: abs(aug[r][col]))
    pivot = aug[pivot_row][col]
    if abs(pivot) < 1e-12:
        raise ValueError("Transform matrix is singular and cannot be inverted")
    if pivot_row != col:
        aug[col], aug[pivot_row] = aug[pivot_row], aug[col]
    inv_pivot = 1.0 / pivot
    aug[col] = [val * inv_pivot for val in aug[col]]
    for r in range(4):
        factor = aug[r][col]
        if r != col and factor != 0.0:
            aug[r] = [aug[r][j] - factor * aug[col][j] for j in range(8)]


def _invert_4x4(elements: tuple[float, ...]) -> tuple[float, ...]:
    """Invert a 4x4 matrix in float64 using Gauss-Jordan with partial pivoting."""
    aug = [
        [float(elements[4 * r + c]) for c in range(4)]
        + [1.0 if r == c else 0.0 for c in range(4)]
        for r in range(4)
    ]
    for col in range(4):
        _eliminate_column(aug, col)
    return _validate_raw_elements(
        [aug[r][c + 4] for r in range(4) for c in range(4)]
    )


def _require_finite_scalar(raw: object, label: str) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ValueError(f"{label} must be finite float32 values")
    f = float32(float(raw))
    if not math.isfinite(f):
        raise ValueError(f"{label} must be finite float32 values")
    return f


def _parse_translation_3(translation_mm: Sequence[float]) -> tuple[float, float, float]:
    if len(translation_mm) != 3:
        raise ValueError("translation_mm must have 3 elements (x, y, z)")
    tx = _require_finite_scalar(translation_mm[0], "translation_mm")
    ty = _require_finite_scalar(translation_mm[1], "translation_mm")
    tz = _require_finite_scalar(translation_mm[2], "translation_mm")
    return (tx, ty, tz)


@dataclass(frozen=True)
class MbaTransform:
    """Immutable row-vector 4x4 transform in assembly millimeters (float32).

    Points transform as ``p_assembly = p_part * transform`` where translation
    occupies ``M41..M43`` (elements 12, 13, 14).
    """

    elements: tuple[float, ...]

    def __post_init__(self) -> None:
        validated = _validate_raw_elements(self.elements)
        object.__setattr__(self, "elements", validated)

    @classmethod
    def identity(cls) -> Self:
        """Return the 4x4 identity transform."""
        return cls(IDENTITY_ELEMENTS)

    @classmethod
    def from_raw_matrix(cls, values: Sequence[float]) -> Self:
        """Construct a transform from any 16 finite row-major float32 values."""
        return cls(_validate_raw_elements(values))

    @classmethod
    def from_row_major_mm(cls, values: Sequence[float]) -> Self:
        """Construct a validated right-handed affine row-vector transform in mm."""
        elements = _validate_raw_elements(values)
        _validate_affine_row_major(elements)
        return cls(elements)

    @classmethod
    def from_translation_mm(cls, x: float, y: float, z: float) -> Self:
        """Construct a pure translation transform in assembly millimeters."""
        tx, ty, tz = _parse_translation_3((x, y, z))
        return cls(
            (
                1.0, 0.0, 0.0, 0.0,
                0.0, 1.0, 0.0, 0.0,
                0.0, 0.0, 1.0, 0.0,
                tx, ty, tz, 1.0,
            )
        )

    @classmethod
    def from_rotation_translation_mm(
        cls,
        rotation_3x3: Sequence[Sequence[float]],
        translation_mm: Sequence[float] = (0.0, 0.0, 0.0),
    ) -> Self:
        """Construct a rigid transform from a row-vector 3x3 rotation and mm translation."""
        if len(rotation_3x3) != 3 or any(len(row) != 3 for row in rotation_3x3):
            raise ValueError("rotation_3x3 must be a 3x3 sequence of floats")
        tx, ty, tz = _parse_translation_3(translation_mm)
        r = [
            _require_finite_scalar(v, "rotation_3x3")
            for row in rotation_3x3
            for v in row
        ]
        elements = (
            r[0], r[1], r[2], 0.0,
            r[3], r[4], r[5], 0.0,
            r[6], r[7], r[8], 0.0,
            tx, ty, tz, 1.0,
        )
        transform = cls(elements)
        if not transform.is_rigid(tol=1e-3):
            raise ValueError(
                "rotation_3x3 must be a proper orthonormal rotation matrix (det=+1)"
            )
        return transform

    @classmethod
    def from_euler_xyz_deg(
        cls,
        rx_deg: float,
        ry_deg: float,
        rz_deg: float,
        translation_mm: Sequence[float] = (0.0, 0.0, 0.0),
    ) -> Self:
        """Construct a rigid transform applying Rx, then Ry, then Rz (degrees), then translation."""
        rx_f = _require_finite_scalar(rx_deg, "Euler angles")
        ry_f = _require_finite_scalar(ry_deg, "Euler angles")
        rz_f = _require_finite_scalar(rz_deg, "Euler angles")
        tx, ty, tz = _parse_translation_3(translation_mm)
        cx, sx = math.cos(math.radians(rx_f)), math.sin(math.radians(rx_f))
        cy, sy = math.cos(math.radians(ry_f)), math.sin(math.radians(ry_f))
        cz, sz = math.cos(math.radians(rz_f)), math.sin(math.radians(rz_f))
        rx = cls((1.0, 0.0, 0.0, 0.0, 0.0, cx, sx, 0.0, 0.0, -sx, cx, 0.0, 0.0, 0.0, 0.0, 1.0))
        ry = cls((cy, 0.0, -sy, 0.0, 0.0, 1.0, 0.0, 0.0, sy, 0.0, cy, 0.0, 0.0, 0.0, 0.0, 1.0))
        rz = cls((cz, sz, 0.0, 0.0, -sz, cz, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0))
        return rx.compose(ry).compose(rz).translated_mm(tx, ty, tz)

    @classmethod
    def from_axis_angle_deg(
        cls,
        axis: Sequence[float],
        angle_deg: float,
        translation_mm: Sequence[float] = (0.0, 0.0, 0.0),
    ) -> Self:
        """Construct a right-handed row-vector rotation about ``axis`` by ``angle_deg``."""
        if len(axis) != 3:
            raise ValueError("axis must be a finite 3-element vector")
        ax = _require_finite_scalar(axis[0], "axis")
        ay = _require_finite_scalar(axis[1], "axis")
        az = _require_finite_scalar(axis[2], "axis")
        angle_f = _require_finite_scalar(angle_deg, "angle_deg")
        length = math.sqrt(ax * ax + ay * ay + az * az)
        if length <= 1e-9:
            raise ValueError("axis vector must have non-zero length")
        ux, uy, uz = ax / length, ay / length, az / length
        rad = math.radians(angle_f)
        c, s = math.cos(rad), math.sin(rad)
        t = 1.0 - c
        tx, ty, tz = _parse_translation_3(translation_mm)
        return cls(
            (
                c + ux * ux * t, ux * uy * t + uz * s, ux * uz * t - uy * s, 0.0,
                uy * ux * t - uz * s, c + uy * uy * t, uy * uz * t + ux * s, 0.0,
                uz * ux * t + uy * s, uz * uy * t - ux * s, c + uz * uz * t, 0.0,
                tx, ty, tz, 1.0,
            )
        )

    @property
    def translation_mm(self) -> tuple[float, float, float]:
        """Translation vector ``(M41, M42, M43)`` in assembly millimeters."""
        e = self.elements
        return (e[12], e[13], e[14])

    @property
    def rotation_3x3(
        self,
    ) -> tuple[
        tuple[float, float, float],
        tuple[float, float, float],
        tuple[float, float, float],
    ]:
        """Upper-left 3x3 linear block in row-major order."""
        e = self.elements
        return ((e[0], e[1], e[2]), (e[4], e[5], e[6]), (e[8], e[9], e[10]))

    @property
    def is_identity(self) -> bool:
        """True when all 16 elements match identity within SharpDX 1e-6 tolerance."""
        return all(
            abs(float32(a - b)) < float32(1e-6)
            for a, b in zip(self.elements, IDENTITY_ELEMENTS, strict=True)
        )

    def is_rigid(self, tol: float = _RIGID_TOL) -> bool:
        """True when the transform is a proper rigid motion (R^T R = I, det(R) = +1)."""
        e = self.elements
        if (
            abs(e[3]) > tol
            or abs(e[7]) > tol
            or abs(e[11]) > tol
            or abs(e[15] - 1.0) > tol
        ):
            return False
        rows = ((e[0], e[1], e[2]), (e[4], e[5], e[6]), (e[8], e[9], e[10]))
        for i in range(3):
            for j in range(3):
                dot = sum(rows[i][k] * rows[j][k] for k in range(3))
                target = 1.0 if i == j else 0.0
                if abs(dot - target) > tol:
                    return False
        det = _det3(*rows[0], *rows[1], *rows[2])
        return abs(det - 1.0) <= tol

    def translated_mm(self, dx: float, dy: float, dz: float) -> Self:
        """Return a copy shifted by ``(dx, dy, dz)`` in assembly millimeters."""
        sdx, sdy, sdz = _parse_translation_3((dx, dy, dz))
        e = self.elements
        return type(self)(
            (*e[:12], e[12] + sdx, e[13] + sdy, e[14] + sdz, e[15])
        )

    def compose(self, other: MbaTransform) -> Self:
        """Return ``self * other`` (applies ``self``, then ``other`` to row vectors)."""
        a, b = self.elements, other.elements
        out = [
            sum(a[4 * r + k] * b[4 * k + c] for k in range(4))
            for r in range(4)
            for c in range(4)
        ]
        return type(self)(_validate_raw_elements(out))

    def inverse(self) -> Self:
        """Return the inverse 4x4 transform, raising ValueError if singular."""
        return type(self)(_invert_4x4(self.elements))

    def transform_point_mm(
        self, x: float, y: float, z: float
    ) -> tuple[float, float, float]:
        """Transform a 3D point ``(x, y, z)`` in mm using row-vector convention."""
        e = self.elements
        return (
            float32(x * e[0] + y * e[4] + z * e[8] + e[12]),
            float32(x * e[1] + y * e[5] + z * e[9] + e[13]),
            float32(x * e[2] + y * e[6] + z * e[10] + e[14]),
        )


@dataclass(frozen=True)
class MbaSettings:
    """Assembly document settings parsed from root ``settings.json``."""

    version: int | None
    subversion: int | None
    engine_family: MbaEngineFamily
    measurement_system: int | None


@dataclass(frozen=True)
class MbaMate:
    """Mechanical mating constraint parsed from ``mates.matesjson``."""

    mate_id: int | None
    uiid: str | None
    environment: int | None
    mate_type: int | None
    orientation: int | None
    part_a_internal_uid: int | None
    part_b_internal_uid: int | None
    part_a_uid: str | None
    part_b_uid: str | None
    component_a_uid: int | None
    component_b_uid: int | None
    offsets_mm: tuple[float, float, float]
    rotation_rad: float
    parent_mba_unique_id: str | None


@dataclass(frozen=True)
class MbaTreeNode:
    """Assembly hierarchy node parsed from ``tree.treejson``."""

    uid: str | None
    name: str | None
    designator: str | None
    title: str | None
    children: tuple[MbaTreeNode, ...] = ()


@dataclass(frozen=True)
class MbaComponentPlacement:
    """Lazily decoded component placement inside one part's ``general.partjson``."""

    designator: str | None
    source_unique_id: str | None
    internal_uid: int | None
    transform: MbaTransform | None
    model_ids: tuple[int, ...]


@dataclass(frozen=True)
class MbaPart:
    """Part occurrence in a multi-board assembly (PCB, STEP, or nested MBA)."""

    member_name: str
    folder_name: str
    source_uid: str | None
    designator: str | None
    part_type: MbaPartType
    internal_uid: int | None
    design_file_name: str | None
    document_path: str | None
    parent_mba_unique_id: str | None
    title: str | None
    is_locked: bool
    is_visible: bool
    is_transparent: bool
    unit: int | None
    pcb_initial_offset_iu: tuple[int, int, int] | None
    transform: MbaTransform | None

    @property
    def pose(self) -> tuple[float, ...] | None:
        """Stored 16 row-major float32 matrix elements (mm translation), or None."""
        return None if self.transform is None else self.transform.elements


MbaPartPose = MbaPart


def _coerce_pose(value: MbaTransform | Sequence[float]) -> tuple[float, ...]:
    if isinstance(value, MbaTransform):
        return value.elements
    return _validate_raw_elements(value)


def _neg_zero_free(value: float) -> float:
    return 0.0 if value == 0.0 else float32(-value)


def _update_vector(
    matrix: dict[str, object], name: str, values: Sequence[float]
) -> None:
    squared = 0.0
    for value in values:
        squared = float32(squared + float32(value * value))
    existing = matrix.get(name)
    vector = dict(existing) if isinstance(existing, dict) else {}
    vector.update((axis, f32_json_number(v)) for axis, v in zip("XYZW", values))
    vector.update(
        IsNormalized=abs(float32(squared - 1.0)) < float32(1e-6),
        IsZero=all(v == 0.0 for v in values),
    )
    matrix[name] = vector


def _update_matrix(matrix: dict[str, object], pose: tuple[float, ...]) -> None:
    matrix.update(
        (key, f32_json_number(val))
        for key, val in zip(MATRIX_FIELDS, pose, strict=True)
    )
    rows = [pose[i : i + 4] for i in range(0, 16, 4)]
    for i, row in enumerate(rows):
        _update_vector(matrix, f"Row{i + 1}", row)
        _update_vector(matrix, f"Column{i + 1}", pose[i::4])
    for i, (positive, negative) in enumerate(
        (("Right", "Left"), ("Up", "Down"), ("Backward", "Forward"))
    ):
        _update_vector(matrix, positive, rows[i][:3])
        _update_vector(
            matrix, negative, tuple(_neg_zero_free(v) for v in rows[i][:3])
        )
    _update_vector(matrix, "TranslationVector", rows[3][:3])
    _update_vector(matrix, "ScaleVector", pose[0:11:5])
    matrix["IsIdentity"] = all(
        abs(float32(a - b)) < float32(1e-6)
        for a, b in zip(pose, IDENTITY_ELEMENTS, strict=True)
    )


def _skip(text: str, pos: int, characters: str) -> int:
    while pos < len(text) and text[pos] in characters:
        pos += 1
    return pos


def _replace_pose(payload: bytes, pose: tuple[float, ...]) -> bytes:
    """Splice only the top-level Transform JSON object, preserving BOM and surrounding bytes."""
    text = payload.decode("utf-8")
    decoder = json.JSONDecoder()
    pos = text.index("{") + 1
    span: tuple[int, int, object] | None = None
    while True:
        pos = _skip(text, pos, " ,\r\n\t")
        if pos >= len(text):
            raise ValueError("Unterminated JSON object in part payload")
        if text[pos] == "}":
            break
        key, end = decoder.raw_decode(text, pos)
        start = _skip(text, text.index(":", end) + 1, " \r\n\t")
        value, end = decoder.raw_decode(text, start)
        if key == "Transform":
            span = (start, end, value)
        pos = end
    if span is None:
        start = end = pos
        matrix: dict[str, object] = {}
        prefix = ("" if text[:pos].rstrip().endswith("{") else ",") + '"Transform":'
    else:
        start, end, existing = span
        matrix = dict(existing) if isinstance(existing, dict) else {}
        prefix = ""
    _update_matrix(matrix, pose)
    replacement = json.dumps(matrix, separators=(",", ":"), allow_nan=False)
    return (text[:start] + prefix + replacement + text[end:]).encode("utf-8")


class AltiumMbaDoc:
    """Immutable snapshot of an ``.MbaDoc`` multi-board physical assembly."""

    def __init__(
        self,
        data: bytes,
        *,
        extra_diagnostics: Sequence[MultiboardDiagnostic] = (),
    ) -> None:
        self._data = data
        self._archive = ZipArchive.parse(data)
        self._members = tuple(entry.raw_name for entry in self._archive.entries)
        diagnostics: list[MultiboardDiagnostic] = []

        self._settings = parse_settings(
            self._archive, diagnostics, MbaSettings, MbaEngineFamily
        )
        self._document_unique_id = parse_docdata_uid(self._archive, diagnostics)
        self._projection_type = parse_projection_type(self._archive, diagnostics)
        self._tree = parse_tree(self._archive, diagnostics, MbaTreeNode)

        part_indices: list[int] = []
        parts: list[MbaPart] = []
        for idx, name in enumerate(self._members):
            if not name.lower().endswith(".partjson"):
                continue
            entry = self._archive.entries[idx]
            payload = read_entry_safe(self._archive, entry, diagnostics)
            if payload is not None:
                part_indices.append(idx)
                parts.append(
                    parse_part(
                        entry.raw_name,
                        payload,
                        diagnostics,
                        MbaPart,
                        MbaPartType,
                        MbaTransform,
                    )
                )
        self._part_indices = tuple(part_indices)
        self._parts = tuple(parts)
        check_c3d_required_members(
            self._parts, self._members, self._settings, MbaEngineFamily, diagnostics
        )
        internal_to_source = {
            part.internal_uid: part.source_uid
            for part in self._parts
            if part.internal_uid is not None and part.source_uid is not None
        }
        self._mates = parse_mates(
            self._archive, internal_to_source, diagnostics, MbaMate
        )
        diagnostics.extend(extra_diagnostics)
        self._diagnostics = tuple(diagnostics)

    @classmethod
    def from_file(cls, path: str | os.PathLike[str]) -> Self:
        """Open a physical assembly without loading its child PCB projects."""
        return cls(Path(path).read_bytes())

    @classmethod
    def from_bytes(cls, data: bytes) -> Self:
        """Open an assembly from raw ZIP bytes."""
        return cls(data)

    @property
    def parts(self) -> tuple[MbaPart, ...]:
        """Part occurrences in archive order, including PCB, MBA, and STEP parts."""
        return self._parts

    @property
    def settings(self) -> MbaSettings | None:
        """Parsed root ``settings.json``, or None when absent."""
        return self._settings

    @property
    def document_unique_id(self) -> str | None:
        """Document ``UniqueId`` from root ``docdata.json``, or None when absent."""
        return self._document_unique_id

    @property
    def projection_type(self) -> int | None:
        """3D viewport ``ProjectionType`` from ``view.configjson`` (0=perspective, 1=orthographic)."""
        return self._projection_type

    @property
    def mates(self) -> tuple[MbaMate, ...]:
        """Assembly mating constraints parsed from ``mates.matesjson``."""
        return self._mates

    @property
    def tree(self) -> MbaTreeNode | None:
        """Assembly tree root parsed from ``tree.treejson``, or None when absent."""
        return self._tree

    @property
    def diagnostics(self) -> tuple[MultiboardDiagnostic, ...]:
        """Structured read diagnostics in report order."""
        return self._diagnostics

    def part_by_source_uid(self, source_uid: str) -> MbaPart | None:
        """Return the first part matching ``source_uid`` exactly, or None."""
        for part in self._parts:
            if part.source_uid == source_uid:
                return part
        return None

    def parts_by_designator(self, designator: str) -> tuple[MbaPart, ...]:
        """Return all parts matching ``designator`` exactly, in archive order."""
        return tuple(part for part in self._parts if part.designator == designator)

    def mates_for_part(self, part_or_uid: MbaPart | str) -> tuple[MbaMate, ...]:
        """Return all mates referencing the given part (by ``MbaPart`` or ``source_uid``)."""
        if isinstance(part_or_uid, MbaPart):
            uid = part_or_uid.source_uid
            internal_uid = part_or_uid.internal_uid
        else:
            uid = part_or_uid
            found = self.part_by_source_uid(part_or_uid)
            internal_uid = found.internal_uid if found is not None else None
        return tuple(
            mate
            for mate in self._mates
            if (uid is not None and (mate.part_a_uid == uid or mate.part_b_uid == uid))
            or (
                internal_uid is not None
                and (
                    mate.part_a_internal_uid == internal_uid
                    or mate.part_b_internal_uid == internal_uid
                )
            )
        )

    def _resolve_part_index(self, source_uid: str) -> tuple[int, MbaPart]:
        matches = [
            (idx, part)
            for idx, part in zip(self._part_indices, self._parts, strict=True)
            if part.source_uid == source_uid
        ]
        if not matches:
            raise KeyError(f"Unknown MBA part source UID: {source_uid}")
        if len(matches) > 1:
            raise ValueError(f"Ambiguous MBA part source UID: {source_uid}")
        return matches[0]

    def part_components(self, source_uid: str) -> tuple[MbaComponentPlacement, ...]:
        """Lazily parse component placements from one part's ``general.partjson``."""
        idx, part = self._resolve_part_index(source_uid)
        payload = self._archive.read(self._archive.entries[idx])
        return parse_part_components(
            payload, part.member_name, MbaComponentPlacement, MbaTransform
        )

    def list_step_models(self, source_uid: str) -> tuple[str, ...]:
        """List archived ``.stp`` / ``.step`` member names belonging to one part."""
        _, part = self._resolve_part_index(source_uid)
        if not part.folder_name:
            return ()
        prefix = f"{part.folder_name.lower()}\\step\\"
        return tuple(
            name
            for name in self._members
            if name.replace("/", "\\").lower().startswith(prefix)
            and name.lower().endswith((".stp", ".step"))
        )

    def read_step_model_bytes(
        self, source_uid: str, member_or_id: str | int
    ) -> bytes:
        """Lazily extract raw STEP bytes for one model of ``source_uid``."""
        _, part = self._resolve_part_index(source_uid)
        if not part.folder_name:
            raise KeyError(f"Part {source_uid} has no folder for STEP models")
        prefix = f"{part.folder_name.lower()}\\step\\"
        if isinstance(member_or_id, bool):
            raise TypeError("member_or_id must be a member name string or integer model id")
        if isinstance(member_or_id, int):
            targets = {
                f"{prefix}{member_or_id}.stp",
                f"{prefix}{member_or_id}.step",
            }
        else:
            norm = member_or_id.replace("/", "\\").lower()
            targets = {
                norm,
                f"{prefix}{norm}",
                f"{prefix}{norm}.stp",
                f"{prefix}{norm}.step",
            }
        for entry in self._archive.entries:
            key = entry.raw_name.replace("/", "\\").lower()
            if (
                key.startswith(prefix)
                and key.endswith((".stp", ".step"))
                and key in targets
            ):
                return self._archive.read(entry)
        raise KeyError(
            f"STEP model {member_or_id!r} not found for part {source_uid}"
        )

    def _with_extra_diagnostics(
        self, extra: Sequence[MultiboardDiagnostic]
    ) -> AltiumMbaDoc:
        """Return a shallow clone with additional diagnostics without re-parsing."""
        clone = object.__new__(type(self))
        clone._data = self._data
        clone._archive = self._archive
        clone._members = self._members
        clone._settings = self._settings
        clone._document_unique_id = self._document_unique_id
        clone._projection_type = self._projection_type
        clone._tree = self._tree
        clone._part_indices = self._part_indices
        clone._parts = self._parts
        clone._mates = self._mates
        clone._diagnostics = (*self._diagnostics, *extra)
        return clone

    def _resolve_pose_edits(
        self, poses: Mapping[str, MbaTransform | Sequence[float]]
    ) -> dict[int, tuple[float, ...]]:
        pending = {uid: _coerce_pose(values) for uid, values in poses.items()}
        edits: dict[int, tuple[float, ...]] = {}
        for index, part in zip(self._part_indices, self._parts, strict=True):
            if part.source_uid is not None and part.source_uid in poses:
                if part.source_uid not in pending:
                    raise ValueError(
                        f"Ambiguous MBA part source UID: {part.source_uid}"
                    )
                edits[index] = pending.pop(part.source_uid)
        if pending:
            raise KeyError(f"Unknown MBA part source UID: {next(iter(pending))}")
        return edits

    def to_bytes(
        self,
        poses: Mapping[str, MbaTransform | Sequence[float]] | None = None,
    ) -> bytes:
        """Return archive bytes with optional pose edits applied via raw ZIP passthrough.

        Locked parts may be repositioned directly. Mate definitions are
        preserved without running a constraint solver.
        """
        if not poses:
            return self._data
        pose_edits = self._resolve_pose_edits(poses)
        if not pose_edits:
            return self._data
        member_edits = {
            idx: _replace_pose(self._archive.read(self._archive.entries[idx]), pose)
            for idx, pose in pose_edits.items()
        }
        return rewrite_zip_members(self._data, member_edits)

    def with_poses(
        self, poses: Mapping[str, MbaTransform | Sequence[float]]
    ) -> AltiumMbaDoc:
        """Return a new ``AltiumMbaDoc`` snapshot with updated part poses."""
        return AltiumMbaDoc(self.to_bytes(poses))

    def save(self, path: str | os.PathLike[str]) -> None:
        """Atomically write this assembly snapshot to ``path``."""
        destination = Path(path)
        parent = destination.parent if str(destination.parent) else Path(".")
        with tempfile.NamedTemporaryFile(dir=parent, delete=False) as stream:
            temporary = Path(stream.name)
        try:
            temporary.write_bytes(self._data)
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)

    def write_poses(
        self,
        path: str | os.PathLike[str],
        poses: Mapping[str, MbaTransform | Sequence[float]],
    ) -> None:
        """Atomically write this snapshot with full poses keyed by exact source UID.

        The matrix acts on row vectors. Elements 12..14 are translation in
        assembly millimeters. Locked parts may be repositioned directly. Mate
        definitions are preserved without running a constraint solver.
        """
        updated_bytes = self.to_bytes(poses)
        destination = Path(path)
        parent = destination.parent if str(destination.parent) else Path(".")
        with tempfile.NamedTemporaryFile(dir=parent, delete=False) as stream:
            temporary = Path(stream.name)
        try:
            temporary.write_bytes(updated_bytes)
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)


__all__ = (
    "AltiumMbaDoc",
    "MbaComponentPlacement",
    "MbaEngineFamily",
    "MbaMate",
    "MbaPart",
    "MbaPartPose",
    "MbaPartType",
    "MbaSettings",
    "MbaTransform",
    "MbaTreeNode",
)
