"""Join system terminals to the compiled pins of their child projects.

The join models Altium's system compile, which reads a system pin's stored
``ExternalNetName`` (Altium's net name lookup on an SdDoc pin) whatever
the child component's marking. Altium's import comparator lists only child
components marked ``System`` = ``Connector`` (its parameter lookup: parameter
name ignoring case, every value of that name compared ignoring case). Here
every child component is a
candidate, marked connectors first: a system component paired with a child
component that is not marked (or is marked ``System`` = ``Block``, which the
import does not bring in) still joins by its stored ids, with a
``child_connector_unmarked`` warning naming the stale marking. Candidates are
keyed by the physical document's ``DocumentID``. Altium's project import
first registers a stored project ``DocumentUniqueId``, and a registration does
not replace a nonempty ID. Altium's schematic load supplies the header ID only
when registration is empty, so every channel instance of one sheet shares its
assigned ID. The system components of one module are keyed by their
``ParentSourceId``. Within each key, Altium's perfect-match pairing pairs each
system component, in order, with the first unused child candidate whose
``DM_UniqueId`` equals its ``SourceId`` (compared exactly, both non-empty).
Pairing is per component object, so connectors that share a designator
(``J?``) stay distinct. The module's system components come in persisted
order: the document's components that belong to the module, as the system
design reader added them module by module. ``ParentSourceId`` is read with
Altium's string parameter lookup: name ignoring case, first value.
A document with neither a registered nor a loaded header ID pairs nothing.
A system pin then matches a child pin by ``SourceId`` = ``UniqueIdName``,
with no name matching, one to one: Altium's pin difference report sorts
both pin lists by that id and marks each pin used once it pairs, so a second
system pin with the same ``SourceId`` stays unmatched. ``List.Sort`` is not
stable, so Altium does not define which of two such pins wins; here the
first in persisted order does. ``SourceId`` is read like ``ParentSourceId``.
Names are compared ignoring case as .NET ``OrdinalIgnoreCase`` does: each
character's simple uppercase mapping, one character to one. A system
component without a pair finds no child. A child pin's net name is what the import writes as
``ExternalNetName`` (Altium's net name lookup): none for a net with no
pin, or with one pin and fewer than two net items; otherwise the flattened
net name. The owner net is the compiled flat net holding the pin. A later pin
with the same unique id as an earlier one is ignored, as Altium's pin
add test ignores it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from ._altium_mbsdoc_graph import (
    MbsComponent,
    MbsModule,
    MbsObjectRef,
    MbsParameter,
)
from ._altium_multiboard_diagnostics import (
    MultiboardDiagnostic,
    MultiboardDiagnosticCode,
)
from ._altium_multiboard_netlist_types import (
    MbsChildContributor,
    MbsChildContributorKind,
    MbsChildJoin,
    MbsChildJoinReason,
    MbsChildJoinStatus,
    MbsChildNet,
    MbsTerminal,
)
from .altium_compiled_design_model import (
    AltiumCompiledComponent,
    AltiumCompiledDesign,
    AltiumCompiledNet,
)
from .altium_design import AltiumDesign
from ._prjpcb_documents import host_document_path
from .altium_mbsdoc import AltiumMbsDoc


@dataclass(frozen=True)
class CompiledChild:
    """A compiled child project and its registered schematic document IDs.

    ``document_ids`` maps a compiled logical document ``source_path`` to the
    registered project ``DocumentUniqueId`` when present, otherwise the loaded
    SchDoc ``UniqueID``, or None when neither supplies an ID.
    """

    design: AltiumCompiledDesign
    document_ids: Mapping[str, str | None]


type ChildCompiler = Callable[[Path], CompiledChild]
# Index of a connector in ``AltiumCompiledDesign.components``.
type _ComponentKey = int


def compile_child_project(path: Path) -> CompiledChild:
    """Load and compile one child ``.PrjPcb`` with its registered document IDs."""
    design = AltiumDesign.from_prjpcb(path)
    compiled = design.compile()
    return _compiled_child(design, compiled, path)


def _compiled_child(
    design: AltiumDesign, compiled: AltiumCompiledDesign, path: Path
) -> CompiledChild:
    """Retain document registration for an already prepared generation."""
    folder = path.parent
    registered = (
        {
            _path_key(host_document_path(folder, entry["path"])): entry["unique_id"]
            for entry in design.project.documents
        }
        if design.project is not None
        else {}
    )
    # Altium's project import registers DocumentUniqueId first, and a
    # registration cannot replace a nonempty ID.
    by_file = {
        _path_key(Path(schdoc.filepath)): (
            registered.get(_path_key(Path(schdoc.filepath)))
            or schdoc._file_unique_id
            or None
        )
        for schdoc in design.schdocs
        if schdoc.filepath is not None
    }
    document_ids = {
        document.source_path: by_file.get(
            _path_key(folder / document.source_path.replace("\\", "/"))
        )
        for document in compiled.logical_documents
    }
    return CompiledChild(compiled, document_ids)


def _path_key(path: Path) -> str:
    return str(path.resolve()).casefold()


_FLAT_SCOPE = "compiled_flat"
# Compiled item rows that are not Altium net items: the terminal row repeats
# the pin, and wires only carry connectivity.
_NOT_NET_ITEMS = frozenset({"terminal", "wire"})
_CONTRIBUTOR_KINDS = {
    "net_label": MbsChildContributorKind.NET_LABEL,
    "port": MbsChildContributorKind.PORT,
    "power_port": MbsChildContributorKind.POWER_PORT,
}


@dataclass(frozen=True)
class ChildJoinModel:
    """Joins in terminal order, the joined child nets, and join diagnostics."""

    joins: tuple[MbsChildJoin, ...]
    child_nets: tuple[MbsChildNet, ...]
    diagnostics: tuple[MultiboardDiagnostic, ...]


def _net_name(pin_count: int, item_count: int, name: str) -> str | None:
    """Altium's net name lookup over the compiled flat net."""
    if pin_count == 0 or (pin_count == 1 and item_count < 2):
        return None
    return name


