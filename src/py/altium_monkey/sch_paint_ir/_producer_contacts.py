"""Qualified native contacts and owned hotspot order for saved sheets."""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from altium_monkey._sch_managed_numeric import managed_internal_coord, unchecked_i32
from altium_monkey._sch_source_admission import _SourceAdmission
from altium_monkey.altium_netlist_single_sheet import _parse_bus_range
from altium_monkey.altium_record_sch__bus_entry import AltiumSchBusEntry
from altium_monkey.altium_record_sch__component import AltiumSchComponent
from altium_monkey.altium_record_sch__cross_sheet_connector import (
    AltiumSchCrossSheetConnector,
)
from altium_monkey.altium_record_sch__junction import AltiumSchJunction
from altium_monkey.altium_record_sch__net_label import AltiumSchNetLabel
from altium_monkey.altium_record_sch__parameter import AltiumSchParameter
from altium_monkey.altium_record_sch__pin import AltiumSchPin
from altium_monkey.altium_record_sch__port import AltiumSchPort
from altium_monkey.altium_record_sch__power_port import AltiumSchPowerPort
from altium_monkey.altium_record_sch__sheet_entry import AltiumSchSheetEntry
from altium_monkey.altium_record_sch__harness_connector import AltiumSchHarnessConnector
from altium_monkey.altium_record_sch__harness_entry import AltiumSchHarnessEntry
from altium_monkey.altium_record_sch__sheet_symbol import AltiumSchSheetSymbol
from altium_monkey.altium_record_sch__sheet_symbol_child_label import (
    AltiumSchSheetSymbolChildLabel,
)
from altium_monkey.altium_record_sch__wire import AltiumSchWire
from altium_monkey.altium_record_types import (
    SchGraphicalObject,
    SchRecordType,
)
from altium_monkey.altium_sch_record_helpers import (
    _coord_scalar_with_basic_entry_distance_to_native_parts,
    _effective_basic_entry_distance_frac1,
)

from ._errors import SchPaintError, SchPaintRenderError
from ._producer_connections import (
    ContactArray,
    ContactObject,
    NativeContact,
    NativePoint,
    QualifiedEditorContacts,
    hot_spots,
    native_point,
    port_points,
)
from ._producer_placed_pin import placed_pin_end
from ._producer_harnessentry import harness_entry_point, harness_frame

_NON_SPATIAL = frozenset(
    (
        SchRecordType.HEADER,
        SchRecordType.TEMPLATE,
        SchRecordType.IMPLEMENTATION_LIST,
        SchRecordType.IMPLEMENTATION,
        SchRecordType.MAP_DEFINER_LIST,
        SchRecordType.MAP_DEFINER,
        SchRecordType.IMPL_PARAMS,
    )
)


def retain_saved_editor_sources(admission: _SourceAdmission) -> _SourceAdmission:
    """Apply the saved-import unlocked-Junction removal without reader mutation."""
    parents = _require_parent_projection(admission)
    excluded = {
        id(source)
        for source in admission.admitted(admission.source_objects)
        if isinstance(source, AltiumSchJunction) and _discard_imported_junction(source)
    }
    eligible = {
        id(source)
        for source in admission.source_objects
        if id(source) not in admission.ignored_ids and id(source) not in excluded
    }
    return _SourceAdmission.from_projection(
        admission.source_objects,
        eligible,
        parents,
        unattached_ids=admission.unattached_ids,
    )


def _discard_imported_junction(source: AltiumSchJunction) -> bool:
    if source.locked:
        return False
    # Altium's post-import warehouse clear's Junction branch reads only the locked flag.
    return True


def _require_parent_projection(
    admission: _SourceAdmission,
) -> Mapping[int, object | None]:
    if admission.parent_by_source_id is None or admission.children_by_owner_id is None:
        raise SchPaintRenderError("render", "unsupported_direct_contact_admission")
    return admission.parent_by_source_id


