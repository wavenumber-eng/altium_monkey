"""Auto-generated Python API Reference extractor for altium-monkey."""

from __future__ import annotations

import enum
import html
import importlib
import inspect
import sys
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

from ._markdown import TocEntry
from ._syntax import highlight_code

try:
    import annotationlib as _annotationlib
except ImportError:
    _annotationlib = None  # type: ignore[assignment]


@dataclass(frozen=True)
class ApiMember:
    name: str
    kind: str
    signature: str
    summary: str


@dataclass(frozen=True)
class ApiSymbol:
    name: str
    import_path: str
    kind: str
    signature: str
    doc: str
    members: tuple[ApiMember, ...]


@dataclass(frozen=True)
class ApiGroup:
    slug: str
    title: str
    description: str
    symbols: tuple[ApiSymbol, ...]


_GROUP_DEFS: tuple[tuple[str, str, str], ...] = (
    (
        "fab",
        "Fabrication & Manufacturing",
        "Board fabrication outputs, FabView queries, options, and PCB font diagnostics.",
    ),
    (
        "schematics",
        "Schematics & Symbols",
        "AltiumSchDoc, AltiumSchLib, record classes, enums, and mil-based factories.",
    ),
    (
        "paint-ir",
        "Schematic Rendering (Paint IR)",
        "Schematic Paint IR A0 scenes, presentation views, and SVG/PNG renderers.",
    ),
    (
        "design",
        "Projects & Compilation",
        "AltiumDesign, project builders, compiled schematic graphs, netlists, and BOM.",
    ),
    (
        "multiboard",
        "Multi-Board Systems",
        "Experimental .PrjMbd, .MbsDoc, .MbaDoc physical assembly poses, module resolution, system netlists, and AltiumSystem C0 composition.",
    ),
    (
        "pcb",
        "PCB, Footprints & Stackups",
        "AltiumPcbDoc, AltiumPcbLib, V7 layer references, builders, and layer stacks.",
    ),
    (
        "draftsman-intlib",
        "Draftsman & Integrated Libraries",
        "Experimental Draftsman documents and IntLib extraction/authoring.",
    ),
    (
        "foundation",
        "Fonts, OLE & Contracts",
        "Installed font discovery, compound-binary OLE helpers, and schema validators.",
    ),
)

_KEYWORD_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "multiboard",
        (
            "multiboard",
            "prjmbd",
            "mbsdoc",
            "mbadoc",
            "mbs_",
            "mba_",
            "altium_system",
            "altiumsystem",
            "system_netlist",
        ),
    ),
    ("paint-ir", ("paint", "schjunction")),
    ("draftsman-intlib", ("draftsman", "intlib")),
    (
        "design",
        (
            "design",
            "compil",
            "netlist",
            "prjpcb",
            "schematic_bom",
            "schematic_contract",
            "structural_graph",
        ),
    ),
    (
        "pcb",
        (
            "pcb",
            "stackup",
            "layer_stack",
            "board_outline",
            "boardoutline",
            "via",
            "pad",
            "keepout",
            "outline",
        ),
    ),
    (
        "schematics",
        ("sch", "pin", "symbol", "ieee", "port", "sheet", "harness", "wire", "bus"),
    ),
)

_FAB_PREFIXES = ("fab", "board", "footprintsvg", "pcbfont", "font_report", "font_use")


def _is_fab_symbol(low_name: str, low_mod: str) -> bool:
    if low_name.startswith("boardoutline") or "board_outline" in low_name:
        return False
    return low_mod.startswith("fab") or low_name.startswith(_FAB_PREFIXES)


