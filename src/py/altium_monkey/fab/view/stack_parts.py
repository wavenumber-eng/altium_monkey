"""A Fab view's stack parts (contract 2.12): ``stackup()``, the physical
rows of the board's substacks and each substack's own rows, its service
substacks (a cavity's) beside them; ``regions()``, every board region with
its substack, outline and bends, and a cavity's part and height; and
``appearance()``, the board's authored display colours.

A dielectric row names its ``DIELECTRIC<n>`` key (``layer_matrix``); any
other row its layer's key, where the matrix holds it. Each row's layer token
is kept beside it (``StackupPart.tokens``), the side table the view's
queries name a row's layer from.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

from msgspec import UNSET, UnsetType

from altium_monkey.altium_pcb_layer_context import (
    PcbContextPhysicalRow,
    PcbDielectricType,
    PcbLayerContext,
    PcbPhysicalRowFamily,
    PcbSubstackKind,
    nm_to_internal_units,
)
from altium_monkey.altium_pcbdoc import AltiumPcbDoc
from altium_monkey.altium_pcbdoc_builder import PcbDocNestedConfig
from altium_monkey.fab.view.layer_matrix import DIELECTRIC_PREFIX, stack_substack_order
from altium_monkey.fab.view.normalize import round_nm
from altium_monkey.fab.view.units import pcb_internal_to_nm
from altium_monkey.fab_view_contracts.generated import (
    FabAppearance,
    FabBend,
    FabBoardRegion,
    FabColour,
    FabDielectric,
    FabDielectricType,
    FabRowColour,
    FabStackRow,
    FabStackRowKind,
    FabStackup,
    FabSubstack,
)
from altium_monkey.geom.generated import Coordinate2D

if TYPE_CHECKING:
    from altium_monkey.fab.view.pcb_fab_view import PcbFabDiagnostic
    from altium_monkey.fab.view.queries import FabView

ITEM_NOT_STATED = "item_not_stated"
# A stack row's kind by its physical row family; a plating, marking or other
# row has none the contract names.
_STACK_ROW_KINDS: dict[PcbPhysicalRowFamily, FabStackRowKind] = {
    PcbPhysicalRowFamily.COPPER: "copper",
    PcbPhysicalRowFamily.PLANE: "copper",
    PcbPhysicalRowFamily.DIELECTRIC: "dielectric",
    PcbPhysicalRowFamily.SOLDER_MASK: "solder_mask",
    PcbPhysicalRowFamily.SOLDER_PASTE: "paste",
    PcbPhysicalRowFamily.OVERLAY: "overlay",
    PcbPhysicalRowFamily.SURFACE_FINISH: "surface_finish",
    PcbPhysicalRowFamily.COVERLAY: "coverlay",
    PcbPhysicalRowFamily.STIFFENER: "stiffener",
    PcbPhysicalRowFamily.ADHESIVE: "adhesive",
}
# Altium's ounce of copper, 1.378 mil, in its internal units (0.0001 mil):
# its ODB++ `.copper_weight` is a copper row's thickness over it.
_UNITS_PER_OUNCE = 13_780.0
# A row's dielectric type in Altium's own terms (the saved ``DIELTYPE``).
_DIELECTRIC_TYPES: dict[PcbDielectricType, FabDielectricType] = {
    PcbDielectricType.NO_DIELECTRIC: "none",
    PcbDielectricType.CORE: "core",
    PcbDielectricType.PREPREG: "prepreg",
    PcbDielectricType.SURFACE_MATERIAL: "surface_material",
    PcbDielectricType.FILM: "film",
}
# The board's authored display colours (Board6 3D configuration): the
# appearance member and its CFG3D colour key; each opacity key adds OPACITY.
_APPEARANCE_KEYS = (
    ("core", "BOARDCORECOLOR"),
    ("prepreg", "BOARDPREPREGCOLOR"),
    ("copper", "COPPERCOLOR"),
    ("top_solder_mask", "TOPSOLDERMASKCOLOR"),
    ("bottom_solder_mask", "BOTSOLDERMASKCOLOR"),
    ("top_silkscreen", "TOPSILKSCREENCOLOR"),
    ("bottom_silkscreen", "BOTSILKSCREENCOLOR"),
)


def _not_stated(message: str) -> PcbFabDiagnostic:
    from altium_monkey.fab.view.pcb_fab_view import PcbFabDiagnostic

    return PcbFabDiagnostic(ITEM_NOT_STATED, "error", message, None, None)


@dataclass(frozen=True, slots=True)
class StackupPart:
    """The stackup (None for a board with no stated substack), each stated
    row's layer token beside it, and the rows left out."""

    stackup: FabStackup | None
    tokens: tuple[str | None, ...]
    diagnostics: tuple[PcbFabDiagnostic, ...]


