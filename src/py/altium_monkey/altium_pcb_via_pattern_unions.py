"""Typed via-stitching and via-shielding SmartUnions."""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Iterable, Mapping, Sequence

from .altium_pcb_region_outline import (
    PcbRegionNativeVertex,
    format_region_angle_token,
    format_region_mil_token,
)
from .altium_pcb_text_codec import (
    decode_pcb_code_unit_list,
    encode_pcb_code_unit_list,
)
from .altium_pcbdoc_unions import PcbSmartUnionItem, PcbSmartUnionKind
from .altium_record_pcb__via import AltiumPcbVia
from .altium_record_types import PcbLayer

if TYPE_CHECKING:
    from .altium_pcbdoc_unions import PcbSmartUnionRecord

# A via-pattern record is four positional sections: the SmartUnion header,
# the options, the template via's own parameter list and a tail. The options
# open with STEP, the template via repeats SELECTION, and the tail opens with
# the first key below.
_OPTIONS_FIRST_KEY = "STEP"
_TEMPLATE_FIRST_KEY = "SELECTION"
_TAIL_FIRST_KEYS = frozenset({"ISCONSTRAINAREA", "VIANETNAME"})

# Altium allocates via-stitching ids in 0x100000..0x1FFFFF and via-shielding
# ids in 0x200000..0x2FFFFF (the via pattern SmartUnion record notes).
PCB_VIA_STITCHING_UNION_ID_BASE = 0x100000
PCB_VIA_SHIELDING_UNION_ID_BASE = 0x200000
PCB_VIA_PATTERN_UNION_ID_SPAN = 0x100000

_UNSET_HOLE_TOLERANCE_IU = 0x7FFFFFFF
_MASK_MODE_NAMES = ("None", "Rule", "Manual")


@dataclass(frozen=True)
class PcbSmartUnionSections:
    """The four positional sections of a via-pattern SmartUnion record."""

    header: tuple[PcbSmartUnionItem, ...]
    options: tuple[PcbSmartUnionItem, ...]
    template_via: tuple[PcbSmartUnionItem, ...]
    tail: tuple[PcbSmartUnionItem, ...]


def split_via_pattern_sections(
    items: Sequence[PcbSmartUnionItem],
) -> PcbSmartUnionSections | None:
    """Split a via-pattern record's ordered items; None for another layout."""
    keys = [key.upper() for key, _ in items]
    if _OPTIONS_FIRST_KEY not in keys:
        return None
    options_start = keys.index(_OPTIONS_FIRST_KEY)
    template_start = next(
        (
            index
            for index in range(options_start, len(keys))
            if keys[index] == _TEMPLATE_FIRST_KEY
        ),
        None,
    )
    if template_start is None:
        return None
    tail_start = next(
        (
            index
            for index in range(template_start, len(keys))
            if keys[index] in _TAIL_FIRST_KEYS
        ),
        len(keys),
    )
    return PcbSmartUnionSections(
        header=tuple(items[:options_start]),
        options=tuple(items[options_start:template_start]),
        template_via=tuple(items[template_start:tail_start]),
        tail=tuple(items[tail_start:]),
    )


def _first(items: Iterable[PcbSmartUnionItem], key: str) -> str | None:
    wanted = key.upper()
    for name, value in items:
        if name.upper() == wanted:
            return value
    return None


def _lookup(items: Sequence[PcbSmartUnionItem]) -> Mapping[str, str]:
    values: dict[str, str] = {}
    for name, value in items:
        values.setdefault(name.upper(), value)
    return values


def parse_pcb_mil_iu(value: str | None, default: int = 0) -> int:
    """Internal units of an Altium `10mil` length; `default` when absent or bad."""
    if value is None:
        return default
    text = value.strip().lower()
    if text.endswith("mil"):
        text = text[:-3]
    try:
        return int(round(float(text) * 10000.0))
    except (ValueError, OverflowError):
        return default


def _bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().upper() == "TRUE"


def _int(value: str | None, default: int = 0) -> int:
    if value is None:
        return default
    try:
        return int(value.strip())
    except ValueError:
        return default


def _float(value: str | None, default: float = 0.0) -> float:
    if value is None:
        return default
    try:
        parsed = float(value.strip())
    except ValueError:
        return default
    return parsed if math.isfinite(parsed) else default


