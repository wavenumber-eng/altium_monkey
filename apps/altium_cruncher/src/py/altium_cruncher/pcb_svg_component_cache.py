"""Positive component artwork reuse before tessellation or mesh placement.

The side key covers exact authored recipes and diagnostic identities. Successful
placements share symbols, but retain per-body warning events and instance data.
Omitted/failed bodies are never represented as reusable negative results.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from .pcb_illustration_body_inputs import IllustrationBodyInput
import logging

from .altium_cruncher_pcb_illustration import (
    CachedComponentPlacement,
    ComponentPlacement,
    IllustrationComponent,
    IllustrationSymbol,
    IllustrationJob,
    BodyMetadata,
    WarningEvents,
    CachedBodies,
    PlacedIllustrations,
    Side,
    RenderKeys,
    ModelGeometryError,
    _body_opacity,
    _component_rotation_degrees,
    _decode_cached_symbol,
    _digest,
    _extrusion_request,
    _analytic_body,
    _step_matrix,
)
from .pcb_illustration_model_geometry import _finite_vector

log = logging.getLogger(__name__)


def _hash_key(value: object) -> str:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(c not in "0123456789abcdef" for c in value)
    ):
        raise ValueError("invalid cached appearance key")
    return value


type ArtworkEntry = tuple[
    CachedComponentPlacement, RenderKeys, dict[int, WarningEvents]
]
type Artwork = tuple[dict[str, IllustrationSymbol], list[ArtworkEntry]]


def _decode_placement(value: dict) -> CachedComponentPlacement:
    part = CachedComponentPlacement(
        value["designator"],
        cast(tuple[float, float], _finite_vector(value["anchor_mm"], 2)),
        tuple(value["bodies"]),
        value["component_index"],
        cast(
            tuple[float, float, float, float, float, float],
            _finite_vector(value["bounds"], 6),
        ),
        value.get("authored_side", "top"),
        _finite_vector((value.get("board_z_offset_mm", 0.0),), 1)[0],
        value.get("illustration_label"),
    )
    if (
        not isinstance(part.designator, str)
        or not part.bodies
        or (
            part.component_index is not None
            and (type(part.component_index) is not int or part.component_index < 0)
        )
        or (
            part.illustration_label is not None
            and not isinstance(part.illustration_label, str)
        )
        or any(part.bounds[i] > part.bounds[i + 3] for i in range(3))
        or part.authored_side not in {"top", "bottom"}
    ):
        raise ValueError("invalid cached component placement")
    return part


def _validate_body(body: BodyMetadata, seen: set[int]) -> int:
    index = body["index"]
    if type(index) is not int or index < 0 or index in seen:
        raise ValueError("invalid cached body identity")
    if body["kind"] not in {"step", "extruded", "cylinder", "sphere"}:
        raise ValueError("invalid cached body kind")
    lower, upper, opacity = _finite_vector(
        (body["lower_z_mm"], body["upper_z_mm"], body["opacity"]), 3
    )
    if lower > upper or not 0 < opacity <= 1:
        raise ValueError("invalid cached body extents or opacity")
    if body["color"] is not None:
        if any(not 0 <= channel <= 1 for channel in _finite_vector(body["color"], 3)):
            raise ValueError("invalid cached body color")
    if body["color"] is not None:
        body["color"] = cast(
            tuple[float, float, float], _finite_vector(body["color"], 3)
        )
    seen.add(index)
    return index


def _decode_warning_events(value: list) -> WarningEvents:
    events: WarningEvents = []
    for event in value:
        if (
            not isinstance(event, (list, tuple))
            or len(event) not in {2, 3}
            or type(event[0]) is not bool
            or not isinstance(event[1], str)
            or (len(event) == 3 and not isinstance(event[2], dict))
        ):
            raise ValueError("invalid cached warning events")
        metadata = dict(event[2]) if len(event) == 3 else {}
        events.append((event[0], event[1], cast(Any, metadata)))
    return events


def _decode_artwork(payload: object) -> Artwork:
    data = cast(dict, payload)
    symbols = {
        _hash_key(key): _decode_cached_symbol(value, allow_warnings=True)
        for key, value in data["symbols"].items()
    }
    entries = []
    seen: set[int] = set()
    for entry in data["entries"]:
        part = _decode_placement(entry["placement"])
        keys = tuple(_hash_key(k) for k in entry["keys"])
        if len(keys) != 2 or keys[0] not in symbols:
            raise ValueError("missing cached component symbol")
        events = {}
        for body in part.bodies:
            index = _validate_body(body, seen)
            events[index] = _decode_warning_events(entry["body_warnings"][str(index)])
        entries.append((part, keys, events))
    return symbols, entries


class ComponentArtworkCache:
    def __init__(
        self,
        job: IllustrationJob,
        bodies: Sequence[IllustrationBodyInput],
        side: Side,
        illustrate: bool,
        excluded: frozenset[str],
    ) -> None:
        """Key one side's artwork by the recipes of a board's ``bodies``,
        given in record order (``view_body_inputs``)."""
        self.job, self.illustrate = job, illustrate
        self.side: Side = side
        self.recipes = {}
        unusable = set()
        signature = []
        for body in bodies:
            index = body.index
            owner = body.owner if body.owner is not None else -index - 1
            if body.designator is not None and body.designator in excluded:
                continue
            try:
                recipe = self._body_recipe(body, owner)
                if recipe is None:
                    continue
                signature.append(_digest(recipe))
                self.recipes.setdefault((owner, recipe["authored_side"]), []).append(
                    recipe
                )
            except (ModelGeometryError, ValueError, TypeError, AttributeError):
                # The original collector still validates/reports this body.
                # Never reuse a component with an unrepresented authored body.
                unusable.add(owner)
                signature.append(dict(uncacheable_body=index, owner=owner))
        for owner in unusable:
            self.recipes.pop((owner, "top"), None)
            self.recipes.pop((owner, "bottom"), None)
        self.key = _digest(
            dict(
                recipes=signature,
                side=side,
                illustrate=illustrate,
                line_width_mm=job.line_width_mm,
                line_mode=job.line_mode.value,
                arc_tolerance_mm=job.arc_tolerance_mm,
                clipping=job._component_artwork_clipping_identity(),
                placement_contract="board-surface-region-thickness-v2-sole-rigid",
                rendering_contract="scoped-aperture-composite-v5-c0-curves",
            )
        )
        self.hit_owners = set()

    def _body_recipe(self, body: IllustrationBodyInput, owner: int) -> dict | None:
        index = body.index
        side = self.side
        is_bottom = body.bottom
        if self.job.region_index is None and is_bottom != (side == "bottom"):
            return None
        authored_side: Side = "bottom" if is_bottom else "top"
        opacity = _body_opacity(body)
        if opacity == 0:
            return None
        anchor = body.anchor_mils
        if anchor is None:
            raise ModelGeometryError("missing anchor")
        designator = (
            str(body.designator)
            if body.designator is not None
            else f"free-body-{index}"
        )
        color = body.colour
        anchor_mm = (anchor[0] * 0.0254, anchor[1] * 0.0254)
        source, color = self._body_recipe_source(
            body,
            anchor,
            anchor_mm,
            is_bottom,
            color,
            opacity,
        )
        return dict(
            index=index,
            owner=owner,
            designator=designator,
            anchor_mm=anchor_mm,
            kind=body.kind,
            source=source,
            color=color,
            opacity=opacity,
            authored_side=authored_side,
        )

    @staticmethod
    def _body_recipe_source(
        body: IllustrationBodyInput,
        anchor: tuple[float, float],
        anchor_mm: tuple[float, float],
        is_bottom: bool,
        color: tuple[float, float, float],
        opacity: float,
    ) -> tuple[object, tuple[float, float, float] | None]:
        if body.kind == 0:
            return _extrusion_request(body, anchor_mm, is_bottom=is_bottom), color
        if body.kind in {2, 3}:
            _, _, _, source = _analytic_body(
                body,
                anchor,
                anchor_mm,
                _component_rotation_degrees(body.component_rotation),
                is_bottom,
                color,
                opacity,
            )
            return source, color
        if body.kind != 1:
            raise ModelGeometryError("unsupported body")
        model = body.model
        if model is None:
            raise ModelGeometryError("unavailable STEP")
        return (
            dict(
                model=model.sha256,
                name=model.name,
                matrix=_step_matrix(body, anchor, is_bottom=is_bottom),
            ),
            color if body.override else None,
        )

    @staticmethod
    def _owner(part: ComponentPlacement) -> tuple[int, Side]:
        owner = (
            part.component_index
            if part.component_index is not None
            else -part.bodies[0]["index"] - 1
        )
        return owner, part.authored_side

    @staticmethod
    def _matches_recipe(
        part: CachedComponentPlacement, recipes: list[dict] | None
    ) -> bool:
        return bool(
            recipes
            and [b["index"] for b in part.bodies] == [r["index"] for r in recipes]
            and part.designator == recipes[0]["designator"]
            and part.anchor_mm == recipes[0]["anchor_mm"]
        )

    def load(self) -> CachedBodies:
        cache = self.job.cache
        if cache is None:
            return {}
        artifact = cache.load("component-artwork", self.key, _decode_artwork)
        cached_bodies = {}
        if artifact is None:
            return cached_bodies
        symbols, entries = artifact
        unsafe = set()
        for part, keys, events in entries:
            owner = self._owner(part)
            recipes = self.recipes.get(owner)
            if not self._matches_recipe(part, recipes):
                if symbols[keys[0]].warnings:
                    unsafe.add(keys[0])
                continue
            if keys[0] in unsafe:
                continue
            self.hit_owners.add(owner)
            self.job._early_components[id(part)] = (
                part,
                keys,
                symbols[keys[0]],
                self.side,
                self.job.line_width_mm,
                self.job.line_mode,
                self.job.arc_tolerance_mm,
                self.illustrate,
            )
            for ordinal, body in enumerate(part.bodies):
                index = body["index"]
                cached_bodies[index] = (part if ordinal == 0 else None, events[index])
        log.info(
            "Reusing illustrations for %d %s components",
            len(self.hit_owners),
            self.side,
        )
        return cached_bodies

    @staticmethod
    def _complete_bodies(part: ComponentPlacement, recipes: list[dict] | None) -> bool:
        return bool(
            recipes
            and [b["index"] for b in part.bodies] == [r["index"] for r in recipes]
        )

    def store(self, placed: PlacedIllustrations) -> None:
        entries, symbols = [], {}
        seen, unsafe = set(), set()
        changed = False
        for part, symbol in placed:
            keys = self.job._render_keys(part, self.side, self.illustrate)
            owner = self._owner(part)
            complete = self._complete_bodies(part, self.recipes.get(owner))
            self._mark_unsafe(keys[0], complete, symbol, seen, unsafe)
            seen.add(keys[0])
            if not complete or keys[0] in unsafe:
                continue
            changed |= owner not in self.hit_owners
            if keys[0] not in symbols:
                symbols[keys[0]] = asdict(symbol)
            entries.append(self._encode_entry(part, keys))
        if entries and changed:
            cache = self.job.cache
            if cache is None:
                return
            cache.store(
                "component-artwork", self.key, dict(entries=entries, symbols=symbols)
            )

    @staticmethod
    def _mark_unsafe(
        key: str,
        complete: bool,
        symbol: IllustrationSymbol,
        seen: set[str],
        unsafe: set[str],
    ) -> None:
        # All eligible bodies must have succeeded. Partial tessellation warnings
        # are safe; an entirely omitted body must retry on the next run.
        if key not in seen and not complete and symbol.warnings:
            # Do not persist borrowed diagnostics when their original producer
            # is incomplete and must retry.
            unsafe.add(key)

    def _encode_entry(self, part: ComponentPlacement, keys: RenderKeys) -> dict:
        placement = dict(
            designator=part.designator,
            anchor_mm=part.anchor_mm,
            bodies=part.bodies,
            component_index=part.component_index,
            bounds=part.bounds,
            authored_side=part.authored_side,
            board_z_offset_mm=part.board_z_offset_mm,
            illustration_label=(
                part.direct.label
                if isinstance(part, IllustrationComponent) and part.direct is not None
                else part.illustration_label
                if isinstance(part, CachedComponentPlacement)
                else None
            ),
        )
        return dict(
            placement=placement,
            keys=keys,
            body_warnings={
                str(body["index"]): self.job._body_warning_events[body["index"]]
                for body in part.bodies
            },
        )
