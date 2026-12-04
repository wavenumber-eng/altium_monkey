"""Unified PCB-first + compiled-schematic-backup parameter resolver for virtual layers.

Precedence per component, per consulted parameter key:
1. Active .PrjPcb variant parameter override (when applicable under FabVariantUse / FabVariations)
2. Non-empty .PcbDoc component parameter (case-insensitive via altium_name_key)
3. Non-empty compiled .SchDoc backup parameter (when parameter_source == "pcb_then_schematic"
   and .PcbDoc is absent or blank/whitespace)
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, cast

from msgspec import UNSET

from altium_monkey.altium_text_semantics import altium_name_key
from altium_monkey.fab.view.schematic_params import (
    SchComponentParams,
    SchematicParamLookup,
)
from altium_monkey.fab_view_contracts.generated import (
    FabComponent,
    FabDiagnostic,
    FabSeverity,
)

from ._types import VirtualParameterSource
from ._visibility import (
    _component_ref,
    _parse_bool_token,
    parse_assembly_outline_detail,
)

if TYPE_CHECKING:
    from altium_monkey.fab.view.queries import FabView

SCH_PARAM_FALLBACK_USED = "sch_param_fallback_used"
SCH_PARAM_PCB_SCH_MISMATCH = "sch_param_pcb_sch_mismatch"
SCH_PARAM_MULTIPART_CONFLICT = "sch_param_multipart_conflict"


def _param_diagnostic(
    code: str,
    severity: FabSeverity,
    message: str,
    *,
    source: str | None = None,
    step: str = "s0",
    copy: str | None = None,
) -> FabDiagnostic:
    return FabDiagnostic(
        role="components",
        severity=severity,
        code=code,
        source=source if source is not None else UNSET,
        step=step,
        copy=copy if copy is not None else UNSET,
        message=message,
    )


class VirtualDiagnosticCollector:
    """Deduplicated collector for virtual-layer parameter resolution diagnostics."""

    def __init__(self) -> None:
        self._diagnostics: list[FabDiagnostic] = []
        self._seen: set[tuple[str, str | None, str]] = set()

    def push(self, diagnostic: FabDiagnostic) -> None:
        """Record diagnostic once per (code, source, message) triple."""
        source_val = diagnostic.source if isinstance(diagnostic.source, str) else None
        key = (diagnostic.code, source_val, diagnostic.message)
        if key not in self._seen:
            self._seen.add(key)
            self._diagnostics.append(diagnostic)

    def extend(self, diagnostics: Iterable[FabDiagnostic]) -> None:
        """Record all diagnostics, deduplicating each entry."""
        for item in diagnostics:
            self.push(item)

    def to_tuple(self) -> tuple[FabDiagnostic, ...]:
        """Return collected diagnostics as an immutable tuple."""
        return tuple(self._diagnostics)


def _component_copy(component: FabComponent) -> str | None:
    copy_val = component.copy
    return copy_val if isinstance(copy_val, str) else None


def _is_blank_optional(value: object) -> bool:
    return not isinstance(value, str) or not value.strip()


def _resolve_initial_sch_context(
    view: FabView | None,
    component_id: str,
    source: VirtualParameterSource,
    diagnostics: VirtualDiagnosticCollector,
    direct_sch: SchComponentParams | None,
    explicit_step: str | None,
) -> tuple[SchComponentParams | None, str]:
    default_step = (
        explicit_step
        if explicit_step is not None
        else (view.board().step if view is not None else "s0")
    )
    if source != "pcb_then_schematic":
        return None, default_step
    if direct_sch is not None:
        return direct_sch, default_step
    if view is None:
        return None, default_step
    raw_lookup = view._schematic_param_lookup(component_id)
    if raw_lookup is None:
        return None, default_step
    lookup = cast(SchematicParamLookup, raw_lookup)
    diagnostics.extend(lookup.load_diagnostics)
    if lookup.match_diagnostic is not None:
        diagnostics.push(lookup.match_diagnostic)
    return lookup.matched, lookup.step


class EffectiveComponentParams:
    """Unified component parameter accessor implementing Variant > PCB > SchDoc precedence."""

    def __init__(
        self,
        view: FabView | None,
        component: FabComponent,
        source: VirtualParameterSource,
        diagnostics: VirtualDiagnosticCollector | None = None,
        *,
        _variant_overrides: Mapping[str, str] | None = None,
        _sch_params: SchComponentParams | None = None,
        _step: str | None = None,
    ) -> None:
        active_diag = (
            diagnostics if diagnostics is not None else VirtualDiagnosticCollector()
        )
        self._component = component
        self._source: VirtualParameterSource = source
        self._diagnostics = active_diag
        self._variant_overrides: Mapping[str, str] | None = (
            _variant_overrides
            if _variant_overrides is not None
            else (
                view._component_variant_param_overrides(component.id)
                if view is not None
                else None
            )
        )
        self._sch_params, self._step = _resolve_initial_sch_context(
            view,
            component.id,
            source,
            active_diag,
            _sch_params,
            _step,
        )

    def _pcb_raw_by_key(self, key: str) -> str | None:
        params = self._component.parameters
        if isinstance(params, type(UNSET)) or not params:
            return None
        for param in params:
            if param.name and altium_name_key(param.name.strip()) == key:
                val = param.value.strip()
                if val:
                    return val
        return None

    def _variant_raw_by_key(self, key: str) -> str | None:
        overrides = self._variant_overrides
        if not overrides:
            return None
        for name, raw in overrides.items():
            if altium_name_key(name.strip()) == key:
                resolved = self._resolve_variant_value(raw).strip()
                return resolved if resolved else None
        return None

    def _resolve_variant_value(self, value: str) -> str:
        if not value.startswith("="):
            return value
        ref_key = altium_name_key(value[1:].strip())
        if self._variant_overrides:
            for name, target in self._variant_overrides.items():
                if altium_name_key(name.strip()) == ref_key:
                    return target
        pcb_val = self._pcb_raw_by_key(ref_key)
        if pcb_val is not None:
            return pcb_val
        if self._source == "pcb_then_schematic" and self._sch_params is not None:
            sch_val = self._sch_params.raw_parameter_by_key(ref_key)
            if sch_val is not None:
                return sch_val
        return value

    def raw_value(self, param_name: str) -> str | None:
        """Resolve a consulted virtual-layer parameter with Variant > PCB > SchDoc precedence."""
        wanted = param_name.strip()
        if not wanted:
            return None
        wanted_key = altium_name_key(wanted)

        variant_val = self._variant_raw_by_key(wanted_key)
        if variant_val is not None:
            return variant_val

        pcb_val = self._pcb_raw_by_key(wanted_key)
        if pcb_val is not None:
            self._check_pcb_sch_mismatch(wanted, wanted_key, pcb_val)
            return pcb_val

        return self._resolve_schematic_backup(wanted, wanted_key)

    def _check_pcb_sch_mismatch(
        self, wanted: str, wanted_key: str, pcb_val: str
    ) -> None:
        if self._source != "pcb_then_schematic" or self._sch_params is None:
            return
        sch_val = self._sch_params.raw_parameter_by_key(wanted_key)
        if sch_val is None or sch_val == pcb_val:
            return
        ref_label = _component_ref(self._component)
        self._diagnostics.push(
            _param_diagnostic(
                SCH_PARAM_PCB_SCH_MISMATCH,
                "info",
                f"Parameter {wanted} on {ref_label} differs between PcbDoc "
                f"({pcb_val}) and SchDoc ({sch_val}); PcbDoc value was used.",
                source=self._component.id,
                step=self._step,
                copy=_component_copy(self._component),
            )
        )

    def _resolve_schematic_backup(self, wanted: str, wanted_key: str) -> str | None:
        if self._source != "pcb_then_schematic" or self._sch_params is None:
            return None
        sch_val = self._sch_params.raw_parameter_by_key(wanted_key)
        if sch_val is None:
            return None
        ref_label = _component_ref(self._component)
        self._diagnostics.push(
            _param_diagnostic(
                SCH_PARAM_FALLBACK_USED,
                "info",
                f"Virtual layer parameter {wanted} on {ref_label} was resolved "
                "from SchDoc backup because PcbDoc lacked a non-empty value; "
                "run Update PCB Document to synchronize.",
                source=self._component.id,
                step=self._step,
                copy=_component_copy(self._component),
            )
        )
        conflicts = self._sch_params.multipart_conflict(wanted_key)
        if conflicts:
            detail = ", ".join(f"part {part_id}={val}" for part_id, val in conflicts)
            self._diagnostics.push(
                _param_diagnostic(
                    SCH_PARAM_MULTIPART_CONFLICT,
                    "warning",
                    f"Multi-part schematic component {ref_label} defines conflicting "
                    f"values for {wanted} across parts ({detail}); lowest part "
                    "index value was used.",
                    source=self._component.id,
                    step=self._step,
                    copy=_component_copy(self._component),
                )
            )
        return sch_val

    def bool_value(
        self, param_name: str, *, allow_outline_modes: bool = False
    ) -> bool | None:
        """Resolve a boolean virtual-layer parameter."""
        raw = self.raw_value(param_name)
        if raw is None:
            return None
        parsed = _parse_bool_token(raw)
        if parsed is not None:
            return parsed
        if allow_outline_modes and parse_assembly_outline_detail(raw) is not None:
            return True
        return None

    def all_params(self) -> tuple[tuple[str, str], ...]:
        """Return merged (name, value) pairs for passive keyword text-blob scanning."""
        merged: list[tuple[str, str]] = []
        key_to_pos: dict[str, int] = {}
        self._merge_pcb_params(merged, key_to_pos)
        self._merge_variant_params(merged, key_to_pos)
        self._merge_sch_params(merged, key_to_pos)
        return tuple(merged)

    def _merge_pcb_params(
        self, merged: list[tuple[str, str]], key_to_pos: dict[str, int]
    ) -> None:
        for param in self._component.parameters:
            key = altium_name_key(param.name.strip())
            if not key:
                continue
            pos = key_to_pos.get(key)
            if pos is not None:
                if not merged[pos][1].strip() and param.value.strip():
                    merged[pos] = (merged[pos][0], param.value)
            else:
                key_to_pos[key] = len(merged)
                merged.append((param.name, param.value))

    def _merge_variant_params(
        self, merged: list[tuple[str, str]], key_to_pos: dict[str, int]
    ) -> None:
        if not self._variant_overrides:
            return
        for name, value in self._variant_overrides.items():
            key = altium_name_key(name.strip())
            if not key:
                continue
            resolved = self._resolve_variant_value(value)
            pos = key_to_pos.get(key)
            if pos is not None:
                merged[pos] = (merged[pos][0], resolved)
            else:
                key_to_pos[key] = len(merged)
                merged.append((name, resolved))

    def _merge_sch_params(
        self, merged: list[tuple[str, str]], key_to_pos: dict[str, int]
    ) -> None:
        if self._source != "pcb_then_schematic" or self._sch_params is None:
            return
        for name, value in self._sch_params.parameters:
            if not value.strip():
                continue
            key = altium_name_key(name.strip())
            if not key:
                continue
            pos = key_to_pos.get(key)
            if pos is not None:
                if not merged[pos][1].strip():
                    merged[pos] = (merged[pos][0], value)
            else:
                key_to_pos[key] = len(merged)
                merged.append((name, value))

    def text_blob_extras(self) -> tuple[str, ...]:
        """Return schematic description and value when PcbDoc description/comment is blank."""
        if self._source != "pcb_then_schematic" or self._sch_params is None:
            return ()
        extras: list[str] = []
        if _is_blank_optional(self._component.description):
            desc = self._sch_params.description.strip()
            if desc:
                extras.append(desc)
        if _is_blank_optional(self._component.comment):
            val = self._sch_params.value.strip()
            if val:
                extras.append(val)
        return tuple(extras)


__all__ = [
    "EffectiveComponentParams",
    "SCH_PARAM_FALLBACK_USED",
    "SCH_PARAM_MULTIPART_CONFLICT",
    "SCH_PARAM_PCB_SCH_MISMATCH",
    "VirtualDiagnosticCollector",
]