from .altium_pcb_stream_helpers import format_bool_text as _bool_token


def _text_value(values: Mapping[str, str], key: str) -> str:
    """A text field, from its UNICODE__ sideband when Altium wrote one."""
    sideband = values.get(f"UNICODE__{key}")
    if sideband is not None:
        decoded = decode_pcb_code_unit_list(sideband)
        if decoded is not None:
            return decoded
    return values.get(key, "")


@dataclass(frozen=True)
class PcbSmartUnionHeader:
    """The SmartUnion placeholder fields every via-pattern record opens with.

    Lengths are internal units. `bounds` is X1, Y1, X2, Y2; Altium 26.10
    rewrites it with the members' extent on save. `union_index` is the
    pattern's id: Altium reads it from `FUNIONINDEX` and its member vias
    hold it. Both `UNIONINDEX` and `FUNIONINDEX` are written from it.
    """

    union_index: int
    layer: str = "TOP"
    locked: bool = False
    polygon_outline: bool = False
    user_routed: bool = True
    keepout: bool = False
    bounds: tuple[int, int, int, int] = (0, 0, 0, 0)
    rotation: float = 0.0
    placeholder: tuple[int, int] = (0, 0)
    primitives_locked: bool = False
    alignment: int = 0
    mirror: bool = False

    @classmethod
    def from_items(
        cls, items: Sequence[PcbSmartUnionItem], union_index: int
    ) -> PcbSmartUnionHeader:
        """The header section; `union_index` is used when it has no FUNIONINDEX."""
        values = _lookup(items)
        return cls(
            union_index=_int(values.get("FUNIONINDEX")) or union_index,
            layer=values.get("LAYER", "TOP"),
            locked=_bool(values.get("LOCKED")),
            polygon_outline=_bool(values.get("POLYGONOUTLINE")),
            user_routed=_bool(values.get("USERROUTED"), True),
            keepout=_bool(values.get("KEEPOUT")),
            bounds=(
                parse_pcb_mil_iu(values.get("X1")),
                parse_pcb_mil_iu(values.get("Y1")),
                parse_pcb_mil_iu(values.get("X2")),
                parse_pcb_mil_iu(values.get("Y2")),
            ),
            rotation=_float(values.get("ROTATION")),
            placeholder=(
                parse_pcb_mil_iu(values.get("PLACEHOLDERX")),
                parse_pcb_mil_iu(values.get("PLACEHOLDERY")),
            ),
            primitives_locked=_bool(values.get("PRIMITIVESLOCKED")),
            alignment=_int(values.get("ALIGNMENT")),
            mirror=_bool(values.get("MIRROR")),
        )

    def to_items(self, kind: PcbSmartUnionKind) -> tuple[PcbSmartUnionItem, ...]:
        """The header as Altium 26.10 writes it."""
        x1, y1, x2, y2 = self.bounds
        return (
            ("SELECTION", "FALSE"),
            ("LAYER", self.layer),
            ("LOCKED", _bool_token(self.locked)),
            ("POLYGONOUTLINE", _bool_token(self.polygon_outline)),
            ("USERROUTED", _bool_token(self.user_routed)),
            ("KEEPOUT", _bool_token(self.keepout)),
            ("UNIONINDEX", str(self.union_index)),
            ("X1", format_region_mil_token(x1)),
            ("Y1", format_region_mil_token(y1)),
            ("X2", format_region_mil_token(x2)),
            ("Y2", format_region_mil_token(y2)),
            ("ROTATION", format_region_angle_token(self.rotation)),
            ("UNIONTYPE", str(int(kind))),
            ("FUNIONINDEX", str(self.union_index)),
            ("X1", format_region_mil_token(x1)),
            ("Y1", format_region_mil_token(y1)),
            ("PLACEHOLDERX", format_region_mil_token(self.placeholder[0])),
            ("PLACEHOLDERY", format_region_mil_token(self.placeholder[1])),
            ("PRIMITIVESLOCKED", _bool_token(self.primitives_locked)),
            ("ALIGNMENT", str(self.alignment)),
            ("MIRROR", _bool_token(self.mirror)),
        )


