"""``acr vdoc`` - bake FabView virtual layers onto Altium mechanical layers.

Executes ``pcbdoc.bake_virtual_layers`` or ``pcblib.bake_virtual_layers`` via
the Monkey Change Order (MCO) engine. By default creates a ``<input>.bak``
backup and updates the target file in place; pass ``-o/--output`` to write to a
separate file instead.
"""

from __future__ import annotations

import argparse
import configparser
import shutil
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Literal, cast

from altium_cruncher._cruncher_console import CruncherUI
from altium_cruncher.altium_cruncher_fab_config import (
    FAB_CONFIG_FILENAME,
    BakeToPcbdocSettings,
    FabSettings,
    FontOverrides,
    VirtualLayerSettings,
    fab_settings,
    load_fab_config,
)
from altium_cruncher.altium_cruncher_mco import (
    MCO_SCHEMA,
    McoExecutionContext,
    execute_mco,
)
from altium_cruncher.altium_cruncher_vdoc_config import (
    DEFAULT_VDOC_LAYER_MAP,
    DEFAULT_VDOC_PCBDOC_LAYERS,
    DEFAULT_VDOC_PCBLIB_LAYERS,
    VDOC_CONFIG_FILENAME,
    VDOC_CONFIG_SCHEMA,
    VdocConfig,
    load_vdoc_config,
    write_default_vdoc_config,
)
from altium_cruncher.config_json import load_json_config
from altium_cruncher.project_discovery import discover_project
from altium_cruncher.virtual_layers_config import (
    deep_merge_mappings,
    normalize_virtual_layer_raw,
    resolve_virtual_layer_settings,
    virtual_settings_to_raw_dict,
)

_PRJPCB_SUFFIX = ".prjpcb"
_PCBDOC_SUFFIX = ".pcbdoc"
_PCBLIB_SUFFIX = ".pcblib"


def _split_csv_args(values: Sequence[str] | None) -> list[str]:
    items: list[str] = []
    if not values:
        return items
    for raw in values:
        for piece in raw.split(","):
            cleaned = piece.strip()
            if cleaned:
                items.append(cleaned)
    return items


def _parse_map_args(values: Sequence[str] | None) -> dict[str, str]:
    from altium_monkey.fab.virtual import canonical_virtual_layer_key

    mapping: dict[str, str] = {}
    for token in _split_csv_args(values):
        if "=" not in token:
            raise ValueError(
                f"Invalid --map entry {token!r}; expected KEY=MECHANICAL_N"
            )
        raw_key, raw_target = token.split("=", 1)
        raw_key = raw_key.strip()
        raw_target = raw_target.strip()
        if not raw_key or not raw_target:
            raise ValueError(
                f"Invalid --map entry {token!r}; both key and layer are required"
            )
        canonical = canonical_virtual_layer_key(raw_key)
        if canonical is None:
            raise ValueError(f"Unknown virtual layer key in --map: {raw_key!r}")
        mapping[canonical] = raw_target
    return mapping


def _canonicalize_layer_filter(cli_layers: Sequence[str]) -> list[str]:
    from altium_monkey.fab.virtual import canonical_virtual_layer_key

    canonical_filter: list[str] = []
    for raw in cli_layers:
        canonical = canonical_virtual_layer_key(raw)
        if canonical is None:
            raise ValueError(f"Unknown virtual layer key in --layers: {raw!r}")
        if canonical not in canonical_filter:
            canonical_filter.append(canonical)
    return canonical_filter


def _canonicalize_config_layer_map(config_layers: Mapping[str, str]) -> dict[str, str]:
    from altium_monkey.fab.virtual import canonical_virtual_layer_key

    config_map: dict[str, str] = {}
    for raw_key, target in config_layers.items():
        canonical = canonical_virtual_layer_key(raw_key)
        if canonical is None:
            raise ValueError(f"Unknown virtual layer key in config: {raw_key!r}")
        config_map[canonical] = target
    return config_map


def _resolve_layer_map(
    *,
    is_pcblib: bool,
    cli_map: Mapping[str, str],
    cli_layers: Sequence[str],
    config_layers: Mapping[str, str],
) -> dict[str, str]:
    canonical_filter = _canonicalize_layer_filter(cli_layers)
    config_map = _canonicalize_config_layer_map(config_layers)
    if canonical_filter:
        result: dict[str, str] = {}
        for key in canonical_filter:
            target = (
                cli_map.get(key)
                or config_map.get(key)
                or DEFAULT_VDOC_LAYER_MAP.get(key)
            )
            if target is None:
                raise ValueError(f"No mechanical layer mapping for {key!r}")
            result[key] = target
        return result
    if cli_map:
        return dict(cli_map)
    if config_map:
        return dict(config_map)
    default_keys = (
        DEFAULT_VDOC_PCBLIB_LAYERS if is_pcblib else DEFAULT_VDOC_PCBDOC_LAYERS
    )
    return {key: DEFAULT_VDOC_LAYER_MAP[key] for key in default_keys}


