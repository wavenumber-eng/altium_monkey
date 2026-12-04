"""IPC-2581B from a board's Fab view (``Fab.to_ipc2581``): the lowering
reads only the view's queries, so a view read from its dump writes the same
document.

The view is read as IPC-2581 reads it: saved geometry, a panel's copies as
steps, the variant as for fabrication. The board is the root step, named by
the writer; each child board a panel's arrays place is a step of its own,
once per set of layers its copies transmit, placed by ``StepRepeat`` rows:
one for a grid of copies, one per copy otherwise. Copies a ``StepRepeat``
cannot hold (an angle the schema's ``angleType`` cannot write, a child that
embeds its own ancestor, a child with no step) are written in the parent's
step, from the panel's flattened view (one level, as its Gerber).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from msgspec import UNSET

from altium_monkey._version import __version__
from altium_monkey.altium_text_helpers import xml_boolean
from altium_monkey.fab.view.queries import FabView
from altium_monkey.fab_view_contracts.generated import (
    FabDiagnostic,
    FabDiagnosticRole,
    FabNegativeStandoffs,
    FabParameter,
    FabRepeat,
    FabSeverity,
)

from .format_geometry import _nm
from .identifiers import (
    QUALIFIED_NAME,
    IdentifierRegistry,
    IdentifierSnapshot,
    qualified_name,
)
from .model import IPC2581_NAMESPACE, PcbIpc2581ExportError, _StandardShape
from .step_repeats import StepRepeatRow, angle_text, repeat_rows
from .view_step import (
    CopiedRepeats,
    Step,
    prepare_step,
    validate_document_layers,
    validate_virtual_layers,
)
from .view_xml import (
    StepWriter,
    content_layers,
    land_shape,
    layer_row,
    pin_shape,
    shape_id,
    stackup_group,
)
from .view_shapes import dictionary_entry
from .xml_writer import XmlText, attrs, document_text, escaped

if TYPE_CHECKING:
    from altium_monkey.fab.virtual._types import VirtualLayerOptions

# The scopes of a step's own diagnostics, after its layer keys'.
_SCOPES = ("holes", "profile", "board", "components", "packages")
# Each written role's diagnostic role.
_ROLES: dict[str, FabDiagnosticRole] = {
    "conductor": "conductor",
    "plane": "plane_copper",
    "dielectric": "dielectric",
    "silkscreen": "silkscreen",
    "solder_mask": "solder_mask",
    "paste": "paste",
    "document": "mechanical",
    "assembly": "mechanical",
}


@dataclass(frozen=True)
class WriterOptions:
    """The IPC-2581 writer's own options: the root step's name, the history
    timestamp (``xs:dateTime``), negative standoff handling, BOM flags, and
    optional document-layer and virtual-layer selections."""

    step_name: str
    creation_date: str
    negative_standoffs: FabNegativeStandoffs = "zero"
    bom: bool = True
    populate: bool = False
    document_layers: tuple[str, ...] | None = None
    virtual_layers: tuple[str, ...] = ()
    virtual_options: VirtualLayerOptions | None = None


@dataclass(frozen=True)
class _PreparedBomRef:
    name: str
    package_ref: str
    layer_ref: str


@dataclass(frozen=True)
class _PreparedBomItem:
    oem_design_number_ref: str
    part_number: str
    description: str
    quantity: int
    pin_count: int
    fitted: bool
    refs: tuple[_PreparedBomRef, ...]
    characteristics: tuple[FabParameter, ...]


@dataclass(frozen=True)
class _PreparedBom:
    name: str
    step_name: str
    items: tuple[_PreparedBomItem, ...]


@dataclass(frozen=True)
class Ipc2581Document:
    """The document's bytes, its diagnostics (the view's, then the
    writer's) and how many items it writes."""

    data: bytes
    diagnostics: tuple[FabDiagnostic, ...]
    count: int


@dataclass
class _Node:
    """A step to write: its view, the keys its copies leave empty, the
    files of the boards above it, its repeats and the copies it holds."""

    key: str
    name: str
    view: FabView
    emptied: frozenset[str]
    chain: tuple[str, ...]
    rows: list[StepRepeatRow] = field(default_factory=list)
    copied: set[str] = field(default_factory=set)

    @property
    def step(self) -> str:
        return self.view.board().step


