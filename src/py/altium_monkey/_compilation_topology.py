"""Query-only interface topology from an already admitted compilation.

Naming validation deliberately does not use these derived island relationships.
"""

from .sch_compiled_design.generated import models as dto


def hierarchy_contacts(
    owner: dto.CompilationDefinition,
) -> list[tuple[dto.CompilationContact, str]]:
    """Return exact-net Port/SheetEntry pairs, preserving their realized pages."""
    schematic = owner.schematic
    if not isinstance(schematic, dto.CompilationSchematic):
        return []
    islands = {
        contact: island.net_binding.net_ref
        for island in schematic.local_islands
        if isinstance(island.net_binding, dto.ExactNet)
        for contact in island.contact_refs
    }
    contacts = {contact.id: contact for contact in schematic.contacts}
    admitted: dict[str, str] = {}
    for link in schematic.hierarchy_links:
        parent, child = (
            contacts[link.parent_contact_ref],
            contacts[link.child_contact_ref],
        )
        if parent.role != "sheet_entry" or child.role != "port":
            continue
        net = islands.get(parent.id)
        if net is not None and net == islands.get(child.id):
            admitted[parent.id] = admitted[child.id] = net
    for island in schematic.local_islands:
        if not any(contact in admitted for contact in island.contact_refs):
            continue
        for identity in island.contact_refs:
            if contacts[identity].role == "harness_entry" and identity in islands:
                admitted[identity] = islands[identity]
    return [
        (contact, admitted[contact.id])
        for contact in schematic.contacts
        if contact.id in admitted
    ]