def _layer_token(layer_id: int) -> str:
    return PcbLayer(int(layer_id)).to_json_name()


def _layer_id(token: str | None, default: PcbLayer) -> int:
    if not token:
        return int(default)
    try:
        return int(PcbLayer.from_json_name(token))
    except ValueError:
        return int(default)


@dataclass(frozen=True)
class PcbSmartUnionTemplateVia:
    """The template via a via pattern places, as its own parameter list.

    `items` is the exact list Altium saved. Its keys repeat the header's
    (SELECTION, LAYER, UNIONINDEX, ...), so it is kept as its own section rather
    than read through the record's first-value lookup. `to_via()` decodes it
    into the ordinary `AltiumPcbVia` model; `from_via()` encodes one back.
    """

    items: tuple[PcbSmartUnionItem, ...]

    def _values(self) -> Mapping[str, str]:
        return _lookup(self.items)

    @property
    def diameter_iu(self) -> int:
        return parse_pcb_mil_iu(self._values().get("DIAMETER"))

    @property
    def hole_size_iu(self) -> int:
        return parse_pcb_mil_iu(self._values().get("HOLESIZE"))

    @property
    def start_layer(self) -> PcbLayer:
        return PcbLayer(_layer_id(self._values().get("STARTLAYER"), PcbLayer.TOP))

    @property
    def end_layer(self) -> PcbLayer:
        return PcbLayer(_layer_id(self._values().get("ENDLAYER"), PcbLayer.BOTTOM))

    @property
    def solder_mask_expansion_mode(self) -> str:
        return self._values().get("SOLDERMASKEXPANSIONMODE", "Rule")

    @property
    def template_link(self) -> tuple[str, str] | None:
        values = self._values()
        library = values.get("TEMPLATELINK.LIBRARYID")
        template = values.get("TEMPLATELINK.TEMPLATEID")
        if library is None or template is None:
            return None
        return library, template

    def to_via(self) -> AltiumPcbVia:
        """The template as an ordinary via record at its saved position."""
        values = self._values()
        via = AltiumPcbVia()
        via.layer = int(PcbLayer.MULTI_LAYER)
        via.x = parse_pcb_mil_iu(values.get("X"))
        via.y = parse_pcb_mil_iu(values.get("Y"))
        via.diameter = parse_pcb_mil_iu(values.get("DIAMETER"))
        via.hole_size = parse_pcb_mil_iu(values.get("HOLESIZE"))
        via.layer_start = _layer_id(values.get("STARTLAYER"), PcbLayer.TOP)
        via.layer_end = _layer_id(values.get("ENDLAYER"), PcbLayer.BOTTOM)
        mode = values.get("SOLDERMASKEXPANSIONMODE", "Rule")
        via.solder_mask_expansion_mode = (
            _MASK_MODE_NAMES.index(mode) if mode in _MASK_MODE_NAMES else 1
        )
        if mode == "Manual":
            front = parse_pcb_mil_iu(values.get("CSE"))
            back = (
                parse_pcb_mil_iu(values.get("CSB"), front)
                if _bool(values.get("CUSE"))
                else front
            )
            via.soldermask_expansion_front = front
            via.soldermask_expansion_back = back
            via._has_soldermask_expansion_front = True
            via._has_soldermask_expansion_back = True
        via.is_tent_top = _bool(values.get("TENTINGTOP"))
        via.is_tent_bottom = _bool(values.get("TENTINGBOTTOM"))
        via.via_mode = _int(values.get("PADMODE"))
        via.diameter_by_layer = [0] * 32
        for layer_id in range(
            min(via.layer_start, via.layer_end), max(via.layer_start, via.layer_end) + 1
        ):
            if 1 <= layer_id <= 32:
                via.diameter_by_layer[layer_id - 1] = via.diameter
        if via.via_mode:
            via.diameter_by_layer[0] = parse_pcb_mil_iu(
                values.get("TOPLAYERSIZE"), via.diameter
            )
            via.diameter_by_layer[31] = parse_pcb_mil_iu(
                values.get("BOTTOMLAYERSIZE"), via.diameter
            )
            for mid in range(1, 31):
                size = values.get(f"MIDLAYER{mid}SIZE")
                if size is not None:
                    via.diameter_by_layer[mid] = parse_pcb_mil_iu(size)
        positive = parse_pcb_mil_iu(
            values.get("HOLEPOSITIVETOLERANCE"), _UNSET_HOLE_TOLERANCE_IU
        )
        negative = parse_pcb_mil_iu(
            values.get("HOLENEGATIVETOLERANCE"), _UNSET_HOLE_TOLERANCE_IU
        )
        via.hole_positive_tolerance = positive
        via.hole_negative_tolerance = negative
        via.drill_layer_pair_type = _int(values.get("DRILLLAYERPAIRTYPE"))
        return via

    @classmethod
    def from_via(cls, via: AltiumPcbVia, union_index: int) -> PcbSmartUnionTemplateVia:
        """Encode a via as a template, in Altium 26.10's key order.

        The design-rule cache keys are written invalid (`CCSV=0` ... `CPRV=0`),
        so Altium recomputes them; a Manual mask writes its expansion in the
        `CSE`/`CSB` cache as Altium does.
        """
        mode = int(via.solder_mask_expansion_mode)
        mode_name = _MASK_MODE_NAMES[mode] if 0 <= mode < 3 else "Rule"
        items: list[PcbSmartUnionItem] = [
            ("SELECTION", "FALSE"),
            ("LAYER", "MULTILAYER"),
            ("LOCKED", "FALSE"),
            ("POLYGONOUTLINE", "FALSE"),
            ("USERROUTED", "TRUE"),
            ("KEEPOUT", "FALSE"),
            ("UNIONINDEX", str(union_index)),
            ("SOLDERMASKEXPANSIONMODE", mode_name),
        ]
        if mode_name == "Manual":
            items.append(("SOLDERMASKEXPANSION_MANUAL", "0mil"))
        items += [
            ("PASTEMASKEXPANSIONMODE", "None"),
            ("X", format_region_mil_token(int(via.x))),
            ("Y", format_region_mil_token(int(via.y))),
            ("DIAMETER", format_region_mil_token(int(via.diameter))),
            ("HOLESIZE", format_region_mil_token(int(via.hole_size))),
            ("STARTLAYER", _layer_token(int(via.layer_start))),
            ("ENDLAYER", _layer_token(int(via.layer_end))),
        ]
        via_mode = int(getattr(via, "via_mode", 0) or 0)
        if via_mode:
            sizes = list(getattr(via, "diameter_by_layer", [via.diameter] * 32))
            items += [("PADMODE", str(via_mode))]
            items += [("TOPLAYERSIZE", format_region_mil_token(int(sizes[0])))]
            mids = range(1, 31) if via_mode == 2 else range(1, 2)
            items += [
                (f"MIDLAYER{mid}SIZE", format_region_mil_token(int(sizes[mid])))
                for mid in mids
            ]
            items += [("BOTTOMLAYERSIZE", format_region_mil_token(int(sizes[31])))]
        manual = mode_name == "Manual"
        items += [
            (key, "2" if manual and key == "CSEV" else "0")
            for key in (
                "CCSV",
                "CPLV",
                "CCWV",
                "CENV",
                "CAGV",
                "CPEV",
                "CSEV",
                "CPCV",
                "CPRV",
            )
        ]
        if manual:
            front = int(via.soldermask_expansion_front)
            back = int(via.soldermask_expansion_back)
            items += [
                ("CSE", format_region_mil_token(front)),
                ("CUSE", _bool_token(back != front)),
                ("CSB", format_region_mil_token(back)),
            ]
        if via.is_tent_top or via.is_tent_bottom:
            items += [
                ("TENTINGTOP", _bool_token(bool(via.is_tent_top))),
                ("TENTINGBOTTOM", _bool_token(bool(via.is_tent_bottom))),
            ]
        items += [
            ("SOLDERMASKEXPANSIONFROMHOLEEDGE", "FALSE"),
            (
                "HOLEPOSITIVETOLERANCE",
                format_region_mil_token(int(via.hole_positive_tolerance)),
            ),
            (
                "HOLENEGATIVETOLERANCE",
                format_region_mil_token(int(via.hole_negative_tolerance)),
            ),
            ("DRILLLAYERPAIRTYPE", str(int(getattr(via, "drill_layer_pair_type", 0)))),
            ("THERMALPROFILESCOUNT", "0"),
        ]
        return cls(tuple(items))

    def with_union_index(self, union_index: int) -> PcbSmartUnionTemplateVia:
        """The same template, owned by another union id."""
        return PcbSmartUnionTemplateVia(
            tuple(
                (key, str(union_index)) if key.upper() == "UNIONINDEX" else (key, value)
                for key, value in self.items
            )
        )