def _listed_prjpcb_boards(project: Path) -> list[Path]:
    from altium_monkey.altium_prjpcb import AltiumPrjPcb

    try:
        documents = AltiumPrjPcb(project).documents
    except (OSError, ValueError, configparser.Error) as error:
        raise ValueError(f"{project}: {type(error).__name__}: {error}") from error
    return [
        (project.parent / document["path"].replace("\\", "/")).resolve()
        for document in documents
        if document["path"].lower().endswith(_PCBDOC_SUFFIX)
    ]


def _vdoc_config_from_fab_bake(bake: BakeToPcbdocSettings) -> VdocConfig:
    defaults = VdocConfig()
    return VdocConfig(
        layers=dict(bake.layers) if bake.layers else dict(defaults.layers),
        pcblib_layers=dict(bake.layers)
        if bake.layers
        else dict(defaults.pcblib_layers),
        backup=bake.backup,
        clear_existing=bake.clear_existing,
        set_layer_names=bake.set_layer_names,
        set_layer_pairs=bake.set_layer_pairs,
        designator_mode=bake.designator_mode,
        cutouts_union_name=bake.cutouts_union_name,
        union_designators_with_component=bake.union_designators_with_component,
    )


def _is_fab_config_payload(data: object) -> bool:
    if not isinstance(data, Mapping):
        return False
    schema = data.get("schema")
    if isinstance(schema, str) and schema.startswith("fab_config"):
        return True
    if schema == VDOC_CONFIG_SCHEMA:
        return False
    return "bake_to_pcbdoc" in data or "gerbers" in data or "ipc2581" in data


def _load_sibling_fab_settings(
    input_path: Path,
) -> tuple[FabSettings | None, Path | None]:
    sibling = input_path.parent / FAB_CONFIG_FILENAME
    if not sibling.is_file():
        return None, None
    authored = load_fab_config(sibling)
    return fab_settings(authored, sibling.parent, FontOverrides(), Path.cwd()), sibling


def _resolve_vdoc_configs(
    *,
    explicit_config: Path | None,
    input_path: Path,
    dry_run: bool,
) -> tuple[VdocConfig, Path | None, bool, VirtualLayerSettings, Path | None]:
    """Resolve effective ``VdocConfig`` and inherited ``VirtualLayerSettings``.

    Returns ``(vdoc_cfg, vdoc_cfg_path, created_config, virtual_settings, fab_cfg_path)``.
    """
    sibling_fab, sibling_fab_path = _load_sibling_fab_settings(input_path)
    base_virtual = (
        sibling_fab.virtual_layers
        if sibling_fab is not None
        else VirtualLayerSettings()
    )

    if explicit_config is not None:
        cfg_path = explicit_config.resolve()
        if not cfg_path.is_file():
            raise FileNotFoundError(f"Config file not found: {cfg_path}")
        raw_payload = load_json_config(cfg_path)
        if _is_fab_config_payload(raw_payload):
            authored = load_fab_config(cfg_path)
            resolved_fab = fab_settings(
                authored, cfg_path.parent, FontOverrides(), Path.cwd()
            )
            return (
                _vdoc_config_from_fab_bake(resolved_fab.bake_to_pcbdoc),
                cfg_path,
                False,
                resolved_fab.virtual_layers,
                cfg_path,
            )
        return (
            load_vdoc_config(cfg_path),
            cfg_path,
            False,
            base_virtual,
            sibling_fab_path,
        )

    sibling_vdoc = input_path.parent / VDOC_CONFIG_FILENAME
    if sibling_vdoc.is_file():
        return (
            load_vdoc_config(sibling_vdoc),
            sibling_vdoc,
            False,
            base_virtual,
            sibling_fab_path,
        )

    if sibling_fab is not None and sibling_fab.bake_to_pcbdoc.layers:
        return (
            _vdoc_config_from_fab_bake(sibling_fab.bake_to_pcbdoc),
            sibling_fab_path,
            False,
            base_virtual,
            sibling_fab_path,
        )

    if not dry_run:
        created_path = write_default_vdoc_config(sibling_vdoc, force=False)
        return (
            load_vdoc_config(created_path),
            created_path,
            True,
            base_virtual,
            sibling_fab_path,
        )

    return VdocConfig(), None, False, base_virtual, sibling_fab_path


def _merge_virtual_layer_dict(
    base_settings: VirtualLayerSettings,
    overrides: Mapping[str, object] | None,
) -> dict[str, object]:
    base_raw = virtual_settings_to_raw_dict(base_settings)
    if not overrides:
        return base_raw
    merged = deep_merge_mappings(base_raw, normalize_virtual_layer_raw(overrides))
    return virtual_settings_to_raw_dict(resolve_virtual_layer_settings(merged))


