"""Physical stackup matrix planning and layer attribute generation for ODB++."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from typing import Literal

from msgspec import UnsetType

from altium_monkey.fab.view.queries import FabView
from altium_monkey.fab_view_contracts.generated import FabLayer, FabStackRow, FabStackup

from .model import OdbMatrixLayer, OdbUidAlloc
from .naming import NameAllocator
from .units import (
    ALTIUM_COPPER_OZ_BASIS_TENTH_NM,
    OdbUnits,
    format_coord,
    format_copper_weight,
)

OdbLayerSide = Literal["none", "top", "bottom"]

_DEFAULT_DOC_ROLES = frozenset({"mechanical", "keepout"})
_ALL_DOC_ROLES = frozenset({"mechanical", "keepout", "drill_drawing"})


@dataclass(frozen=True, slots=True)
class PlannedLayer:
    """One planned ODB++ matrix layer paired with its ``FabView`` source keys."""

    odb_name: str
    uid: int
    context: str
    layer_type: str
    add_type: str
    polarity: str
    form: str
    source_keys: tuple[str, ...]
    attrs: tuple[tuple[str, str], ...]
    old_name: str = ""
    start_name: str = ""
    end_name: str = ""
    stack_row_ids: tuple[str, ...] = ()
    substack_ids: tuple[str, ...] = ()
    side: OdbLayerSide = "none"
    base_key: str | None = None

    def to_matrix_layer(self, row: int) -> OdbMatrixLayer:
        """Convert to a numbered ``OdbMatrixLayer`` entry."""

        return OdbMatrixLayer(
            row=row,
            uid=self.uid,
            context=self.context,
            layer_type=self.layer_type,
            add_type=self.add_type,
            name=self.odb_name,
            polarity=self.polarity,
            start_name=self.start_name,
            end_name=self.end_name,
            old_name=self.old_name,
            form=self.form,
        )


@dataclass(frozen=True, slots=True)
class MatrixPlan:
    """Ordered buildup and document layers plus copper key-to-ODB name lookup."""

    buildup: tuple[PlannedLayer, ...]
    documents: tuple[PlannedLayer, ...]
    copper_odb_name: dict[str, str]
    board_thickness_nm: int


def collect_document_layer_keys(
    rows: Sequence[FabLayer], extra_keys: Iterable[str] = ()
) -> frozenset[str]:
    """Collect document-role layer keys declared on a board plus extra document keys."""

    keys = {row.key for row in rows if row.role in _ALL_DOC_ROLES}
    keys.update(extra_keys)
    return frozenset(keys)


def validate_document_layers(
    keys: tuple[str, ...] | UnsetType | None,
    allowed_keys: AbstractSet[str],
) -> frozenset[str] | None:
    """Validate optional ``document_layers`` selection against board document keys."""

    if keys is None or isinstance(keys, UnsetType):
        return None
    invalid = [key for key in keys if key not in allowed_keys]
    if invalid:
        listed = ", ".join(repr(key) for key in invalid)
        raise ValueError(
            f"document_layers accepts board document-role layer keys; got {listed}"
        )
    return frozenset(keys)


@dataclass(frozen=True, slots=True)
class _StackFlexMeta:
    flex_row_ids: frozenset[str]
    coverlay_sides: frozenset[OdbLayerSide]
    solder_mask_sides: frozenset[OdbLayerSide]
    coverlay_substacks: frozenset[str]
    rows_by_layer_key: dict[str, tuple[str, ...]]
    negative_planes: bool = False
    copper_oz_basis_tenth_nm: int = ALTIUM_COPPER_OZ_BASIS_TENTH_NM


def _layer_sides_by_key(rows: tuple[FabLayer, ...]) -> dict[str, OdbLayerSide]:
    sides: dict[str, OdbLayerSide] = {}
    for row in rows:
        if row.side == "top":
            sides[row.key] = "top"
        elif row.side == "bottom":
            sides[row.key] = "bottom"
    return sides


def _classify_mask_rows(
    rows: tuple[FabStackRow, ...],
    first_cu: int,
    last_cu: int,
    layer_sides: Mapping[str, OdbLayerSide],
) -> tuple[
    set[OdbLayerSide],
    set[OdbLayerSide],
    set[str],
    set[str],
    dict[str, tuple[str, ...]],
]:
    coverlay_sides: set[OdbLayerSide] = set()
    solder_mask_sides: set[OdbLayerSide] = set()
    coverlay_row_ids: set[str] = set()
    mask_row_ids: set[str] = set()
    by_key: dict[str, list[str]] = {}
    for idx, row in enumerate(rows):
        if isinstance(row.layer_key, str) and row.layer_key:
            by_key.setdefault(row.layer_key, []).append(row.id)
        side = _row_side(row, idx, first_cu, last_cu, layer_sides)
        if row.kind == "coverlay":
            coverlay_row_ids.add(row.id)
            if side != "none":
                coverlay_sides.add(side)
        elif row.kind == "solder_mask":
            mask_row_ids.add(row.id)
            if side != "none":
                solder_mask_sides.add(side)
    return (
        coverlay_sides,
        solder_mask_sides,
        coverlay_row_ids,
        mask_row_ids,
        {k: tuple(v) for k, v in by_key.items()},
    )


def _flex_row_ids(stackup: FabStackup) -> frozenset[str]:
    return frozenset(
        rid for sub in stackup.substacks if sub.form == "flex" for rid in sub.rows
    )


def _coverlay_only_substacks(
    stackup: FabStackup, cov_rows: set[str], mask_rows: set[str]
) -> frozenset[str]:
    out: set[str] = set()
    for sub in stackup.substacks:
        sub_set = set(sub.rows)
        if (sub_set & cov_rows) and not (sub_set & mask_rows):
            out.add(sub.id)
    return frozenset(out)


def _copper_row_bounds(rows: tuple[FabStackRow, ...]) -> tuple[int, int]:
    copper_indices = [idx for idx, row in enumerate(rows) if row.kind == "copper"]
    if not copper_indices:
        return len(rows), -1
    return copper_indices[0], copper_indices[-1]


def _collect_stack_meta(
    stackup: FabStackup | None,
    layer_sides: Mapping[str, OdbLayerSide],
    *,
    negative_planes: bool = False,
    copper_oz_basis_tenth_nm: int = ALTIUM_COPPER_OZ_BASIS_TENTH_NM,
) -> _StackFlexMeta:
    if stackup is None or not stackup.rows:
        return _StackFlexMeta(
            frozenset(),
            frozenset(),
            frozenset(),
            frozenset(),
            {},
            negative_planes=negative_planes,
            copper_oz_basis_tenth_nm=copper_oz_basis_tenth_nm,
        )
    first_cu, last_cu = _copper_row_bounds(stackup.rows)
    cov_sides, mask_sides, cov_rows, mask_rows, by_key = _classify_mask_rows(
        stackup.rows, first_cu, last_cu, layer_sides
    )
    return _StackFlexMeta(
        flex_row_ids=_flex_row_ids(stackup),
        coverlay_sides=frozenset(cov_sides),
        solder_mask_sides=frozenset(mask_sides),
        coverlay_substacks=_coverlay_only_substacks(stackup, cov_rows, mask_rows),
        rows_by_layer_key=by_key,
        negative_planes=negative_planes,
        copper_oz_basis_tenth_nm=copper_oz_basis_tenth_nm,
    )


def _row_side(
    row: FabStackRow,
    idx: int,
    first_cu: int,
    last_cu: int,
    layer_sides: Mapping[str, OdbLayerSide],
) -> OdbLayerSide:
    if isinstance(row.layer_key, str):
        explicit = layer_sides.get(row.layer_key)
        if explicit in ("top", "bottom"):
            return explicit
    if idx < first_cu:
        return "top"
    if idx > last_cu:
        return "bottom"
    return "none"


def _layer_form(fab_layer: FabLayer | None, is_flex: bool = False) -> str:
    if is_flex or (fab_layer is not None and fab_layer.flex is True):
        return "FLEX"
    return "RIGID"


def _outer_matched(rows: tuple[FabLayer, ...], role: str, side: str) -> list[FabLayer]:
    return [r for r in rows if r.role == role and r.side == side]


def _film_substacks(matched: list[FabLayer]) -> tuple[str, ...]:
    out: list[str] = []
    seen: set[str] = set()
    for layer in matched:
        if isinstance(layer.substacks, UnsetType):
            continue
        for sid in layer.substacks:
            if sid not in seen:
                seen.add(sid)
                out.append(sid)
    return tuple(out)


def _film_row_ids(keys: tuple[str, ...], meta: _StackFlexMeta) -> tuple[str, ...]:
    out: list[str] = []
    seen: set[str] = set()
    for key in keys:
        for rid in meta.rows_by_layer_key.get(key, ()):
            if rid not in seen:
                seen.add(rid)
                out.append(rid)
    return tuple(out)


def _build_surface_layer(
    matched: list[FabLayer],
    side: OdbLayerSide,
    odb_type: str,
    add_type: str,
    fallback: str,
    is_flex: bool,
    meta: _StackFlexMeta,
    names: NameAllocator,
    uids: OdbUidAlloc,
) -> PlannedLayer:
    primary = next((r for r in matched if isinstance(r.base, UnsetType)), matched[0])
    keys = tuple(dict.fromkeys(r.key for r in matched))
    raw_name = (
        fallback
        if add_type == "COVERLAY"
        and primary.base is not None
        and not isinstance(primary.base, UnsetType)
        else (primary.name or fallback)
    )
    odb_name = names.allocate(raw_name, fallback=fallback)
    return PlannedLayer(
        odb_name=odb_name,
        uid=uids.next_uid(),
        context="BOARD",
        layer_type=odb_type,
        add_type=add_type,
        polarity="POSITIVE",
        form=_layer_form(primary, is_flex=is_flex),
        source_keys=keys,
        attrs=(),
        stack_row_ids=_film_row_ids(keys, meta),
        substack_ids=_film_substacks(matched),
        side=side,
    )


def _is_coverlay_film(layer: FabLayer, meta: _StackFlexMeta) -> bool:
    if isinstance(layer.substacks, UnsetType) or not layer.substacks:
        return False
    return all(sid in meta.coverlay_substacks for sid in layer.substacks)


def _split_solder_mask_and_coverlay(
    matched: list[FabLayer],
    side: OdbLayerSide,
    odb_type: str,
    fallback: str,
    meta: _StackFlexMeta,
    names: NameAllocator,
    uids: OdbUidAlloc,
) -> list[PlannedLayer] | None:
    if side not in meta.solder_mask_sides:
        return [
            _build_surface_layer(
                matched, side, odb_type, "COVERLAY", fallback, True, meta, names, uids
            )
        ]
    cov = [r for r in matched if _is_coverlay_film(r, meta)]
    msk = [r for r in matched if not _is_coverlay_film(r, meta)]
    if not (cov and msk):
        return None
    return [
        _build_surface_layer(
            msk, side, odb_type, "", fallback, False, meta, names, uids
        ),
        _build_surface_layer(
            cov,
            side,
            odb_type,
            "COVERLAY",
            f"{side}_coverlay",
            True,
            meta,
            names,
            uids,
        ),
    ]


def _plan_outer_surfaces(
    rows: tuple[FabLayer, ...],
    role: str,
    side: OdbLayerSide,
    odb_type: str,
    fallback: str,
    meta: _StackFlexMeta,
    names: NameAllocator,
    uids: OdbUidAlloc,
) -> list[PlannedLayer]:
    matched = _outer_matched(rows, role, side)
    if not matched:
        return []
    if role == "solder_mask" and side in meta.coverlay_sides:
        split = _split_solder_mask_and_coverlay(
            matched, side, odb_type, fallback, meta, names, uids
        )
        if split is not None:
            return split
    return [
        _build_surface_layer(
            matched, side, odb_type, "", fallback, False, meta, names, uids
        )
    ]


def _copper_attrs(
    row: FabStackRow | None, units: OdbUnits, copper_oz_basis_tenth_nm: int
) -> tuple[tuple[str, str], ...]:
    if row is None:
        return ()
    weight_oz = None if isinstance(row.copper_weight, UnsetType) else row.copper_weight
    if row.thickness <= 0 and weight_oz is None:
        return ()
    return (
        (
            ".copper_weight",
            format_copper_weight(
                row.thickness,
                units,
                weight_oz=weight_oz,
                copper_oz_basis_tenth_nm=copper_oz_basis_tenth_nm,
            ),
        ),
    )


def _dielectric_attrs(row: FabStackRow, units: OdbUnits) -> tuple[tuple[str, str], ...]:
    if row.thickness <= 0:
        return ()
    return ((".layer_dielectric", format_coord(row.thickness, units)),)


def _copper_layer_name(fab_layer: FabLayer, stack_row: FabStackRow | None) -> str:
    if stack_row is not None and stack_row.name:
        return stack_row.name
    return fab_layer.name or fab_layer.key


def _copper_add_type(is_plane: bool, is_flex: bool) -> str:
    if not is_flex:
        return ""
    return "PG_FLEX" if is_plane else "SIGNAL_FLEX"


def _plan_copper_layer(
    fab_layer: FabLayer,
    stack_row: FabStackRow | None,
    plane_copper: dict[str, str],
    meta: _StackFlexMeta,
    units: OdbUnits,
    names: NameAllocator,
    uids: OdbUidAlloc,
    copper_odb_name: dict[str, str],
) -> PlannedLayer:
    is_plane = fab_layer.polarity == "negative"
    emit_negative = is_plane and meta.negative_planes
    is_flex = (fab_layer.flex is True) or (
        stack_row is not None and stack_row.id in meta.flex_row_ids
    )
    if emit_negative:
        src_key = fab_layer.key
    elif is_plane:
        src_key = plane_copper.get(fab_layer.key, fab_layer.key)
    else:
        src_key = fab_layer.key
    odb_name = names.allocate(
        _copper_layer_name(fab_layer, stack_row), fallback=fab_layer.key.lower()
    )
    copper_odb_name[fab_layer.key] = odb_name
    return PlannedLayer(
        odb_name=odb_name,
        uid=uids.next_uid(),
        context="BOARD",
        layer_type="POWER_GROUND" if is_plane else "SIGNAL",
        add_type=_copper_add_type(is_plane, is_flex),
        polarity="NEGATIVE" if emit_negative else "POSITIVE",
        form=_layer_form(fab_layer, is_flex=is_flex),
        source_keys=(src_key,) if src_key else (),
        attrs=_copper_attrs(stack_row, units, meta.copper_oz_basis_tenth_nm),
        stack_row_ids=(stack_row.id,) if stack_row is not None else (),
        base_key=fab_layer.key,
    )


def _plan_dielectric_layer(
    stack_row: FabStackRow,
    fab_layer: FabLayer | None,
    meta: _StackFlexMeta,
    units: OdbUnits,
    names: NameAllocator,
    uids: OdbUidAlloc,
) -> PlannedLayer:
    fallback = (
        stack_row.layer_key.lower()
        if isinstance(stack_row.layer_key, str)
        else "dielectric"
    )
    is_flex = (fab_layer is not None and fab_layer.flex is True) or (
        stack_row.id in meta.flex_row_ids
    )
    odb_name = names.allocate(stack_row.name or fallback, fallback=fallback)
    return PlannedLayer(
        odb_name=odb_name,
        uid=uids.next_uid(),
        context="BOARD",
        layer_type="DIELECTRIC",
        add_type="",
        polarity="POSITIVE",
        form=_layer_form(fab_layer, is_flex=is_flex),
        source_keys=(),
        attrs=_dielectric_attrs(stack_row, units),
        stack_row_ids=(stack_row.id,),
    )


def _plan_stack_row(
    srow: FabStackRow,
    by_key: dict[str, FabLayer],
    plane_copper: dict[str, str],
    meta: _StackFlexMeta,
    units: OdbUnits,
    names: NameAllocator,
    uids: OdbUidAlloc,
    copper_odb_name: dict[str, str],
    seen_copper: set[str],
) -> PlannedLayer | None:
    lkey = srow.layer_key if isinstance(srow.layer_key, str) else None
    if srow.kind == "copper" and lkey is not None and lkey in by_key:
        seen_copper.add(lkey)
        return _plan_copper_layer(
            by_key[lkey], srow, plane_copper, meta, units, names, uids, copper_odb_name
        )
    if srow.kind == "dielectric":
        fab_l = by_key.get(lkey) if lkey is not None else None
        return _plan_dielectric_layer(srow, fab_l, meta, units, names, uids)
    return None


def _plan_core_from_stackup(
    rows: tuple[FabLayer, ...],
    stack_rows: tuple[FabStackRow, ...],
    plane_copper: dict[str, str],
    meta: _StackFlexMeta,
    units: OdbUnits,
    names: NameAllocator,
    uids: OdbUidAlloc,
    copper_odb_name: dict[str, str],
) -> list[PlannedLayer]:
    by_key = {r.key: r for r in rows}
    planned: list[PlannedLayer] = []
    seen_copper: set[str] = set()
    for srow in stack_rows:
        layer = _plan_stack_row(
            srow,
            by_key,
            plane_copper,
            meta,
            units,
            names,
            uids,
            copper_odb_name,
            seen_copper,
        )
        if layer is not None:
            planned.append(layer)
    for fab_l in rows:
        if fab_l.role == "conductor" and fab_l.key not in seen_copper:
            planned.append(
                _plan_copper_layer(
                    fab_l, None, plane_copper, meta, units, names, uids, copper_odb_name
                )
            )
    return planned


def _plan_core_fallback(
    rows: tuple[FabLayer, ...],
    plane_copper: dict[str, str],
    meta: _StackFlexMeta,
    units: OdbUnits,
    names: NameAllocator,
    uids: OdbUidAlloc,
    copper_odb_name: dict[str, str],
) -> list[PlannedLayer]:
    planned: list[PlannedLayer] = []
    for fab_l in rows:
        if fab_l.role == "conductor":
            planned.append(
                _plan_copper_layer(
                    fab_l, None, plane_copper, meta, units, names, uids, copper_odb_name
                )
            )
        elif fab_l.role == "dielectric":
            odb_name = names.allocate(
                fab_l.name or fab_l.key, fallback=fab_l.key.lower()
            )
            planned.append(
                PlannedLayer(
                    odb_name=odb_name,
                    uid=uids.next_uid(),
                    context="BOARD",
                    layer_type="DIELECTRIC",
                    add_type="",
                    polarity="POSITIVE",
                    form=_layer_form(fab_l),
                    source_keys=(),
                    attrs=(),
                )
            )
    return planned


def _has_layer_content(view: FabView, key: str) -> bool:
    items = view.layer(key)
    for group in (items.lands, items.areas, items.strokes):
        if not isinstance(group, UnsetType) and len(group) > 0:
            return True
    return False


def _plan_document_layers(
    view: FabView,
    rows: tuple[FabLayer, ...],
    selected: frozenset[str] | None,
    names: NameAllocator,
    uids: OdbUidAlloc,
) -> list[PlannedLayer]:
    allowed_roles = _DEFAULT_DOC_ROLES if selected is None else _ALL_DOC_ROLES
    planned: list[PlannedLayer] = []
    for fab_l in rows:
        if fab_l.role not in allowed_roles:
            continue
        if selected is not None and fab_l.key not in selected:
            continue
        if not _has_layer_content(view, fab_l.key):
            continue
        odb_name = names.allocate(fab_l.name or fab_l.key, fallback=fab_l.key.lower())
        planned.append(
            PlannedLayer(
                odb_name=odb_name,
                uid=uids.next_uid(),
                context="MISC",
                layer_type="DOCUMENT",
                add_type="",
                polarity="POSITIVE",
                form="",
                source_keys=(fab_l.key,),
                attrs=(),
            )
        )
    return planned


_TOP_SURFACES: tuple[tuple[str, OdbLayerSide, str, str], ...] = (
    ("silkscreen", "top", "SILK_SCREEN", "top_overlay"),
    ("paste", "top", "SOLDER_PASTE", "top_paste"),
    ("solder_mask", "top", "SOLDER_MASK", "top_solder"),
)
_BOTTOM_SURFACES: tuple[tuple[str, OdbLayerSide, str, str], ...] = (
    ("solder_mask", "bottom", "SOLDER_MASK", "bottom_solder"),
    ("paste", "bottom", "SOLDER_PASTE", "bottom_paste"),
    ("silkscreen", "bottom", "SILK_SCREEN", "bottom_overlay"),
)


def _plan_surface_group(
    rows: tuple[FabLayer, ...],
    specs: tuple[tuple[str, OdbLayerSide, str, str], ...],
    meta: _StackFlexMeta,
    names: NameAllocator,
    uids: OdbUidAlloc,
) -> list[PlannedLayer]:
    out: list[PlannedLayer] = []
    for role, side, odb_type, fallback in specs:
        out.extend(
            _plan_outer_surfaces(
                rows, role, side, odb_type, fallback, meta, names, uids
            )
        )
    return out


def plan_matrix(
    view: FabView,
    units: OdbUnits,
    document_layers: frozenset[str] | None,
    names: NameAllocator,
    uids: OdbUidAlloc,
    *,
    negative_planes: bool = False,
    copper_oz_basis_tenth_nm: int = ALTIUM_COPPER_OZ_BASIS_TENTH_NM,
) -> MatrixPlan:
    """Plan buildup and document layers in physical ODB++ stackup order."""

    rows = view.layers()
    plane_copper = {
        r.base: r.key
        for r in rows
        if r.role == "plane_copper" and isinstance(r.base, str)
    }
    stackup = view.stackup()
    meta = _collect_stack_meta(
        stackup,
        _layer_sides_by_key(rows),
        negative_planes=negative_planes,
        copper_oz_basis_tenth_nm=copper_oz_basis_tenth_nm,
    )
    buildup = _plan_surface_group(rows, _TOP_SURFACES, meta, names, uids)

    copper_odb_name: dict[str, str] = {}
    thickness_nm = stackup.thickness if stackup is not None else 0
    if stackup is not None and stackup.rows:
        buildup.extend(
            _plan_core_from_stackup(
                rows,
                stackup.rows,
                plane_copper,
                meta,
                units,
                names,
                uids,
                copper_odb_name,
            )
        )
    else:
        buildup.extend(
            _plan_core_fallback(
                rows, plane_copper, meta, units, names, uids, copper_odb_name
            )
        )

    buildup.extend(_plan_surface_group(rows, _BOTTOM_SURFACES, meta, names, uids))
    documents = _plan_document_layers(view, rows, document_layers, names, uids)
    return MatrixPlan(
        buildup=tuple(buildup),
        documents=tuple(documents),
        copper_odb_name=copper_odb_name,
        board_thickness_nm=thickness_nm,
    )


__all__ = [
    "MatrixPlan",
    "OdbLayerSide",
    "PlannedLayer",
    "collect_document_layer_keys",
    "plan_matrix",
    "validate_document_layers",
]
