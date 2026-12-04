"""Virtual pad designator label layers (``PAD_LABELS_TOP``, ``PAD_LABELS_BOTTOM``).

Renders fitted pad designator labels (e.g. ``1``, ``A1``, ``VCC``, ``K``) inside
each copper pad on the requested side using either built-in vector stroke fonts
or TrueType glyph outlines (with optional pure geometric knockout via boolean
difference on the pad polygon, preserving counter islands).

Works uniformly on:
- ``.PcbDoc`` ``FabView`` instances (iterating fitted components on ``side``,
  honoring ``visibility`` / DNP / ``PAD_LABELS`` parameter overrides, plus any
  board-free pads on ``side``), and
- ``.PcbLib`` ``footprint_view(footprint)`` instances (where ``placements()`` is
  empty and pads appear directly as ``PlacedLand`` entries on ``TOP`` /
  ``BOTTOM``).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import TYPE_CHECKING, Literal

from msgspec import UNSET

from altium_monkey.fab._view_items import layer_items
from altium_monkey.fab.geometry.placed import (
    PlacedItem,
    PlacedLand,
    PlacedLayer,
)

from ._params import VirtualDiagnosticCollector
from ._pin1 import (
    _hole_shapes_by_owner,
    _pin_pad_shape,
    emit_pad_label,
)
from ._types import (
    VIRTUAL_LAYER_SPECS,
    PadLabelLayerOptions,
    VirtualFontMode,
    VirtualItemStyle,
    VirtualLayerOptions,
    VirtualLayerResult,
    VirtualStrokeFont,
)
from ._visibility import (
    is_component_fitted_for_assembly,
    lookup_designator_override,
    resolve_component_visibility,
)

if TYPE_CHECKING:
    from altium_monkey.fab.view.queries import FabView

_MECHANICAL_PAD_RE = re.compile(
    r"^(?:MH|MP|MTG|MOUNT|SH|SHLD|SHIELD|ALIGN|LOC|PEG|TAB|CASE|CHAS|CHASSIS)\d*$",
    re.IGNORECASE,
)
_THROUGH_HOLE_LAND_ROLES = frozenset({"plated_pad", "non_plated_pad"})
_PAD_LABEL_COLOR = "#C2410C"
_DEFAULT_PAD_LABEL_OPTIONS = PadLabelLayerOptions()


def _effective_text_settings(
    options: VirtualLayerOptions,
) -> tuple[VirtualFontMode, VirtualStrokeFont, str, bool]:
    cfg = options.pad_labels
    font_mode: VirtualFontMode = (
        cfg.font_mode
        if cfg.font_mode != _DEFAULT_PAD_LABEL_OPTIONS.font_mode
        else options.font_mode
    )
    stroke_font: VirtualStrokeFont = (
        cfg.stroke_font
        if cfg.stroke_font != _DEFAULT_PAD_LABEL_OPTIONS.stroke_font
        else options.stroke_font
    )
    font_family: str = (
        cfg.font_family
        if cfg.font_family != _DEFAULT_PAD_LABEL_OPTIONS.font_family
        else options.font_family
    )
    font_bold: bool = (
        cfg.font_bold
        if cfg.font_bold != _DEFAULT_PAD_LABEL_OPTIONS.font_bold
        else options.font_bold
    )
    return font_mode, stroke_font, font_family, font_bold


def _is_through_hole_pad(
    land: PlacedLand | None,
    owner_id: str | None,
    hole_shapes: Mapping[str, object],
) -> bool:
    if owner_id is not None and owner_id in hole_shapes:
        return True
    if land is not None and land.role in _THROUGH_HOLE_LAND_ROLES:
        return True
    return False


def _resolve_pad_label_text(raw: str, cfg: PadLabelLayerOptions) -> str | None:
    label = raw.strip()
    if not label:
        if cfg.skip_empty_designators:
            return None
        label = "?"
    if cfg.skip_mechanical_pads and _MECHANICAL_PAD_RE.match(label):
        return None
    return label


def _collect_copper_lands(
    view: FabView,
    side: Literal["top", "bottom"],
    comp_ids: dict[str, str],
) -> tuple[
    dict[str, PlacedLand],
    dict[tuple[str, str], PlacedLand],
    list[PlacedLand],
]:
    copper_key = "TOP" if side == "top" else "BOTTOM"
    lands_by_owner: dict[str, PlacedLand] = {}
    lands_by_comp_pin: dict[tuple[str, str], PlacedLand] = {}
    all_pad_lands: list[PlacedLand] = []
    for item in layer_items(view, copper_key, comp_ids).items:
        if not isinstance(item, PlacedLand):
            continue
        if item.kind == "pad_land":
            all_pad_lands.append(item)
        if item.id:
            lands_by_owner.setdefault(item.id, item)
        if item.component and item.pin is not None:
            lands_by_comp_pin.setdefault(
                (item.component, item.pin.strip().casefold()), item
            )
    return lands_by_owner, lands_by_comp_pin, all_pad_lands


def _collect_component_pad_labels(
    view: FabView,
    side: Literal["top", "bottom"],
    options: VirtualLayerOptions,
    *,
    spec_name: str,
    spec_key: str,
    text_settings: tuple[VirtualFontMode, VirtualStrokeFont, str, bool],
    lands_by_owner: dict[str, PlacedLand],
    lands_by_comp_pin: dict[tuple[str, str], PlacedLand],
    hole_shapes: dict[str, object],
    items: list[PlacedItem],
    styles: dict[str, VirtualItemStyle],
    owners: dict[str, str],
    labeled_owners: set[str],
    collector: VirtualDiagnosticCollector,
) -> None:
    cfg = options.pad_labels
    visibility = cfg.visibility if cfg.visibility is not None else options.visibility
    font_mode, stroke_font, font_family, font_bold = text_settings

    for comp in view.placements():
        if comp.side != side or not is_component_fitted_for_assembly(
            comp, view, visibility
        ):
            continue
        ov = lookup_designator_override(cfg.overrides, comp)
        if not resolve_component_visibility(
            comp,
            "pad_labels",
            visibility,
            override=ov,
            visibility_mode=cfg.visibility_mode,
            view=view,
            parameter_source=options.parameter_source,
            collector=collector,
        ):
            continue
        pins = comp.pins
        if isinstance(pins, type(UNSET)) or not pins:
            continue
        seen_comp_pads: set[str] = set()
        for pin_idx, pin in enumerate(pins):
            owner_id = pin.owner if isinstance(pin.owner, str) else None
            dedupe_key = owner_id or f"{comp.id}:{pin.name.strip()}:{pin_idx}"
            if dedupe_key in seen_comp_pads:
                continue
            seen_comp_pads.add(dedupe_key)
            if owner_id is not None:
                if owner_id in labeled_owners:
                    continue
                labeled_owners.add(owner_id)

            land, hole, pad_shape = _pin_pad_shape(
                comp,
                pin,
                lands_by_owner,
                lands_by_comp_pin,
                hole_shapes,  # type: ignore[arg-type]
            )
            if pad_shape is None:
                continue
            if not cfg.include_through_hole and (
                hole is not None or _is_through_hole_pad(land, owner_id, hole_shapes)
            ):
                continue

            label = _resolve_pad_label_text(pin.name, cfg)
            if label is None:
                continue

            emitted, emitted_styles = emit_pad_label(
                pad_shape,
                label,
                side,
                font_mode=font_mode,
                stroke_font=stroke_font,
                font_family=font_family,
                font_bold=font_bold,
                stroke_width_ratio=cfg.stroke_width_ratio,
                knockout=cfg.knockout,
                fill_ratio=cfg.fill_ratio,
                min_height_nm=cfg.min_height_nm,
                max_height_nm=cfg.max_height_nm,
                orientation=cfg.orientation,
                allow_rotate_90=(cfg.orientation != "upright"),
                layer_name=spec_name,
                layer_key=spec_key,
                kind="pad_label",
                id_prefix=f"padlbl.{comp.id}.{label}.{pin_idx}",
                color=_PAD_LABEL_COLOR,
                opacity=1.0,
            )
            for item in emitted:
                items.append(item)
                owners[item.id] = comp.id
            styles.update(emitted_styles)


def _collect_free_pad_labels(
    all_pad_lands: list[PlacedLand],
    side: Literal["top", "bottom"],
    cfg: PadLabelLayerOptions,
    *,
    spec_name: str,
    spec_key: str,
    text_settings: tuple[VirtualFontMode, VirtualStrokeFont, str, bool],
    hole_shapes: Mapping[str, object],
    items: list[PlacedItem],
    styles: dict[str, VirtualItemStyle],
    labeled_owners: set[str],
) -> None:
    font_mode, stroke_font, font_family, font_bold = text_settings
    for land_idx, land in enumerate(all_pad_lands):
        if land.component is not None:
            continue
        owner_id = land.id or None
        if owner_id is not None:
            if owner_id in labeled_owners:
                continue
            labeled_owners.add(owner_id)
        if not cfg.include_through_hole and _is_through_hole_pad(
            land, owner_id, hole_shapes
        ):
            continue
        label = _resolve_pad_label_text(land.pin or "", cfg)
        if label is None:
            continue
        emitted, emitted_styles = emit_pad_label(
            land.shape,
            label,
            side,
            font_mode=font_mode,
            stroke_font=stroke_font,
            font_family=font_family,
            font_bold=font_bold,
            stroke_width_ratio=cfg.stroke_width_ratio,
            knockout=cfg.knockout,
            fill_ratio=cfg.fill_ratio,
            min_height_nm=cfg.min_height_nm,
            max_height_nm=cfg.max_height_nm,
            orientation=cfg.orientation,
            allow_rotate_90=(cfg.orientation != "upright"),
            layer_name=spec_name,
            layer_key=spec_key,
            kind="pad_label",
            id_prefix=f"padlbl.free.{land_idx}.{label}",
            color=_PAD_LABEL_COLOR,
            opacity=1.0,
        )
        items.extend(emitted)
        styles.update(emitted_styles)


def build_pad_labels_layer(
    view: FabView,
    side: Literal["top", "bottom"],
    options: VirtualLayerOptions,
) -> VirtualLayerResult:
    """Build ``PAD_LABELS_TOP`` or ``PAD_LABELS_BOTTOM``."""
    key = "PAD_LABELS_TOP" if side == "top" else "PAD_LABELS_BOTTOM"
    spec = VIRTUAL_LAYER_SPECS[key]
    layer = PlacedLayer(spec.name, spec.role, spec.side)

    cfg = options.pad_labels
    text_settings = _effective_text_settings(options)
    comp_ids = {c.id: c.id for c in view.placements()}
    lands_by_owner, lands_by_comp_pin, all_pad_lands = _collect_copper_lands(
        view, side, comp_ids
    )
    hole_shapes = _hole_shapes_by_owner(view)

    items: list[PlacedItem] = []
    styles: dict[str, VirtualItemStyle] = {}
    owners: dict[str, str] = {}
    labeled_owners: set[str] = set()
    collector = VirtualDiagnosticCollector()

    # 1. Component-owned pads on a board (or transient footprint component)
    _collect_component_pad_labels(
        view,
        side,
        options,
        spec_name=spec.name,
        spec_key=spec.key,
        text_settings=text_settings,
        lands_by_owner=lands_by_owner,
        lands_by_comp_pin=lands_by_comp_pin,
        hole_shapes=hole_shapes,  # type: ignore[arg-type]
        items=items,
        styles=styles,
        owners=owners,
        labeled_owners=labeled_owners,
        collector=collector,
    )

    # 2. Board-free pads AND direct `.PcbLib` `footprint_view(footprint)` pads
    _collect_free_pad_labels(
        all_pad_lands,
        side,
        cfg,
        spec_name=spec.name,
        spec_key=spec.key,
        text_settings=text_settings,
        hole_shapes=hole_shapes,
        items=items,
        styles=styles,
        labeled_owners=labeled_owners,
    )

    return VirtualLayerResult(
        key=spec.key,
        layer=layer,
        placed=tuple(items),
        styles=styles,
        color_mode=cfg.color_mode,
        owners=owners,
        diagnostics=collector.to_tuple(),
    )