def _classify_group(name: str, module_name: str) -> str:
    low_mod = module_name.lower()
    low_name = name.lower()
    if (
        low_mod
        in {
            "altium_mbadoc",
            "altium_prjmbd",
            "altium_mbsdoc",
            "altium_multiboard",
            "altium_multiboard_netlist",
            "altium_system",
        }
        or low_name.startswith(
            ("mba", "mbs", "prjmbd", "multiboard", "altiummba", "altiumsystem")
        )
        or low_name in {"system_netlist_schema", "load_system_netlist_json"}
    ):
        return "multiboard"
    if _is_fab_symbol(low_name, low_mod):
        return "fab"
    haystack = f"{low_mod} {low_name}"
    for slug, keywords in _KEYWORD_GROUPS:
        if any(k in haystack for k in keywords):
            return slug
    return "foundation"


def _first_line(doc: str | None) -> str:
    if not doc:
        return ""
    for line in inspect.cleandoc(doc).splitlines():
        stripped = line.strip()
        if stripped:
            return stripped
    return ""


def _package_root() -> Path | None:
    pkg = sys.modules.get("altium_monkey")
    pkg_file = getattr(pkg, "__file__", None) if pkg is not None else None
    return Path(pkg_file).resolve().parent if isinstance(pkg_file, str) else None


def _sanitize_param_default(value: object, pkg_root: Path | None) -> object:
    if pkg_root is None or not isinstance(value, (str, Path)):
        return value
    raw = str(value)
    if not raw or not Path(raw).is_absolute():
        return value
    try:
        rel = Path(raw).resolve().relative_to(pkg_root)
    except ValueError:
        return value
    rel_text = f"altium_monkey/{rel.as_posix()}"
    return Path(rel_text) if isinstance(value, Path) else rel_text


def _safe_signature(obj: object) -> str:
    try:
        if _annotationlib is not None:
            sig = inspect.signature(
                obj,  # type: ignore[arg-type]
                annotation_format=_annotationlib.Format.STRING,
            )
        else:
            sig = inspect.signature(obj)  # type: ignore[arg-type]
    except (TypeError, ValueError, NameError, AttributeError):
        return ""
    pkg_root = _package_root()
    if pkg_root is not None:
        new_params: list[inspect.Parameter] = []
        changed = False
        for param in sig.parameters.values():
            if param.default is not inspect.Parameter.empty:
                sanitized = _sanitize_param_default(param.default, pkg_root)
                if sanitized != param.default:
                    param = param.replace(default=sanitized)
                    changed = True
            new_params.append(param)
        if changed:
            sig = sig.replace(parameters=new_params)
    return str(sig)


def _symbol_kind(obj: object) -> str:
    if inspect.isclass(obj):
        return "enum" if issubclass(obj, enum.Enum) else "class"
    if inspect.isroutine(obj) or callable(obj):
        return "function"
    return "constant"


def _member_from_attr(name: str, raw: object) -> ApiMember | None:
    if isinstance(raw, property):
        ret = ""
        if raw.fget is not None:
            sig = _safe_signature(raw.fget)
            if "->" in sig:
                ret = " -> " + sig.split("->", 1)[1].strip()
        return ApiMember(name, "property", ret, _first_line(raw.__doc__))
    if isinstance(raw, (staticmethod, classmethod)):
        fn = raw.__func__
        kind = "staticmethod" if isinstance(raw, staticmethod) else "classmethod"
        return ApiMember(name, kind, _safe_signature(fn), _first_line(fn.__doc__))
    if inspect.isfunction(raw):
        return ApiMember(name, "method", _safe_signature(raw), _first_line(raw.__doc__))
    return None


def _extract_class_members(cls: type) -> tuple[ApiMember, ...]:
    if issubclass(cls, enum.Enum):
        return tuple(
            ApiMember(item.name, "member", f"= {item.value!r}", "")
            for item in list(cls)[:120]
        )
    if getattr(cls, "__total__", None) is not None and hasattr(cls, "__annotations__"):
        anns = getattr(cls, "__annotations__", {})
        return tuple(
            ApiMember(name, "option", f": {ann}", "")
            for name, ann in list(anns.items())[:120]
            if isinstance(name, str) and not name.startswith("_")
        )
    members: list[ApiMember] = []
    for name in sorted(cls.__dict__.keys()):
        if name.startswith("_"):
            continue
        member = _member_from_attr(name, cls.__dict__[name])
        if member is not None:
            members.append(member)
    return tuple(members[:200])