# Simple uppercase mappings that Python's full mapping expands: the Greek
# lowercase letters with iota subscript map to their titlecase forms.
_SIMPLE_UPPER = {
    **{
        chr(code): chr(code + 8)
        for base in (0x1F80, 0x1F90, 0x1FA0)
        for code in range(base, base + 8)
    },
    "\u1fb3": "\u1fbc",
    "\u1fc3": "\u1fcc",
    "\u1ff3": "\u1ffc",
}


def _ordinal_upper(text: str) -> str:
    """.NET ``OrdinalIgnoreCase`` key: each character's simple uppercase
    mapping. A full mapping that expands (U+00DF to ``SS``) is not a
    simple mapping, so that character is kept."""
    return "".join(_simple_upper(char) for char in text)


def _simple_upper(char: str) -> str:
    mapped = _SIMPLE_UPPER.get(char)
    if mapped is not None:
        return mapped
    upper = char.upper()
    return upper if len(upper) == 1 else char


class _HasParameters(Protocol):
    @property
    def parameters(self) -> tuple[MbsParameter, ...]: ...


def _comparator_parameter(owner: _HasParameters, name: str) -> str | None:
    """Altium's string parameter lookup: name ignoring case, first value.

    None when the parameter is absent (Altium then reads the empty string).
    """
    key = _ordinal_upper(name)
    for parameter in owner.parameters:
        if _ordinal_upper(parameter.name) == key:
            return parameter.value or ""
    return None


def _has_system_value(component: AltiumCompiledComponent, value: str) -> bool:
    """Whether a ``System`` parameter holds ``value``, as Altium's parameter
    lookup finds it."""
    return any(
        _ordinal_upper(name) == "SYSTEM" and _ordinal_upper(text) == value
        for name, text in component.parameters
    )


class _StaleMarking(StrEnum):
    """Why a child candidate is not a marked ``System`` = ``Connector``."""

    UNMARKED = "unmarked"
    BLOCK = "block"


def _stale_marking(component: AltiumCompiledComponent) -> _StaleMarking | None:
    """None for a marked connector (Altium's is connector)."""
    if _has_system_value(component, "CONNECTOR"):
        return None
    if _has_system_value(component, "BLOCK"):
        return _StaleMarking.BLOCK
    return _StaleMarking.UNMARKED