def _format_collision_counts(counts_by_kind: Mapping[str, int]) -> str:
    parts = [f"{kind}={count}" for kind, count in counts_by_kind.items() if count > 0]
    return ", ".join(parts) if parts else "0"


def _check_layer_collisions(
    *,
    target_path: Path,
    is_pcblib: bool,
    layer_map: Mapping[str, str],
    set_layer_names: bool,
    footprints: Sequence[str],
    force: bool,
    ui: CruncherUI,
) -> bool:
    """Return True if baking may proceed, or False if blocked by occupied layers."""
    from altium_monkey.altium_pcbdoc import AltiumPcbDoc
    from altium_monkey.altium_pcblib import AltiumPcbLib
    from altium_monkey.fab.virtual import (
        BakeVirtualLayersOptions,
        detect_mechanical_layer_collisions,
    )

    doc_or_lib = (
        AltiumPcbLib.from_file(target_path)
        if is_pcblib
        else AltiumPcbDoc.from_file(target_path)
    )
    collisions = detect_mechanical_layer_collisions(
        doc_or_lib,
        BakeVirtualLayersOptions(
            layer_map=dict(layer_map),
            set_layer_names=set_layer_names,
        ),
        footprints=footprints or None,
    )
    if not collisions:
        return True

    rows = [
        [
            c.mechanical_layer,
            c.virtual_key,
            c.current_name,
            f"{c.total_primitives} ({_format_collision_counts(c.counts_by_kind)})",
        ]
        for c in collisions
    ]
    if force:
        ui.step_warn(
            "Layer collision (--force)",
            f"overwriting {len(collisions)} occupied mechanical layer(s) in {target_path.name}",
        )
        ui.table(
            ["LAYER", "VIRTUAL KEY", "CURRENT NAME", "EXISTING"],
            rows,
            col_colors={0: "yellow", 1: "cyan", 2: "dim", 3: "yellow"},
        )
        return True

    ui.step_err(
        "Occupied mechanical layer(s)",
        f"{len(collisions)} target layer(s) in {target_path.name} already hold non-virtual primitives",
    )
    ui.table(
        ["LAYER", "VIRTUAL KEY", "CURRENT NAME", "EXISTING"],
        rows,
        col_colors={0: "red", 1: "cyan", 2: "dim", 3: "yellow"},
    )
    ui.step_info(
        "How to fix",
        f"Edit {VDOC_CONFIG_FILENAME} to remap colliding layers (up to MECHANICAL53), "
        "or re-run with --force to overwrite them.",
    )
    return False


def _resolve_backup_path(
    input_file: Path,
    *,
    backup_path_arg: Path | None,
) -> Path:
    if backup_path_arg is not None:
        return backup_path_arg.resolve()
    return input_file.with_name(input_file.name + ".bak")


def _emit_layer_report_line(
    ui: CruncherUI,
    *,
    virtual_key: str,
    mechanical_layer: str,
    tracks: int,
    arcs: int,
    regions: int,
    texts: int,
    cleared: int,
    clear_only: bool,
    elapsed_s: float | None = None,
) -> None:
    if clear_only:
        detail = f"{cleared} cleared"
    else:
        written = tracks + arcs + regions + texts
        detail = (
            f"{written} written ({tracks}T/{arcs}A/{regions}R/{texts}txt), "
            f"{cleared} cleared"
        )
    ui.step_ok(
        virtual_key,
        detail,
        target=mechanical_layer,
        elapsed_s=elapsed_s,
    )


def _emit_bake_diagnostics(
    ui: CruncherUI,
    warnings: Sequence[str],
    diagnostics: Sequence[Mapping[str, object]],
) -> None:
    """Emit warning lines and concise info summaries for schematic-backup diagnostics."""
    for warning in warnings:
        ui.step_warn("Warning", warning)
    fallback_count = sum(
        1
        for row in diagnostics
        if str(row.get("code", "")) == "sch_param_fallback_used"
    )
    if fallback_count > 0:
        ui.step_info(
            "Schematic fallback",
            f"{fallback_count} unsynced parameter(s) resolved from .SchDoc backup "
            "(run Update PCB Document to synchronize)",
        )
    mismatch_count = sum(
        1
        for row in diagnostics
        if str(row.get("code", "")) == "sch_param_pcb_sch_mismatch"
    )
    if mismatch_count > 0:
        ui.step_info(
            "PCB/SchDoc drift",
            f"{mismatch_count} parameter(s) differ between .PcbDoc and .SchDoc (.PcbDoc used)",
        )


def _maybe_create_vdoc_backup(
    input_path: Path,
    output_path: Path,
    *,
    dry_run: bool,
    no_backup: bool,
    config_backup: bool,
    backup_path_arg: Path | None,
    ui: CruncherUI,
) -> bool:
    in_place = output_path.resolve() == input_path.resolve()
    if in_place and not dry_run and not no_backup and config_backup:
        backup_dest = _resolve_backup_path(input_path, backup_path_arg=backup_path_arg)
        backup_dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(input_path, backup_dest)
        ui.step_info("Backup", str(backup_dest))
    return in_place


