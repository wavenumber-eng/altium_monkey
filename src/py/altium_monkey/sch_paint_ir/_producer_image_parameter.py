"""Prepare and emit an admitted image parameter's selected embedded model."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import cast

from altium_monkey._sch_source_admission import _SourceAdmission
from altium_monkey.altium_record_sch__image import AltiumSchImage
from altium_monkey.altium_record_sch__parameter import AltiumSchImageParameter

from . import generated as dto
from ._errors import SchPaintRenderError
from ._producer import SceneBuilder
from ._producer_images import ImagePainter


@dataclass(frozen=True, slots=True)
class PreparedImageParameter:
    source: AltiumSchImageParameter
    model: AltiumSchImage | None

    @property
    def painted_source_ids(self) -> frozenset[int]:
        if self.model is None:
            return frozenset((id(self.source),))
        return frozenset((id(self.source), id(self.model)))


def prepare_image_parameter(
    source: AltiumSchImageParameter, admission: _SourceAdmission
) -> PreparedImageParameter | None:
    """Select the actual draw-object model, not a copied plain Comment field."""
    if not admission.admits(source):
        return None
    if source.is_hidden:
        return PreparedImageParameter(source, None)
    model = source._model_source(admission)
    if model is None:
        return PreparedImageParameter(source, None)
    if not isinstance(model, AltiumSchImage):
        raise SchPaintRenderError("render", "unsupported_direct_image_parameter_model")
    return PreparedImageParameter(source, model)


def emit_image_parameter(
    builder: SceneBuilder,
    prepared: PreparedImageParameter,
    images: ImagePainter | None,
    links: Mapping[int, dto.SourceLink | None],
) -> dict[int, str]:
    """Use the caller's genuine frame and links for the wrapper and model."""
    if prepared.model is not None and images is None:
        raise SchPaintRenderError("render", "missing_direct_image_context")
    occurrences = {
        id(prepared.source): builder.begin("source", links.get(id(prepared.source)))
    }
    if prepared.model is not None:
        model = prepared.model
        occurrences[id(model)] = builder.begin("source", links.get(id(model)))
        # Altium's image parameter drawing bypasses the selected model's EnableDraw.
        cast("ImagePainter", images).image(builder, model)
        builder.end()
    # Altium's group drawing retains this boundary even for hidden or absent models.
    builder.end()
    return occurrences
