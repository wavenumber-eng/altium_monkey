"""The fab, gerbz, ipc2581, and odbpp commands' configuration (`fab.jsonc`).

``fab``, ``gerbz``, ``ipc2581``, and ``odbpp`` read ``fab.jsonc`` beside the
board or project, or the file ``--config`` names. Where that file does not exist
they write a commented template with the defaults and run with them. Paths in
the file are relative to its folder; the flags' paths are relative to the
current directory.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Literal, cast

from altium_cruncher.config_json import (
    JsoncCommentMap,
    load_json_config,
    render_commented_jsonc,
)
from altium_cruncher.contracts.generated.fab_config import (
    FabConfigInput,
    FabFontPolicy,
)
from altium_cruncher.contracts.workflows import (
    decode_fab_config,
    workflow_comments,
    workflow_metadata,
)
from altium_cruncher.virtual_layers_config import (
    AssemblyDesignatorSettings,
    AssemblyOutlineOverrideSettings,
    AssemblyOutlineSettings,
    CapacitorOverrideSettings,
    CapacitorSettings,
    CutoutSettings,
    DiodeOverrideSettings,
    DiodeSettings,
    InductorOverrideSettings,
    InductorSettings,
    PadLabelSettings,
    Pin1OverrideSettings,
    Pin1Settings,
    ResistorOverrideSettings,
    ResistorSettings,
    VirtualLayerSettings,
    VisibilityOverrideSettings,
    VisibilitySettings,
    build_virtual_layer_options,
    resolve_virtual_layer_settings as _resolve_virtual_layer_settings_shared,
    virtual_settings_to_raw_dict,
)

if TYPE_CHECKING:
    from altium_monkey.altium_installed_fonts import InstalledFonts

FAB_CONFIG_FILENAME = "fab.jsonc"
_STEM = "fab_config"


@dataclass(frozen=True, slots=True)
class FontSettings:
    """The font settings of one board's Fab view.

    ``policy`` is ``"altium"`` (Altium's rule) or ``"embedded_first"``.
    ``files`` and ``folders`` are the absolute paths of the fonts that count
    as installed. ``standard_only`` uses the standard Windows list alone, not
    this machine's fonts. ``recorded`` is a recorded installed-font list,
    read from the private ``--installed-fonts-list`` flag, in place of
    either (the tests' reference machine's list).
    """

    policy: FabFontPolicy
    files: tuple[Path, ...]
    folders: tuple[Path, ...]
    standard_only: bool
    recorded: InstalledFonts | None = None

    def installed_fonts(self) -> InstalledFonts | None:
        """The installed-font list the view judges fonts by: the recorded
        list when given, else the standard Windows list alone when
        ``standard_only``, else None, the view's default, this machine's."""
        if self.recorded is not None:
            return self.recorded
        if not self.standard_only:
            return None
        from altium_monkey.altium_installed_fonts import InstalledFonts

        return InstalledFonts.standard_windows()


@dataclass(frozen=True, slots=True)
class OutputSettings:
    """Which fabrication outputs `acr fab` generates."""

    gerbers: bool = True
    nc_drill: bool = True
    ipc2581: bool = False
    odbpp: bool = False


@dataclass(frozen=True, slots=True)
class GerberSettings:
    """Gerber selection, naming, and X2 settings."""

    x2_attributes: bool = True
    keepout: bool = True
    profile: bool = True
    pad_masters: bool = False
    drill_guide: bool = False
    drill_drawing: bool = False
    # None means Altium's reference OutJob 1..32 plot set (["altium"]);
    # () means no mechanical layers; ("used",) means all used; else explicit tokens.
    mechanical_layers: tuple[str, ...] | None = ()
    extensions: dict[str, str] = field(default_factory=dict)
    virtual_layers: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class NcDrillSettings:
    """Excellon NC drill settings."""

    board_edge_rout: bool = True


@dataclass(frozen=True, slots=True)
class Ipc2581Settings:
    """IPC-2581B output settings."""

    bom: bool = True
    populate: bool = True
    # None means all non-empty document layers (["all"]); () means none.
    document_layers: tuple[str, ...] | None = ()
    merge_net_ties: bool = False
    edge_cutouts: Literal["fold", "drop"] = "fold"
    include_virtual_layers: bool = True
    virtual_layers: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class OdbppSettings:
    """ODB++Design v8.1u4 output settings."""

    units: Literal["inch", "mm"] = "inch"
    archive: Literal["tgz", "zip", "directory"] = "tgz"
    plane_mode: Literal["positive", "negative"] = "positive"
    job_name: str | None = None
    creation_date: str | None = None
    # None means all non-empty document layers (["all"]); () means none.
    document_layers: tuple[str, ...] | None = ()
    include_virtual_layers: bool = True
    virtual_layers: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class BakeToPcbdocSettings:
    """Opt-in mechanical-layer baking settings for ``acr fab``."""

    enabled: bool = False
    output: Path | None = None
    backup: bool = True
    clear_existing: bool = True
    set_layer_names: bool = True
    set_layer_pairs: bool = True
    cutouts_union_name: str = "Virtual_Cutouts"
    union_designators_with_component: bool = True
    designator_mode: Literal["strokes", "native_text"] = "strokes"
    layers: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class FabSettings:
    """Full resolved `fab.jsonc` settings for one input."""

    fonts: FontSettings
    outputs: OutputSettings = field(default_factory=OutputSettings)
    gerbers: GerberSettings = field(default_factory=GerberSettings)
    nc_drill: NcDrillSettings = field(default_factory=NcDrillSettings)
    ipc2581: Ipc2581Settings = field(default_factory=Ipc2581Settings)
    odbpp: OdbppSettings = field(default_factory=OdbppSettings)
    virtual_layers: VirtualLayerSettings = field(default_factory=VirtualLayerSettings)
    bake_to_pcbdoc: BakeToPcbdocSettings = field(default_factory=BakeToPcbdocSettings)


@dataclass(frozen=True, slots=True)
class FontOverrides:
    """The fab flags that override the font configuration for one run."""

    files: tuple[Path, ...] = ()
    folders: tuple[Path, ...] = ()
    standard_only: bool = False
    embedded_first: bool = False
    installed_list: Path | None = None


@dataclass(frozen=True, slots=True)
class FabConfigResolution:
    """Each input's font & fab settings, with the templates written for this
    run and the templates that could not be written (path and reason)."""

    settings: dict[Path, FontSettings]
    created: tuple[Path, ...] = ()
    unwritten: tuple[tuple[Path, str], ...] = ()
    fab_settings: dict[Path, FabSettings] = field(default_factory=dict)


def fab_config_template_text() -> str:
    """The commented template ``fab`` writes where no configuration exists."""
    return render_commented_jsonc(
        workflow_metadata(_STEM, "resolved-defaults"),
        comments_by_path=cast(JsoncCommentMap, workflow_comments(_STEM)),
        header_lines=cast(list[str], workflow_metadata(_STEM, "header-lines")),
    )


def write_fab_config_template(path: Path) -> None:
    """Write the template at ``path``, with LF line ends on every platform."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(fab_config_template_text(), encoding="utf-8", newline="\n")


def load_fab_config(path: Path) -> FabConfigInput:
    """Read a ``fab_config.a0`` file; a ValueError names the file and the field."""
    try:
        return decode_fab_config(load_json_config(path))
    except (OSError, ValueError, IndexError) as error:
        raise ValueError(f"fab config {path}: {error}") from error


def fab_config_path(config: Path | None, input_file: Path, cwd: Path) -> Path:
    """An input's configuration: ``config`` from ``cwd`` when given, else
    ``fab.jsonc`` beside the input."""
    if config is not None:
        return _absolute(cwd, config)
    return input_file.parent / FAB_CONFIG_FILENAME


def font_settings(
    config: FabConfigInput,
    config_folder: Path,
    overrides: FontOverrides,
    cwd: Path,
) -> FontSettings:
    """The font settings of a configuration in ``config_folder`` with the
    flags' overrides. An omitted field takes the contract's default."""
    defaults = _default_section("fonts")
    fonts = config.get("fonts", {})
    policy = cast(FabFontPolicy, fonts.get("policy", defaults["policy"]))
    if overrides.embedded_first:
        policy = "embedded_first"
    files = cast(list[str], fonts.get("files", defaults["files"]))
    folders = cast(list[str], fonts.get("folders", defaults["folders"]))
    standard_only = bool(fonts.get("standard_only", defaults["standard_only"]))
    return FontSettings(
        policy=policy,
        files=(*_paths(config_folder, files), *_paths(cwd, overrides.files)),
        folders=(*_paths(config_folder, folders), *_paths(cwd, overrides.folders)),
        standard_only=standard_only or overrides.standard_only,
        recorded=_recorded(cwd, overrides.installed_list),
    )


def fab_settings(
    config: FabConfigInput,
    config_folder: Path,
    overrides: FontOverrides,
    cwd: Path,
) -> FabSettings:
    """Resolve the full hierarchical `fab.jsonc` settings with contract defaults."""
    resolved_fonts = font_settings(config, config_folder, overrides, cwd)
    out_def = _default_section("outputs")
    out_raw = cast(Mapping[str, object], config.get("outputs", {}))
    outputs = OutputSettings(
        gerbers=bool(out_raw.get("gerbers", out_def["gerbers"])),
        nc_drill=bool(out_raw.get("nc_drill", out_def["nc_drill"])),
        ipc2581=bool(out_raw.get("ipc2581", out_def["ipc2581"])),
        odbpp=bool(out_raw.get("odbpp", out_def["odbpp"])),
    )

    g_def = _default_section("gerbers")
    g_raw = cast(Mapping[str, object], config.get("gerbers", {}))
    raw_mech = cast(
        list[str], g_raw.get("mechanical_layers", g_def["mechanical_layers"])
    )
    if len(raw_mech) == 1 and raw_mech[0].strip().lower() == "altium":
        mech_layers: tuple[str, ...] | None = None
    else:
        mech_layers = tuple(str(item) for item in raw_mech)
    gerbers = GerberSettings(
        x2_attributes=bool(g_raw.get("x2_attributes", g_def["x2_attributes"])),
        keepout=bool(g_raw.get("keepout", g_def["keepout"])),
        profile=bool(g_raw.get("profile", g_def["profile"])),
        pad_masters=bool(g_raw.get("pad_masters", g_def["pad_masters"])),
        drill_guide=bool(g_raw.get("drill_guide", g_def["drill_guide"])),
        drill_drawing=bool(g_raw.get("drill_drawing", g_def["drill_drawing"])),
        mechanical_layers=mech_layers,
        extensions={
            str(k): str(v)
            for k, v in cast(
                Mapping[str, str], g_raw.get("extensions", g_def["extensions"])
            ).items()
        },
        virtual_layers=tuple(
            str(item)
            for item in cast(
                list[str], g_raw.get("virtual_layers", g_def["virtual_layers"])
            )
        ),
    )

    nc_def = _default_section("nc_drill")
    nc_raw = cast(Mapping[str, object], config.get("nc_drill", {}))
    nc_drill = NcDrillSettings(
        board_edge_rout=bool(nc_raw.get("board_edge_rout", nc_def["board_edge_rout"]))
    )

    ipc_def = _default_section("ipc2581")
    ipc_raw = cast(Mapping[str, object], config.get("ipc2581", {}))
    raw_docs = cast(
        list[str], ipc_raw.get("document_layers", ipc_def["document_layers"])
    )
    if len(raw_docs) == 1 and raw_docs[0].strip().lower() == "all":
        doc_layers: tuple[str, ...] | None = None
    else:
        doc_layers = tuple(str(item) for item in raw_docs)
    ipc2581 = Ipc2581Settings(
        bom=bool(ipc_raw.get("bom", ipc_def["bom"])),
        populate=bool(ipc_raw.get("populate", ipc_def["populate"])),
        document_layers=doc_layers,
        merge_net_ties=bool(ipc_raw.get("merge_net_ties", ipc_def["merge_net_ties"])),
        edge_cutouts=cast(
            Literal["fold", "drop"],
            ipc_raw.get("edge_cutouts", ipc_def["edge_cutouts"]),
        ),
        include_virtual_layers=bool(
            ipc_raw.get("include_virtual_layers", ipc_def["include_virtual_layers"])
        ),
        virtual_layers=tuple(
            str(item)
            for item in cast(
                list[str],
                ipc_raw.get("virtual_layers", ipc_def["virtual_layers"]),
            )
        ),
    )

    odbpp = _resolve_odbpp(cast(Mapping[str, object], config.get("odbpp", {})))
    virtual_layers = _resolve_virtual_layers(
        cast(Mapping[str, object], config.get("virtual_layers", {}))
    )
    bake_to_pcbdoc = _resolve_bake_to_pcbdoc(
        cast(Mapping[str, object], config.get("bake_to_pcbdoc", {})),
        config_folder,
    )
    return FabSettings(
        fonts=resolved_fonts,
        outputs=outputs,
        gerbers=gerbers,
        nc_drill=nc_drill,
        ipc2581=ipc2581,
        odbpp=odbpp,
        virtual_layers=virtual_layers,
        bake_to_pcbdoc=bake_to_pcbdoc,
    )


def _resolve_odbpp(raw: Mapping[str, object]) -> OdbppSettings:
    odb_def = _default_section("odbpp")
    raw_docs = cast(list[str], raw.get("document_layers", odb_def["document_layers"]))
    if len(raw_docs) == 1 and raw_docs[0].strip().lower() == "all":
        doc_layers: tuple[str, ...] | None = None
    else:
        doc_layers = tuple(str(item) for item in raw_docs)
    raw_job = raw.get("job_name")
    job_name = (
        str(raw_job).strip() if isinstance(raw_job, str) and raw_job.strip() else None
    )
    raw_date = raw.get("creation_date")
    creation_date = (
        str(raw_date).strip()
        if isinstance(raw_date, str) and raw_date.strip()
        else None
    )
    return OdbppSettings(
        units=cast(Literal["inch", "mm"], raw.get("units", odb_def["units"])),
        archive=cast(
            Literal["tgz", "zip", "directory"],
            raw.get("archive", odb_def["archive"]),
        ),
        plane_mode=cast(
            Literal["positive", "negative"],
            raw.get("plane_mode", odb_def["plane_mode"]),
        ),
        job_name=job_name,
        creation_date=creation_date,
        document_layers=doc_layers,
        include_virtual_layers=bool(
            raw.get("include_virtual_layers", odb_def["include_virtual_layers"])
        ),
        virtual_layers=tuple(
            str(item)
            for item in cast(
                list[str],
                raw.get("virtual_layers", odb_def["virtual_layers"]),
            )
        ),
    )


def _resolve_bake_to_pcbdoc(
    raw: Mapping[str, object],
    config_folder: Path,
) -> BakeToPcbdocSettings:
    defaults = BakeToPcbdocSettings()
    raw_output = raw.get("output")
    output_path = (
        _absolute(config_folder, str(raw_output))
        if isinstance(raw_output, str) and raw_output.strip()
        else None
    )
    raw_layers = cast(Mapping[str, object], raw.get("layers", {}))
    return BakeToPcbdocSettings(
        enabled=bool(raw.get("enabled", defaults.enabled)),
        output=output_path,
        backup=bool(raw.get("backup", defaults.backup)),
        clear_existing=bool(raw.get("clear_existing", defaults.clear_existing)),
        set_layer_names=bool(raw.get("set_layer_names", defaults.set_layer_names)),
        set_layer_pairs=bool(raw.get("set_layer_pairs", defaults.set_layer_pairs)),
        cutouts_union_name=str(
            raw.get("cutouts_union_name", defaults.cutouts_union_name)
        ),
        union_designators_with_component=bool(
            raw.get(
                "union_designators_with_component",
                defaults.union_designators_with_component,
            )
        ),
        designator_mode=cast(
            Literal["strokes", "native_text"],
            raw.get("designator_mode", defaults.designator_mode),
        ),
        layers={str(k): str(v) for k, v in raw_layers.items()},
    )


def _resolve_virtual_layers(raw: Mapping[str, object]) -> VirtualLayerSettings:
    return _resolve_virtual_layer_settings_shared(
        raw,
        base_defaults=_default_section("virtual_layers"),
    )


def resolve_virtual_layer_settings(
    raw: Mapping[str, object] | None,
) -> VirtualLayerSettings:
    """Resolve a raw ``fab.jsonc`` ``virtual_layers`` mapping into ``VirtualLayerSettings``."""
    return _resolve_virtual_layers(raw or {})


def _recorded(cwd: Path, path: Path | None) -> InstalledFonts | None:
    """The recorded installed-font list at ``path`` (from ``cwd``)."""
    if path is None:
        return None
    from altium_monkey.altium_installed_fonts import InstalledFonts

    listed = _absolute(cwd, path)
    try:
        return InstalledFonts.from_json(listed)
    except (OSError, ValueError) as error:
        raise ValueError(f"installed fonts list {listed}: {error}") from error


def resolve_fab_configs(
    inputs: Sequence[Path],
    *,
    config: Path | None,
    overrides: FontOverrides,
    cwd: Path,
) -> FabConfigResolution:
    """Each input's font & fab settings, writing the template where its
    configuration does not exist and running with the defaults there."""
    settings: dict[Path, FontSettings] = {}
    full_settings: dict[Path, FabSettings] = {}
    by_config: dict[Path, FabSettings] = {}
    created: list[Path] = []
    unwritten: list[tuple[Path, str]] = []
    for input_file in inputs:
        path = fab_config_path(config, input_file, cwd)
        if path not in by_config:
            authored: FabConfigInput = {}
            if not path.exists():
                try:
                    write_fab_config_template(path)
                    created.append(path)
                except OSError as error:
                    unwritten.append((path, str(error)))
            if path.exists():
                authored = load_fab_config(path)
            by_config[path] = fab_settings(authored, path.parent, overrides, cwd)
        resolved = by_config[path]
        settings[input_file] = resolved.fonts
        full_settings[input_file] = resolved
    return FabConfigResolution(
        settings, tuple(created), tuple(unwritten), full_settings
    )


def _default_section(name: str) -> dict[str, object]:
    defaults = cast(dict[str, object], workflow_metadata(_STEM, "resolved-defaults"))
    return cast(dict[str, object], defaults[name])


def _absolute(folder: Path, path: Path | str) -> Path:
    return Path(os.path.normpath(folder / path))


def _paths(folder: Path, paths: Iterable[Path | str]) -> tuple[Path, ...]:
    return tuple(_absolute(folder, path) for path in paths)


__all__ = [
    "AssemblyDesignatorSettings",
    "AssemblyOutlineOverrideSettings",
    "AssemblyOutlineSettings",
    "BakeToPcbdocSettings",
    "CapacitorOverrideSettings",
    "CapacitorSettings",
    "CutoutSettings",
    "DiodeOverrideSettings",
    "DiodeSettings",
    "FAB_CONFIG_FILENAME",
    "FabConfigResolution",
    "FabSettings",
    "FontOverrides",
    "FontSettings",
    "GerberSettings",
    "InductorOverrideSettings",
    "InductorSettings",
    "Ipc2581Settings",
    "NcDrillSettings",
    "OdbppSettings",
    "OutputSettings",
    "PadLabelSettings",
    "Pin1OverrideSettings",
    "Pin1Settings",
    "ResistorOverrideSettings",
    "ResistorSettings",
    "VirtualLayerSettings",
    "VisibilityOverrideSettings",
    "VisibilitySettings",
    "build_virtual_layer_options",
    "fab_config_path",
    "fab_config_template_text",
    "fab_settings",
    "font_settings",
    "load_fab_config",
    "resolve_fab_configs",
    "resolve_virtual_layer_settings",
    "virtual_settings_to_raw_dict",
    "write_fab_config_template",
]