# A group of copies: its array's record, its child's step and the keys it
# transmits (None: every key).
_Group = tuple[str, str, tuple[str, ...] | None]


class _Notes:
    """The writer's own diagnostics."""

    def __init__(self) -> None:
        self.items: list[FabDiagnostic] = []

    def add(
        self,
        node: _Node,
        role: FabDiagnosticRole,
        note: tuple[str, FabSeverity, str, str | None, str | None],
    ) -> None:
        code, severity, message, key, source = note
        self.items.append(
            FabDiagnostic(
                role=role,
                layer_key=key if key is not None else UNSET,
                severity=severity,
                code=code,
                source=source if source is not None else UNSET,
                step=node.step,
                message=message,
            )
        )


class _Tree:
    """The root step and each child step its repeats reach, breadth first,
    each once per (child step, transmitted keys)."""

    def __init__(self, view: FabView, name: str, notes: _Notes) -> None:
        root = _Node(name, name, view, frozenset(), (view.board().file.sha256,))
        self.nodes = [root]
        self._by_key = {root.key: root}
        self._notes = notes
        for node in self.nodes:
            self._visit(node)

    def _visit(self, node: _Node) -> None:
        """A step's groups of copies (one array's copies of one child step
        transmitting one set of keys), each repeats of its child's step or,
        where they cannot be, the step's own content."""

        groups: dict[_Group, list[FabRepeat]] = {}
        for repeat in node.view.repeats():
            layers = repeat.layers if isinstance(repeat.layers, tuple) else None
            record = repeat.id.split("[", 1)[0]
            groups.setdefault((record, repeat.step, layers), []).append(repeat)
        for (record, step, layers), repeats in groups.items():
            label = f"EmbeddedBoards6 record {record[1:]} of {node.name}"
            child = self._writable(node, node.view.child(step), repeats, label)
            if child is None:
                node.copied.update(repeat.id for repeat in repeats)
                continue
            key = (
                f"step:{step}" if layers is None else f"step:{step}|{','.join(layers)}"
            )
            rows = repeat_rows([repeat.placement for repeat in repeats], key)
            node.rows.extend(rows or ())
            if key not in self._by_key:
                self._add(node, key, child, layers)

    def _add(
        self, node: _Node, key: str, child: FabView, layers: tuple[str, ...] | None
    ) -> None:
        """A child step: its keys the copies do not transmit left empty."""

        emptied = (
            frozenset(row.key for row in child.layers()) - set(layers)
            if layers is not None
            else frozenset()
        )
        found = _Node(
            key,
            child.board().name,
            child,
            emptied,
            (*node.chain, child.board().file.sha256),
        )
        self._by_key[key] = found
        self.nodes.append(found)

    def _writable(
        self,
        node: _Node,
        child: FabView | None,
        repeats: list[FabRepeat],
        label: str,
    ) -> FabView | None:
        """The child view a group of copies is written as repeats of; None
        where they cannot be, its copies the parent step's own, with a note."""

        problem: tuple[str, FabSeverity, str] | None = None
        if child is None or child.profile() is None:
            problem = (
                "ipc2581_step_not_written",
                "warning",
                f"{label}: the child board has no IPC-2581 step; its copies are "
                "written in the parent step",
            )
        elif child.board().file.sha256 in node.chain:
            problem = (
                "ipc2581_step_cycle",
                "warning",
                f"{label}: {child.board().file.file_name} embeds a board that "
                "embeds it; its copies are written in the parent step, one level "
                "deep",
            )
        elif angle_text(repeats[0].placement) is None:
            problem = (
                "ipc2581_array_written_as_copies",
                "info",
                f"{label}: IPC-2581 writes a step repeat's angle with 3 digits, "
                "two after the point; its copies are written in the parent step",
            )
        if problem is None:
            return child
        code, severity, message = problem
        self._notes.items.append(
            FabDiagnostic(
                role="board",
                severity=severity,
                code=code,
                step=node.step,
                message=message,
            )
        )
        return None