@dataclass
class _Rows:
    rows: list[FabStackRow]
    # Each stated row's substacks, service substacks included.
    held: list[frozenset[int]]
    tokens: list[str | None]
    stated_ids: dict[int, str]
    projection: int
    notes: list[PcbFabDiagnostic]


def stackup_part(view: FabView) -> StackupPart:
    """The board step's stackup (contract 2.12): the physical rows of its
    substacks (service substacks aside), top to bottom, as Altium's
    IPC-2581 ``Stackup`` and ODB++ layer attributes state them, and each
    substack's own rows: the board's primary one first, then each board
    region's, then any other, as Altium's IPC-2581 lists every substack's
    rows, a region's or not. Altium's service substacks (each cavity's, the
    board stack less the rows over its part's layer) follow in the same
    order as ``service_substacks``, numbered after them, each naming the
    stated rows it holds; a row only service substacks hold is not stated.

    The thickness is the sum of the rows of one substack; of several,
    Altium's IPC-2581 ``StackupGroup`` thickness: the first row of each
    layer in stack order, a row naming no layer (a surface finish) left
    out (as Altium's rigid-flex IPC-2581 captures show)."""

    context = view._draw._pcbdoc.layers()
    order = stack_substack_order(context)
    if not order:
        return StackupPart(None, (), ())
    keys = {layer.key for layer in view.layers()}
    found = _stack_rows(context, set(order), keys)
    if not found.rows:
        return StackupPart(None, (), tuple(found.notes))
    stackup = FabStackup(
        thickness=(
            sum(row.thickness for row in found.rows)
            if len(order) == 1
            else found.projection
        ),
        rows=tuple(found.rows),
        substacks=tuple(_substacks(context, order, found, 1)),
        service_substacks=tuple(
            _substacks(
                context,
                stack_substack_order(context, service=True),
                found,
                len(order) + 1,
            )
        )
        or UNSET,
    )
    return StackupPart(stackup, tuple(found.tokens), tuple(found.notes))


def _stack_rows(context: PcbLayerContext, members: set[int], keys: set[str]) -> _Rows:
    found = _Rows([], [], [], {}, 0, [])
    projected: set[str] = set()
    dielectrics = 0
    for row in context.physical_rows:
        held = frozenset(row.substacks)
        if not held & members:
            continue
        token = None if row.layer is None else context.layer(row.layer).token
        if row.family == PcbPhysicalRowFamily.DIELECTRIC:
            dielectrics += 1
            key: str | None = f"{DIELECTRIC_PREFIX}{dielectrics}"
        else:
            key = token if token in keys else None
        stated = _stack_row(row, f"row.{len(found.rows) + 1}", key, found.notes)
        if stated is None:
            continue
        found.rows.append(stated)
        found.held.append(held)
        found.tokens.append(token)
        found.stated_ids[row.id] = stated.id
        if token is not None and token not in projected:
            projected.add(token)
            found.projection += stated.thickness
    return found


def _substacks(
    context: PcbLayerContext, order: list[int], found: _Rows, first: int
) -> list[FabSubstack]:
    by_id = {item.id: item for item in context.substacks}
    substacks: list[FabSubstack] = []
    for number, substack_id in enumerate(order, first):
        substack = by_id[substack_id]
        own = [row for row, held in zip(found.rows, found.held) if substack_id in held]
        substacks.append(
            FabSubstack(
                id=f"substack.{number}",
                name=substack.name,
                rows=tuple(row.id for row in own),
                form="flex" if substack.kind == PcbSubstackKind.FLEX else "rigid",
                source_ref=substack.source_ref or UNSET,
                thickness=sum(row.thickness for row in own),
                primary=True if substack_id == context.primary else UNSET,
                colours=tuple(_substack_colours(context, substack_id, found.stated_ids))
                or UNSET,
            )
        )
    return substacks


