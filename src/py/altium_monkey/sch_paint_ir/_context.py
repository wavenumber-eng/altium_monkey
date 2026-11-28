"""Frozen source-planning context for individual schematic objects."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import replace
from types import MappingProxyType
from typing import TYPE_CHECKING, cast

from altium_monkey.altium_text_semantics import altium_name_key

from ._errors import SchPaintRenderError
from ._model import SchPaintIR, _extract_with_automatic_junctions
from ._view import SchPaintView

if TYPE_CHECKING:
    from altium_monkey.altium_record_sch__component import AltiumSchComponent
    from altium_monkey.altium_record_types import SchPrimitive
    from altium_monkey.altium_schdoc import AltiumSchDoc
    from altium_monkey.altium_schlib import AltiumSchLib


class SchPaintContext:
    """Immutable snapshot of source facts required for Paint IR planning."""

    __slots__ = (
        "_document",
        "_occurrences",
        "_parameters",
        "_identity_witnesses",
        "_view",
        "_automatic_junction_occurrences",
    )

    _identity_witnesses: Mapping[int, object]

    def __init__(
        self,
        *,
        parameters: Mapping[str, str] | None = None,
        view: SchPaintView | None = None,
    ) -> None:
        if view is not None and not isinstance(view, SchPaintView):
            raise TypeError("view must be a SchPaintView or None")
        self._view = view or SchPaintView.editor()
        self._automatic_junction_occurrences: Mapping[str, tuple[str, ...]] = (
            MappingProxyType({})
        )
        self._parameters = _copy_parameters(parameters)
        self._document: SchPaintIR | None = None
        self._occurrences: Mapping[int, str] = MappingProxyType({})

    @classmethod
    def _from_direct_scene(
        cls,
        *,
        scene: SchPaintIR,
        occurrence_by_source_id: Mapping[int, str],
        source_objects: Sequence[object],
        parameters: Mapping[str, str] | None = None,
        view: SchPaintView | None = None,
        automatic_junction_occurrences: Mapping[str, tuple[str, ...]] | None = None,
    ) -> SchPaintContext:
        """Retain a completed producer-owned scene and its original identities."""
        result = cls(parameters=parameters, view=view)
        _install_snapshot(
            result,
            scene=scene,
            occurrence_by_source_id=occurrence_by_source_id,
            source_objects=source_objects,
            automatic_junction_occurrences=automatic_junction_occurrences,
        )
        return result

    @classmethod
    def for_document(
        cls,
        document: AltiumSchDoc,
        *,
        project_parameters: Mapping[str, str] | None = None,
        designator_text_overrides: Mapping[str, str] | None = None,
        view: SchPaintView | None = None,
    ) -> SchPaintContext:
        """Snapshot a complete SchDoc and its object extraction identities."""
        from altium_monkey.altium_schdoc import AltiumSchDoc

        if not isinstance(document, AltiumSchDoc):
            raise TypeError("document must be an AltiumSchDoc")
        if view is not None and not isinstance(view, SchPaintView):
            raise TypeError("view must be a SchPaintView or None")
        view = view or SchPaintView.editor()
        project = dict(_copy_parameters(project_parameters))
        overrides = dict(_copy_parameters(designator_text_overrides))
        from ._producer_connectors import _standalone_port_settings
        from ._producer_harness import _standalone_harness_crossovers_display
        from ._producer_schdoc import produce_document

        parameters, owners, junctions, colors = document._ordinary_paint_requests(
            project
        )
        direct = produce_document(
            document,
            view=view or SchPaintView.editor(),
            project_parameters=project,
            parameter_request=parameters,
            sheet_owner_request=owners,
            sheet_watermarks=document._paint_sheet_watermarks(),
            _junction_settings=junctions,
            _junction_colors=colors,
            _designator_text_overrides=overrides,
            # Altium's default preferences: fresh ordinary unresolved text.
            _empty_value_text_color=8_421_504,
            _port_settings=replace(
                _standalone_port_settings(),
                unconnected_left_to_right=view.unconnected_ports_left_to_right,
            ),
            _harness_crossovers_display=_standalone_harness_crossovers_display(),
        )
        return cls._from_direct_scene(
            scene=direct.document,
            occurrence_by_source_id=direct.occurrence_by_source_id,
            source_objects=tuple(document.all_objects),
            parameters=project,
            view=view,
            automatic_junction_occurrences=direct.automatic_junction_occurrences,
        )

    @classmethod
    def for_component(
        cls,
        component: AltiumSchComponent,
        *,
        part_id: int | None = None,
        display_mode: int | None = None,
        parameters: Mapping[str, str] | None = None,
        view: SchPaintView | None = None,
    ) -> SchPaintContext:
        """Snapshot a placed component through its owning document when available."""
        from altium_monkey.altium_record_sch__component import AltiumSchComponent
        from altium_monkey.altium_schdoc import AltiumSchDoc

        if not isinstance(component, AltiumSchComponent):
            raise TypeError("component must be an AltiumSchComponent")
        if view is not None and not isinstance(view, SchPaintView):
            raise TypeError("view must be a SchPaintView or None")
        _validate_view_selector(part_id, "part_id")
        _validate_view_selector(display_mode, "display_mode")
        binding = getattr(component, "_bound_schematic_context", None)
        owner = None if binding is None else binding.owner
        if isinstance(owner, AltiumSchDoc):
            if part_id is not None or display_mode is not None:
                return _selected_component_context(
                    owner,
                    component,
                    part_id=part_id,
                    display_mode=display_mode,
                    parameters=parameters,
                    view=view,
                )
            result = cls.for_document(owner, project_parameters=parameters, view=view)
            if id(component) in result._occurrences:
                return result
        return cls(parameters=parameters, view=view)

    @classmethod
    def for_symbol(
        cls,
        library: AltiumSchLib,
        symbol_name: str,
        *,
        part_id: int | None = None,
        display_mode: int | None = None,
    ) -> SchPaintContext:
        """Snapshot one selected SchLib symbol view and its extraction identities."""
        from altium_monkey.altium_schlib import AltiumSchLib

        if not isinstance(library, AltiumSchLib):
            raise TypeError("library must be an AltiumSchLib")
        if not isinstance(symbol_name, str) or not symbol_name:
            raise ValueError("symbol_name must be a nonempty string")
        _validate_view_selector(part_id, "part_id")
        _validate_view_selector(display_mode, "display_mode")
        from ._producer_schlib import produce_symbol

        symbol = library._find_symbol(symbol_name)
        direct = produce_symbol(library, symbol_name, part_id, display_mode)
        return cls._from_direct_scene(
            scene=direct.document,
            occurrence_by_source_id=direct.occurrence_by_source_id,
            source_objects=tuple(symbol.objects),
        )

    @property
    def parameters(self) -> Mapping[str, str]:
        """Return the normalized, immutable parameter snapshot."""
        return self._parameters

    def _paint_ir_for(self, source: SchPrimitive) -> SchPaintIR:
        occurrence = self._occurrences.get(id(source))
        if self._document is not None:
            if occurrence is None or not self._has_snapshot_identity(source):
                raise SchPaintRenderError("render", "source_not_in_context")
            overlays = self._automatic_junction_occurrences.get(occurrence, ())
            extracted = (
                _extract_with_automatic_junctions(self._document, occurrence, overlays)
                if overlays
                else self._document.extract_group(occurrence)
            )
            return _object_document(extracted)
        return _plan_detached(source, self._parameters, self._view)

    def _has_snapshot_identity(self, source: SchPrimitive) -> bool:
        if not hasattr(self, "_identity_witnesses"):
            return True
        return self._identity_witnesses.get(id(source)) is source


def _install_snapshot(
    context: SchPaintContext,
    *,
    scene: SchPaintIR,
    occurrence_by_source_id: Mapping[int, str],
    source_objects: Sequence[object],
    automatic_junction_occurrences: Mapping[str, tuple[str, ...]] | None = None,
) -> None:
    """Install finished, detached output without retaining mutable source facts."""
    occurrences = dict(occurrence_by_source_id)
    witnesses = {
        id(source): source for source in source_objects if id(source) in occurrences
    }
    groups = {group.occurrence_id for group in scene.groups}
    if not all(
        source_id in witnesses and occurrence in groups
        for source_id, occurrence in occurrences.items()
    ):
        raise SchPaintRenderError("render", "invalid_direct_snapshot_membership")
    # Only exact identity is consulted later. SceneBuilder.finish has already
    # detached all draw operands and resources from source and builder aliases.
    context._document = scene
    context._occurrences = MappingProxyType(occurrences)
    context._identity_witnesses = MappingProxyType(witnesses)
    # Resolve the finite private owner map through actual source group ancestry
    # once at snapshot installation, so later object previews use O(1) lookup.
    # Null source links are still governed by exact occurrence membership.
    groups_by_id = {group.occurrence_id: group for group in scene.groups}
    expanded: dict[str, list[str]] = {}
    seen_overlays: set[str] = set()
    for owner, overlay_ids in (automatic_junction_occurrences or {}).items():
        owner_group = groups_by_id.get(owner)
        if owner_group is None or owner_group.role != "source":
            raise SchPaintRenderError("render", "invalid_automatic_junction_owner")
        for overlay_id in overlay_ids:
            overlay = groups_by_id.get(overlay_id)
            if (
                overlay is None
                or overlay.role != "derived_source"
                or overlay_id in seen_overlays
                or overlay.start_index <= owner_group.end_index
                or (None if overlay.source is None else overlay.source._value)
                != (None if owner_group.source is None else owner_group.source._value)
            ):
                raise SchPaintRenderError(
                    "render", "invalid_automatic_junction_membership"
                )
            seen_overlays.add(overlay_id)
            current = owner_group
            while True:
                # Sheet/root ancestors already contain these exact tail spans;
                # their ordinary body extraction must not append them again.
                if not (
                    current.start_index <= overlay.start_index
                    and overlay.end_index <= current.end_index
                ):
                    expanded.setdefault(current.occurrence_id, []).append(overlay_id)
                parent_id = current.parent_occurrence_id
                if parent_id is None:
                    break
                current = groups_by_id[parent_id]
    context._automatic_junction_occurrences = MappingProxyType(
        {
            owner: tuple(sorted(ids, key=lambda key: groups_by_id[key].start_index))
            for owner, ids in expanded.items()
        }
    )


def _plan_detached(
    source: SchPrimitive, parameters: Mapping[str, str], view: SchPaintView
) -> SchPaintIR:
    from altium_monkey.altium_record_types import SchPrimitive
    from altium_monkey.altium_schdoc import AltiumSchDoc

    if not isinstance(source, SchPrimitive):
        raise TypeError("source must be a SchPrimitive")
    snapshot = deepcopy(source)
    document = AltiumSchDoc()
    try:
        document.add_object(snapshot)
        context = SchPaintContext.for_document(
            document, project_parameters=parameters, view=view
        )
        occurrence = context._occurrences.get(id(snapshot))
        if occurrence is None:
            raise SchPaintRenderError("render", "missing_source_context")
        assert context._document is not None
        return _object_document(context._paint_ir_for(snapshot), detached=True)
    except SchPaintRenderError:
        raise
    except (TypeError, ValueError) as error:
        raise SchPaintRenderError(
            "render", "missing_source_context", detail=str(error)
        ) from error


def _object_document(document: SchPaintIR, *, detached: bool = False) -> SchPaintIR:
    value = document.to_dict()
    value["viewport_mil"] = None
    if detached:
        # A temporary container supplies services, not persisted source identity.
        for command in cast(list[dict[str, object]], value["commands"]):
            if "source" in command:
                command["source"] = None
            if command["kind"] == "begin_group":
                command["name"] = (
                    "root"
                    if command["role"] == "root"
                    else f"{command['role']}/{command['paint_pass']}/none/none"
                )
    return SchPaintIR(value)


def _selected_component_context(
    owner: AltiumSchDoc,
    component: AltiumSchComponent,
    *,
    part_id: int | None,
    display_mode: int | None,
    parameters: Mapping[str, str] | None,
    view: SchPaintView | None,
) -> SchPaintContext:
    original_sources = tuple(owner.all_objects)
    component_index = _identity_index(original_sources, component)
    snapshot = deepcopy(owner)
    snapshot_sources = tuple(snapshot.all_objects)
    selected = snapshot_sources[component_index]
    _apply_component_view(selected, part_id, display_mode)
    result = SchPaintContext.for_document(
        snapshot, project_parameters=parameters, view=view
    )
    cloned_occurrences = result._occurrences
    occurrences = {
        id(original): cloned_occurrences[id(copied)]
        for original, copied in zip(original_sources, snapshot_sources, strict=True)
        if _belongs_to_component(original, component)
        and id(copied) in cloned_occurrences
    }
    assert result._document is not None
    retained_overlays = result._automatic_junction_occurrences
    _install_snapshot(
        result,
        scene=result._document,
        occurrence_by_source_id=occurrences,
        source_objects=original_sources,
    )
    result._automatic_junction_occurrences = retained_overlays
    return result


def _identity_index(sources: tuple[object, ...], target: object) -> int:
    for index, source in enumerate(sources):
        if source is target:
            return index
    raise SchPaintRenderError("render", "source_not_in_context")


def _apply_component_view(
    component: object,
    part_id: int | None,
    display_mode: int | None,
) -> None:
    if part_id is not None:
        setter = getattr(component, "set_current_part", None)
        if not callable(setter):
            raise SchPaintRenderError("render", "missing_source_context")
        setter(part_id)
    if display_mode is not None:
        setattr(component, "display_mode", display_mode)


def _belongs_to_component(source: object, component: object) -> bool:
    current: object | None = source
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        if current is component:
            return True
        seen.add(id(current))
        current = getattr(current, "parent", None)
    return False


def _copy_parameters(value: Mapping[str, str] | None) -> Mapping[str, str]:
    if value is None:
        return MappingProxyType({})
    if not isinstance(value, Mapping):
        raise TypeError("parameters must be a mapping")
    copied: dict[str, str] = {}
    origins: dict[str, str] = {}
    for key, child in value.items():
        if not isinstance(key, str) or not isinstance(child, str):
            raise TypeError("parameter keys and values must be strings")
        normalized = altium_name_key(key)
        if normalized in copied:
            raise ValueError(
                f"parameter names collide under OrdinalIgnoreCase: "
                f"{origins[normalized]!r} and {key!r}"
            )
        copied[normalized] = child
        origins[normalized] = key
    return MappingProxyType(copied)


def _visible_grid_mil(document: AltiumSchDoc) -> float | None:
    sheet = document.sheet
    if sheet is None or not bool(sheet.visible_grid_on):
        return None
    return float(sheet.visible_grid_size) * 10.0


def _validate_view_selector(value: int | None, name: str) -> None:
    if value is not None and (not isinstance(value, int) or isinstance(value, bool)):
        raise TypeError(f"{name} must be an int or None")


__all__ = ("SchPaintContext",)
