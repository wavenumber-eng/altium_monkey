"""Unified orthogonal component visibility policy for FabView virtual layers and pcb-svg.

Shared across Gerber virtual layers, IPC-2581, ``acr vdoc`` baking, SVG virtual
layers, and assembly overlay consumers so every output obeys one consistent rule
across all 8 component-scoped families:
``assembly_outline``, ``assembly_designator``, ``pin1``, ``pad_labels``,
``diodes``, ``capacitors``, ``inductors``, ``resistors``.

Uniform resolution precedence per component, per family:
0. Population / fitted gate: ``not component.fitted`` or designator in
   ``policy.excluded_designators`` (DNP / variant exclusion) -> ALWAYS HIDE.
1. Family per-component config override (``override`` argument, tri-state
   ``bool | None``; semantic-only overrides pass ``None`` and do not decide visibility).
2. Shared visibility matrix override (``policy.overrides[ref].for_feature(feature)``).
3. Dedicated Altium component / footprint boolean parameter:
   - ``ASSEMBLY_OUTLINE`` (also accepts detail mode tokens ``simple``/``detail``/``bounding_box`` as ``True``)
   - ``ASSEMBLY_DESIGNATOR``
   - ``PIN1_MARKER``
   - ``PAD_LABELS``
   - ``DIODE_SYMBOL``
   - ``CAPACITOR_SYMBOL``
   - ``INDUCTOR_SYMBOL``
   - ``RESISTOR_SYMBOL``
   When present with a recognized token, skips exclusions and default policy.
4. Global exclusions: ``exclude_kinds`` (default ``("graphical", "net_tie")``),
   ``exclude_designator_prefixes``, and optional caller-supplied ``extra_excluded_prefixes``.
5. Family default policy ``visibility_mode``:
   - ``"all"`` -> SHOW
   - ``"polarized_only"`` -> SHOW iff ``is_polarized`` is True
   - ``"explicit"`` -> HIDE (only P1/P2/P3 opt-in renders)
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal, TypeVar

from msgspec import UNSET

if TYPE_CHECKING:
    from altium_monkey.fab.view.queries import FabView
    from altium_monkey.fab_view_contracts.generated import FabComponent

    from ._params import EffectiveComponentParams, VirtualDiagnosticCollector
    from ._types import (
        AssemblyOutlineDetail,
        VirtualParameterSource,
        VirtualVisibilityMode,
    )

VisibilityFeature = Literal[
    "assembly_outline",
    "assembly_designator",
    "pin1",
    "pad_labels",
    "diodes",
    "capacitors",
    "inductors",
    "resistors",
]

DEFAULT_EXCLUDED_COMPONENT_KINDS: tuple[str, ...] = ("graphical", "net_tie")

_T = TypeVar("_T")

_PREFIX_RE = re.compile(r"^([A-Za-z]+)")
_TRUE_TOKENS = frozenset(
    {"1", "true", "yes", "on", "show", "include", "enable", "enabled"}
)
_FALSE_TOKENS = frozenset(
    {"0", "false", "no", "off", "none", "hide", "exclude", "disable", "disabled"}
)
_DETAIL_MODE_MAP: dict[str, AssemblyOutlineDetail] = {
    "simple": "simple",
    "outline": "simple",
    "detail": "detail",
    "detailed": "detail",
    "bounding_box": "bounding_box",
    "bbox": "bounding_box",
    "bounding-box": "bounding_box",
}


@dataclass(frozen=True, slots=True)
class ComponentVisibilityOverride:
    """Per-component visibility overrides across all 8 component-scoped virtual layer families."""

    assembly_outline: bool | None = None
    assembly_designator: bool | None = None
    pin1: bool | None = None
    pad_labels: bool | None = None
    diodes: bool | None = None
    capacitors: bool | None = None
    inductors: bool | None = None
    resistors: bool | None = None

    def for_feature(self, feature: VisibilityFeature) -> bool | None:
        if feature == "assembly_outline":
            return self.assembly_outline
        if feature == "assembly_designator":
            return self.assembly_designator
        if feature == "pad_labels":
            return self.pad_labels
        if feature == "diodes":
            return self.diodes
        if feature == "capacitors":
            return self.capacitors
        if feature == "inductors":
            return self.inductors
        if feature == "resistors":
            return self.resistors
        return self.pin1


@dataclass(frozen=True, slots=True)
class ComponentVisibilityPolicy:
    """Shared component inclusion policy across all 8 component-scoped virtual layer families."""

    exclude_kinds: tuple[str, ...] = DEFAULT_EXCLUDED_COMPONENT_KINDS
    exclude_designator_prefixes: tuple[str, ...] = ()
    outline_parameter: str = "ASSEMBLY_OUTLINE"
    designator_parameter: str = "ASSEMBLY_DESIGNATOR"
    pin1_parameter: str = "PIN1_MARKER"
    pad_labels_parameter: str = "PAD_LABELS"
    diode_parameter: str = "DIODE_SYMBOL"
    capacitor_parameter: str = "CAPACITOR_SYMBOL"
    inductor_parameter: str = "INDUCTOR_SYMBOL"
    resistor_parameter: str = "RESISTOR_SYMBOL"
    overrides: Mapping[str, ComponentVisibilityOverride] = field(default_factory=dict)
    excluded_designators: frozenset[str] = field(default_factory=frozenset)

    def parameter_name(self, feature: VisibilityFeature) -> str:
        if feature == "assembly_outline":
            return self.outline_parameter
        if feature == "assembly_designator":
            return self.designator_parameter
        if feature == "pad_labels":
            return self.pad_labels_parameter
        if feature == "diodes":
            return self.diode_parameter
        if feature == "capacitors":
            return self.capacitor_parameter
        if feature == "inductors":
            return self.inductor_parameter
        if feature == "resistors":
            return self.resistor_parameter
        return self.pin1_parameter


def _component_ref(component: FabComponent) -> str:
    out = component.output_designator
    if isinstance(out, str) and out.strip():
        return out.strip()
    return component.designator.strip()


def _designator_prefix(ref: str) -> str:
    match = _PREFIX_RE.match(ref.strip())
    return match.group(1).upper() if match else ""


def designator_prefix(component: FabComponent) -> str:
    """Return the uppercased leading alphabetic prefix of ``component``'s designator."""
    return _designator_prefix(_component_ref(component))


