"""Pure deterministic ASCII serializer from ``OdbJob`` IR to ODB++ files."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from .fonts_standard import STANDARD_FONT_TEXT
from .model import (
    OdbArc,
    OdbCadnet,
    OdbCompLayer,
    OdbContour,
    OdbEdaData,
    OdbFeature,
    OdbFeatureAttr,
    OdbFeatureLayer,
    OdbInfo,
    OdbJob,
    OdbLine,
    OdbMatrix,
    OdbPad,
    OdbPkgOutline,
    OdbPkgOutlineCircle,
    OdbPkgOutlineContour,
    OdbPkgOutlineRect,
    OdbSegArc,
    OdbShortf,
    OdbStep,
    OdbSurface,
    OdbToolsTable,
    OdbUserAttr,
    OdbZone,
)
from .units import (
    OdbUnits,
    coord_formatter,
    format_angle_deg,
    format_coord,
    format_feature_size,
    format_tool_thickness,
)

_TEXT_SYSATTRS = frozenset(
    {
        ".geometry",
        ".string",
        ".net_name",
        ".comp_name",
        ".pin_name",
        ".comment",
        ".customer",
        ".technology",
        ".variant_list",
        ".comp_type",
        ".barcode_type",
        ".placement_layer",
    }
)


def _emit_info(info: OdbInfo) -> str:
    lines = [
        f"UNITS={info.units}",
        "ODB_VERSION_MAJOR=8",
        "ODB_VERSION_MINOR=1",
        f"ODB_SOURCE={info.source}",
        f"CREATION_DATE={info.creation_date}",
        f"SAVE_DATE={info.save_date}",
        f"PRODUCT_MODEL_NAME={info.product_model_name}",
        f"MAX_UID={info.max_uid}",
    ]
    return "\n".join(lines) + "\n"


def _emit_userattr(attrs: Sequence[OdbUserAttr]) -> str:
    blocks: list[str] = []
    for item in attrs:
        block = [
            f"{item.kind} {{",
            f"    NAME={item.name}",
            f"    ENTITY={item.entity}",
            f"    DEF={item.default}",
            "}",
        ]
        blocks.append("\n".join(block))
    return ("\n\n".join(blocks) + "\n") if blocks else ""


def _emit_attrlist(units: OdbUnits, attrs: Sequence[tuple[str, str]]) -> str:
    lines = [f"UNITS={units}"]
    for key, value in attrs:
        lines.append(f"{key} = {value}")
    return "\n".join(lines) + "\n"


def _emit_matrix(matrix: OdbMatrix) -> str:
    blocks: list[str] = []
    for step in matrix.steps:
        blocks.append(
            "\n".join(
                (
                    "STEP {",
                    f"    COL={step.col}",
                    f"    ID={step.uid}",
                    f"    NAME={step.name}",
                    "}",
                )
            )
        )
    for layer in matrix.layers:
        lines = [
            "LAYER {",
            f"    ROW={layer.row}",
            f"    CONTEXT={layer.context}",
            f"    TYPE={layer.layer_type}",
        ]
        if layer.add_type:
            lines.append(f"    ADD_TYPE={layer.add_type}")
        lines.extend(
            (
                f"    ID={layer.uid}",
                f"    NAME={layer.name}",
                f"    POLARITY={layer.polarity}",
                f"    START_NAME={layer.start_name}",
                f"    END_NAME={layer.end_name}",
                f"    OLD_NAME={layer.old_name}",
            )
        )
        if layer.form:
            lines.append(f"    FORM={layer.form}")
        lines.append("}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks) + "\n"


def _emit_stephdr(step: OdbStep) -> str:
    fmt = coord_formatter(step.units)
    lines = [
        f"UNITS={step.units}",
        f"X_DATUM={fmt(step.x_datum_nm)}",
        f"Y_DATUM={fmt(step.y_datum_nm)}",
        "X_ORIGIN=0",
        "Y_ORIGIN=0",
    ]
    for sr in step.repeats:
        lines.extend(
            (
                "",
                "STEP-REPEAT {",
                f"    NAME={sr.name}",
                f"    X={fmt(sr.x_nm)}",
                f"    Y={fmt(sr.y_nm)}",
                f"    DX={fmt(sr.dx_nm)}",
                f"    DY={fmt(sr.dy_nm)}",
                f"    NX={sr.nx}",
                f"    NY={sr.ny}",
                f"    ANGLE={format_angle_deg(sr.angle_deg)}",
                f"    FLIP={'YES' if sr.flip else 'NO'}",
                f"    MIRROR={'YES' if sr.mirror else 'NO'}",
                "}",
            )
        )
    if step.repeats:
        lines.append("")
    lines.extend(
        (
            "TOP_ACTIVE=0",
            "BOTTOM_ACTIVE=0",
            "RIGHT_ACTIVE=0",
            "LEFT_ACTIVE=0",
            "AFFECTING_BOM=",
            "AFFECTING_BOM_CHANGED=0",
        )
    )
    return "\n".join(lines) + "\n"


def _append_contour_lines(
    contour: OdbContour,
    fmt: Callable[[int], str],
    append: Callable[[str], None],
) -> None:
    append(f"OB {fmt(contour.xs_nm)} {fmt(contour.ys_nm)} {contour.kind}")
    arc_cls = OdbSegArc
    for seg in contour.segments:
        if type(seg) is arc_cls:
            cw = "Y" if seg.clockwise else "N"
            append(
                f"OC {fmt(seg.xe_nm)} {fmt(seg.ye_nm)} "
                f"{fmt(seg.xc_nm)} {fmt(seg.yc_nm)} {cw}"
            )
        else:
            append(f"OS {fmt(seg.xe_nm)} {fmt(seg.ye_nm)}")
    append("OE")


def _emit_zones(zones: Sequence[OdbZone], units: OdbUnits) -> str:
    fmt = coord_formatter(units)
    lines = [f"UNITS={units}"]
    append = lines.append
    for zone in zones:
        append(f"ZONE {zone.name};UID={zone.uid}")
        lyrs = " ".join(str(uid) for uid in zone.layer_uids)
        append(f"LYR {lyrs}")
        for surf in zone.surfaces:
            pol = "P" if surf.positive else "N"
            append(f"S {pol} {surf.dcode}")
            for contour in surf.contours:
                _append_contour_lines(contour, fmt, append)
            append("SE")
    return "\n".join(lines) + "\n"


def _emit_shortf(shortf: OdbShortf) -> str:
    lines = [f"UNITS={shortf.units}"]
    lyr_line = f"LYR {' '.join(shortf.layers)}" if shortf.layers else "LYR"
    lines.append(lyr_line)
    for rec in shortf.records:
        uids_str = " ".join(str(u) for u in rec.net_uids)
        lines.append(f"SRTF {uids_str} ID={rec.uid}")
        lines.append(f"FID {rec.fid.fid_type} {rec.fid.lyr_num} {rec.fid.f_num}")
    return "\n".join(lines) + "\n"


def _emit_profile(surfaces: Sequence[OdbSurface], units: OdbUnits) -> str:
    fmt = coord_formatter(units)
    lines = [f"UNITS={units}"]
    append = lines.append
    for surf in surfaces:
        pol = "P" if surf.positive else "N"
        append(f"S {pol} {surf.dcode}")
        for contour in surf.contours:
            _append_contour_lines(contour, fmt, append)
        append("SE")
    return "\n".join(lines) + "\n"


def _collect_feature_tables(
    features: Sequence[OdbFeature],
) -> tuple[dict[str, int], dict[str, int], dict[str, int]]:
    symbols: dict[str, int] = {}
    attr_names: dict[str, int] = {}
    attr_texts: dict[str, int] = {}
    surf_cls = OdbSurface
    text_sysattrs = _TEXT_SYSATTRS
    for feat in features:
        if type(feat) is not surf_cls:
            sym = feat.symbol  # type: ignore[union-attr]
            if sym not in symbols:
                symbols[sym] = len(symbols)
        if feat.attrs:
            for attr in feat.attrs:
                name = attr.name
                if name not in attr_names:
                    attr_names[name] = len(attr_names)
                if name in text_sysattrs and attr.value is not None:
                    if attr.value not in attr_texts:
                        attr_texts[attr.value] = len(attr_texts)
    return symbols, attr_names, attr_texts


def _format_attr_suffix(
    attrs: Sequence[OdbFeatureAttr],
    uid: int | None,
    attr_names: dict[str, int],
    attr_texts: dict[str, int],
) -> str:
    if not attrs:
        return f" ;ID={uid}" if uid is not None else ""
    tokens: list[str] = []
    for attr in attrs:
        aid = attr_names[attr.name]
        if attr.value is None:
            tokens.append(str(aid))
        elif attr.name in _TEXT_SYSATTRS:
            tokens.append(f"{aid}={attr_texts[attr.value]}")
        else:
            tokens.append(f"{aid}={attr.value}")
    if uid is not None:
        tokens.append(f"ID={uid}")
    return f" ;{','.join(tokens)}"


def _format_pad_orient(pad: OdbPad) -> str:
    if pad.orient_code in (8, 9):
        deg = 0.0 if pad.orient_angle_deg is None else pad.orient_angle_deg
        return f"{pad.orient_code} {format_angle_deg(deg)}"
    return str(pad.orient_code)


def _append_surface_record(
    feat: OdbSurface,
    pol: str,
    suffix: str,
    fmt: Callable[[int], str],
    append: Callable[[str], None],
) -> None:
    append(f"S {pol} {feat.dcode}{suffix}")
    for contour in feat.contours:
        _append_contour_lines(contour, fmt, append)
    append("SE")


def _append_arc_record(
    feat: OdbArc,
    pol: str,
    suffix: str,
    fmt: Callable[[int], str],
    symbols: dict[str, int],
    append: Callable[[str], None],
) -> None:
    cw = "Y" if feat.clockwise else "N"
    append(
        f"A {fmt(feat.xs_nm)} {fmt(feat.ys_nm)} {fmt(feat.xe_nm)} {fmt(feat.ye_nm)} "
        f"{fmt(feat.xc_nm)} {fmt(feat.yc_nm)} {symbols[feat.symbol]} {pol} "
        f"{feat.dcode} {cw}{suffix}"
    )


def _append_feature_record(
    feat: OdbFeature,
    fmt: Callable[[int], str],
    symbols: dict[str, int],
    attr_names: dict[str, int],
    attr_texts: dict[str, int],
    append: Callable[[str], None],
) -> None:
    pol = "P" if feat.positive else "N"
    suffix = _format_attr_suffix(feat.attrs, feat.uid, attr_names, attr_texts)
    if isinstance(feat, OdbLine):
        append(
            f"L {fmt(feat.xs_nm)} {fmt(feat.ys_nm)} {fmt(feat.xe_nm)} {fmt(feat.ye_nm)} "
            f"{symbols[feat.symbol]} {pol} {feat.dcode}{suffix}"
        )
        return
    if isinstance(feat, OdbPad):
        append(
            f"P {fmt(feat.x_nm)} {fmt(feat.y_nm)} {symbols[feat.symbol]} "
            f"{pol} {feat.dcode} {_format_pad_orient(feat)}{suffix}"
        )
        return
    if isinstance(feat, OdbSurface):
        _append_surface_record(feat, pol, suffix, fmt, append)
        return
    _append_arc_record(feat, pol, suffix, fmt, symbols, append)


def _emit_features(features: Sequence[OdbFeature], units: OdbUnits) -> str:
    symbols, attr_names, attr_texts = _collect_feature_tables(features)
    fmt = coord_formatter(units)
    lines = [f"UNITS={units}"]
    append = lines.append
    for sym, idx in symbols.items():
        append(f"${idx} {sym}")
    for name, idx in attr_names.items():
        append(f"@{idx} {name}")
    for text, idx in attr_texts.items():
        append(f"&{idx} {text}")
    for feat in features:
        _append_feature_record(feat, fmt, symbols, attr_names, attr_texts, append)
    return "\n".join(lines) + "\n"


def _emit_tools(table: OdbToolsTable) -> str:
    units = table.units
    lines = [
        f"UNITS={units}",
        f"THICKNESS={format_tool_thickness(table.thickness_nm, units)}",
        f"USER_PARAMS={table.user_params}",
    ]
    for tool in table.tools:
        lines.extend(
            (
                "",
                "TOOLS {",
                f"    NUM={tool.num}",
                f"    TYPE={tool.tool_type}",
                f"    TYPE2={tool.type2}",
                f"    MIN_TOL={format_feature_size(tool.min_tol_nm, units)}",
                f"    MAX_TOL={format_feature_size(tool.max_tol_nm, units)}",
                f"    FINISH_SIZE={format_feature_size(tool.finish_size_nm, units)}",
                f"    DRILL_SIZE={format_feature_size(tool.drill_size_nm, units)}",
                "}",
            )
        )
    return "\n".join(lines) + "\n"


def _emit_components(layer: OdbCompLayer) -> str:
    units = layer.units
    fmt = coord_formatter(units)
    attr_names: dict[str, int] = {}
    attr_texts: dict[str, int] = {}
    for comp in layer.components:
        for attr in comp.attrs:
            attr_names.setdefault(attr.name, len(attr_names))
            if attr.name in _TEXT_SYSATTRS and attr.value is not None:
                attr_texts.setdefault(attr.value, len(attr_texts))
    lines = [f"UNITS={units}"]
    append = lines.append
    for name, idx in attr_names.items():
        append(f"@{idx} {name}")
    for text, idx in attr_texts.items():
        append(f"&{idx} {text}")
    for comp in layer.components:
        suffix = _format_attr_suffix(comp.attrs, comp.uid, attr_names, attr_texts)
        append(
            f"CMP {comp.pkg_ref} {fmt(comp.x_nm)} {fmt(comp.y_nm)} "
            f"{format_angle_deg(comp.rot_deg)} {comp.mirror} "
            f"{comp.comp_name} {comp.part_name}{suffix}"
        )
        for key, val in comp.props:
            append(f"PRP {key} '{val}'")
        for top in comp.toeprints:
            append(
                f"TOP {top.pin_num} {fmt(top.x_nm)} {fmt(top.y_nm)} "
                f"{format_angle_deg(top.rot_deg)} {top.mirror} "
                f"{top.net_num} {top.subnet_num} {top.name}"
            )
    return "\n".join(lines) + "\n"


def _append_pkg_outline(
    outline: OdbPkgOutline,
    fmt: Callable[[int], str],
    append: Callable[[str], None],
) -> None:
    if isinstance(outline, OdbPkgOutlineRect):
        append(
            f"RC {fmt(outline.xmin_nm)} {fmt(outline.ymin_nm)} "
            f"{fmt(outline.width_nm)} {fmt(outline.height_nm)}"
        )
        return
    if isinstance(outline, OdbPkgOutlineCircle):
        append(f"CR {fmt(outline.xc_nm)} {fmt(outline.yc_nm)} {fmt(outline.radius_nm)}")
        return
    assert isinstance(outline, OdbPkgOutlineContour)
    append("CT")
    _append_contour_lines(outline.contour, fmt, append)
    append("CE")


def _append_eda_packages(
    eda: OdbEdaData,
    fmt: Callable[[int], str],
    append: Callable[[str], None],
) -> None:
    for pkg in eda.packages:
        append(
            f"PKG {pkg.name} {fmt(pkg.pitch_nm)} "
            f"{fmt(pkg.xmin_nm)} {fmt(pkg.ymin_nm)} "
            f"{fmt(pkg.xmax_nm)} {fmt(pkg.ymax_nm)}"
            f";ID={pkg.uid}"
        )
        if pkg.outline is not None:
            _append_pkg_outline(pkg.outline, fmt, append)
        for pin in pkg.pins:
            append(
                f"PIN {pin.name} {pin.pin_type} "
                f"{fmt(pin.xc_nm)} {fmt(pin.yc_nm)} "
                f"{fmt(pin.fhs_nm)} {pin.etype} {pin.mtype};ID={pin.uid}"
            )
            if pin.outline is not None:
                _append_pkg_outline(pin.outline, fmt, append)


def _emit_eda_data(eda: OdbEdaData, default_source: str = "") -> str:
    fmt = coord_formatter(eda.units)
    hdr = eda.header_source or default_source
    lines = [f"UNITS={eda.units}", f"HDR {hdr}"]
    append = lines.append
    append(f"LYR {' '.join(eda.layers)}" if eda.layers else "LYR")
    for net in eda.nets:
        append(f"NET {net.name};ID={net.uid}")
        for snt in net.subnets:
            if snt.kind == "TOP":
                append(f"SNT TOP {snt.side} {snt.cmp_num} {snt.top_num}")
            else:
                append(f"SNT {snt.kind}")
            for fid in snt.fids:
                append(f"FID {fid.fid_type} {fid.lyr_num} {fid.f_num}")
    _append_eda_packages(eda, fmt, append)
    return "\n".join(lines) + "\n"


def _emit_cadnet(cadnet: OdbCadnet) -> str:
    fmt = coord_formatter(cadnet.units)
    lines = [f"UNITS={cadnet.units}", "H optimize n", "H staggered n"]
    append = lines.append
    for idx, name in cadnet.nets:
        append(f"${idx} {name}")
    for pt in cadnet.points:
        exp = "e" if pt.exposed else "c"
        row = f"{pt.net_num} {pt.radius_str} {fmt(pt.x_nm)} {fmt(pt.y_nm)} {pt.side} {exp}"
        if pt.is_via:
            row += " v"
        if pt.layer_uid is not None:
            row += f" ld={pt.layer_uid}"
        append(row)
    return "\n".join(lines) + "\n"


def _plan_layer_files(
    prefix: str, layer: OdbFeatureLayer, entries: list[tuple[str, Callable[[], str]]]
) -> None:
    base = f"{prefix}/layers/{layer.name}"
    entries.append(
        (f"{base}/attrlist", lambda u=layer.units, a=layer.attrs: _emit_attrlist(u, a))
    )
    entries.append(
        (
            f"{base}/features",
            lambda f=layer.features, u=layer.units: _emit_features(f, u),
        )
    )
    if layer.tools is not None:
        tools = layer.tools
        entries.append((f"{base}/tools", lambda t=tools: _emit_tools(t)))


def _plan_step_files(
    root: str,
    step: OdbStep,
    default_source: str,
    entries: list[tuple[str, Callable[[], str]]],
) -> None:
    step_base = f"{root}/steps/{step.name}"
    entries.append((f"{step_base}/stephdr", lambda s=step: _emit_stephdr(s)))
    entries.append(
        (
            f"{step_base}/attrlist",
            lambda u=step.units, a=step.attrs: _emit_attrlist(u, a),
        )
    )
    if step.profile:
        entries.append(
            (
                f"{step_base}/profile",
                lambda p=step.profile, u=step.units: _emit_profile(p, u),
            )
        )
    if step.zones:
        entries.append(
            (
                f"{step_base}/zones",
                lambda z=step.zones, u=step.units: _emit_zones(z, u),
            )
        )
    for layer in step.layers:
        _plan_layer_files(step_base, layer, entries)
    for comp_layer in step.comp_layers:
        base = f"{step_base}/layers/{comp_layer.name}"
        entries.append(
            (
                f"{base}/attrlist",
                lambda u=comp_layer.units, a=comp_layer.attrs: _emit_attrlist(u, a),
            )
        )
        entries.append(
            (f"{base}/components", lambda cl=comp_layer: _emit_components(cl))
        )
    if step.eda is not None:
        eda = step.eda
        entries.append(
            (
                f"{step_base}/eda/data",
                lambda e=eda, s=default_source: _emit_eda_data(e, s),
            )
        )
    if step.shortf is not None:
        shortf = step.shortf
        entries.append((f"{step_base}/eda/shortf", lambda sf=shortf: _emit_shortf(sf)))
    if step.cadnet is not None:
        cadnet = step.cadnet
        entries.append(
            (
                f"{step_base}/netlists/cadnet/netlist",
                lambda c=cadnet: _emit_cadnet(c),
            )
        )


def plan_job_files(job: OdbJob) -> list[tuple[str, Callable[[], str]]]:
    """Build a deterministically path-sorted manifest of lazy file emitters."""

    root = job.job_name
    entries: list[tuple[str, Callable[[], str]]] = [
        (f"{root}/misc/info", lambda: _emit_info(job.info)),
        (
            f"{root}/misc/attrlist",
            lambda: _emit_attrlist(job.info.units, job.misc_attrs),
        ),
        (f"{root}/misc/userattr", lambda: _emit_userattr(job.user_attrs)),
        (f"{root}/fonts/standard", lambda: STANDARD_FONT_TEXT),
        (f"{root}/matrix/matrix", lambda: _emit_matrix(job.matrix)),
    ]
    for sym in job.symbols:
        sym_base = f"{root}/symbols/{sym.name}"
        entries.append(
            (
                f"{sym_base}/features",
                lambda f=sym.features, u=sym.units: _emit_features(f, u),
            )
        )
        entries.append(
            (
                f"{sym_base}/attrlist",
                lambda u=sym.units, a=sym.attrs: _emit_attrlist(u, a),
            )
        )
    for step in job.steps:
        _plan_step_files(root, step, job.info.source, entries)
    entries.sort(key=lambda item: item[0])
    return entries


def emit_job_files(job: OdbJob) -> dict[str, bytes]:
    """Serialize ``OdbJob`` into a deterministically sorted ``<job_name>/...`` file map."""

    return {path: emitter().encode("utf-8") for path, emitter in plan_job_files(job)}


__all__ = ["emit_job_files", "format_coord", "plan_job_files"]