def lower_ipc2581(
    view: FabView,
    options: WriterOptions,
    flattened: Callable[[], FabView] | None = None,
) -> Ipc2581Document:
    """The IPC-2581B document of ``view`` (saved, steps, fabrication) with
    the writer's ``options``. ``flattened`` gives the same board's view
    with its copies flattened, which states the copies a ``StepRepeat``
    cannot hold; without it they are not written, and reported."""

    if not options.step_name.strip():
        raise ValueError("the step name must not be blank")
    doc_filter = validate_document_layers(options.document_layers)
    virt_layers = validate_virtual_layers(options.virtual_layers)
    notes = _Notes()
    tree = _Tree(view, options.step_name, notes)
    steps = [
        _prepared(
            node,
            flattened,
            notes,
            doc_filter,
            virt_layers,
            options.virtual_options,
        )
        for node in tree.nodes
    ]
    nodes = {step.key: node for step, node in zip(steps, tree.nodes, strict=True)}
    shapes = _shapes(steps, nodes, notes)
    ids = _registry(steps, shapes)
    ecad_w = XmlText(1)
    count, written_components = _ecad(ecad_w, steps, nodes, ids, shapes, options, notes)
    boms = _prepare_boms(steps, ids, written_components, options)
    w = XmlText(1)
    _content(w, steps, ids, shapes, boms)
    _logistic_header(w)
    _history(w, view, options)
    for bom in boms:
        _write_bom(w, bom, options)
    w.extend(ecad_w)
    if boms:
        _write_avl(w, boms, options)
    diagnostics = (*_view_diagnostics(steps, include_bom=options.bom), *notes.items)
    data = document_text('IPC-2581 revision="B"', IPC2581_NAMESPACE, w)
    return Ipc2581Document(data, diagnostics, count)


def _prepared(
    node: _Node,
    flattened: Callable[[], FabView] | None,
    notes: _Notes,
    document_layers: frozenset[str] | None,
    virtual_layers: tuple[str, ...] = (),
    virtual_options: VirtualLayerOptions | None = None,
) -> Step:
    copied: CopiedRepeats | None = None
    if node.copied:
        flat = _flattened(node, flattened)
        if flat is None:
            notes.items.append(
                FabDiagnostic(
                    role="board",
                    severity="error",
                    code="ipc2581_feature_not_written",
                    step=node.step,
                    message=f"{node.name}: copies {', '.join(sorted(node.copied))} "
                    "are not written: no flattened view states them",
                )
            )
        else:
            copied = CopiedRepeats(frozenset(node.copied), flat)
    scope = "" if node.key == notes_root_key(node) else f"{node.key}/"
    return prepare_step(
        node.view,
        (node.key, node.name, scope),
        node.emptied,
        copied,
        lambda *note: notes.add(
            node, "board" if note[3] is None else "conductor", note
        ),
        document_layers,
        virtual_layers,
        virtual_options,
    )


def notes_root_key(node: _Node) -> str:
    """The root step's key: the one with no board above it."""

    return node.key if len(node.chain) == 1 else ""


def _flattened(node: _Node, flattened: Callable[[], FabView] | None) -> FabView | None:
    if flattened is None:
        return None
    flat = flattened()
    return flat if len(node.chain) == 1 else flat.child(node.step)


def _shapes(
    steps: list[Step], nodes: dict[str, _Node], notes: _Notes
) -> dict[int, _StandardShape]:
    """Each land's standard shape, by the land; a land with none is left out
    and reported."""

    found: dict[int, _StandardShape] = {}
    for step in steps:
        for stack in step.padstacks:
            for key, land in stack.lands:
                try:
                    found[id(land)] = land_shape(land)
                except PcbIpc2581ExportError as error:
                    notes.add(
                        nodes[step.key],
                        "packages",
                        (
                            "ipc2581_feature_not_written",
                            "error",
                            f"{error.code}: {error.detail}",
                            key,
                            stack.source,
                        ),
                    )
    return found


def _shape_order(
    steps: list[Step], shapes: dict[int, _StandardShape]
) -> list[_StandardShape]:
    """The dictionary's shapes, each once, in the order the steps use them:
    each padstack's lands, then each package's pins."""

    order: dict[_StandardShape, None] = {}
    for step in steps:
        for stack in step.padstacks:
            for _, land in stack.lands:
                shape = shapes.get(id(land))
                if shape is not None:
                    order.setdefault(shape, None)
    for step in steps:
        for _, package in step.packages:
            for pin in package.pins:
                try:
                    order.setdefault(pin_shape(pin)[0], None)
                except PcbIpc2581ExportError:
                    continue
    return list(order)


