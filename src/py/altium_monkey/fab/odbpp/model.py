"""Immutable typed intermediate representation for ODB++Design v8.1u4 jobs."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from .units import OdbUnits

ContourKind = Literal["I", "H"]


class OdbUidAlloc:
    """Deterministic monotonically increasing UID allocator starting at 1."""

    __slots__ = ("_next",)

    def __init__(self, start: int = 1) -> None:
        self._next = start

    def next_uid(self) -> int:
        """Allocate and return the next unique integer UID."""

        uid = self._next
        self._next += 1
        return uid

    @property
    def max_uid(self) -> int:
        """Return the highest UID allocated so far, or 0 if none."""

        return self._next - 1


@dataclass(frozen=True, slots=True)
class OdbUserAttr:
    """One custom attribute declaration written to ``misc/userattr``."""

    kind: str
    name: str
    entity: str
    default: str = ""


@dataclass(frozen=True, slots=True)
class OdbInfo:
    """Header fields written to ``misc/info``."""

    units: OdbUnits
    product_model_name: str
    creation_date: str
    save_date: str
    source: str
    max_uid: int


@dataclass(frozen=True, slots=True)
class OdbMatrixStep:
    """One ``STEP`` block in ``matrix/matrix``."""

    col: int
    uid: int
    name: str


@dataclass(frozen=True, slots=True)
class OdbMatrixLayer:
    """One ``LAYER`` block in ``matrix/matrix``."""

    row: int
    uid: int
    context: str
    layer_type: str
    add_type: str
    name: str
    polarity: str
    start_name: str = ""
    end_name: str = ""
    old_name: str = ""
    form: str = ""


@dataclass(frozen=True, slots=True)
class OdbMatrix:
    """Complete ``matrix/matrix`` model."""

    steps: tuple[OdbMatrixStep, ...]
    layers: tuple[OdbMatrixLayer, ...]


@dataclass(frozen=True, slots=True)
class OdbFeatureAttr:
    """One feature-level attribute (boolean when ``value`` is ``None``)."""

    name: str
    value: str | None = None


@dataclass(frozen=True, slots=True)
class OdbSegLine:
    """Straight polygon contour segment (``OS``)."""

    xe_nm: int
    ye_nm: int


@dataclass(frozen=True, slots=True)
class OdbSegArc:
    """Circular arc polygon contour segment (``OC``)."""

    xe_nm: int
    ye_nm: int
    xc_nm: int
    yc_nm: int
    clockwise: bool


OdbContourSeg = OdbSegLine | OdbSegArc


@dataclass(frozen=True, slots=True)
class OdbContour:
    """One closed island (``I``, CW) or hole (``H``, CCW) contour."""

    kind: ContourKind
    xs_nm: int
    ys_nm: int
    segments: tuple[OdbContourSeg, ...]


@dataclass(frozen=True, slots=True)
class OdbLine:
    """Line feature record (``L``)."""

    xs_nm: int
    ys_nm: int
    xe_nm: int
    ye_nm: int
    symbol: str
    positive: bool = True
    dcode: int = 0
    attrs: tuple[OdbFeatureAttr, ...] = ()
    uid: int | None = None
    source: str | None = None


@dataclass(frozen=True, slots=True)
class OdbArc:
    """Circular arc feature record (``A``)."""

    xs_nm: int
    ys_nm: int
    xe_nm: int
    ye_nm: int
    xc_nm: int
    yc_nm: int
    symbol: str
    positive: bool = True
    dcode: int = 0
    clockwise: bool = False
    attrs: tuple[OdbFeatureAttr, ...] = ()
    uid: int | None = None
    source: str | None = None


@dataclass(frozen=True, slots=True)
class OdbPad:
    """Pad feature record (``P``)."""

    x_nm: int
    y_nm: int
    symbol: str
    positive: bool = True
    dcode: int = 0
    orient_code: int = 0
    orient_angle_deg: float | None = None
    attrs: tuple[OdbFeatureAttr, ...] = ()
    uid: int | None = None
    source: str | None = None


@dataclass(frozen=True, slots=True)
class OdbSurface:
    """Surface feature record (``S ... SE``)."""

    contours: tuple[OdbContour, ...]
    positive: bool = True
    dcode: int = 0
    attrs: tuple[OdbFeatureAttr, ...] = ()
    uid: int | None = None
    source: str | None = None


OdbFeature = OdbLine | OdbArc | OdbPad | OdbSurface


@dataclass(frozen=True, slots=True)
class OdbTool:
    """One ``TOOLS`` block inside a drill layer ``tools`` file."""

    num: int
    tool_type: str
    type2: str
    min_tol_nm: int
    max_tol_nm: int
    finish_size_nm: int
    drill_size_nm: int


@dataclass(frozen=True, slots=True)
class OdbToolsTable:
    """Complete drill ``tools`` file model."""

    units: OdbUnits
    thickness_nm: int
    tools: tuple[OdbTool, ...]
    user_params: str = ""


@dataclass(frozen=True, slots=True)
class OdbFeatureRef:
    """Single-pass feature index metadata captured alongside emitted features."""

    layer_name: str
    fid_type: str
    f_num: int
    net_name: str | None = None
    source: str | None = None
    component: str | None = None
    pin: str | None = None
    is_via: bool = False
    is_pad: bool = False
    center_nm: tuple[int, int] | None = None


@dataclass(frozen=True, slots=True)
class OdbFeatureLayer:
    """One layer directory inside ``steps/<step>/layers/<name>``."""

    name: str
    units: OdbUnits
    features: tuple[OdbFeature, ...]
    attrs: tuple[tuple[str, str], ...] = ()
    tools: OdbToolsTable | None = None
    feature_indices: tuple[tuple[str, int], ...] = ()
    feature_refs: tuple[OdbFeatureRef, ...] = ()


@dataclass(frozen=True, slots=True)
class OdbSymbolDef:
    """One custom user symbol directory inside ``symbols/<name>``."""

    name: str
    units: OdbUnits
    features: tuple[OdbFeature, ...]
    attrs: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class OdbPkgOutlineRect:
    """Rectangle outline (``RC <llx> <lly> <w> <h>``) inside ``PKG`` or ``PIN``."""

    xmin_nm: int
    ymin_nm: int
    width_nm: int
    height_nm: int


@dataclass(frozen=True, slots=True)
class OdbPkgOutlineCircle:
    """Circle outline (``CR <xc> <yc> <r>``) inside ``PIN``."""

    xc_nm: int
    yc_nm: int
    radius_nm: int


@dataclass(frozen=True, slots=True)
class OdbPkgOutlineContour:
    """Contour outline (``CT / OB..OE / CE``) inside ``PKG``."""

    contour: OdbContour


OdbPkgOutline = OdbPkgOutlineRect | OdbPkgOutlineCircle | OdbPkgOutlineContour


@dataclass(frozen=True, slots=True)
class OdbEdaPin:
    """One ``PIN`` record inside an ``eda/data`` ``PKG`` block."""

    name: str
    pin_type: str
    xc_nm: int
    yc_nm: int
    fhs_nm: int
    etype: str
    mtype: str
    uid: int
    outline: OdbPkgOutline | None = None


@dataclass(frozen=True, slots=True)
class OdbEdaPkg:
    """One ``PKG`` record inside ``eda/data``."""

    name: str
    pitch_nm: int
    xmin_nm: int
    ymin_nm: int
    xmax_nm: int
    ymax_nm: int
    uid: int
    outline: OdbPkgOutline | None = None
    pins: tuple[OdbEdaPin, ...] = ()


@dataclass(frozen=True, slots=True)
class OdbEdaFid:
    """One ``FID <type> <lyr_num> <f_num>`` record inside ``eda/data``."""

    fid_type: str
    lyr_num: int
    f_num: int


@dataclass(frozen=True, slots=True)
class OdbEdaSubnet:
    """One ``SNT`` subnet record inside ``eda/data`` (``TOP``, ``VIA``, or ``TRC``)."""

    kind: str
    side: str = ""
    cmp_num: int = 0
    top_num: int = 0
    fids: tuple[OdbEdaFid, ...] = ()


@dataclass(frozen=True, slots=True)
class OdbEdaNet:
    """One ``NET`` block inside ``eda/data``."""

    name: str
    uid: int
    subnets: tuple[OdbEdaSubnet, ...] = ()


@dataclass(frozen=True, slots=True)
class OdbEdaData:
    """Complete ``steps/<step>/eda/data`` model."""

    units: OdbUnits
    layers: tuple[str, ...]
    nets: tuple[OdbEdaNet, ...]
    packages: tuple[OdbEdaPkg, ...]
    header_source: str = ""


@dataclass(frozen=True, slots=True)
class OdbToeprint:
    """One ``TOP`` toeprint record inside a ``CMP`` block."""

    pin_num: int
    x_nm: int
    y_nm: int
    rot_deg: float
    mirror: str
    net_num: int
    subnet_num: int
    name: str


@dataclass(frozen=True, slots=True)
class OdbComponent:
    """One ``CMP`` record with its ``PRP`` and ``TOP`` children."""

    pkg_ref: int
    x_nm: int
    y_nm: int
    rot_deg: float
    mirror: str
    comp_name: str
    part_name: str
    attrs: tuple[OdbFeatureAttr, ...]
    uid: int
    props: tuple[tuple[str, str], ...] = ()
    toeprints: tuple[OdbToeprint, ...] = ()


@dataclass(frozen=True, slots=True)
class OdbCompLayer:
    """One component layer directory (``comp_+_top`` or ``comp_+_bot``)."""

    name: str
    units: OdbUnits
    components: tuple[OdbComponent, ...]
    attrs: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class OdbCadnetPoint:
    """One point record in ``steps/<step>/netlists/cadnet/netlist``."""

    net_num: int
    radius_str: str
    x_nm: int
    y_nm: int
    side: str
    exposed: bool
    is_via: bool = False
    layer_uid: int | None = None


@dataclass(frozen=True, slots=True)
class OdbCadnet:
    """Complete ``steps/<step>/netlists/cadnet/netlist`` model."""

    units: OdbUnits
    nets: tuple[tuple[int, str], ...]
    points: tuple[OdbCadnetPoint, ...]


@dataclass(frozen=True, slots=True)
class OdbStepRepeat:
    """One ``STEP-REPEAT`` placement block in ``steps/<step>/stephdr``."""

    name: str
    x_nm: int
    y_nm: int
    dx_nm: int
    dy_nm: int
    nx: int
    ny: int
    angle_deg: float
    flip: bool = False
    mirror: bool = False


@dataclass(frozen=True, slots=True)
class OdbZone:
    """One board-region zone in ``steps/<step>/zones``."""

    name: str
    uid: int
    layer_uids: tuple[int, ...]
    surfaces: tuple[OdbSurface, ...]


@dataclass(frozen=True, slots=True)
class OdbShortfRecord:
    """One ``SRTF`` + ``FID`` record pair in ``steps/<step>/eda/shortf``."""

    net_uids: tuple[int, ...]
    uid: int
    fid: OdbEdaFid


@dataclass(frozen=True, slots=True)
class OdbShortf:
    """Complete ``steps/<step>/eda/shortf`` model for net-tie bridges."""

    units: OdbUnits
    layers: tuple[str, ...]
    records: tuple[OdbShortfRecord, ...]


@dataclass(frozen=True, slots=True)
class OdbStep:
    """One step directory inside ``steps/<name>``."""

    name: str
    units: OdbUnits
    x_datum_nm: int
    y_datum_nm: int
    profile: tuple[OdbSurface, ...]
    attrs: tuple[tuple[str, str], ...]
    layers: tuple[OdbFeatureLayer, ...]
    comp_layers: tuple[OdbCompLayer, ...] = ()
    eda: OdbEdaData | None = None
    cadnet: OdbCadnet | None = None
    shortf: OdbShortf | None = None
    zones: tuple[OdbZone, ...] = ()
    repeats: tuple[OdbStepRepeat, ...] = ()


@dataclass(frozen=True, slots=True)
class OdbJob:
    """Complete ODB++Design v8.1u4 job IR ready for serialization."""

    job_name: str
    info: OdbInfo
    user_attrs: tuple[OdbUserAttr, ...]
    misc_attrs: tuple[tuple[str, str], ...]
    matrix: OdbMatrix
    symbols: tuple[OdbSymbolDef, ...]
    steps: tuple[OdbStep, ...]


__all__ = [
    "ContourKind",
    "OdbArc",
    "OdbCadnet",
    "OdbCadnetPoint",
    "OdbCompLayer",
    "OdbComponent",
    "OdbContour",
    "OdbContourSeg",
    "OdbEdaData",
    "OdbEdaFid",
    "OdbEdaNet",
    "OdbEdaPin",
    "OdbEdaPkg",
    "OdbEdaSubnet",
    "OdbFeature",
    "OdbFeatureAttr",
    "OdbFeatureLayer",
    "OdbFeatureRef",
    "OdbInfo",
    "OdbJob",
    "OdbLine",
    "OdbMatrix",
    "OdbMatrixLayer",
    "OdbMatrixStep",
    "OdbPad",
    "OdbPkgOutline",
    "OdbPkgOutlineCircle",
    "OdbPkgOutlineContour",
    "OdbPkgOutlineRect",
    "OdbSegArc",
    "OdbSegLine",
    "OdbShortf",
    "OdbShortfRecord",
    "OdbStep",
    "OdbStepRepeat",
    "OdbSurface",
    "OdbSymbolDef",
    "OdbToeprint",
    "OdbTool",
    "OdbToolsTable",
    "OdbUidAlloc",
    "OdbUserAttr",
    "OdbZone",
]