def _stack_row(
    row: PcbContextPhysicalRow,
    row_id: str,
    key: str | None,
    notes: list[PcbFabDiagnostic],
) -> FabStackRow | None:
    """One stack row, or none with ``item_not_stated`` for a row of no
    kind the contract names (plating, marking or another)."""

    kind = _STACK_ROW_KINDS.get(row.family)
    if kind is None:
        notes.append(
            _not_stated(
                f"stack row {row.name}, of no kind the contract names: the Fab "
                "view cannot state it, so it is left out"
            )
        )
        return None
    copper_weight: float | UnsetType = UNSET
    if kind == "copper" and row.thickness_nm is not None:
        copper_weight = nm_to_internal_units(row.thickness_nm) / _UNITS_PER_OUNCE
    return FabStackRow(
        id=row_id,
        kind=kind,
        name=row.name,
        layer_key=key if key is not None else UNSET,
        thickness=row.thickness_nm if row.thickness_nm is not None else 0,
        material=row.material if row.material is not None else UNSET,
        dielectric=_row_dielectric(row),
        copper_weight=copper_weight,
        colour=rgb(row.material_color) or UNSET,
    )


def _row_dielectric(row: PcbContextPhysicalRow) -> FabDielectric | UnsetType:
    """A row's dielectric type, constant and loss tangent, unless it saves
    no type or no constant; a row saving no loss tangent has 0, as Altium's
    ODB++ writes it."""

    if row.dielectric_type is None or row.dielectric_constant is None:
        return UNSET
    kind = _DIELECTRIC_TYPES.get(row.dielectric_type)
    if kind is None:
        return UNSET
    return FabDielectric(
        type=kind,
        constant=row.dielectric_constant,
        loss_tangent=row.loss_tangent if row.loss_tangent is not None else 0.0,
    )


def rgb(argb: str | None) -> str | None:
    """A row's saved material colour, ``#AARRGGBB`` as the layer context reads
    StackupX ``Material.Color``, as ``#rrggbb``, its alpha left out."""

    if not isinstance(argb, str) or len(argb) != 9 or not argb.startswith("#"):
        return None
    return f"#{argb[3:].lower()}"


def _substack_colours(
    context: PcbLayerContext, substack: int, stated_ids: dict[int, str]
) -> list[FabRowColour]:
    """The colours a substack saves for its rows over theirs (StackupX
    substack properties): each stated row whose colour in the substack's
    envelope differs from its own."""

    base = {row.id: row.material_color for row in context.physical_rows}
    colours: list[FabRowColour] = []
    for item in context.envelope(substack).rows:
        row = item.row
        stated = stated_ids.get(row.id)
        if stated is None or row.material_color == base.get(row.id):
            continue
        colour = rgb(row.material_color)
        if colour is not None:
            colours.append(FabRowColour(row=stated, colour=colour))
    return colours


@dataclass(frozen=True, slots=True)
class RegionsPart:
    regions: tuple[FabBoardRegion, ...]
    diagnostics: tuple[PcbFabDiagnostic, ...]


def regions_part(view: FabView) -> RegionsPart:
    """Every board region in record order (contract 2.12), as Altium's
    records hold them: each with the substack it holds (a cavity's its
    service substack), its outline with exact arcs and its holes, its bends
    in the step's frame, their saved points lifted by the region's rounded
    anchor, the component its record names and its saved cavity height. A
    region whose saved substack names none the stackup holds holds the
    board's primary substack (``_region_substack``). A region on no stated
    substack, or whose outline encloses no area, is left out with
    ``item_not_stated``."""

    from altium_monkey.fab.view.virtual_keys import board_region_shape

    document = view._draw._pcbdoc
    context = document.layers()
    records = list(getattr(document, "board_regions", ()) or ())
    order = (
        *stack_substack_order(context),
        *stack_substack_order(context, service=True),
    )
    numbers = {
        substack: f"substack.{number}" for number, substack in enumerate(order, 1)
    }
    regions: list[FabBoardRegion] = []
    notes: list[PcbFabDiagnostic] = []
    for index, record in enumerate(records):
        name = str(getattr(record, "name", "") or "")
        substack = _region_substack(context, index, numbers)
        if substack is None:
            notes.append(
                _not_stated(
                    f"board region {name or index}, holding no substack the "
                    "stackup states: the Fab view cannot state it, so it is left out"
                )
            )
            continue
        try:
            shape = board_region_shape(record)
        except ValueError:
            notes.append(
                _not_stated(
                    f"board region {name or index}, whose outline encloses no "
                    "area: the Fab view cannot state it, so it is left out"
                )
            )
            continue
        regions.append(
            FabBoardRegion(
                id=f"board_region.{index}",
                name=name,
                substack=substack,
                outline=shape,
                bends=tuple(_region_bends(record)),
                locked_3d=bool(getattr(record, "locked_3d", False)),
                component=_region_component(record),
                cavity_height=_cavity_height(record),
            )
        )
    return RegionsPart(tuple(regions), tuple(notes))


def _region_component(record: object) -> str | UnsetType:
    """The component a board region's record names: a cavity's part."""

    index = getattr(record, "component_index", None)
    return f"component.{index}" if isinstance(index, int) else UNSET