def _physical_child_components(
    compiled: AltiumCompiledDesign,
) -> tuple[AltiumCompiledComponent, ...]:
    if not compiled._component_body_evidence:
        return compiled.components
    from .altium_design_compiler import _merge_compiled_component_group

    bodies: dict[tuple[str, str, int, str], list[AltiumCompiledComponent]] = {}
    for body in compiled._component_body_evidence:
        for occurrence in body._managed_source_component_occurrences:
            bodies.setdefault(occurrence, []).append(body)
    result: list[AltiumCompiledComponent] = []
    for component in compiled.components:
        by_document: dict[str, list[AltiumCompiledComponent]] = {}
        # Altium's component adapter collection filters the original aggregate's
        # sub-parts by schematic/hierarchy before choosing its local
        # representative.
        for occurrence in component._managed_source_component_occurrences:
            by_document.setdefault(occurrence[0], []).extend(bodies[occurrence])
        result.extend(
            _merge_compiled_component_group(subset) for subset in by_document.values()
        )
    return tuple(result)


def _physical_child_pin_uids(
    compiled: AltiumCompiledDesign,
    components: tuple[AltiumCompiledComponent, ...],
) -> dict[_ComponentKey, frozenset[str]] | None:
    if compiled._physical_component_pin_uids is None:
        return None
    return {
        position: frozenset(
            compiled._physical_component_pin_uids[
                component._managed_source_component_occurrences
            ]
        )
        for position, component in enumerate(components)
    }


class _ChildIndex:
    """Connector groups, pins, and flat nets of one compiled child."""

    def __init__(self, design_unit: str, child: CompiledChild) -> None:
        compiled = child.design
        self.design_unit = design_unit
        self.components = _physical_child_components(compiled)
        self.pin_ids = _physical_child_pin_uids(compiled, self.components)
        document_ids = {
            doc.id: child.document_ids.get(doc.source_path)
            for doc in compiled.physical_documents
        }
        # Candidates per DocumentID, then per DM_UniqueId: marked connectors
        # (as the comparator lists them) in compile order, then the others.
        self.groups: dict[str, dict[str, list[_ComponentKey]]] = {}
        # Candidates that are not marked connectors, and why.
        self.stale: dict[_ComponentKey, _StaleMarking] = {}
        for marked in (True, False):
            for position, component in enumerate(self.components):
                document_id = document_ids.get(component.physical_document_id)
                if document_id is None:
                    continue
                marking = _stale_marking(component)
                if (marking is None) != marked:
                    continue
                if marking is not None:
                    self.stale[position] = marking
                by_id = self.groups.setdefault(document_id, {})
                by_id.setdefault(component.source_unique_id_path, []).append(position)
        documents = {doc.id: doc.source_path for doc in compiled.physical_documents}
        self.pins: dict[tuple[str, str, str], AltiumCompiledNet] = {}
        self.nets: dict[str, MbsChildNet] = {}
        for net in compiled.nets:
            if net.scope != _FLAT_SCOPE:
                continue
            self.nets[net.id] = self._child_net(net, documents)
            for item in net.items:
                if item.kind == "pin":
                    key = (item.physical_document_id, item.designator, item.object_id)
                    self.pins.setdefault(key, net)

    def has_pin(
        self, owner: _ComponentKey, pin_id: str, net: AltiumCompiledNet | None
    ) -> bool:
        if self.pin_ids is None:
            return net is not None
        return pin_id in self.pin_ids[owner]

    def _child_net(
        self, net: AltiumCompiledNet, documents: Mapping[str, str]
    ) -> MbsChildNet:
        from .altium_design_compiler import _compiled_flat_item_category

        # NetAdapter.DM_AllNetItems/DM_AllNetItemCount expose active Items;
        # the compiled projection also retains RemovedItems and graph evidence.
        active = tuple(
            item
            for item in net.items
            if _compiled_flat_item_category(item) == 0
            and item.kind not in _NOT_NET_ITEMS
        )
        contributors = tuple(
            MbsChildContributor(
                kind=_CONTRIBUTOR_KINDS[item.kind],
                text=item.name,
                document_path=documents.get(item.physical_document_id, ""),
                object_unique_id=item.object_id,
            )
            for item in active
            if item.kind in _CONTRIBUTOR_KINDS
        )
        return MbsChildNet(
            design_unit=self.design_unit,
            ref=net.id,
            name=net.name,
            name_is_generated=not contributors,
            pin_count=sum(1 for item in active if item.kind == "pin"),
            item_count=len(active),
            contributors=contributors,
        )