def _area_vertices(
    items: Sequence[PcbSmartUnionItem],
) -> tuple[PcbRegionNativeVertex, ...]:
    values = _lookup(items)
    vertices: list[PcbRegionNativeVertex] = []
    index = 0
    while f"KIND{index}" in values:
        round_ = _int(values.get(f"KIND{index}")) == 1
        vertices.append(
            PcbRegionNativeVertex(
                x=parse_pcb_mil_iu(values.get(f"VX{index}")),
                y=parse_pcb_mil_iu(values.get(f"VY{index}")),
                is_round=round_,
                center_x=parse_pcb_mil_iu(values.get(f"CX{index}")),
                center_y=parse_pcb_mil_iu(values.get(f"CY{index}")),
                radius=parse_pcb_mil_iu(values.get(f"R{index}")),
                start_angle=_float(values.get(f"SA{index}")),
                end_angle=_float(values.get(f"EA{index}")),
            )
        )
        index += 1
    return tuple(vertices)


def _area_items(
    vertices: Sequence[PcbRegionNativeVertex],
) -> tuple[PcbSmartUnionItem, ...]:
    items: list[PcbSmartUnionItem] = []
    for index, vertex in enumerate(vertices):
        items += [
            (f"KIND{index}", "1" if vertex.is_round else "0"),
            (f"VX{index}", format_region_mil_token(vertex.x)),
            (f"VY{index}", format_region_mil_token(vertex.y)),
            (f"CX{index}", format_region_mil_token(vertex.center_x)),
            (f"CY{index}", format_region_mil_token(vertex.center_y)),
            (f"SA{index}", format_region_angle_token(vertex.start_angle)),
            (f"EA{index}", format_region_angle_token(vertex.end_angle)),
            (f"R{index}", format_region_mil_token(vertex.radius)),
        ]
    return tuple(items)