def is_other_component_family_prefix(
    prefix: str,
    *,
    own_prefixes: Collection[str],
    other_prefixes: Collection[str],
) -> bool:
    """Return True when ``prefix`` belongs to another component family, blocking
    cross-family keyword auto-detection."""
    cleaned = prefix.strip().upper()
    if not cleaned:
        return False
    own = {p.strip().upper() for p in own_prefixes if p and p.strip()}
    if cleaned in own:
        return False
    others = {p.strip().upper() for p in other_prefixes if p and p.strip()}
    return cleaned in others


def is_excluded_component_kind(
    component: FabComponent,
    policy: ComponentVisibilityPolicy | None = None,
) -> bool:
    """Return True when ``component.kind`` is listed in ``policy.exclude_kinds``."""
    active = policy if policy is not None else ComponentVisibilityPolicy()
    excluded_kinds = {k.strip().lower() for k in active.exclude_kinds if k.strip()}
    kind = str(component.kind or "").strip().lower()
    return bool(kind and kind in excluded_kinds)


def lookup_designator_override(
    overrides: Mapping[str, _T],
    component: FabComponent,
) -> _T | None:
    """Case-insensitive override lookup checking ``output_designator`` then ``designator``."""
    if not overrides:
        return None
    candidates: list[str] = []
    out = component.output_designator
    if isinstance(out, str) and out.strip():
        candidates.append(out.strip())
    des = component.designator.strip()
    if des and des not in candidates:
        candidates.append(des)
    if not candidates:
        return None

    for ref in candidates:
        direct = overrides.get(ref)
        if direct is not None:
            return direct
    for ref in candidates:
        folded = ref.casefold()
        for key, value in overrides.items():
            if key.strip().casefold() == folded:
                return value
    return None


def parse_assembly_outline_detail(raw: str | None) -> AssemblyOutlineDetail | None:
    """Parse an assembly outline detail mode token (``simple``, ``detail``, ``bounding_box``)."""
    if raw is None:
        return None
    tok = raw.strip().lower()
    if not tok:
        return None
    return _DETAIL_MODE_MAP.get(tok)


