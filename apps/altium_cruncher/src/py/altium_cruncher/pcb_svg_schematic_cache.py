"""Content-addressed disk cache for compiled schematic component parameters.

Avoids re-parsing and re-compiling unchanged ``.SchDoc`` hierarchies on warm
runs when ``parameter_source == "pcb_then_schematic"`` is active, while
preserving exact compiled component parameter resolution and automatic cache
invalidation whenever the project, annotation file, or any schematic changes.
"""

from __future__ import annotations

import hashlib
from importlib.metadata import version
import json
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from altium_monkey.altium_compiled_design_model import AltiumCompiledDesign
    from altium_monkey.fab.view.queries import FabView

    from .pcb_svg_model_cache import PcbSvgModelCache

_CACHE_KIND = "schematic-params"
_PAYLOAD_SCHEMA = "pcb.svg.schematic-params.a0"
_CHUNK_BYTES = 1024 * 1024


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def _collect_schdoc_hashes(
    project: object, project_dir: Path
) -> list[tuple[str, str]] | None:
    """Hash every compile .SchDoc listed by ``project``; None if any is missing."""
    from altium_monkey.altium_prjpcb import host_document_path

    schdocs: list[tuple[str, str]] = []
    seen: set[str] = set()
    for document in project._compile_documents():  # type: ignore[attr-defined]
        raw = str(document.get("path", ""))
        key_name = raw.replace("\\", "/").lower()
        if not key_name.endswith(".schdoc") or key_name in seen:
            continue
        seen.add(key_name)
        resolved = host_document_path(project_dir, raw)
        if not resolved.is_file():
            # Let FabView report missing schematics via its normal diagnostic path.
            return None
        try:
            schdocs.append((key_name, _file_sha256(resolved)))
        except OSError:
            return None
    return schdocs or None