class _Joiner:
    def __init__(
        self,
        doc: AltiumMbsDoc,
        members: Mapping[MbsObjectRef, tuple[str, Path | None]],
        compiler: ChildCompiler,
    ) -> None:
        self._doc = doc
        self._members = members
        self._compiler = compiler
        self._indexes: dict[str, _ChildIndex | None] = {}
        self._pairs: dict[MbsObjectRef, dict[MbsObjectRef, _ComponentKey]] = {}
        # Child pins already matched, per matched component pair: a module
        # occurrence and its child connector.
        self._used_pins: set[tuple[MbsObjectRef, _ComponentKey, str]] = set()
        # System components already reported as paired with a stale marking.
        self._stale_reported: set[tuple[MbsObjectRef, MbsObjectRef]] = set()
        self.used_nets: dict[tuple[str, str], MbsChildNet] = {}
        self.diagnostics: list[MultiboardDiagnostic] = []

    def _index(self, design_unit: str, path: Path | None) -> _ChildIndex | None:
        if design_unit not in self._indexes:
            self._indexes[design_unit] = self._compile(design_unit, path)
        return self._indexes[design_unit]

    def _compile(self, design_unit: str, path: Path | None) -> _ChildIndex | None:
        try:
            if path is None:
                raise FileNotFoundError(design_unit)
            return _ChildIndex(design_unit, self._compiler(path))
        except Exception as error:  # noqa: BLE001 - any compile failure is reported
            # The exception text can hold host paths; only its type is kept,
            # in the message so the ledger target stays the child project.
            self.diagnostics.append(
                MultiboardDiagnostic.create(
                    MultiboardDiagnosticCode.CHILD_COMPILE_FAILED,
                    f"child project {design_unit} did not compile "
                    f"({type(error).__name__})",
                    document=design_unit,
                )
            )
            return None

    def join(self, terminal: MbsTerminal) -> MbsChildJoin:
        pin = self._doc.pin(terminal.ref)
        component = (
            self._doc.component(terminal.ref.parent) if terminal.ref.parent else None
        )
        member = self._members.get(terminal.owner_ref)
        base = MbsChildJoin(
            terminal_ref=terminal.ref,
            module_ref=terminal.owner_ref,
            design_unit=None if member is None else member[0],
            status=MbsChildJoinStatus.UNRESOLVED,
            reason=MbsChildJoinReason.MODULE_UNRESOLVED,
            component_unique_id=None
            if component is None
            else _comparator_parameter(component, "SourceId"),
            pin_unique_id_name=None
            if pin is None
            else _comparator_parameter(pin, "SourceId"),
            child_net_ref=None,
            child_net_name=None,
        )
        if member is None:
            return base
        index = self._index(*member)
        if index is None:
            return replace(base, reason=MbsChildJoinReason.CHILD_COMPILE_FAILED)
        module = self._doc.module(terminal.owner_ref)
        owner = (
            None
            if module is None or component is None
            else self._module_pairs(module, index).get(component.ref)
        )
        if owner is None or module is None or component is None:
            return self._unresolved(base, MbsChildJoinReason.COMPONENT_NOT_FOUND)
        self._check_marking(module, component, index, owner)
        return self._exact(base, index, terminal, owner)

    def _check_marking(
        self,
        module: MbsModule,
        component: MbsComponent,
        index: _ChildIndex,
        owner: _ComponentKey,
    ) -> None:
        """Report, once per system component, a pair whose child component is
        not a marked connector: Altium's import would remove it."""
        marking = index.stale.get(owner)
        key = (module.ref, component.ref)
        if marking is None or key in self._stale_reported:
            return
        self._stale_reported.add(key)
        self.diagnostics.append(
            MultiboardDiagnostic.create(
                MultiboardDiagnosticCode.CHILD_CONNECTOR_UNMARKED,
                _stale_marking_message(module, component, marking),
                module_ref=module.ref.full_id,
                element_id=component.ref.full_id,
                detail=marking.value,
            )
        )

    def _module_pairs(
        self, module: MbsModule, index: _ChildIndex
    ) -> dict[MbsObjectRef, _ComponentKey]:
        if module.ref not in self._pairs:
            self._pairs[module.ref] = _pair_components(module.components, index)
        return self._pairs[module.ref]

    def _exact(
        self,
        base: MbsChildJoin,
        index: _ChildIndex,
        terminal: MbsTerminal,
        owner: _ComponentKey,
    ) -> MbsChildJoin:
        component = index.components[owner]
        pin_id = base.pin_unique_id_name or ""
        net = index.pins.get(
            (component.physical_document_id, component.physical_designator, pin_id)
        )
        used = (base.module_ref, owner, pin_id)
        if used in self._used_pins or not index.has_pin(owner, pin_id, net):
            return self._unresolved(base, MbsChildJoinReason.PIN_NOT_FOUND)
        self._used_pins.add(used)
        if net is None:
            self._check_name(terminal, None)
            return replace(base, status=MbsChildJoinStatus.EXACT, reason=None)
        child = index.nets[net.id]
        self.used_nets.setdefault((index.design_unit, child.ref), child)
        name = _net_name(child.pin_count, child.item_count, child.name)
        self._check_name(terminal, name)
        return MbsChildJoin(
            terminal_ref=base.terminal_ref,
            module_ref=base.module_ref,
            design_unit=base.design_unit,
            status=MbsChildJoinStatus.EXACT,
            reason=None,
            component_unique_id=base.component_unique_id,
            pin_unique_id_name=base.pin_unique_id_name,
            child_net_ref=child.ref,
            child_net_name=name,
        )

    def _unresolved(
        self, base: MbsChildJoin, reason: MbsChildJoinReason
    ) -> MbsChildJoin:
        self.diagnostics.append(
            MultiboardDiagnostic.create(
                MultiboardDiagnosticCode.CHILD_JOIN_UNRESOLVED,
                f"no child pin in {base.design_unit} for system pin "
                f"{base.terminal_ref.full_id} ({reason.value})",
                module_ref=base.module_ref.full_id,
                element_id=base.terminal_ref.full_id,
                detail=reason.value,
            )
        )
        return replace(base, reason=reason)

    def _check_name(self, terminal: MbsTerminal, name: str | None) -> None:
        # Altium's ECO pin net name check: an exact comparison of the pin's
        # runtime ExternalNetName with the child's net name, so a missing name
        # and an empty one differ.
        if terminal.resolved_snapshot_name == name:
            return
        self.diagnostics.append(
            MultiboardDiagnostic.create(
                MultiboardDiagnosticCode.CHILD_NET_NAME_CHANGED,
                f"system pin {terminal.ref.full_id} stores "
                f"{terminal.resolved_snapshot_name!r}; the child net is now {name!r}",
                module_ref=terminal.owner_ref.full_id,
                element_id=terminal.ref.full_id,
            )
        )