def prepare_editor_contacts(
    admission: _SourceAdmission,
    *,
    connected_harness_entry_ids: frozenset[int] = frozenset(),
    harness_port_ids: frozenset[int] | None = None,
) -> QualifiedEditorContacts:
    """Prepare model-visible points before the separate actual mask-state pass."""
    _require_parent_projection(admission)
    contacts: list[NativeContact] = []
    manual: set[NativePoint] = set()
    local: dict[int, tuple[NativePoint, ...]] = {}
    children: dict[int, tuple[ContactObject, ...]] = {}
    for source in admission.admitted(admission.source_objects):
        _require_known_source(source)
        if not isinstance(
            source,
            (
                SchGraphicalObject,
                AltiumSchSheetEntry,
                AltiumSchPin,
                AltiumSchHarnessEntry,
                AltiumSchParameter,
            ),
        ):
            continue
        contacts.extend(
            _source_contacts(
                source, admission, connected_harness_entry_ids, harness_port_ids
            )
        )
        if isinstance(source, AltiumSchJunction):
            if source.locked:
                manual.add(native_point(source.location))
        owned = _hotspot_children(source, admission)
        children[id(source)] = owned
        points = _local_hotspots(source, admission, owned)
        if points is not None:
            local[id(source)] = points
    return QualifiedEditorContacts(
        admission,
        tuple(contacts),
        frozenset(manual),
        MappingProxyType(local),
        MappingProxyType(children),
    )


def _require_known_source(source: object) -> None:
    # Non-contact and future/unknown record families contribute zero contacts,
    # matching Rust's infallible SourceContacts::prepare_native_document.
    del source


def _source_contacts(
    source: ContactObject,
    admission: _SourceAdmission,
    connected_harness_entry_ids: frozenset[int],
    harness_port_ids: frozenset[int] | None = None,
) -> tuple[NativeContact, ...]:
    if isinstance(source, (AltiumSchHarnessConnector, AltiumSchHarnessEntry)):
        return _harness_contact(source, admission, connected_harness_entry_ids)
    if isinstance(source, AltiumSchPin):
        return _pin_contact(source, admission)
    if isinstance(source, AltiumSchSheetEntry):
        return _entry_contact(source, admission, connected_harness_entry_ids)
    if isinstance(source, AltiumSchCrossSheetConnector):
        if admission.parent(source) is not None:
            return ()
        return (
            NativeContact(
                source, None, 0, native_point(source.location), "cross_sheet", "wire"
            ),
        )
    if isinstance(source, AltiumSchPowerPort):
        if admission.parent(source) is not None:
            return ()
        return (
            NativeContact(
                source,
                None,
                0,
                native_point(source.location),
                "power",
                _contact_array(source.text),
            ),
        )
    if isinstance(source, AltiumSchPort):
        return _port_contacts(source, admission, harness_port_ids)
    return ()


def _port_contacts(
    source: AltiumSchPort,
    admission: _SourceAdmission,
    harness_port_ids: frozenset[int] | None,
) -> tuple[NativeContact, ...]:
    if admission.parent(source) is not None:
        return ()
    if harness_port_ids is not None:
        array: ContactArray = (
            "bus" if id(source) in harness_port_ids else _contact_array(source.name)
        )
    else:
        array = "bus" if source.harness_type else _contact_array(source.name)
    return tuple(
        NativeContact(source, None, index, point, "port", array)
        for index, point in enumerate(port_points(source))
    )


def _harness_contact(
    source: AltiumSchHarnessConnector | AltiumSchHarnessEntry,
    admission: _SourceAdmission,
    connected: frozenset[int],
) -> tuple[NativeContact, ...]:
    if isinstance(source, AltiumSchHarnessConnector):
        if admission.parent(source) is not None:
            return ()
        try:
            master = harness_frame(source).master
        except SchPaintError:
            return ()
        return (NativeContact(source, source, 0, master, "harness_output", "bus"),)
    owner = admission.parent(source)
    if type(owner) is not AltiumSchHarnessConnector:
        return ()
    assert isinstance(owner, AltiumSchHarnessConnector)
    try:
        point = harness_entry_point(source, owner, admission)
    except SchPaintRenderError:
        return ()
    array: ContactArray = (
        "bus"
        if source.harness_type or id(source) in connected
        else _contact_array(source.name)
    )
    return (
        NativeContact(
            source,
            owner,
            0,
            point,
            "harness_entry",
            array,
        ),
    )


