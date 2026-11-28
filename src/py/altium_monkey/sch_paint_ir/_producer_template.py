"""Emit admitted embedded template children in their real source boundaries."""

from __future__ import annotations

from ._errors import _record_preparation_diagnostic
from ._diagnostics import SchPaintDiagnostic

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from altium_monkey._sch_source_admission import _SourceAdmission
from altium_monkey.altium_record_sch__component import AltiumSchComponent
from altium_monkey.altium_record_sch__image import AltiumSchImage
from altium_monkey.altium_record_sch__label import AltiumSchLabel
from altium_monkey.altium_record_sch__template import AltiumSchTemplate
from altium_monkey.altium_record_sch__text_frame import AltiumSchTextFrame

from . import generated as dto
from ._producer import SceneBuilder
from ._producer_component import PreparedComponent, emit_owned_component
from ._errors import SchPaintError, SchPaintRenderError
from ._view import SchPaintView
from ._producer_wires import EffectiveJunctionSettings, EffectiveJunctionColors
from ._producer_hotspots import emit_hotspots
from ._producer_images import ImagePainter
from ._producer_label import LabelPainter
from ._producer_parameters import OrdinaryParameters
from ._producer_shapes import DocumentShapeSource, emit_document_shape
from ._producer_textframe import emit_textframe

type TemplateSource = (
    DocumentShapeSource
    | AltiumSchLabel
    | AltiumSchImage
    | AltiumSchTextFrame
    | AltiumSchComponent
)


@dataclass(frozen=True, slots=True)
class PreparedTemplate:
    source: AltiumSchTemplate
    children: tuple[TemplateSource, ...]

    @property
    def painted_source_ids(self) -> frozenset[int]:
        return frozenset((id(self.source), *(id(child) for child in self.children)))


def prepare_template(
    source: AltiumSchTemplate,
    admission: _SourceAdmission,
    qualify: Callable[[object], TemplateSource | None],
    *,
    _svg_diagnostics: list[SchPaintDiagnostic] | None = None,
    _svg_context: str = "",
    _diagnosed_source_ids: set[int] | None = None,
) -> PreparedTemplate:
    children: list[TemplateSource] = []
    for child in admission.children(source, ()):
        try:
            qualified = qualify(child)
        except SchPaintError as error:
            if _svg_diagnostics is None:
                raise
            _record_preparation_diagnostic(
                _svg_diagnostics,
                error,
                child,
                owner=source,
                source_objects=admission.source_objects,
                parents=admission.parent_by_source_id,
                context=_svg_context,
            )
            if _diagnosed_source_ids is not None:
                _diagnosed_source_ids.add(id(child))
            continue
        if qualified is not None:
            children.append(qualified)
    return PreparedTemplate(source, tuple(children))


def emit_template(
    builder: SceneBuilder,
    prepared: PreparedTemplate,
    labels: LabelPainter,
    images: ImagePainter,
    parameters: OrdinaryParameters,
    links: Mapping[int, dto.SourceLink | None],
    *,
    components: Mapping[int, PreparedComponent] | None = None,
    view: SchPaintView | None = None,
    junction_settings: EffectiveJunctionSettings | None = None,
    junction_colors: EffectiveJunctionColors | None = None,
    effective_colors: Mapping[int, int] | None = None,
) -> dict[int, str]:
    """Retain the source boundary, inherited hotspots and native child order."""
    occurrences = {
        id(prepared.source): builder.begin("source", links.get(id(prepared.source)))
    }
    _emit_template_hotspots(builder, prepared, components, view)
    for source in prepared.children:
        if isinstance(source, AltiumSchComponent):
            if components is None or id(source) not in components:
                raise SchPaintRenderError("render", "missing_direct_template_component")
            occurrences.update(
                emit_owned_component(
                    builder,
                    components[id(source)],
                    labels,
                    links,
                    images=images,
                    view=view,
                    junction_settings=junction_settings,
                    junction_colors=junction_colors,
                    effective_colors=effective_colors,
                )
            )
            continue
        if type(source) is AltiumSchLabel and not source.text:
            # The native empty label still resolves its font and bounds, but
            # Altium's geometry group drawing emits no boundary for its empty group.
            _emit_child(builder, source, labels, images, parameters)
            continue
        occurrences[id(source)] = builder.begin("source", links.get(id(source)))
        _emit_child(builder, source, labels, images, parameters)
        builder.end()
    builder.end()
    return occurrences


def _emit_template_hotspots(
    builder: SceneBuilder,
    prepared: PreparedTemplate,
    components: Mapping[int, PreparedComponent] | None,
    view: SchPaintView | None,
) -> None:
    if view is None or not view.hotspots:
        return
    if components is None:
        return
    component = next(
        (
            components.get(id(child))
            for child in prepared.children
            if isinstance(child, AltiumSchComponent)
        ),
        None,
    )
    if component is None:
        # Missing actual component preparation remains the existing emission
        # branch's diagnostic; literal-only templates have no such owner.
        return
    if component.context is None or component.editor_contacts is None:
        raise SchPaintRenderError("render", "missing_direct_template_hotspots")
    if component.context.options.is_metafile:
        return
    # Altium's group drawing paints inherited child-before-self hotspot
    # facts in the Template boundary before it traverses the children.
    emit_hotspots(
        builder,
        component.editor_contacts.hotspot_points(prepared.source),
        area_color=component.area_color,
    )


def _emit_child(
    builder: SceneBuilder,
    source: DocumentShapeSource | AltiumSchLabel | AltiumSchImage | AltiumSchTextFrame,
    labels: LabelPainter,
    images: ImagePainter,
    parameters: OrdinaryParameters,
) -> None:
    if isinstance(source, AltiumSchLabel):
        labels.label(builder, source, display_text=parameters.label_display(source))
    elif isinstance(source, AltiumSchImage):
        images.image(builder, source)
    elif isinstance(source, AltiumSchTextFrame):
        emit_textframe(
            builder, source, labels, display_text=parameters.textframe_display(source)
        )
    else:
        emit_document_shape(builder, source)