def _effective_params(
    view: FabView | None,
    component: FabComponent,
    parameter_source: VirtualParameterSource,
    collector: VirtualDiagnosticCollector | None,
) -> EffectiveComponentParams:
    from ._params import EffectiveComponentParams

    return EffectiveComponentParams(view, component, parameter_source, collector)


def _raw_parameter_value(
    component: FabComponent,
    param_name: str,
    *,
    view: FabView | None = None,
    parameter_source: VirtualParameterSource = "pcb_then_schematic",
    collector: VirtualDiagnosticCollector | None = None,
) -> str | None:
    return _effective_params(view, component, parameter_source, collector).raw_value(
        param_name
    )


def _parse_bool_token(raw: str | None) -> bool | None:
    if raw is None:
        return None
    tok = raw.strip().lower()
    if not tok:
        return None
    if tok in _TRUE_TOKENS:
        return True
    if tok in _FALSE_TOKENS:
        return False
    return None


def _parameter_bool(
    component: FabComponent,
    param_name: str,
    *,
    allow_outline_modes: bool = False,
    view: FabView | None = None,
    parameter_source: VirtualParameterSource = "pcb_then_schematic",
    collector: VirtualDiagnosticCollector | None = None,
) -> bool | None:
    return _effective_params(view, component, parameter_source, collector).bool_value(
        param_name, allow_outline_modes=allow_outline_modes
    )


def resolve_assembly_outline_detail(
    component: FabComponent,
    policy: ComponentVisibilityPolicy,
    default_detail: AssemblyOutlineDetail,
    *,
    override_detail: AssemblyOutlineDetail | None = None,
    view: FabView | None = None,
    parameter_source: VirtualParameterSource = "pcb_then_schematic",
    collector: VirtualDiagnosticCollector | None = None,
) -> AssemblyOutlineDetail:
    """Resolve effective assembly outline detail mode for one component.

    Precedence:
    1. Explicit per-component config override (``override_detail``)
    2. Mode token on ``policy.outline_parameter`` (default ``ASSEMBLY_OUTLINE``)
    3. Mode token on ``ASSEMBLY_OUTLINE_DETAIL``
    4. Layer default (``default_detail``)
    """
    if override_detail is not None:
        return override_detail
    outline_raw = _raw_parameter_value(
        component,
        policy.outline_parameter,
        view=view,
        parameter_source=parameter_source,
        collector=collector,
    )
    parsed = parse_assembly_outline_detail(outline_raw)
    if parsed is not None:
        return parsed
    detail_raw = _raw_parameter_value(
        component,
        "ASSEMBLY_OUTLINE_DETAIL",
        view=view,
        parameter_source=parameter_source,
        collector=collector,
    )
    parsed = parse_assembly_outline_detail(detail_raw)
    if parsed is not None:
        return parsed
    return default_detail


def is_component_excluded_designator(
    component: FabComponent,
    policy: ComponentVisibilityPolicy | None = None,
) -> bool:
    """Return True when ``component`` is in ``policy.excluded_designators`` (DNP / variant)."""
    if policy is None or not policy.excluded_designators:
        return False
    excluded_folded = {
        tok.strip().casefold() for tok in policy.excluded_designators if tok.strip()
    }
    if not excluded_folded:
        return False
    out = component.output_designator
    if (
        isinstance(out, str)
        and out.strip()
        and out.strip().casefold() in excluded_folded
    ):
        return True
    des = component.designator.strip()
    return bool(des and des.casefold() in excluded_folded)


def has_explicit_visibility_opt_in(
    component: FabComponent,
    feature: VisibilityFeature,
    policy: ComponentVisibilityPolicy | None = None,
    *,
    override: bool | None = None,
    view: FabView | None = None,
    parameter_source: VirtualParameterSource = "pcb_then_schematic",
    collector: VirtualDiagnosticCollector | None = None,
) -> bool:
    """Return True iff P1/P2 config override or P3 Altium visibility parameter explicitly opts in."""
    active = policy if policy is not None else ComponentVisibilityPolicy()
    if override is not None:
        return bool(override)
    entry = lookup_designator_override(active.overrides, component)
    if entry is not None:
        entry_val = entry.for_feature(feature)
        if entry_val is not None:
            return bool(entry_val)
    param_val = _parameter_bool(
        component,
        active.parameter_name(feature),
        allow_outline_modes=(feature == "assembly_outline"),
        view=view,
        parameter_source=parameter_source,
        collector=collector,
    )
    return param_val is True