def _registry(
    steps: list[Step], shapes: dict[int, _StandardShape]
) -> IdentifierSnapshot:
    registry = IdentifierRegistry()
    for step in steps:
        registry.add("step", step.key, preferred=step.name)
    for step in steps:
        for layer in step.layers:
            registry.add("layer", layer.key)
        for name in sorted(_nets(step)):
            registry.add("net", name)
        _register_parts(registry, step)
    for step in steps:
        for net in step.view.nets():
            if isinstance(net.merged, str):
                registry.alias("net", net.name, net.merged)
    for shape in _shape_order(steps, shapes):
        registry.add("shape", shape_id(shape))
    return registry.freeze()


def _nets(step: Step) -> set[str]:
    """The net names a step's items and padstacks name."""

    names = {stack.net for stack in step.padstacks if stack.net}
    for items in step.features.values():
        names.update(
            item.net for item in items if isinstance(item.net, str) and item.net.strip()
        )
    return {name for name in names if name is not None}


def _register_parts(registry: IdentifierRegistry, step: Step) -> None:
    """A step's packages, pins and components, by sources its scope
    qualifies."""

    for key, package in step.packages:
        scoped = step.scoped(key)
        registry.add("package", scoped, preferred=package.name)
        for pin in package.pins:
            preferred = (
                pin.name if QUALIFIED_NAME.fullmatch(pin.name) else f"PIN_{pin.name}"
            )
            registry.add(f"pin:{scoped}", pin.name, preferred=preferred)
    for key, _, component in step.components:
        registry.add("component", step.scoped(key), preferred=component.designator)


def _content(
    w: XmlText,
    steps: list[Step],
    ids: IdentifierSnapshot,
    shapes: dict[int, _StandardShape],
    boms: list[_PreparedBom],
) -> None:
    w.open("Content", ' roleRef="SENDER"')
    w.empty(
        "FunctionMode",
        ' mode="USERDEF" level="1" comment="PCB fabrication data"',
    )
    for step in steps:
        w.empty("StepRef", f' name="{escaped(ids.get("step", step.key))}"')
    named: dict[str, None] = {}
    for step in steps:
        for key in content_layers(step):
            named.setdefault(ids.get("layer", key), None)
    for name in named:
        w.empty("LayerRef", f' name="{escaped(name)}"')
    for bom in boms:
        w.empty("BomRef", f' name="{escaped(bom.name)}"')
    if boms:
        w.empty("AvlRef", ' name="AVL"')
    order = _shape_order(steps, shapes)
    if order:
        w.open("DictionaryStandard", ' units="MILLIMETER"')
        for shape in order:
            dictionary_entry(w, escaped(ids.get("shape", shape_id(shape))), shape)
        w.close("DictionaryStandard")
    w.close("Content")


def _logistic_header(w: XmlText) -> None:
    w.open("LogisticHeader")
    w.empty("Role", ' id="SENDER" roleFunction="SENDER"')
    w.empty(
        "Enterprise", ' id="ALTIUM_MONKEY" name="altium-monkey" code="ALTIUM_MONKEY"'
    )
    w.empty(
        "Person", ' name="altium-monkey" enterpriseRef="ALTIUM_MONKEY" roleRef="SENDER"'
    )
    w.close("LogisticHeader")


def _history(w: XmlText, view: FabView, options: WriterOptions) -> None:
    w.open(
        "HistoryRecord",
        attrs(
            {
                "number": "1",
                "origination": options.creation_date,
                "software": "altium-monkey",
                "lastChange": options.creation_date,
            }
        ),
    )
    w.open(
        "FileRevision",
        attrs(
            {
                "fileRevisionId": view.board().file.sha256,
                "comment": "Generated from one immutable PcbDoc revision",
            }
        ),
    )
    w.open(
        "SoftwarePackage",
        attrs(
            {"name": "altium-monkey", "vendor": "Wavenumber", "revision": __version__}
        ),
    )
    w.empty("Certification", ' certificationStatus="SELFTEST"')
    w.close("SoftwarePackage")
    w.close("FileRevision")
    w.close("HistoryRecord")