def _execute_vdoc_bake_mco(
    *,
    op_id: str,
    op_name: str,
    op_args: dict[str, object],
    work_dir: Path,
    output_name: str,
    clear_only: bool,
    dry_run: bool,
    ui: CruncherUI,
) -> tuple[object, bool, float]:
    if clear_only:
        label = "Previewing virtual layer clear" if dry_run else "Clearing virtual layers"
        verb = "from"
    else:
        label = "Previewing virtual layers" if dry_run else "Baking virtual layers"
        verb = "into"
    started = time.perf_counter()
    streamed_any = False
    with ui.spinner(f"{label} {verb} {output_name}...") as spin:

        def _on_progress(event: str, payload: object) -> None:
            nonlocal streamed_any
            if event == "stage" and isinstance(payload, str):
                spin.update(payload)
            elif event == "layer_done" and isinstance(payload, tuple) and len(payload) == 2:
                rep, layer_elapsed = payload
                streamed_any = True
                _emit_layer_report_line(
                    ui,
                    virtual_key=str(getattr(rep, "virtual_key", "")),
                    mechanical_layer=str(getattr(rep, "mechanical_layer", "")),
                    tracks=int(getattr(rep, "tracks", 0)),
                    arcs=int(getattr(rep, "arcs", 0)),
                    regions=int(getattr(rep, "regions", 0)),
                    texts=int(getattr(rep, "texts", 0)),
                    cleared=int(getattr(rep, "cleared", 0)),
                    clear_only=clear_only,
                    elapsed_s=float(layer_elapsed),
                )

        mco_result = execute_mco(
            {
                "schema": MCO_SCHEMA,
                "operations": [{"id": op_id, "op": op_name, "args": op_args}],
            },
            McoExecutionContext(
                work_dir=work_dir,
                dry_run=dry_run,
                progress_callback=_on_progress,
            ),
        )
    return mco_result, streamed_any, time.perf_counter() - started


def _emit_unstreamed_bake_rows(
    ui: CruncherUI,
    layers: Sequence[Mapping[str, object]],
    *,
    clear_only: bool,
) -> None:
    for row in layers:
        _emit_layer_report_line(
            ui,
            virtual_key=str(row.get("virtual_key", "")),
            mechanical_layer=str(row.get("mechanical_layer", "")),
            tracks=int(cast(int, row.get("tracks", 0))),
            arcs=int(cast(int, row.get("arcs", 0))),
            regions=int(cast(int, row.get("regions", 0))),
            texts=int(cast(int, row.get("texts", 0))),
            cleared=int(cast(int, row.get("cleared", 0))),
            clear_only=clear_only,
        )


def _report_vdoc_bake_result(
    ui: CruncherUI,
    *,
    input_name: str,
    output_name: str,
    mco_result: object,
    streamed_any: bool,
    elapsed: float,
    clear_only: bool,
    dry_run: bool,
    is_pcblib: bool,
) -> bool:
    if not getattr(mco_result, "ok"):
        last = getattr(mco_result, "results")[-1]
        ui.step_err(input_name, last.error or last.message)
        return False
    outputs = cast(dict[str, object], getattr(mco_result, "results")[0].outputs)
    if not streamed_any:
        _emit_unstreamed_bake_rows(
            ui,
            cast(list[dict[str, object]], outputs.get("layers", [])),
            clear_only=clear_only,
        )
    _emit_bake_diagnostics(
        ui,
        cast(list[str], outputs.get("warnings", [])),
        cast(list[dict[str, object]], outputs.get("diagnostics", [])),
    )
    summary_text = _format_vdoc_bake_summary(
        outputs, clear_only=clear_only, is_pcblib=is_pcblib
    )
    mode_badge = "dry-run" if dry_run else ("cleared" if clear_only else "")
    ui.step_ok(output_name, summary_text, elapsed_s=elapsed, badge=mode_badge)
    return True


def _format_vdoc_bake_summary(
    outputs: Mapping[str, object],
    *,
    clear_only: bool,
    is_pcblib: bool,
) -> str:
    layers_removed = cast(list[str], outputs.get("layers_removed", []))
    removed_suffix = f", {len(layers_removed)} layer(s) hidden" if layers_removed else ""
    total_written = int(cast(int, outputs.get("total_written", 0)))
    total_cleared = int(cast(int, outputs.get("total_cleared", 0)))
    if is_pcblib:
        fp_count = int(cast(int, outputs.get("footprints_processed", 0)))
        if clear_only:
            return f"{fp_count} footprints, {total_cleared} primitives cleared{removed_suffix}"
        return f"{fp_count} footprints, {total_written} primitives written, {total_cleared} cleared"
    if clear_only:
        return f"{total_cleared} primitives cleared{removed_suffix}"
    unions = int(cast(int, outputs.get("unions_created", 0)))
    return f"{total_written} primitives written, {total_cleared} cleared, {unions} unions"


