"""A Fab view read from its dump (``FabView.from_json``): every query
answered from the dump's own answers, with no board.

The dump (``altium_monkey.fab_view.a0``) holds each step's answers in the
queries' order, so a dump-backed view answers each query as the view that
wrote it did. A dump holds no draw stage, nor any model's STEP bytes
(``model_bytes`` raises ``ValueError``).
"""

from __future__ import annotations

from collections.abc import Sequence

import msgspec

from altium_monkey.fab.view.queries import FabView
from altium_monkey.fab_view_contracts.generated import (
    FabAppearance,
    FabBoard,
    FabBoardRegion,
    FabBody,
    FabBomLine,
    FabComponent,
    FabCounterhole,
    FabDiagnostic,
    FabDrillPair,
    FabFontReport,
    FabHole,
    FabLayer,
    FabLayerItems,
    FabModel,
    FabNet,
    FabOwner,
    FabPackage,
    FabPadstack,
    FabProfile,
    FabRepeat,
    FabStackup,
    FabStepData,
    FabViewA0,
    FabViewContext,
)

# The board parts, each of which files its diagnostics under its own role.
_PART_ROLES = frozenset(
    {"holes", "profile", "board", "fonts", "components", "packages", "bodies", "bom"}
)


class DumpedFabView(FabView):
    """One step of a Fab view's dump, answering the view's queries."""

    def __init__(self, dump: FabViewA0, step: FabStepData) -> None:
        self._dump = dump
        self._data = step
        self._by_key = {row.key: items for row, items in zip(step.layers, step.items)}

    def context(self) -> FabViewContext:
        return self._dump.context

    def drill_pairs(self) -> tuple[FabDrillPair, ...]:
        return self._data.drill_pairs

    def layers(self) -> tuple[FabLayer, ...]:
        return self._data.layers

    def layer(self, key: str) -> FabLayerItems:
        found = self._by_key.get(key)
        return found if found is not None else FabLayerItems(key=key)

    def holes(self) -> tuple[FabHole, ...]:
        return self._data.holes

    def counterholes(self) -> tuple[FabCounterhole, ...]:
        return self._data.counterholes

    def profile(self) -> FabProfile | None:
        profile = self._data.profile
        return profile if isinstance(profile, FabProfile) else None

    def repeats(self) -> tuple[FabRepeat, ...]:
        return self._data.repeats

    def board(self) -> FabBoard:
        return self._data.board

    def child(self, step: str) -> FabView | None:
        for data in self._dump.steps:
            if data.board.step == step and data is not self._data:
                return DumpedFabView(self._dump, data)
        return None

    def stackup(self) -> FabStackup | None:
        stackup = self._data.stackup
        empty = not stackup.rows and not stackup.substacks and not stackup.thickness
        return None if empty else stackup

    def regions(self) -> tuple[FabBoardRegion, ...]:
        return self._data.regions

    def appearance(self) -> FabAppearance | None:
        appearance = self._data.appearance
        return appearance if isinstance(appearance, FabAppearance) else None

    def fonts(self) -> FabFontReport:
        return self._data.fonts

    def diagnostics(self, scope: str) -> tuple[FabDiagnostic, ...]:
        """A layer key's diagnostics, or a board part's: ``holes``,
        ``profile``, ``board``, ``components``, ``packages``, ``bodies`` or
        ``bom``."""

        if scope in self._by_key:
            return tuple(
                item for item in self._data.diagnostics if item.layer_key == scope
            )
        if scope not in _PART_ROLES:
            return ()
        return tuple(
            item
            for item in self._data.diagnostics
            if item.role == scope and not isinstance(item.layer_key, str)
        )

    def nets(self) -> tuple[FabNet, ...]:
        return self._data.nets

    def owners(self) -> tuple[FabOwner, ...]:
        return self._data.owners

    def padstacks(self) -> tuple[FabPadstack, ...]:
        return self._data.padstacks

    def bodies(self) -> tuple[FabBody, ...]:
        return self._data.bodies

    def models(self) -> tuple[FabModel, ...]:
        return self._data.models

    def model_bytes(self, model: str) -> bytes:
        """A dump holds no model bytes: raises ``ValueError``."""

        raise ValueError(f"a Fab view's dump holds no bytes of {model}")

    def components(self) -> tuple[FabComponent, ...]:
        return self._data.components

    def placements(self) -> tuple[FabComponent, ...]:
        """The dump's components, less their packages."""

        return tuple(
            msgspec.structs.replace(component, package=msgspec.UNSET)
            for component in self._data.components
        )

    def _placed_component_diagnostics(self) -> tuple[FabDiagnostic, ...]:
        return self.diagnostics(scope="components")

    def packages(self) -> tuple[FabPackage, ...]:
        return self._data.packages

    def bom(self) -> tuple[FabBomLine, ...]:
        return self._data.bom

    def attach_compiled_design(self, compiled: object) -> None:
        """No-op on dump-backed views to preserve strict dump isolation."""
        _ = compiled

    def _schematic_param_lookup(self, component_id: str) -> None:
        _ = component_id
        return None

    def _schematic_compile_count(self) -> int:
        return 0

    def _component_variant_param_overrides(self, component_id: str) -> None:
        return self._schematic_param_lookup(component_id)

    def _component_variant_param_override(
        self, component_id: str, param_name: str
    ) -> None:
        _ = (component_id, param_name)
        return None

    def to_json(self, layers: Sequence[str] | None = None) -> bytes:
        """The dump again: the board's with every step, a child's with its
        own step alone; with ``layers``, only those keys' rows, items and
        diagnostics."""

        from msgspec import structs

        from altium_monkey.fab.view.dump import FAB_VIEW_SCHEMA
        from altium_monkey.fab_view_contracts.generated.codecs import (
            GeneratedStructuralCodec,
        )

        steps = self._dump.steps
        if self._data is not steps[0]:
            steps = (self._data,)
        if layers is not None:
            chosen = set(layers)
            steps = tuple(_chosen(step, chosen) for step in steps)
        dump = structs.replace(self._dump, steps=tuple(steps))
        return GeneratedStructuralCodec().encode(FAB_VIEW_SCHEMA, dump)


def _chosen(step: FabStepData, keys: set[str]) -> FabStepData:
    from msgspec import structs

    kept = [
        (row, items) for row, items in zip(step.layers, step.items) if row.key in keys
    ]
    dropped = {row.key for row in step.layers} - keys
    return structs.replace(
        step,
        layers=tuple(row for row, _ in kept),
        items=tuple(items for _, items in kept),
        diagnostics=tuple(
            item
            for item in step.diagnostics
            if not (isinstance(item.layer_key, str) and item.layer_key in dropped)
        ),
    )


__all__ = ["DumpedFabView"]