def _ecad(
    w: XmlText,
    steps: list[Step],
    nodes: dict[str, _Node],
    ids: IdentifierSnapshot,
    shapes: dict[int, _StandardShape],
    options: WriterOptions,
    notes: _Notes,
) -> tuple[int, dict[str, dict[str, tuple[str, str, str, int]]]]:
    w.open("Ecad", ' name="BOARD"')
    w.empty("CadHeader", ' units="MILLIMETER"')
    w.open("CadData")
    _layers_and_stackup(w, steps, ids)
    count = 0
    written_components: dict[str, dict[str, tuple[str, str, str, int]]] = {}
    for step in steps:
        node = nodes[step.key]
        writer = StepWriter(
            step,
            ids,
            shapes,
            options.negative_standoffs,
            lambda *note, node=node, step=step: notes.add(
                node, _note_role(step, note[3]), note
            ),
        )
        writer.write(w, node.rows)
        count += writer.written
        written_components[step.key] = writer.written_components
    w.close("CadData")
    w.close("Ecad")
    return count, written_components


def _prepare_boms(
    steps: list[Step],
    ids: IdentifierSnapshot,
    written_components: dict[str, dict[str, tuple[str, str, str, int]]],
    options: WriterOptions,
) -> list[_PreparedBom]:
    """Prepare one IPC-2581 ``<Bom>`` per step with at least one written BOM
    item; empty when ``options.bom`` is false or no step writes components."""

    if not options.bom:
        return []
    bom_ids = IdentifierRegistry()
    raw_boms: list[tuple[Step, list[tuple[str, _PreparedBomItem]]]] = []
    for step in steps:
        written = written_components.get(step.key, {})
        if not written:
            continue
        items: list[tuple[str, _PreparedBomItem]] = []
        for line in step.view.bom():
            refs = [
                _PreparedBomRef(name=ref_des, package_ref=pkg_ref, layer_ref=layer_ref)
                for comp_id in line.components
                if comp_id in written
                for ref_des, pkg_ref, layer_ref, _ in (written[comp_id],)
            ]
            if not refs:
                continue
            first_comp = next(c for c in line.components if c in written)
            pin_count = written[first_comp][3]
            source_key = f"{step.key}:{line.id}"
            preferred = (
                line.design_number.strip() or line.part_number.strip() or line.id
            )
            bom_ids.add("oem", source_key, preferred=preferred)
            items.append(
                (
                    source_key,
                    _PreparedBomItem(
                        oem_design_number_ref="",
                        part_number=line.part_number,
                        description=line.description,
                        quantity=len(refs),
                        pin_count=pin_count,
                        fitted=line.fitted,
                        refs=tuple(refs),
                        characteristics=line.characteristics,
                    ),
                )
            )
        if items:
            raw_boms.append((step, items))
    if not raw_boms:
        return []
    for index, (step, _) in enumerate(raw_boms):
        preferred_bom = "BOM" if index == 0 else f"BOM_{ids.get('step', step.key)}"
        bom_ids.add("bom", step.key, preferred=preferred_bom)
    snapshot = bom_ids.freeze()
    prepared: list[_PreparedBom] = []
    for step, items in raw_boms:
        resolved_items = tuple(
            _PreparedBomItem(
                oem_design_number_ref=snapshot.get("oem", source_key),
                part_number=item.part_number,
                description=item.description,
                quantity=item.quantity,
                pin_count=item.pin_count,
                fitted=item.fitted,
                refs=item.refs,
                characteristics=item.characteristics,
            )
            for source_key, item in items
        )
        prepared.append(
            _PreparedBom(
                name=snapshot.get("bom", step.key),
                step_name=ids.get("step", step.key),
                items=resolved_items,
            )
        )
    return prepared