def _contact_array(name: str) -> ContactArray:
    return "bus" if _parse_bus_range(name) is not None else "wire"


def _pin_contact(
    pin: AltiumSchPin, admission: _SourceAdmission
) -> tuple[NativeContact, ...]:
    owner = admission.parent(pin)
    if type(owner) is not AltiumSchComponent:
        return ()
    assert isinstance(owner, AltiumSchComponent)
    if not _model_pin_is_visible(pin, owner):
        return ()
    array = _contact_array(pin.designator)
    return (NativeContact(pin, owner, 0, placed_pin_end(pin), "placed_pin", array),)


def _model_pin_is_visible(pin: AltiumSchPin, owner: AltiumSchComponent) -> bool:
    # A pin that stores no OwnerPartId is a common (part 0) pin: Altium draws it on
    # every part, compiles it on every part and counts it at its hotspot (a capture
    # draws the dot where two wires end at such a pin).
    part = pin.owner_part_id if getattr(pin, "_owner_part_id_stored", True) else 0
    if part not in (owner.current_part_id, 0):
        return False
    if (
        owner.display_mode_count > 1
        and pin.owner_part_display_mode != owner.display_mode
    ):
        return False
    # A hidden pin is a visible contact when its component shows hidden pins,
    # as Rust's contact pass counts it.
    return not pin.is_hidden or owner.show_hidden_pins


def _entry_contact(
    entry: AltiumSchSheetEntry,
    admission: _SourceAdmission,
    connected_harness_entry_ids: frozenset[int],
) -> tuple[NativeContact, ...]:
    owner = admission.parent(entry)
    if type(owner) is not AltiumSchSheetSymbol:
        return ()
    assert isinstance(owner, AltiumSchSheetSymbol)
    try:
        point = sheet_entry_contact_point(entry, owner, admission)
    except SchPaintRenderError:
        return ()
    # DefineType(PinBase) also uses the actual nonempty SignalHarness link.
    array: ContactArray = (
        "bus"
        if entry.harness_type or id(entry) in connected_harness_entry_ids
        else _contact_array(entry.name)
    )
    return (
        NativeContact(
            entry,
            owner,
            0,
            point,
            "sheet_entry",
            array,
        ),
    )


def sheet_entry_contact_point(
    entry: AltiumSchSheetEntry,
    owner: AltiumSchSheetSymbol,
    admission: _SourceAdmission,
) -> NativePoint:
    """Compose the actual owner-derived entry location in native Int32 units."""
    if admission.parent(entry) is not owner:
        raise SchPaintRenderError("render", "unsupported_direct_contact_entry_owner")
    fraction = _effective_basic_entry_distance_frac1(entry)
    x, y = native_point(owner.location)
    if entry.side in (0, 1):
        shifted = _coord_scalar_with_basic_entry_distance_to_native_parts(
            owner.location.y,
            owner.location.y_frac,
            entry.distance_from_top,
            fraction,
            direction=-1,
        )
        y = managed_internal_coord(*shifted)
        if entry.side == 1:
            x = unchecked_i32(
                x + managed_internal_coord(owner.x_size, owner.x_size_frac)
            )
    elif entry.side in (2, 3):
        shifted = _coord_scalar_with_basic_entry_distance_to_native_parts(
            owner.location.x,
            owner.location.x_frac,
            entry.distance_from_top,
            fraction,
            direction=1,
        )
        x = managed_internal_coord(*shifted)
        if entry.side == 3:
            y = unchecked_i32(
                y - managed_internal_coord(owner.y_size, owner.y_size_frac)
            )
    else:
        raise SchPaintRenderError("render", "unsupported_direct_contact_entry_side")
    return unchecked_i32(x), unchecked_i32(y)