def _bake_single_pcbdoc(
    *,
    pcbdoc_path: Path,
    project_path: Path | None,
    output_path: Path,
    layer_map: Mapping[str, str],
    virtual_layers_raw: Mapping[str, object],
    vdoc_cfg: VdocConfig,
    variant: str | None,
    designator_mode: Literal["strokes", "native_text"],
    clear_existing: bool,
    clear_only: bool,
    remove_cleared_layers: bool,
    set_layer_names: bool,
    set_layer_pairs: bool,
    dry_run: bool,
    no_backup: bool,
    backup_path_arg: Path | None,
    force: bool,
    ui: CruncherUI,
) -> bool:
    if (clear_existing or clear_only) and not _check_layer_collisions(
        target_path=pcbdoc_path,
        is_pcblib=False,
        layer_map=layer_map,
        set_layer_names=set_layer_names,
        footprints=(),
        force=force,
        ui=ui,
    ):
        return False

    in_place = _maybe_create_vdoc_backup(
        pcbdoc_path,
        output_path,
        dry_run=dry_run,
        no_backup=no_backup,
        config_backup=vdoc_cfg.backup,
        backup_path_arg=backup_path_arg,
        ui=ui,
    )
    op_args: dict[str, object] = {
        "input": str(pcbdoc_path),
        "layer_map": dict(layer_map),
        "virtual_layers": dict(virtual_layers_raw),
        "clear_existing": True if clear_only else clear_existing,
        "clear_only": clear_only,
        "remove_cleared_layers": remove_cleared_layers,
        "set_layer_names": set_layer_names,
        "set_layer_pairs": set_layer_pairs,
        "cutouts_union_name": vdoc_cfg.cutouts_union_name,
        "union_designators_with_component": vdoc_cfg.union_designators_with_component,
        "designator_mode": designator_mode,
    }
    if not in_place:
        op_args["output"] = str(output_path)
    if project_path is not None:
        op_args["project"] = str(project_path)
    if variant:
        op_args["variant"] = variant

    mco_result, streamed_any, elapsed = _execute_vdoc_bake_mco(
        op_id="vdoc_bake_pcbdoc",
        op_name="pcbdoc.bake_virtual_layers",
        op_args=op_args,
        work_dir=pcbdoc_path.parent,
        output_name=output_path.name,
        clear_only=clear_only,
        dry_run=dry_run,
        ui=ui,
    )
    return _report_vdoc_bake_result(
        ui,
        input_name=pcbdoc_path.name,
        output_name=output_path.name,
        mco_result=mco_result,
        streamed_any=streamed_any,
        elapsed=elapsed,
        clear_only=clear_only,
        dry_run=dry_run,
        is_pcblib=False,
    )


def _bake_pcblib(
    *,
    pcblib_path: Path,
    output_path: Path,
    footprints: Sequence[str],
    layer_map: Mapping[str, str],
    virtual_layers_raw: Mapping[str, object],
    vdoc_cfg: VdocConfig,
    designator_mode: Literal["strokes", "native_text"],
    clear_existing: bool,
    clear_only: bool,
    remove_cleared_layers: bool,
    set_layer_names: bool,
    set_layer_pairs: bool,
    dry_run: bool,
    no_backup: bool,
    backup_path_arg: Path | None,
    force: bool,
    ui: CruncherUI,
) -> bool:
    if (clear_existing or clear_only) and not _check_layer_collisions(
        target_path=pcblib_path,
        is_pcblib=True,
        layer_map=layer_map,
        set_layer_names=set_layer_names,
        footprints=footprints,
        force=force,
        ui=ui,
    ):
        return False

    in_place = _maybe_create_vdoc_backup(
        pcblib_path,
        output_path,
        dry_run=dry_run,
        no_backup=no_backup,
        config_backup=vdoc_cfg.backup,
        backup_path_arg=backup_path_arg,
        ui=ui,
    )
    op_args: dict[str, object] = {
        "input": str(pcblib_path),
        "layer_map": dict(layer_map),
        "virtual_layers": dict(virtual_layers_raw),
        "clear_existing": True if clear_only else clear_existing,
        "clear_only": clear_only,
        "remove_cleared_layers": remove_cleared_layers,
        "set_layer_names": set_layer_names,
        "set_layer_pairs": set_layer_pairs,
        "designator_mode": designator_mode,
    }
    if not in_place:
        op_args["output"] = str(output_path)
    if footprints:
        op_args["footprints"] = list(footprints)

    mco_result, streamed_any, elapsed = _execute_vdoc_bake_mco(
        op_id="vdoc_bake_pcblib",
        op_name="pcblib.bake_virtual_layers",
        op_args=op_args,
        work_dir=pcblib_path.parent,
        output_name=output_path.name,
        clear_only=clear_only,
        dry_run=dry_run,
        ui=ui,
    )
    return _report_vdoc_bake_result(
        ui,
        input_name=pcblib_path.name,
        output_name=output_path.name,
        mco_result=mco_result,
        streamed_any=streamed_any,
        elapsed=elapsed,
        clear_only=clear_only,
        dry_run=dry_run,
        is_pcblib=True,
    )