def _stale_marking_message(
    module: MbsModule, component: MbsComponent, marking: _StaleMarking
) -> str:
    marked = (
        "is marked System=Block, not System=Connector"
        if marking is _StaleMarking.BLOCK
        else "is not marked System=Connector"
    )
    module_name = module.designator or module.ref.full_id
    component_name = component.designator or component.ref.full_id
    return (
        f"{module_name} {component_name}: the child component at this SourceId "
        f"{marked}; Altium's import would remove it; joined by its stored ids"
    )


def _pair_components(
    components: Iterable[MbsComponent], index: _ChildIndex
) -> dict[MbsObjectRef, _ComponentKey]:
    """Altium's perfect-match pairing within each ``DocumentID`` group,
    marked connectors first."""
    used: set[_ComponentKey] = set()
    pairs: dict[MbsObjectRef, _ComponentKey] = {}
    for component in components:
        source_id = _comparator_parameter(component, "SourceId")
        parent = _comparator_parameter(component, "ParentSourceId")
        if not source_id or parent is None:
            continue
        for key in index.groups.get(parent, {}).get(source_id, ()):
            if key not in used:
                used.add(key)
                pairs[component.ref] = key
                break
    return pairs


def build_child_joins(
    doc: AltiumMbsDoc,
    terminals: Iterable[MbsTerminal],
    members: Mapping[MbsObjectRef, tuple[str, Path | None]],
    compiler: ChildCompiler,
) -> ChildJoinModel:
    """Join every module terminal; ``members`` maps a resolved module to its
    child project (normalized member path, host path)."""
    joiner = _Joiner(doc, members, compiler)
    joins = tuple(
        joiner.join(terminal)
        for terminal in terminals
        if doc.module(terminal.owner_ref) is not None
    )
    return ChildJoinModel(
        joins=joins,
        child_nets=tuple(joiner.used_nets.values()),
        diagnostics=tuple(joiner.diagnostics),
    )