def _net_items(key: str, name: str) -> tuple[PcbSmartUnionItem, ...]:
    """A net-name field; non-ASCII text also gets Altium's UNICODE__ sideband."""
    if name.isascii():
        return ((key, name),)
    plain = name.encode("ascii", "replace").decode("ascii")
    return ((key, plain),)


def _unicode_sidebands(
    fields: Sequence[tuple[str, str]],
) -> tuple[PcbSmartUnionItem, ...]:
    sidebands = tuple(
        (f"UNICODE__{key}", encode_pcb_code_unit_list(value))
        for key, value in fields
        if not value.isascii()
    )
    return (*sidebands, ("UNICODE", "EXISTS")) if sidebands else ()


@dataclass(frozen=True)
class PcbViaPatternOptions:
    """The options both via patterns share. Lengths are internal units.

    For stitching `net_name` is the stitched (via) net; for shielding it is the
    shielded net and `PcbViaShieldingOptions.via_net_name` is the vias' net
    (Altium 26.10.1.6's option exporters; the via pattern SmartUnion record
    notes).
    """

    step: int
    stagger: bool
    net_name: str
    via_pad_clearance: int
    pullback: int


@dataclass(frozen=True)
class PcbViaStitchingOptions(PcbViaPatternOptions):
    """Via-stitching options."""

    offset_x: int = 0
    offset_y: int = 0
    check_rules_inside: bool = False


@dataclass(frozen=True)
class PcbViaShieldingOptions(PcbViaPatternOptions):
    """Via-shielding options.

    The 26.x fields default as Altium 26.10 writes them for a file saved
    before they existed. `via_pitch` and `row_spacing` of None are not
    saved; 26.10 then writes the template diameter plus `step` and plus
    `row_step` respectively.
    """

    via_net_name: str = ""
    distance: int = 0
    row_count: int = 1
    row_step: int = 0
    multiple_objects: bool = False
    add_copper: bool = False
    add_poly_cutout: bool = False
    shielded_objects: tuple[tuple[str, int], ...] = ()
    check_rules_inside: bool = False
    via_pitch: int | None = None
    row_spacing: int | None = None
    keep_equal_via_pitch: bool = False
    fill_inner_area: bool = False
    via_pitch_positive_tolerance: int = 0
    via_pitch_negative_tolerance: int = 0
    via_offset: int = 0
    constraint_area: str = ""
    template_layer_pairs: str = ""
    optimize_via_pitch: bool = False
    is_constraint_area: bool = False