def _cmd_init_vdoc_config(args: argparse.Namespace, ui: CruncherUI) -> int:
    explicit_config_raw = getattr(args, "config", None)
    raw_input = getattr(args, "input", None)
    if explicit_config_raw:
        target = Path(explicit_config_raw).resolve()
    elif raw_input is not None:
        in_path = Path(raw_input).resolve()
        target = (
            (in_path / VDOC_CONFIG_FILENAME)
            if in_path.is_dir()
            else (in_path.parent / VDOC_CONFIG_FILENAME)
        )
    else:
        target = (Path.cwd() / VDOC_CONFIG_FILENAME).resolve()

    force_config = bool(getattr(args, "force_config", False)) or bool(
        getattr(args, "force", False)
    )
    try:
        written = write_default_vdoc_config(target, force=force_config)
    except FileExistsError as error:
        ui.step_err("Config exists", f"{error} (pass --force-config to overwrite)")
        return 1
    ui.step_ok("Config template", str(written))
    return 0


def _resolve_vdoc_input_path(args: argparse.Namespace, ui: CruncherUI) -> Path | None:
    raw_input = getattr(args, "input", None)
    try:
        input_path = (
            discover_project(Path.cwd()).resolve()
            if raw_input is None
            else Path(raw_input).resolve()
        )
    except ValueError as error:
        ui.step_err("Input", str(error))
        return None
    if not input_path.is_file():
        ui.step_err("Input not found", str(input_path))
        return None
    if input_path.suffix.lower() not in {_PRJPCB_SUFFIX, _PCBDOC_SUFFIX, _PCBLIB_SUFFIX}:
        ui.step_err(
            "Unsupported input",
            f"{input_path.name} (expected .PrjPcb, .PcbDoc, or .PcbLib)",
        )
        return None
    return input_path


def _resolve_vdoc_boards(
    input_path: Path,
    output_arg: Path | None,
    ui: CruncherUI,
) -> tuple[list[Path], Path | None] | None:
    if input_path.suffix.lower() != _PRJPCB_SUFFIX:
        from altium_monkey.fab import find_board_project

        return [input_path], find_board_project(input_path).project
    try:
        boards = [p for p in _listed_prjpcb_boards(input_path) if p.is_file()]
    except ValueError as error:
        ui.step_err("Project", str(error))
        return None
    if not boards:
        ui.step_err("Project", f"{input_path.name} lists no existing .PcbDoc")
        return None
    if output_arg is not None and len(boards) > 1:
        ui.step_err(
            "Output",
            "-o/--output cannot target a single file when a project has multiple boards",
        )
        return None
    return boards, input_path


def _resolve_vdoc_runtime_flags(
    args: argparse.Namespace, vdoc_cfg: VdocConfig
) -> dict[str, object]:
    designator_mode_arg = getattr(args, "designator_mode", None)
    clear_only = bool(getattr(args, "clear", False))
    no_clear = bool(getattr(args, "no_clear", False))
    output_arg_raw = getattr(args, "output", None)
    backup_path_raw = getattr(args, "backup_path", None)
    return {
        "designator_mode": (
            cast(Literal["strokes", "native_text"], designator_mode_arg)
            if designator_mode_arg is not None
            else vdoc_cfg.designator_mode
        ),
        "clear_only": clear_only,
        "remove_cleared_layers": not bool(getattr(args, "keep_layers", False)),
        "clear_existing": True if clear_only else (False if no_clear else vdoc_cfg.clear_existing),
        "set_layer_names": False if getattr(args, "no_layer_names", False) else vdoc_cfg.set_layer_names,
        "set_layer_pairs": False if getattr(args, "no_layer_pairs", False) else vdoc_cfg.set_layer_pairs,
        "no_backup": bool(getattr(args, "no_backup", False)),
        "force": bool(getattr(args, "force", False)),
        "output_arg": Path(output_arg_raw).resolve() if output_arg_raw else None,
        "backup_path_arg": Path(backup_path_raw) if backup_path_raw else None,
        "variant": getattr(args, "variant", None),
    }


def _emit_vdoc_header(
    ui: CruncherUI,
    input_path: Path,
    *,
    clear_only: bool,
    config_path: Path | None,
    created_config: bool,
    fab_cfg_path: Path | None,
) -> None:
    ui.section("Virtual Document Clear" if clear_only else "Virtual Document Bake", input_path.name)
    if config_path is not None:
        ui.step_info("Config (created)" if created_config else "Config", str(config_path))
    if not clear_only and fab_cfg_path is not None and fab_cfg_path != config_path:
        ui.step_info("Virtual opts", str(fab_cfg_path))