def _hotspot_children(
    source: ContactObject,
    admission: _SourceAdmission,
) -> tuple[ContactObject, ...]:
    return tuple(
        child
        for child in admission.children(source, ())
        if isinstance(
            child,
            (
                SchGraphicalObject,
                AltiumSchSheetEntry,
                AltiumSchPin,
                AltiumSchHarnessEntry,
            ),
        )
        and child.record_type not in _NON_SPATIAL
        and _hotspot_child_is_visible(child, source)
    )


def _hotspot_child_is_visible(child: ContactObject, owner: ContactObject) -> bool:
    if isinstance(owner, AltiumSchComponent):
        if not isinstance(child, AltiumSchPin):
            return False
        if child.is_hidden and not owner.show_hidden_pins:
            return False
        # HotSpotsFinder uses the drawing filter: a pin that stores no
        # OwnerPartId field is drawn (Altium capture).
        return child.owner_part_display_mode == owner.display_mode and (
            child.owner_part_id in (owner.current_part_id, 0)
            or owner.current_part_id == -1
            or not getattr(child, "_owner_part_id_stored", True)
        )
    if isinstance(
        child, (AltiumSchPin, AltiumSchParameter, AltiumSchSheetSymbolChildLabel)
    ):
        return not child.is_hidden
    # Altium's ordinal attribute lookup returns zero for the
    # ordinary roles without an IsHidden interface; it is not a raw-field gate.
    return True


def _local_hotspots(
    source: ContactObject,
    admission: _SourceAdmission,
    children: tuple[ContactObject, ...],
) -> tuple[NativePoint, ...] | None:
    if isinstance(source, AltiumSchComponent):
        return () if children else (native_point(source.location),)
    if isinstance(source, AltiumSchPowerPort):
        # Definition replication is a separate actual custom-power provider.
        return None if source.object_definition_id else (native_point(source.location),)
    if isinstance(source, AltiumSchPin):
        return (placed_pin_end(source),)
    if isinstance(source, (AltiumSchHarnessConnector, AltiumSchHarnessEntry)):
        return _harness_hotspots(source, admission)
    if isinstance(source, AltiumSchSheetEntry):
        owner = admission.parent(source)
        if not isinstance(owner, AltiumSchSheetSymbol):
            return ()
        try:
            return (sheet_entry_contact_point(source, owner, admission),)
        except SchPaintError:
            return ()
    if isinstance(
        source,
        (
            AltiumSchWire,
            AltiumSchPort,
            AltiumSchBusEntry,
            AltiumSchCrossSheetConnector,
            AltiumSchNetLabel,
        ),
    ):
        return hot_spots(source)
    return _other_local_hotspots(source)


def _harness_hotspots(
    source: AltiumSchHarnessConnector | AltiumSchHarnessEntry,
    admission: _SourceAdmission,
) -> tuple[NativePoint, ...]:
    if isinstance(source, AltiumSchHarnessConnector):
        try:
            return (harness_frame(source).master,)
        except SchPaintError:
            return ()
    owner = admission.parent(source)
    if not isinstance(owner, AltiumSchHarnessConnector):
        return ()
    try:
        return (harness_entry_point(source, owner, admission),)
    except SchPaintError:
        return ()


def _other_local_hotspots(source: ContactObject) -> tuple[NativePoint, ...]:
    if isinstance(source, AltiumSchJunction):
        return (native_point(source.location),) if source.locked else ()
    if isinstance(source, (AltiumSchParameter, AltiumSchSheetSymbolChildLabel)):
        return () if source.auto_position else (native_point(source.location),)
    if isinstance(source, SchGraphicalObject) and source.record_type in (
        SchRecordType.NO_ERC,
        SchRecordType.PARAMETER_SET,
    ):
        return (native_point(source.location),)
    return ()