def is_component_fitted_for_assembly(
    component: FabComponent,
    view: FabView | None = None,
    policy: ComponentVisibilityPolicy | None = None,
) -> bool:
    """Return whether ``component`` is populated for assembly-scoped virtual layers.

    Honors ``component.fitted`` (directly set under ``variant="applied"``),
    ``policy.excluded_designators`` (caller-supplied variant DNP list), and
    the active project variant recorded in ``view.context()`` even when
    ``view`` was built with ``variant="fabrication"`` (where Altium's
    bare-board rule keeps ``component.fitted=True`` unless the variant sets
    ``AllowFabricationOutputs=True``).
    """
    if not component.fitted:
        return False
    if is_component_excluded_designator(component, policy):
        return False
    if view is not None:
        ctx = view.context()
        proj = ctx.project
        if not isinstance(proj, type(UNSET)) and proj is not None:
            selected = proj.variant
            if (
                isinstance(selected, str)
                and selected
                and selected != "[No Variations]"
                and not isinstance(proj.variant_allows_fabrication, type(UNSET))
            ):
                variants = component.variants
                if not isinstance(variants, type(UNSET)) and selected not in variants:
                    return False
    return True


def resolve_component_visibility(
    component: FabComponent,
    feature: VisibilityFeature,
    policy: ComponentVisibilityPolicy | None = None,
    *,
    override: bool | None = None,
    extra_excluded_prefixes: Collection[str] = (),
    visibility_mode: VirtualVisibilityMode = "all",
    is_polarized: bool | None = None,
    view: FabView | None = None,
    allow_dnp: bool = False,
    parameter_source: VirtualParameterSource = "pcb_then_schematic",
    collector: VirtualDiagnosticCollector | None = None,
) -> bool:
    """Return whether ``component`` should appear on virtual layer ``feature``.

    Uniform precedence:
    0. Population / fitted gate (not fitted for assembly or in
       ``policy.excluded_designators``) -> ``False`` (unless ``allow_dnp=True``
       for DNP cross-out rendering)
    1. Family per-component config override (``override``)
    2. Shared visibility matrix override (``policy.overrides[ref]``)
    3. Altium component/footprint boolean parameter (skips steps 4 and 5)
    4. ``policy.exclude_kinds`` and designator prefix exclusions
    5. Family ``visibility_mode`` (``"all"``, ``"polarized_only"``, ``"explicit"``)
    """
    active = policy if policy is not None else ComponentVisibilityPolicy()

    # Gate 1: DNP / unfitted components are always suppressed (beats P1-P5),
    # unless explicitly allowed for DNP cross-out annotation on assembly layers.
    if not allow_dnp and not is_component_fitted_for_assembly(component, view, active):
        return False

    # P1: Family per-component config override (highest priority)
    if override is not None:
        return bool(override)

    # P2: Shared visibility matrix override
    entry = lookup_designator_override(active.overrides, component)
    if entry is not None:
        entry_val = entry.for_feature(feature)
        if entry_val is not None:
            return bool(entry_val)

    # P3: Altium component / footprint parameter (overrides exclusions & visibility_mode)
    param_val = _parameter_bool(
        component,
        active.parameter_name(feature),
        allow_outline_modes=(feature == "assembly_outline"),
        view=view,
        parameter_source=parameter_source,
        collector=collector,
    )
    if param_val is not None:
        return param_val

    # P4: Kind and designator prefix exclusions
    if is_excluded_component_kind(component, active):
        return False

    prefix = designator_prefix(component)
    if prefix:
        excluded_prefixes = {
            p.strip().upper()
            for p in (*active.exclude_designator_prefixes, *extra_excluded_prefixes)
            if p and p.strip()
        }
        if prefix in excluded_prefixes:
            return False

    # P5: Family default visibility_mode policy
    if visibility_mode == "explicit":
        return False
    if visibility_mode == "polarized_only":
        return bool(is_polarized)
    return True
