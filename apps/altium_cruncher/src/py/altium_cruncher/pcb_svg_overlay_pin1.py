"""Pin 1 and polarity overlays (``PIN1_TOP``, ``PIN1_BOTTOM``, ``POLARITY_TOP``,
``POLARITY_BOTTOM``) routed through ``FabView`` / ``svg_virtual_layer_elements``.

Eliminates duplicate Pin 1 geometry math in ``altium_cruncher`` while preserving
pcb-svg's DOM ids (``pin1-<designator>-<pad>``) and ``data-*`` attributes.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
import html
import re
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from altium_monkey.fab import FabView

from altium_monkey.fab.svg import svg_virtual_layer_elements
from altium_monkey.fab.virtual import (
    canonical_virtual_layer_key,
    is_grid_pad_designator,
)

from .altium_cruncher_pcb_svg_config import pcb_svg_virtual_family_enabled
from .pcb_svg_engine import OverlayProvider, OverlayRequest, OverlayResult
from .pcb_svg_helpers import (
    fab_diagnostics_to_wire,
    fab_page,
    safe_svg_id,
    style_color,
    style_enabled,
)
from .pcb_svg_render_job import PcbSvgRenderJob
from .pcb_svg_virtual_options import build_pcb_svg_virtual_options

_SIDES: dict[str, tuple[Literal["top", "bottom"], str, int, str, str]] = {
    "PIN1_TOP": ("top", "PIN1_TOP", 9006, "pin1-markers-top", "Pin 1 Top"),
    "PIN1_BOTTOM": (
        "bottom",
        "PIN1_BOTTOM",
        9007,
        "pin1-markers-bottom",
        "Pin 1 Bottom",
    ),
    "POLARITY_TOP": ("top", "PIN1_TOP", 9006, "pin1-markers-top", "Pin 1 Top"),
    "POLARITY_BOTTOM": (
        "bottom",
        "PIN1_BOTTOM",
        9007,
        "pin1-markers-bottom",
        "Pin 1 Bottom",
    ),
}

_DATA_ID_RE = re.compile(r'data-id="([^"]+)"')
_DATA_KIND_RE = re.compile(r'data-kind="([^"]+)"')
_TAG_PREFIX_RE = re.compile(r"^pin1\.([^.]+)\.([^.]+)\.(.+?)(?:\.\d+)?$")
_DIRECT_ID_RE = re.compile(r"^pin1\.([^.]+)\.(.+?)(?:\.\d+)?$")
_KNOWN_TAGS = frozenset(
    {"diode_A", "diode_K", "cap_pos", "cap_neg", "pol_pos", "pol_neg", "sym"}
)


def _match_longest_comp_id(rest: str, comp_ids: set[str]) -> str | None:
    matches = [cid for cid in comp_ids if rest.startswith(cid + ".")]
    return max(matches, key=len) if matches else None


def _parse_pin1_item_id(
    item_id: str,
    comp_ids: set[str],
) -> tuple[str, str | None, str] | None:
    """Parse ``pin1.<comp_id>[.<tag>].<pin>[.<stroke_idx>]`` into ``(comp_id, tag, pin)``."""
    if not item_id.startswith("pin1."):
        return None
    rest = item_id[5:]
    matched_comp = _match_longest_comp_id(rest, comp_ids)
    if matched_comp is None:
        m = _TAG_PREFIX_RE.match(item_id)
        if m and m.group(2) in _KNOWN_TAGS:
            return m.group(1), m.group(2), m.group(3)
        m2 = _DIRECT_ID_RE.match(item_id)
        return (m2.group(1), None, m2.group(2)) if m2 else None
    tail = rest[len(matched_comp) + 1 :]
    if "." in tail:
        head, after = tail.split(".", 1)
        if head in _KNOWN_TAGS:
            return matched_comp, head, _strip_stroke_suffix(after)
    return matched_comp, None, _strip_stroke_suffix(tail)


_STROKE_SUFFIX_RE = re.compile(r"^[a-z]?\d+$")


def _strip_stroke_suffix(tail: str) -> str:
    # Text strokes/regions carry trailing ``.s0``, ``.r0``, ``.k0``, or ``.0``;
    # strip that suffix so all strokes of one pad label group into one DOM node.
    if "." in tail:
        base, suffix = tail.rsplit(".", 1)
        if base and _STROKE_SUFFIX_RE.fullmatch(suffix):
            return base
    return tail


def _unique_id(candidate: str, used: set[str]) -> str:
    unique, number = candidate, 1
    while unique in used:
        number += 1
        unique = f"{candidate}-{number}"
    used.add(unique)
    return unique


def _pin1_namespace(designator: str, pin_token: str) -> str:
    return (
        f"pin1-{safe_svg_id(designator or 'component')}"
        f"-{safe_svg_id(pin_token.strip() or 'pad')}"
    )


def _inject_circle_attrs(element: str, extra_attrs: str) -> str:
    if element.endswith("/>"):
        return f"{element[:-2]} {extra_attrs}/>"
    idx = element.find(">")
    if idx >= 0:
        return f"{element[:idx]} {extra_attrs}{element[idx:]}"
    return element


_PIN1_TAG_ROLES: dict[str, tuple[str, str, str]] = {
    "diode_A": ("A-", "pin1-diode-label", ' data-diode-terminal="A"'),
    "diode_K": ("K-", "pin1-diode-label", ' data-diode-terminal="K"'),
    "cap_pos": ("pos-", "pin1-polarity-label", ' data-polarity="+"'),
    "pol_pos": ("pos-", "pin1-polarity-label", ' data-polarity="+"'),
    "cap_neg": ("neg-", "pin1-polarity-label", ' data-polarity="-"'),
    "pol_neg": ("neg-", "pin1-polarity-label", ' data-polarity="-"'),
}


def _group_pin1_elements(
    elements: list[str], comp_ids: set[str]
) -> list[tuple[tuple[str, str | None, str] | None, str, list[str]]]:
    groups: list[tuple[tuple[str, str | None, str] | None, str, list[str]]] = []
    group_index: dict[tuple[str, str | None, str], int] = {}
    for elem in elements:
        id_match = _DATA_ID_RE.search(elem)
        kind_match = _DATA_KIND_RE.search(elem)
        kind = kind_match.group(1) if kind_match else "pin1_marker"
        parsed = (
            _parse_pin1_item_id(html.unescape(id_match.group(1)), comp_ids)
            if id_match
            else None
        )
        if parsed is None:
            groups.append((None, kind, [elem]))
            continue
        idx = group_index.get(parsed)
        if idx is None:
            group_index[parsed] = len(groups)
            groups.append((parsed, kind, [elem]))
        else:
            groups[idx][2].append(elem)
    return groups


def _format_pin1_group(
    key: tuple[str, str | None, str],
    kind: str,
    group_elems: list[str],
    comp_by_id: Mapping[str, object],
    used_ids: set[str],
) -> str:
    comp_id, tag, pin_name = key
    comp = comp_by_id.get(comp_id)
    designator = str(getattr(comp, "designator", comp_id)).strip()
    role = _PIN1_TAG_ROLES.get(tag or "")
    if role is not None:
        pin_token, feature, extra_role = f"{role[0]}{pin_name}", role[1], role[2]
    else:
        pin_token, feature, extra_role = pin_name, "pin1-marker", ""
    dom_id = _unique_id(_pin1_namespace(designator, pin_token), used_ids)
    meta_attrs = (
        f'id="{html.escape(dom_id, quote=True)}" '
        f'data-feature="{feature}" '
        f'data-component-designator="{html.escape(designator, quote=True)}" '
        f'data-pad-designator="{html.escape(pin_name, quote=True)}"'
        f"{extra_role}"
    )
    if (
        len(group_elems) == 1
        and group_elems[0].startswith("<circle ")
        and kind == "pin1_marker"
        and tag is None
        and not is_grid_pad_designator(pin_name)
    ):
        return _inject_circle_attrs(group_elems[0], meta_attrs)
    return f"<g {meta_attrs}>\n" + "\n".join(group_elems) + "\n</g>"


def _pin1_enabled(request: OverlayRequest) -> bool:
    return (
        pcb_svg_virtual_family_enabled(request.session.config, "pin1")
        and style_enabled(request.styles, "pin1_marker")
        and style_enabled(request.styles, "pin1")
    )


def render_pin1_fragments(
    request: OverlayRequest,
    *,
    ensure_schematic_params: Callable[[FabView], None] | None = None,
) -> OverlayResult:
    """Render ``PIN1_TOP`` / ``PIN1_BOTTOM`` (and ``POLARITY_*`` aliases) via
    ``FabView`` / ``svg_virtual_layer_elements``."""
    if not _pin1_enabled(request):
        return OverlayResult()

    styles = request.styles
    session = request.session
    canonical = canonical_virtual_layer_key(request.token) or "PIN1_TOP"
    pin1_style_sec = styles.get("pin1") or styles.get("pin1_marker") or {}
    fallback_color = style_color({"p": dict(pin1_style_sec)}, "p", "#FF0000bb")
    virtual_opts, style_overrides = build_pcb_svg_virtual_options(
        session.config,
        styles,
        view=request.request.view,
        excluded_designators=session.excluded_designators,
        layer_key=canonical,
    )
    if (
        ensure_schematic_params is not None
        and virtual_opts.parameter_source == "pcb_then_schematic"
    ):
        ensure_schematic_params(session.query_view)
    page_opts = replace(
        fab_page(request.context, fallback_color),
        annotate=True,
        virtual_options=virtual_opts,
        virtual_style_overrides=style_overrides,
    )
    raw_diagnostics: list[object] = []
    elements = svg_virtual_layer_elements(
        session.query_view,
        canonical,
        page_opts,
        diagnostics=raw_diagnostics,  # type: ignore[arg-type]
    )
    wire_diagnostics = fab_diagnostics_to_wire(
        raw_diagnostics,  # type: ignore[arg-type]
        layer_token=request.token,
    )
    if not elements:
        return OverlayResult(diagnostics=wire_diagnostics)

    comp_by_id = {c.id: c for c in session.query_view.placements()}
    groups = _group_pin1_elements(elements, set(comp_by_id))
    used_ids: set[str] = set()
    fragments: list[str] = []
    for key, kind, group_elems in groups:
        if key is None:
            fragments.extend(group_elems)
        else:
            fragments.append(_format_pin1_group(key, kind, group_elems, comp_by_id, used_ids))
    return OverlayResult(fragments=tuple(fragments), diagnostics=wire_diagnostics)


def pin1_overlays(job: PcbSvgRenderJob) -> Mapping[str, OverlayProvider]:
    """Return ``PIN1_TOP``, ``PIN1_BOTTOM``, ``POLARITY_TOP``, and ``POLARITY_BOTTOM`` providers."""
    provider = Pin1Overlay(job)
    return {token: provider for token in _SIDES}


class Pin1Overlay:
    """Timed Pin 1 / Polarity overlay provider backed by ``FabView``."""

    def __init__(self, job: PcbSvgRenderJob) -> None:
        self._job = job

    def __call__(self, request: OverlayRequest) -> OverlayResult:
        side = _SIDES[request.token][0]
        with self._job.measure("layer", layer=request.token, side=side) as timing:
            timing["cache"] = "built"
            return render_pin1_fragments(
                request,
                ensure_schematic_params=self._job.ensure_schematic_params,
            )


__all__ = [
    "Pin1Overlay",
    "pin1_overlays",
    "render_pin1_fragments",
]