def _load_vdoc_invocation(
    args: argparse.Namespace,
    input_path: Path,
    dry_run: bool,
    ui: CruncherUI,
) -> tuple[VdocConfig, Path | None, bool, Path | None, dict[str, str], dict[str, object], list[str]] | None:
    explicit_config_raw = getattr(args, "config", None)
    explicit_config = Path(explicit_config_raw) if explicit_config_raw else None
    try:
        vdoc_cfg, config_path, created_config, base_virtual, fab_cfg_path = _resolve_vdoc_configs(
            explicit_config=explicit_config, input_path=input_path, dry_run=dry_run
        )
        cli_map = _parse_map_args(getattr(args, "map", None))
        cli_layers = _split_csv_args(getattr(args, "layers", None))
        cli_footprints = _split_csv_args(getattr(args, "footprints", None))
    except (OSError, ValueError) as error:
        ui.step_err("Configuration", str(error))
        return None
    is_pcblib = input_path.suffix.lower() == _PCBLIB_SUFFIX
    try:
        layer_map = _resolve_layer_map(
            is_pcblib=is_pcblib,
            cli_map=cli_map,
            cli_layers=cli_layers,
            config_layers=vdoc_cfg.pcblib_layers if is_pcblib else vdoc_cfg.layers,
        )
    except ValueError as error:
        ui.step_err("Layer map", str(error))
        return None
    virtual_layers_raw = _merge_virtual_layer_dict(base_virtual, vdoc_cfg.virtual_layers_overrides)
    parameter_source_arg = getattr(args, "parameter_source", None)
    if parameter_source_arg is not None:
        virtual_layers_raw["parameter_source"] = str(parameter_source_arg)
    return vdoc_cfg, config_path, created_config, fab_cfg_path, layer_map, virtual_layers_raw, cli_footprints


def cmd_vdoc(args: argparse.Namespace) -> int:
    """Execute ``acr vdoc``."""
    ui = CruncherUI(no_color=bool(getattr(args, "no_color", False)))
    if bool(getattr(args, "init_config", False)):
        return _cmd_init_vdoc_config(args, ui)

    input_path = _resolve_vdoc_input_path(args, ui)
    if input_path is None:
        return 1
    dry_run = bool(getattr(args, "dry_run", False))
    loaded = _load_vdoc_invocation(args, input_path, dry_run, ui)
    if loaded is None:
        return 1
    vdoc_cfg, config_path, created_config, fab_cfg_path, layer_map, virtual_layers_raw, cli_footprints = loaded
    flags = _resolve_vdoc_runtime_flags(args, vdoc_cfg)
    _emit_vdoc_header(
        ui,
        input_path,
        clear_only=bool(flags["clear_only"]),
        config_path=config_path,
        created_config=created_config,
        fab_cfg_path=fab_cfg_path,
    )
    output_arg = cast("Path | None", flags["output_arg"])
    if input_path.suffix.lower() == _PCBLIB_SUFFIX:
        ok = _bake_pcblib(
            pcblib_path=input_path,
            output_path=output_arg if output_arg is not None else input_path,
            footprints=cli_footprints,
            layer_map=layer_map,
            virtual_layers_raw=virtual_layers_raw,
            vdoc_cfg=vdoc_cfg,
            designator_mode=cast(Literal["strokes", "native_text"], flags["designator_mode"]),
            clear_existing=bool(flags["clear_existing"]),
            clear_only=bool(flags["clear_only"]),
            remove_cleared_layers=bool(flags["remove_cleared_layers"]),
            set_layer_names=bool(flags["set_layer_names"]),
            set_layer_pairs=bool(flags["set_layer_pairs"]),
            dry_run=dry_run,
            no_backup=bool(flags["no_backup"]),
            backup_path_arg=cast("Path | None", flags["backup_path_arg"]),
            force=bool(flags["force"]),
            ui=ui,
        )
        return 0 if ok else 1

    resolved_boards = _resolve_vdoc_boards(input_path, output_arg, ui)
    if resolved_boards is None:
        return 1
    boards, project_path = resolved_boards
    results = [
        _bake_single_pcbdoc(
            pcbdoc_path=board_path,
            project_path=project_path,
            output_path=output_arg if output_arg is not None else board_path,
            layer_map=layer_map,
            virtual_layers_raw=virtual_layers_raw,
            vdoc_cfg=vdoc_cfg,
            variant=cast("str | None", flags["variant"]),
            designator_mode=cast(Literal["strokes", "native_text"], flags["designator_mode"]),
            clear_existing=bool(flags["clear_existing"]),
            clear_only=bool(flags["clear_only"]),
            remove_cleared_layers=bool(flags["remove_cleared_layers"]),
            set_layer_names=bool(flags["set_layer_names"]),
            set_layer_pairs=bool(flags["set_layer_pairs"]),
            dry_run=dry_run,
            no_backup=bool(flags["no_backup"]),
            backup_path_arg=cast("Path | None", flags["backup_path_arg"]),
            force=bool(flags["force"]),
            ui=ui,
        )
        for board_path in boards
    ]
    return 0 if all(results) else 1