def _project_cache_key(project_path: Path) -> str | None:
    """Content key over the .PrjPcb, all compile .SchDoc files, and .Annotation."""
    from altium_monkey.altium_prjpcb import AltiumPrjPcb

    if not project_path.is_file():
        return None
    try:
        project = AltiumPrjPcb(project_path)
    except Exception:  # noqa: BLE001 - fall back to FabView error handling
        return None
    schdocs = _collect_schdoc_hashes(project, project_path.parent)
    if schdocs is None:
        return None
    annotation_path = project_path.with_suffix(".Annotation")
    try:
        project_sha = _file_sha256(project_path)
        annotation_sha = (
            _file_sha256(annotation_path) if annotation_path.is_file() else None
        )
    except OSError:
        return None
    seed = json.dumps(
        {
            "schema": _PAYLOAD_SCHEMA,
            "monkey": version("altium-monkey"),
            "project": project_sha,
            "annotation": annotation_sha,
            "schdocs": schdocs,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(seed).hexdigest()


def _encode_compiled_design(compiled: AltiumCompiledDesign) -> dict[str, object]:
    """Project only the fields read by SchematicParameterIndex.from_compiled_design."""
    rows: list[dict[str, object]] = []
    for comp in compiled.components:
        constituents = list(getattr(comp, "_constituent_source_unique_id_paths", ()))
        conflicts = [
            [str(key), [[int(part), str(val)] for part, val in entries]]
            for key, entries in getattr(comp, "_multipart_parameter_conflicts", ())
        ]
        rows.append(
            {
                "id": comp.id,
                "physical_designator": comp.physical_designator,
                "display_designator": comp.display_designator,
                "source_unique_id_path": comp.source_unique_id_path,
                "constituent_uids": constituents,
                "parameters": [[str(k), str(v)] for k, v in comp.parameters],
                "multipart_conflicts": conflicts,
                "description": comp.description,
                "value": comp.value,
            }
        )
    return {"schema": _PAYLOAD_SCHEMA, "components": rows}


def _placeholder_compile_options() -> object:
    from altium_monkey.altium_compiled_design_model import AltiumProjectCompileOptions

    return AltiumProjectCompileOptions(
        hierarchy_mode="automatic",
        hierarchy_mode_value=0,
        effective_hierarchy_mode="flat",
        allow_port_net_names=True,
        allow_sheet_entry_net_names=True,
        netlist_single_pin_nets=False,
        append_sheet_number_to_local_nets=False,
        power_port_names_take_priority=False,
        name_nets_hierarchically=False,
        auto_sheet_numbering=False,
        allow_device_sheet_editing=False,
        channel_designator_format="",
        channel_room_naming_style=0,
        channel_room_level_separator="",
        new_indexing_of_sheet_symbols=False,
        reorder_documents_on_compile=False,
        push_eco_to_annotation_file=False,
    )


def _decode_component(raw: object) -> object:
    from altium_monkey.altium_compiled_design_model import AltiumCompiledComponent

    if not isinstance(raw, dict):
        raise ValueError("invalid cached schematic component entry")
    params = tuple((str(pair[0]), str(pair[1])) for pair in raw["parameters"])
    constituents = tuple(str(path) for path in raw["constituent_uids"])
    conflicts = tuple(
        (str(entry[0]), tuple((int(p), str(v)) for p, v in entry[1]))
        for entry in raw["multipart_conflicts"]
    )
    return AltiumCompiledComponent(
        id=str(raw["id"]),
        logical_document_id="",
        physical_document_id="",
        source_object_id="",
        source_unique_id_path=str(raw["source_unique_id_path"]),
        logical_designator=str(raw["physical_designator"]),
        physical_designator=str(raw["physical_designator"]),
        display_designator=str(raw["display_designator"]),
        lib_reference="",
        design_item_id="",
        footprint="",
        component_kind="STANDARD",
        component_kind_value=0,
        include_in_netlist=True,
        exclude_from_bom=False,
        value=str(raw["value"]),
        description=str(raw["description"]),
        parameters=params,
        pin_count=0,
        all_pin_count=0,
        part_count=1,
        current_part_id=1,
        _constituent_source_unique_id_paths=constituents,
        _multipart_parameter_conflicts=conflicts,
    )


def _decode_compiled_design(payload: object) -> AltiumCompiledDesign:
    from altium_monkey.altium_compiled_design_model import (
        COMPILED_DESIGN_SCHEMA,
        AltiumCompiledAnnotationState,
        AltiumCompiledComponent,
        AltiumCompiledDesign,
        AltiumProjectCompileOptions,
    )

    if not isinstance(payload, dict) or payload.get("schema") != _PAYLOAD_SCHEMA:
        raise ValueError("invalid cached schematic parameter schema")
    raw_components = payload.get("components")
    if not isinstance(raw_components, list):
        raise ValueError("invalid cached schematic components list")
    components = tuple(
        cast("AltiumCompiledComponent", _decode_component(row))
        for row in raw_components
    )
    return AltiumCompiledDesign(
        schema=COMPILED_DESIGN_SCHEMA,
        source_path=None,
        options=cast("AltiumProjectCompileOptions", _placeholder_compile_options()),
        annotation=AltiumCompiledAnnotationState(status="cached", path=None),
        logical_documents=(),
        physical_documents=(),
        sheet_symbols=(),
        components=components,
        nets=(),
        diagnostics=(),
    )


def ensure_cached_schematic_params(
    query_view: FabView,
    project_path: Path,
    model_cache: PcbSvgModelCache,
) -> bool:
    """Attach cached compiled schematic parameters to ``query_view`` when available.

    Returns True when compiled schematic parameters were attached (from disk
    cache or after compiling and storing cleanly), or False to let FabView's
    normal loader/diagnostic path handle the project.
    """
    if not hasattr(query_view, "attach_compiled_design"):
        return False
    key = _project_cache_key(project_path)
    if key is None:
        return False
    cached = model_cache.load(_CACHE_KIND, key, _decode_compiled_design)
    if cached is not None:
        query_view.attach_compiled_design(cached)
        return True
    from altium_monkey.altium_design import AltiumDesign
    from altium_monkey.fab.view.schematic_params import _skipped_project_schematics

    try:
        design = AltiumDesign.from_prjpcb(project_path)
        if not design.schdocs or _skipped_project_schematics(design):
            return False
        compiled = design.compile()
    except Exception:  # noqa: BLE001 - never stop; let FabView record diagnostic
        return False
    model_cache.store(_CACHE_KIND, key, _encode_compiled_design(compiled))
    query_view.attach_compiled_design(compiled)
    return True