def _write_bom(w: XmlText, bom: _PreparedBom, options: WriterOptions) -> None:
    w.open("Bom", attrs({"name": bom.name}))
    w.open("BomHeader", attrs({"assembly": bom.step_name, "revision": "1"}))
    w.empty("StepRef", attrs({"name": bom.step_name}))
    w.close("BomHeader")
    for item in bom.items:
        item_attrs: dict[str, str] = {
            "OEMDesignNumberRef": item.oem_design_number_ref,
            "quantity": str(item.quantity),
            "pinCount": str(item.pin_count),
            "category": "ELECTRICAL",
            "internalPartNumber": item.part_number,
            "description": item.description,
        }
        w.open("BomItem", attrs(item_attrs))
        for ref in item.refs:
            ref_attrs: dict[str, str] = {
                "name": ref.name,
                "packageRef": ref.package_ref,
            }
            if options.populate:
                ref_attrs["populate"] = xml_boolean(item.fitted)
            ref_attrs["layerRef"] = ref.layer_ref
            w.empty("RefDes", attrs(ref_attrs))
        if item.characteristics:
            w.open("Characteristics", ' category="ELECTRICAL"')
            for param in item.characteristics:
                w.empty(
                    "Textual",
                    attrs(
                        {
                            "textualCharacteristicName": param.name,
                            "textualCharacteristicValue": param.value,
                        }
                    ),
                )
            w.close("Characteristics")
        else:
            w.empty("Characteristics", ' category="ELECTRICAL"')
        w.close("BomItem")
    w.close("Bom")


def _write_avl(w: XmlText, boms: list[_PreparedBom], options: WriterOptions) -> None:
    w.open("Avl", ' name="AVL"')
    w.empty(
        "AvlHeader",
        attrs(
            {
                "title": "AVL",
                "source": "altium-monkey",
                "author": "altium-monkey",
                "datetime": options.creation_date,
                "version": "1",
            }
        ),
    )
    for bom in boms:
        for item in bom.items:
            mpn_name = qualified_name(
                item.part_number.strip() or item.oem_design_number_ref
            )
            w.open(
                "AvlItem",
                attrs({"OEMDesignNumber": item.oem_design_number_ref}),
            )
            w.open("AvlVmpn", ' qualified="true" chosen="true"')
            w.empty("AvlMpn", attrs({"name": mpn_name}))
            w.empty("AvlVendor", ' enterpriseRef="ALTIUM_MONKEY"')
            w.close("AvlVmpn")
            w.close("AvlItem")
    w.close("Avl")


def _layers_and_stackup(w: XmlText, steps: list[Step], ids: IdentifierSnapshot) -> None:
    """Every step's layers, each name once, then the one stackup: a group
    per step, the overall thickness the first stacked step's."""

    declared: set[str] = set()
    for step in steps:
        for layer in step.layers:
            row = layer_row(ids, layer)
            if row["name"] not in declared:
                declared.add(row["name"])
                w.empty("Layer", attrs(row))
    stacked = [step for step in steps if step.stackup is not None]
    if not stacked:
        return
    first = stacked[0].stackup
    assert first is not None
    w.open(
        "Stackup",
        f' name="Stackup" overallThickness="{_nm(first.thickness)}" tolPlus="0"'
        ' tolMinus="0" whereMeasured="OTHER"',
    )
    for step in stacked:
        stackup_group(w, ids, step)
    w.close("Stackup")


def _note_role(step: Step, key: str | None) -> FabDiagnosticRole:
    if key is None:
        return "packages"
    for layer in step.layers:
        if key == layer.key or key in layer.keys:
            return _ROLES[layer.role]
    return "board"


def _view_diagnostics(
    steps: list[Step], *, include_bom: bool = True
) -> list[FabDiagnostic]:
    """The view's diagnostics of what the document reads: each written key,
    then the holes, profile, board, components, packages and (when BOM is
    enabled) bom; each view once, followed by deduplicated virtual-layer diagnostics."""

    from altium_monkey.fab.virtual._params import VirtualDiagnosticCollector

    scopes = (*_SCOPES, "bom") if include_bom else _SCOPES
    found: list[FabDiagnostic] = []
    virtual_collector = VirtualDiagnosticCollector()
    seen: set[str] = set()
    for step in steps:
        view = step.view
        if view.board().step in seen:
            continue
        seen.add(view.board().step)
        for layer in step.layers:
            for key in layer.keys:
                found.extend(view.diagnostics(key))
        for scope in scopes:
            found.extend(view.diagnostics(scope))
        virtual_collector.extend(step.virtual_diagnostics)
    found.extend(virtual_collector.to_tuple())
    return found


__all__ = ["Ipc2581Document", "WriterOptions", "lower_ipc2581"]