def _pattern_options(values: Mapping[str, str]) -> dict[str, object]:
    return {
        "step": parse_pcb_mil_iu(values.get("STEP")),
        "stagger": _bool(values.get("STAGGER")),
        "net_name": _text_value(values, "NETNAME"),
        "via_pad_clearance": parse_pcb_mil_iu(values.get("VIAPADCLEARANCE")),
        "pullback": parse_pcb_mil_iu(values.get("PULLBACK")),
    }


def _pattern_option_items(
    options: PcbViaPatternOptions,
) -> tuple[PcbSmartUnionItem, ...]:
    return (
        ("STEP", format_region_mil_token(options.step)),
        ("STAGGER", _bool_token(options.stagger)),
        *_net_items("NETNAME", options.net_name),
        ("VIAPADCLEARANCE", format_region_mil_token(options.via_pad_clearance)),
        ("PULLBACK", format_region_mil_token(options.pullback)),
    )


def _shielded_objects(values: Mapping[str, str]) -> tuple[tuple[str, int], ...]:
    kinds = [kind for kind in values.get("OBJECTSID", "").split(",") if kind]
    indexes = [
        _int(index, -1) for index in values.get("OBJECTSINDEX", "").split(",") if index
    ]
    return tuple(zip(kinds, indexes))


@dataclass(frozen=True)
class PcbViaStitchingUnion:
    """One via-stitching SmartUnion: its options, template and area.

    `area` is the stitched area outline (Altium's `SerializeAreaShape`);
    `constrain_area` is its ISCONSTRAINAREA flag. Member vias are the
    ordinary vias whose native union index equals `union_index`.
    """

    header: PcbSmartUnionHeader
    options: PcbViaStitchingOptions
    template_via: PcbSmartUnionTemplateVia
    constrain_area: bool = True
    area: tuple[PcbRegionNativeVertex, ...] = ()
    used_improved_rebuild: bool = False
    record_index: int | None = None

    @property
    def union_index(self) -> int:
        return self.header.union_index

    @classmethod
    def from_record(cls, record: PcbSmartUnionRecord) -> PcbViaStitchingUnion | None:
        if record.union_type != int(PcbSmartUnionKind.VIA_STITCHING):
            return None
        sections = split_via_pattern_sections(record.items)
        if sections is None:
            return None
        options = _lookup(sections.options + sections.tail)
        tail = _lookup(sections.tail)
        return cls(
            header=PcbSmartUnionHeader.from_items(sections.header, record.union_index),
            options=PcbViaStitchingOptions(
                **_pattern_options(options),
                offset_x=parse_pcb_mil_iu(options.get("OFFSETX")),
                offset_y=parse_pcb_mil_iu(options.get("OFFSETY")),
                check_rules_inside=_bool(options.get("CHECKRULESINSIDESTITCHING")),
            ),
            template_via=PcbSmartUnionTemplateVia(sections.template_via),
            constrain_area=_bool(tail.get("ISCONSTRAINAREA"), True),
            area=_area_vertices(sections.tail),
            used_improved_rebuild=_bool(tail.get("USEDIMPROVEDREBUILD")),
            record_index=record.record_index,
        )

    def to_items(self) -> tuple[PcbSmartUnionItem, ...]:
        """The record as Altium 26.10 writes it."""
        options = self.options
        return (
            *self.header.to_items(PcbSmartUnionKind.VIA_STITCHING),
            *_pattern_option_items(options),
            ("OFFSETX", format_region_mil_token(options.offset_x)),
            ("OFFSETY", format_region_mil_token(options.offset_y)),
            ("CHECKRULESINSIDESTITCHING", _bool_token(options.check_rules_inside)),
            *self.template_via.items,
            ("ISCONSTRAINAREA", _bool_token(self.constrain_area)),
            ("USEDIMPROVEDREBUILD", _bool_token(self.used_improved_rebuild)),
            *_area_items(self.area),
            *_unicode_sidebands((("NETNAME", options.net_name),)),
        )

    def member_vias(self, vias: Sequence[AltiumPcbVia]) -> tuple[AltiumPcbVia, ...]:
        return tuple(via for via in vias if via.native_union_index == self.union_index)