def _build_symbol(name: str, obj: object, import_path: str) -> ApiSymbol:
    kind = _symbol_kind(obj)
    if kind in {"class", "enum"}:
        sig = (
            f"class {name}{_safe_signature(obj)}" if kind == "class" else f"enum {name}"
        )
        members = _extract_class_members(obj)  # type: ignore[arg-type]
    elif kind == "function":
        sig = f"def {name}{_safe_signature(obj)}"
        members = ()
    elif hasattr(obj, "__value__"):
        sig = f"type {name} = {getattr(obj, '__value__')!r}"
        members = ()
    else:
        sig = f"{name}: {type(obj).__name__}"
        members = ()
    raw_doc = inspect.getdoc(obj) or ""
    if kind == "constant" and raw_doc == inspect.getdoc(type(obj)):
        raw_doc = ""
    return ApiSymbol(
        name=name,
        import_path=import_path,
        kind=kind,
        signature=sig,
        doc=raw_doc,
        members=members,
    )


def _import_altium_monkey(repo_root: Path) -> ModuleType | None:
    for src_py in (repo_root / "src" / "py", repo_root.parent / "src" / "py"):
        if (src_py / "altium_monkey" / "__init__.py").is_file():
            src_str = str(src_py)
            if src_str not in sys.path:
                sys.path.insert(0, src_str)
            break
    try:
        return importlib.import_module("altium_monkey")
    except Exception:
        return None


def _collect_root_exports(
    pkg: ModuleType, seen: set[str], buckets: dict[str, list[ApiSymbol]]
) -> None:
    for name in list(getattr(pkg, "__all__", ())):
        if not isinstance(name, str) or name.startswith("_") or name in seen:
            continue
        obj = getattr(pkg, name, None)
        if obj is None:
            continue
        seen.add(name)
        mod_name = str(getattr(obj, "__module__", "")).removeprefix("altium_monkey.")
        buckets[_classify_group(name, mod_name)].append(
            _build_symbol(name, obj, f"from altium_monkey import {name}")
        )


def _collect_extra_exports(
    pkg: ModuleType, seen: set[str], buckets: dict[str, list[ApiSymbol]]
) -> None:
    extra = getattr(pkg, "_EXTRA_PUBLIC_SURFACES", {})
    if not isinstance(extra, dict):
        return
    for rel_mod, names in extra.items():
        try:
            submod = importlib.import_module(f"altium_monkey.{rel_mod}")
        except Exception:
            continue
        for name in names:
            if not isinstance(name, str) or name.startswith("_") or name in seen:
                continue
            obj = getattr(submod, name, None)
            if obj is None:
                continue
            seen.add(name)
            buckets[_classify_group(name, str(rel_mod))].append(
                _build_symbol(name, obj, f"from altium_monkey.{rel_mod} import {name}")
            )


def _collect_fab_exports(seen: set[str], buckets: dict[str, list[ApiSymbol]]) -> None:
    try:
        fab_mod = importlib.import_module("altium_monkey.fab")
    except Exception:
        return
    for name in list(getattr(fab_mod, "__all__", ())):
        if not isinstance(name, str) or name.startswith("_") or name in seen:
            continue
        obj = getattr(fab_mod, name, None)
        if obj is None:
            continue
        seen.add(name)
        buckets["fab"].append(
            _build_symbol(name, obj, f"from altium_monkey.fab import {name}")
        )