def register_parser(subparsers: argparse._SubParsersAction) -> None:
    """Register ``vdoc`` (and aliases ``virtual-doc``, ``virtual_doc``)."""
    parser = subparsers.add_parser(
        "vdoc",
        aliases=["virtual-doc", "virtual_doc"],
        help="Bake FabView virtual layers onto Altium mechanical layers of a PcbDoc or PcbLib",
        description=(
            "Compute FabView virtual layers (cutouts, Pin 1, polarity symbols, "
            "assembly outlines, assembly designators, pad labels) and bake them "
            "onto Altium mechanical layers through MCO using vdoc.jsonc "
            "(defaulting to MECHANICAL35..51, above Altium's standard M1..M32 "
            "library layers). Refuses to overwrite occupied non-virtual mechanical "
            "layers unless --force is passed."
        ),
    )
    parser.add_argument(
        "input",
        nargs="?",
        type=Path,
        help="Input .PrjPcb, .PcbDoc, or .PcbLib (omit to auto-discover a project in CWD).",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to vdoc.jsonc (or fab.jsonc). Auto-discovers or creates sibling vdoc.jsonc.",
    )
    parser.add_argument(
        "--init-config",
        action="store_true",
        help="Write a starter commented vdoc.jsonc configuration file and exit.",
    )
    parser.add_argument(
        "--force-config",
        action="store_true",
        help="Overwrite an existing vdoc.jsonc when used with --init-config.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Allow clearing target mechanical layers that already contain non-virtual primitives.",
    )
    parser.add_argument(
        "--map",
        action="append",
        default=None,
        metavar="KEY=LAYER",
        help="Map virtual layer key to mechanical layer (repeatable/comma-separated, e.g. CUTOUTS=MECHANICAL35,PIN1_TOP=MECHANICAL36).",
    )
    parser.add_argument(
        "--layers",
        action="append",
        default=None,
        metavar="KEYS",
        help="Comma-separated virtual layer filter (e.g. CUTOUTS,PIN1_TOP,PAD_LABELS_TOP).",
    )
    parser.add_argument(
        "--footprints",
        action="append",
        default=None,
        metavar="NAMES",
        help="Comma-separated footprint filter for .PcbLib inputs.",
    )
    parser.add_argument(
        "--variant",
        default=None,
        help="Altium assembly variant name for project/board baking.",
    )
    parser.add_argument(
        "--designator-mode",
        choices=["strokes", "native_text"],
        default=None,
        help="Assembly designator baking mode (default: strokes).",
    )
    parser.add_argument(
        "--parameter-source",
        choices=["pcb_then_schematic", "pcb_only"],
        default=None,
        help=(
            "Component parameter source policy for virtual layers: "
            "pcb_then_schematic (default; read .PcbDoc first and fall back to "
            "compiled .SchDoc parameters from the owning .PrjPcb) or pcb_only "
            "(read .PcbDoc parameters only)."
        ),
    )
    parser.add_argument(
        "--clear",
        "--clear-only",
        dest="clear",
        action="store_true",
        help="Clear previously baked virtual primitives and virtual unions on mapped mechanical layers without redrawing, and hide emptied virtual layers from Altium.",
    )
    parser.add_argument(
        "--keep-layers",
        action="store_true",
        help="When used with --clear, keep the cleared virtual mechanical layers enabled, named, and paired in Altium instead of hiding them.",
    )
    parser.add_argument(
        "--no-clear",
        action="store_true",
        help="Do not clear previously baked primitives/unions on target mechanical layers.",
    )
    parser.add_argument(
        "--no-layer-names",
        action="store_true",
        help="Do not set display names on target mechanical layers.",
    )
    parser.add_argument(
        "--no-layer-pairs",
        action="store_true",
        help="Do not configure top/bottom mechanical layer pairs.",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=None,
        help="Write baked document to a separate path instead of overwriting in place.",
    )
    parser.add_argument(
        "--backup-path",
        type=Path,
        default=None,
        help="Custom backup path when overwriting in place (default: <input>.bak).",
    )
    parser.add_argument(
        "--no-backup",
        action="store_true",
        help="Do not create a .bak backup before overwriting in place.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate inputs and preview without writing files.",
    )
    parser.add_argument(
        "--no-color",
        action="store_true",
        help="Disable ANSI colors on stderr.",
    )
    parser.set_defaults(handler=cmd_vdoc)