def _cavity_height(record: object) -> int | UnsetType:
    """A board region's saved ``CAVITYHEIGHT`` in nm, where it saves one
    that reads: mils with a ``mil`` suffix, internal units without one."""

    saved = str(getattr(record, "cavity_height", "") or "").strip()
    scale = 1.0
    if saved.lower().endswith("mil"):
        saved, scale = saved[:-3], 10_000.0
    try:
        units = round(float(saved) * scale)
    except (ValueError, OverflowError):
        return UNSET
    return pcb_internal_to_nm(units)


def _region_substack(
    context: PcbLayerContext, index: int, numbers: dict[int, str]
) -> str | None:
    """The stackup id of the substack a board region holds, if it states
    one. A region whose saved ``LAYERSTACKID`` names no substack of the
    board (the layer context's diagnostic) holds the primary one: Altium's
    Gerber, ODB++ and IPC-2581 draw every layer of the stack inside it."""

    if index >= len(context.board_regions):
        return None
    held = context.board_region(index).substack
    if held is None:
        held = context.primary
    return numbers.get(held) if held is not None else None


def _region_bends(record: object) -> list[FabBend]:
    """A board region's bending lines as saved, each placed in the step's
    frame by the region's anchor (``bending_line_points``); a line with no
    endpoint or a region with no outline states none."""

    bends: list[FabBend] = []
    for line in getattr(record, "bending_lines", ()) or ():
        points = record.bending_line_points(line)  # type: ignore[attr-defined]
        if points is None:
            continue
        x1, y1, x2, y2 = points
        fold = getattr(line, "fold_index", None)
        bends.append(
            FabBend(
                start=Coordinate2D(
                    x=round_nm(pcb_internal_to_nm(x1)),
                    y=round_nm(pcb_internal_to_nm(y1)),
                ),
                end=Coordinate2D(
                    x=round_nm(pcb_internal_to_nm(x2)),
                    y=round_nm(pcb_internal_to_nm(y2)),
                ),
                radius=round_nm(
                    pcb_internal_to_nm(getattr(line, "radius_raw", 0) or 0)
                ),
                angle=millidegrees(getattr(line, "angle_deg", 0.0)),
                fold=fold if isinstance(fold, int) and fold >= 0 else UNSET,
            )
        )
    return bends


def millidegrees(value: object) -> int:
    angle = float(value or 0.0)  # type: ignore[arg-type]
    return round_nm(angle * 1000.0) if math.isfinite(angle) else 0


def appearance_part(view: FabView) -> FabAppearance | None:
    """The board's authored display colours (contract 2.12): each CFG3D
    colour the board's 3D configuration saves, a COLORREF (``$00BBGGRR``)
    from 0 to 0xFFFFFF as ``#rrggbb``, with its opacity (0 to 1, 1 where none
    is saved or it does not read). Display settings, not manufacturing
    data; none where the board saves no 3D configuration."""

    return _board_appearance(view._draw._pcbdoc)


def _board_appearance(document: AltiumPcbDoc) -> FabAppearance | None:
    board = getattr(document, "board", None)
    raw = getattr(board, "raw_record", {}).get("3DCONFIGURATION") if board else None
    if not isinstance(raw, str):
        return None
    config = PcbDocNestedConfig.from_value(raw)
    stated: dict[str, FabColour] = {}
    for member, key in _APPEARANCE_KEYS:
        colour = _colour(config, key)
        if colour is not None:
            stated[member] = colour
    return FabAppearance(**stated) if stated else None  # type: ignore[arg-type]


def _colour(config: PcbDocNestedConfig, key: str) -> FabColour | None:
    value = config.get_value(f"CFG3D.{key}")
    try:
        colour = int(str(value).strip()) if value is not None else -1
    except ValueError:
        return None
    if not 0 <= colour <= 0xFFFFFF:
        return None
    red, green, blue = colour & 0xFF, (colour >> 8) & 0xFF, (colour >> 16) & 0xFF
    opacity = 1.0
    saved = config.get_value(f"CFG3D.{key}OPACITY")
    if saved is not None:
        try:
            parsed = float(str(saved).strip())
        except ValueError:
            parsed = math.nan
        if math.isfinite(parsed):
            opacity = min(max(parsed, 0.0), 1.0)
    return FabColour(colour=f"#{red:02x}{green:02x}{blue:02x}", opacity=opacity)


__all__ = [
    "RegionsPart",
    "StackupPart",
    "appearance_part",
    "millidegrees",
    "regions_part",
    "rgb",
    "stackup_part",
]
