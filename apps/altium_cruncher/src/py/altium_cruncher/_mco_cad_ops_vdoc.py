"""Virtual-layer baking MCO operations extracted from ``altium_cruncher_mco_cad_ops``."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Literal, cast

from altium_cruncher.contracts.mco import mco_default

if TYPE_CHECKING:
    from altium_cruncher.altium_cruncher_mco import (
        McoExecutionContext,
        McoOperationResult,
        McoOperationSpec,
    )


def _bake_mutation_paths(
    args: Mapping[str, object],
    context: McoExecutionContext,
) -> object:
    from altium_cruncher import altium_cruncher_mco_cad_ops as ops

    input_file = ops._path_from_arg(args, "input", context)
    output_value = ops._optional_string(args, "output", None)
    output_file = (
        input_file if output_value is None else ops._resolve_path(output_value, context)
    )
    return ops.FileMutationPaths(input_file=input_file, output_file=output_file)


def _parse_bake_target_mapping(raw_key: str, raw_target: Mapping[str, object]) -> object:
    from altium_monkey.fab.virtual import MechanicalLayerTarget

    layer_val = raw_target.get("layer")
    if not isinstance(layer_val, str) or not layer_val.strip():
        raise ValueError(
            f"Target object for {raw_key!r} requires a non-empty 'layer' string"
        )
    name_val = raw_target.get("name")
    if name_val is not None and not isinstance(name_val, str):
        raise ValueError(f"Target object 'name' for {raw_key!r} must be a string")
    pair_val = raw_target.get("pair_with")
    if pair_val is not None and not isinstance(pair_val, str):
        raise ValueError(f"Target object 'pair_with' for {raw_key!r} must be a string")
    return MechanicalLayerTarget(layer=layer_val, name=name_val, pair_with=pair_val)


def _parse_bake_target(raw_key: str, raw_target: object) -> object:
    if isinstance(raw_target, str):
        if not raw_target.strip():
            raise ValueError(
                f"Target mechanical layer for {raw_key!r} must be non-empty"
            )
        return raw_target
    if isinstance(raw_target, Mapping):
        return _parse_bake_target_mapping(raw_key, raw_target)
    raise ValueError(
        f"Target for {raw_key!r} must be a mechanical layer string or object"
    )


def _parse_bake_layer_map(raw: object) -> dict[str, object]:
    from altium_monkey.fab.virtual import canonical_virtual_layer_key

    if not isinstance(raw, Mapping) or not raw:
        raise ValueError("Field 'layer_map' must be a non-empty object")
    parsed: dict[str, object] = {}
    for raw_key, raw_target in raw.items():
        if not isinstance(raw_key, str) or not raw_key.strip():
            raise ValueError("Keys in 'layer_map' must be non-empty strings")
        canonical = canonical_virtual_layer_key(raw_key)
        if canonical is None:
            raise ValueError(f"Unknown virtual layer key in 'layer_map': {raw_key!r}")
        parsed[canonical] = _parse_bake_target(raw_key, raw_target)
    return parsed


def _bake_designator_mode(
    args: Mapping[str, object],
    op: str,
) -> Literal["strokes", "native_text"]:
    from altium_cruncher import altium_cruncher_mco_cad_ops as ops

    raw = ops._optional_string(
        args, "designator_mode", cast("str | None", mco_default(op, "designator_mode"))
    )
    if raw not in ("strokes", "native_text"):
        raise ValueError("Field 'designator_mode' must be 'strokes' or 'native_text'")
    return cast(Literal["strokes", "native_text"], raw)


def _bake_virtual_options_from_args(args: Mapping[str, object]) -> object:
    from altium_cruncher.virtual_layers_config import (
        build_virtual_layer_options,
        resolve_virtual_layer_settings,
    )

    raw_virtual = args.get("virtual_layers")
    if raw_virtual is not None and not isinstance(raw_virtual, Mapping):
        raise ValueError("Field 'virtual_layers' must be an object")
    settings = resolve_virtual_layer_settings(
        cast("Mapping[str, object] | None", raw_virtual)
    )
    return build_virtual_layer_options(settings)


def _serialize_bake_layers(layers: object) -> list[dict[str, object]]:
    return [
        {
            "virtual_key": str(getattr(row, "virtual_key")),
            "mechanical_layer": str(getattr(row, "mechanical_layer")),
            "cleared": int(getattr(row, "cleared")),
            "tracks": int(getattr(row, "tracks")),
            "arcs": int(getattr(row, "arcs")),
            "regions": int(getattr(row, "regions")),
            "texts": int(getattr(row, "texts")),
            "skipped": int(getattr(row, "skipped")),
            "unions_created": int(getattr(row, "unions_created")),
        }
        for row in cast("list[object]", list(cast("tuple[object, ...]", layers)))
    ]


def _serialize_bake_diagnostics(diagnostics: object) -> list[dict[str, object]]:
    import msgspec

    rows: list[dict[str, object]] = []
    for diag in cast("list[object]", list(cast("tuple[object, ...]", diagnostics))):
        raw_source = getattr(diag, "source", None)
        source = None if isinstance(raw_source, msgspec.UnsetType) else raw_source
        row: dict[str, object] = {
            "code": str(getattr(diag, "code", "")),
            "severity": str(getattr(diag, "severity", "warning")),
            "message": str(getattr(diag, "message", "")),
        }
        if source is not None:
            row["source"] = str(source)
        rows.append(row)
    return rows


def _progress_hooks(
    context: McoExecutionContext,
) -> tuple[Callable[[str], None] | None, Callable[[object, float], None] | None]:
    if context.progress_callback is None:
        return None, None
    return (
        lambda msg: context.emit_progress("stage", msg),
        lambda row, sec: context.emit_progress("layer_done", (row, sec)),
    )


def _build_pcbdoc_bake_options(
    args: Mapping[str, object],
    layer_map: Mapping[str, object],
    virtual_options: object,
) -> object:
    from altium_cruncher import altium_cruncher_mco_cad_ops as ops
    from altium_monkey.fab.virtual import (
        BakeVirtualLayersOptions,
        MechanicalLayerTarget,
        VirtualLayerOptions,
    )

    op = "pcbdoc.bake_virtual_layers"
    cutouts_union_name = (
        ops._optional_string(
            args,
            "cutouts_union_name",
            cast("str | None", mco_default(op, "cutouts_union_name")),
        )
        or "Virtual_Cutouts"
    )
    return BakeVirtualLayersOptions(
        layer_map=cast("Mapping[str, str | MechanicalLayerTarget]", layer_map),
        virtual_options=cast(VirtualLayerOptions, virtual_options),
        clear_existing=ops._optional_bool(
            args, "clear_existing", bool(mco_default(op, "clear_existing"))
        ),
        clear_only=ops._optional_bool(args, "clear_only", False),
        remove_cleared_layers=ops._optional_bool(args, "remove_cleared_layers", True),
        set_layer_names=ops._optional_bool(
            args, "set_layer_names", bool(mco_default(op, "set_layer_names"))
        ),
        set_layer_pairs=ops._optional_bool(
            args, "set_layer_pairs", bool(mco_default(op, "set_layer_pairs"))
        ),
        cutouts_union_name=cutouts_union_name,
        union_designators_with_component=ops._optional_bool(
            args,
            "union_designators_with_component",
            bool(mco_default(op, "union_designators_with_component")),
        ),
        designator_mode=_bake_designator_mode(args, op),
    )


def _prepare_bake_fab_view(
    pcbdoc: object,
    project_raw: str | None,
    variant: str | None,
    clear_only: bool,
    context: McoExecutionContext,
) -> object | None:
    from altium_cruncher import altium_cruncher_mco_cad_ops as ops

    if clear_only or project_raw is None:
        return None
    project_path = ops._resolve_path(project_raw, context)
    context.emit_progress("stage", f"Preparing FabView ({project_path.name})...")
    fab_kwargs: dict[str, object] = {"project": str(project_path)}
    if variant is not None:
        fab_kwargs["variant"] = variant
    return getattr(pcbdoc, "fab")(**fab_kwargs).view(geometry="plotted")


def _op_pcbdoc_bake_virtual_layers(
    spec: McoOperationSpec,
    context: McoExecutionContext,
) -> McoOperationResult:
    from altium_cruncher import altium_cruncher_mco_cad_ops as ops
    from altium_monkey.fab.virtual import (
        BakeVirtualLayersOptions,
        bake_virtual_layers_to_pcbdoc,
    )

    paths = cast(ops.FileMutationPaths, _bake_mutation_paths(spec.args, context))
    layer_map = _parse_bake_layer_map(spec.args.get("layer_map"))
    virtual_options = _bake_virtual_options_from_args(spec.args)
    project_raw = ops._optional_string(spec.args, "project", None)
    variant = ops._optional_string(spec.args, "variant", None)
    bake_options = cast(
        BakeVirtualLayersOptions,
        _build_pcbdoc_bake_options(spec.args, layer_map, virtual_options),
    )
    if context.dry_run:
        return ops._dry_run_result(
            spec,
            paths,
            {
                "layers": [],
                "total_cleared": 0,
                "total_written": 0,
                "unions_created": 0,
                "warnings": [],
                "diagnostics": [],
            },
        )

    context.emit_progress("stage", f"Loading {paths.input_file.name}...")
    pcbdoc = ops._open_pcbdoc_for_mutation(paths, context)
    fab_view = _prepare_bake_fab_view(
        pcbdoc, project_raw, variant, bake_options.clear_only, context
    )
    on_stage, on_layer_done = _progress_hooks(context)
    report = bake_virtual_layers_to_pcbdoc(
        pcbdoc,
        fab_view=fab_view,  # type: ignore[arg-type]
        variant=variant if fab_view is None else None,
        options=bake_options,
        on_stage=on_stage,
        on_layer_done=on_layer_done,
    )
    ops._mark_pcbdoc_dirty(context, paths)
    return ops._success_result(
        spec,
        paths,
        {
            "layers": _serialize_bake_layers(report.layers),
            "total_cleared": report.total_cleared,
            "total_written": report.total_written,
            "unions_created": report.unions_created,
            "layers_removed": list(report.layers_removed),
            "warnings": list(report.warnings),
            "diagnostics": _serialize_bake_diagnostics(report.diagnostics),
        },
    )


def _parse_pcblib_footprints_arg(raw_footprints: object) -> list[str] | None:
    if raw_footprints is None:
        return None
    if not isinstance(raw_footprints, list) or any(
        not isinstance(item, str) or not item for item in raw_footprints
    ):
        raise ValueError("Field 'footprints' must be an array of non-empty strings")
    return list(raw_footprints)


def _op_pcblib_bake_virtual_layers(
    spec: McoOperationSpec,
    context: McoExecutionContext,
) -> McoOperationResult:
    from altium_cruncher import altium_cruncher_mco_cad_ops as ops
    from altium_monkey.fab.virtual import (
        BakeVirtualLayersOptions,
        MechanicalLayerTarget,
        VirtualLayerOptions,
        bake_virtual_layers_to_pcblib,
    )

    op = "pcblib.bake_virtual_layers"
    paths = cast(ops.FileMutationPaths, _bake_mutation_paths(spec.args, context))
    layer_map = _parse_bake_layer_map(spec.args.get("layer_map"))
    virtual_options = cast(
        VirtualLayerOptions, _bake_virtual_options_from_args(spec.args)
    )
    footprints = _parse_pcblib_footprints_arg(spec.args.get("footprints"))
    bake_options = BakeVirtualLayersOptions(
        layer_map=cast("Mapping[str, str | MechanicalLayerTarget]", layer_map),
        virtual_options=virtual_options,
        clear_existing=ops._optional_bool(
            spec.args, "clear_existing", bool(mco_default(op, "clear_existing"))
        ),
        clear_only=ops._optional_bool(spec.args, "clear_only", False),
        remove_cleared_layers=ops._optional_bool(
            spec.args, "remove_cleared_layers", True
        ),
        set_layer_names=ops._optional_bool(
            spec.args, "set_layer_names", bool(mco_default(op, "set_layer_names"))
        ),
        set_layer_pairs=ops._optional_bool(
            spec.args, "set_layer_pairs", bool(mco_default(op, "set_layer_pairs"))
        ),
        designator_mode=_bake_designator_mode(spec.args, op),
    )

    if context.dry_run:
        return ops._dry_run_result(
            spec,
            paths,
            {
                "footprints_processed": 0,
                "layers": [],
                "total_cleared": 0,
                "total_written": 0,
                "warnings": [],
            },
        )

    context.emit_progress("stage", f"Loading {paths.input_file.name}...")
    pcblib = ops._open_pcblib_for_mutation(paths, context)
    on_stage, on_layer_done = _progress_hooks(context)
    report = bake_virtual_layers_to_pcblib(
        pcblib,
        footprints=footprints,
        options=bake_options,
        on_stage=on_stage,
        on_layer_done=on_layer_done,
    )
    ops._mark_pcblib_dirty(context, paths)
    return ops._success_result(
        spec,
        paths,
        {
            "footprints_processed": report.footprints_processed,
            "layers": _serialize_bake_layers(report.layers),
            "total_cleared": report.total_cleared,
            "total_written": report.total_written,
            "layers_removed": list(report.layers_removed),
            "warnings": list(report.warnings),
        },
    )