@dataclass(frozen=True)
class PcbViaShieldingUnion:
    """One via-shielding SmartUnion: its options and template.

    Member vias are the ordinary vias whose native union index equals
    `union_index`.
    """

    header: PcbSmartUnionHeader
    options: PcbViaShieldingOptions
    template_via: PcbSmartUnionTemplateVia
    used_improved_rebuild: bool = False
    record_index: int | None = None

    @property
    def union_index(self) -> int:
        return self.header.union_index

    @classmethod
    def from_record(cls, record: PcbSmartUnionRecord) -> PcbViaShieldingUnion | None:
        if record.union_type != int(PcbSmartUnionKind.VIA_SHIELDING):
            return None
        sections = split_via_pattern_sections(record.items)
        if sections is None:
            return None
        values = _lookup(sections.options + sections.tail)
        via_pitch = values.get("VIAPITCH")
        row_spacing = values.get("ROWSPACING")
        return cls(
            header=PcbSmartUnionHeader.from_items(sections.header, record.union_index),
            options=PcbViaShieldingOptions(
                **_pattern_options(values),
                via_net_name=_text_value(values, "VIANETNAME"),
                distance=parse_pcb_mil_iu(values.get("DISTANCE")),
                row_count=_int(values.get("ROWCOUNT"), 1),
                row_step=parse_pcb_mil_iu(values.get("ROWSTEP")),
                multiple_objects=_bool(values.get("MULTIPLEOBJECTS")),
                add_copper=_bool(values.get("ADDCOPPER")),
                add_poly_cutout=_bool(values.get("ADDPOLYCUTOUT")),
                shielded_objects=_shielded_objects(values),
                check_rules_inside=_bool(values.get("CHECKRULESINSIDESHIELDING")),
                via_pitch=None if via_pitch is None else parse_pcb_mil_iu(via_pitch),
                row_spacing=None
                if row_spacing is None
                else parse_pcb_mil_iu(row_spacing),
                keep_equal_via_pitch=_bool(values.get("KEEPEQUALVIAPITCH")),
                fill_inner_area=_bool(values.get("FILLINNERAREA")),
                via_pitch_positive_tolerance=parse_pcb_mil_iu(
                    values.get("VIAPITCHPOSITIVETOLERANCE")
                ),
                via_pitch_negative_tolerance=parse_pcb_mil_iu(
                    values.get("VIAPITCHNEGATIVETOLERANCE")
                ),
                via_offset=parse_pcb_mil_iu(values.get("VIAOFFSET")),
                constraint_area=values.get("CONSTRAINTAREA", ""),
                template_layer_pairs=values.get("TEMPLATELAYERPAIRS", ""),
                optimize_via_pitch=_bool(values.get("OPTIMIZEVIAPITCH")),
                is_constraint_area=_bool(values.get("ISCONSTRAINTAREA")),
            ),
            template_via=PcbSmartUnionTemplateVia(sections.template_via),
            used_improved_rebuild=_bool(values.get("USEDIMPROVEDREBUILD")),
            record_index=record.record_index,
        )

    @property
    def effective_via_pitch(self) -> int:
        """`via_pitch`, or the template diameter plus `step` 26.10 writes."""
        if self.options.via_pitch is not None:
            return self.options.via_pitch
        return self.template_via.diameter_iu + self.options.step

    @property
    def effective_row_spacing(self) -> int:
        """`row_spacing`, or the template diameter plus `row_step` 26.10 writes."""
        if self.options.row_spacing is not None:
            return self.options.row_spacing
        return self.template_via.diameter_iu + self.options.row_step

    def to_items(self) -> tuple[PcbSmartUnionItem, ...]:
        """The record as Altium 26.10 writes it."""
        options = self.options
        objects: tuple[PcbSmartUnionItem, ...] = ()
        if options.shielded_objects:
            objects = (
                ("OBJECTSID", ",".join(kind for kind, _ in options.shielded_objects)),
                (
                    "OBJECTSINDEX",
                    ",".join(str(index) for _, index in options.shielded_objects),
                ),
            )
        return (
            *self.header.to_items(PcbSmartUnionKind.VIA_SHIELDING),
            *_pattern_option_items(options),
            *self.template_via.items,
            *_net_items("VIANETNAME", options.via_net_name),
            ("DISTANCE", format_region_mil_token(options.distance)),
            ("ROWCOUNT", str(options.row_count)),
            ("ROWSTEP", format_region_mil_token(options.row_step)),
            ("MULTIPLEOBJECTS", _bool_token(options.multiple_objects)),
            ("ADDCOPPER", _bool_token(options.add_copper)),
            ("ADDPOLYCUTOUT", _bool_token(options.add_poly_cutout)),
            ("CHECKRULESINSIDESHIELDING", _bool_token(options.check_rules_inside)),
            *objects,
            ("VIAPITCH", format_region_mil_token(self.effective_via_pitch)),
            ("ROWSPACING", format_region_mil_token(self.effective_row_spacing)),
            ("KEEPEQUALVIAPITCH", _bool_token(options.keep_equal_via_pitch)),
            ("FILLINNERAREA", _bool_token(options.fill_inner_area)),
            (
                "VIAPITCHPOSITIVETOLERANCE",
                format_region_mil_token(options.via_pitch_positive_tolerance),
            ),
            (
                "VIAPITCHNEGATIVETOLERANCE",
                format_region_mil_token(options.via_pitch_negative_tolerance),
            ),
            ("VIAOFFSET", format_region_mil_token(options.via_offset)),
            ("CONSTRAINTAREA", options.constraint_area),
            ("TEMPLATELAYERPAIRS", options.template_layer_pairs),
            ("OPTIMIZEVIAPITCH", _bool_token(options.optimize_via_pitch)),
            ("ISCONSTRAINTAREA", _bool_token(options.is_constraint_area)),
            ("USEDIMPROVEDREBUILD", _bool_token(self.used_improved_rebuild)),
            *_unicode_sidebands(
                (("NETNAME", options.net_name), ("VIANETNAME", options.via_net_name))
            ),
        )

    def member_vias(self, vias: Sequence[AltiumPcbVia]) -> tuple[AltiumPcbVia, ...]:
        return tuple(via for via in vias if via.native_union_index == self.union_index)