def collect_api_groups(repo_root: Path) -> tuple[ApiGroup, ...]:
    pkg = _import_altium_monkey(repo_root)
    if pkg is None:
        return ()
    seen: set[str] = set()
    buckets: dict[str, list[ApiSymbol]] = {slug: [] for slug, _, _ in _GROUP_DEFS}
    _collect_root_exports(pkg, seen, buckets)
    _collect_fab_exports(seen, buckets)
    _collect_extra_exports(pkg, seen, buckets)

    groups: list[ApiGroup] = []
    for slug, title, desc in _GROUP_DEFS:
        syms = sorted(
            buckets[slug], key=lambda item: (item.kind != "class", item.name.lower())
        )
        if syms:
            groups.append(
                ApiGroup(slug=slug, title=title, description=desc, symbols=tuple(syms))
            )
    return tuple(groups)


def render_api_group_page(group: ApiGroup) -> tuple[str, tuple[TocEntry, ...]]:
    toc: list[TocEntry] = []
    cards: list[str] = []
    filter_bar = (
        '<div class="mk-filter-bar" data-filter-scope="api">'
        f'<input type="search" id="api-search" placeholder="Filter {len(group.symbols)} symbols..." aria-label="Filter API symbols">'
        '<select id="api-kind" aria-label="Filter by symbol kind">'
        '<option value="">All kinds</option>'
        '<option value="class">Classes</option>'
        '<option value="enum">Enums</option>'
        '<option value="function">Functions</option>'
        '<option value="constant">Constants</option>'
        "</select>"
        f'<span class="mk-filter-count" id="api-count">{len(group.symbols)} / {len(group.symbols)} shown</span>'
        "</div>"
    )
    badge_map = {
        "class": "info",
        "enum": "divergence",
        "function": "fixed",
        "constant": "recorded",
    }
    for sym in group.symbols:
        anchor = f"sym-{sym.name.lower()}"
        toc.append(TocEntry(2, anchor, sym.name))
        sig_html = highlight_code(sym.signature, "python")
        imp_html = highlight_code(sym.import_path, "python")
        search_blob = f"{sym.name} {sym.kind} {sym.import_path} {sym.doc[:160]}".lower()
        cards.append(
            f'<article class="mk-api-card" id="{html.escape(anchor, quote=True)}" '
            f'data-kind="{html.escape(sym.kind, quote=True)}" '
            f'data-search="{html.escape(search_blob, quote=True)}">'
            '<div class="mk-aod-head">'
            f'<span class="mk-badge" data-kind="{badge_map.get(sym.kind, "recorded")}">{html.escape(sym.kind)}</span>'
            f"<h3>{html.escape(sym.name)}</h3>"
            "</div>"
            f'<div class="mk-api-sig"><code>{imp_html}</code></div>'
            f'<div class="mk-api-sig"><code>{sig_html}</code></div>'
            f"{_render_doc_paragraphs(sym.doc)}"
            f"{_render_members_table(sym.members)}"
            "</article>"
        )

    header = (
        f"<h1>{html.escape(group.title)}</h1>"
        f"<p>{html.escape(group.description)}</p>"
        f"{filter_bar}"
    )
    return header + "\n".join(cards), tuple(toc[:60])


def _render_doc_paragraphs(doc: str) -> str:
    if not doc.strip():
        return ""
    paras = [p.strip() for p in doc.split("\n\n") if p.strip()]
    return "\n".join(
        f"<p>{html.escape(' '.join(p.splitlines()))}</p>" for p in paras[:4]
    )


def _render_members_table(members: tuple[ApiMember, ...]) -> str:
    if not members:
        return ""
    rows = [
        "<tr>"
        f'<td><span class="mk-badge" data-kind="recorded">{html.escape(m.kind)}</span></td>'
        f"<td><code>{html.escape(f'{m.name}{m.signature}')}</code></td>"
        f"<td>{html.escape(m.summary)}</td>"
        "</tr>"
        for m in members
    ]
    return (
        "<details>"
        f"<summary>Members ({len(members)})</summary>"
        '<div class="mk-table-wrap"><table>'
        "<thead><tr><th>Kind</th><th>Signature</th><th>Summary</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody>"
        "</table></div></details>"
    )