def encode_pcb_smart_union_payload(items: Sequence[PcbSmartUnionItem]) -> bytes:
    """A SmartUnions/Data record payload: `|KEY=VALUE...` and Altium's NUL."""
    text = "".join(f"|{key}={value}" for key, value in items)
    return text.encode("ascii", "replace") + b"\x00"


def next_pcb_via_pattern_union_index(
    kind: PcbSmartUnionKind, used: Iterable[int]
) -> int:
    """The id Altium allocates for a new via pattern of `kind`.

    Altium 26.10.1.6 GenerateUnionID keeps one id range per
    pattern: the highest used id in the range (or its base),
    plus one, skipping ids already in use.
    """
    base = (
        PCB_VIA_STITCHING_UNION_ID_BASE
        if kind == PcbSmartUnionKind.VIA_STITCHING
        else PCB_VIA_SHIELDING_UNION_ID_BASE
    )
    used_ids = {int(index) for index in used}
    in_range = [
        index
        for index in used_ids
        if base < index < base + PCB_VIA_PATTERN_UNION_ID_SPAN
    ]
    candidate = max(in_range, default=base) + 1
    while candidate in used_ids:
        candidate += 1
    if candidate >= base + PCB_VIA_PATTERN_UNION_ID_SPAN:
        raise ValueError(f"No free {kind.name.lower()} union id remains")
    return candidate


def with_union_index(
    union: PcbViaStitchingUnion | PcbViaShieldingUnion, union_index: int
) -> PcbViaStitchingUnion | PcbViaShieldingUnion:
    """The same pattern under another union id (header and template)."""
    return replace(
        union,
        header=replace(union.header, union_index=union_index),
        template_via=union.template_via.with_union_index(union_index),
    )
