"""Retain compiler-proved scalar contacts of aggregate native interfaces."""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING, cast

import msgspec

from .sch_compiled_design.generated import models as dto
from .sch_paint_ir._model import _source_key

if TYPE_CHECKING:
    from ._compilation_schematic import _Context
    from .altium_compiled_design_model import AltiumCompiledNet


def retain_members(ctx: _Context, schematic: dto.CompilationSchematic) -> None:
    """Preserve member islands and explicit links; never resolve by net spelling."""
    from ._prepared_compiled_view import _canonical_targets

    canonical = _canonical_targets(ctx.compiled, ctx.prepared)
    projected = {island.id: island for island in schematic.local_islands}
    islands = {
        (
            str(row["page_occurrence_ref"]),
            str(
                cast(dict[str, object], row["source_identity"]).get(
                    "sch.source_key.compiled_net", ""
                )
            ),
        ): projected[str(row["id"])]
        for row in ctx.graph.local_net_occurrences
    }
    pages_by_physical: dict[str, list[str]] = defaultdict(list)
    for page in schematic.pages:
        pages_by_physical[page.physical_document_key].append(page.id)
    members: dict[str, list[dto.CompilationContact]] = defaultdict(list)
    seen: set[str] = set()
    for native in ctx.compiled.nets:
        if native.scope != "physical_local" or len(native.physical_document_ids) != 1:
            continue
        for page_ref in pages_by_physical[native.physical_document_ids[0]]:
            _retain_contacts(
                ctx, schematic, native, page_ref, islands, canonical, members, seen
            )
    _retain_links(ctx, schematic, members)


def _retain_contacts(
    ctx: _Context,
    schematic: dto.CompilationSchematic,
    native: AltiumCompiledNet,
    page_ref: str,
    islands: dict[tuple[str, str], dto.CompilationIsland],
    canonical: dict[str, set[str]],
    members: dict[str, list[dto.CompilationContact]],
    seen: set[str],
) -> None:
    from ._compilation_schematic import _record_evidence, _net_binding

    physical = ctx.physical_by_page[page_ref]
    for endpoint in native.endpoints:
        if endpoint.role != "harness_entry":
            continue
        uid = endpoint.object_id or endpoint.element_id
        if not uid:
            continue
        # Synthetic compiler member role is not the authored record kind.
        candidates = [
            kind
            for kind in ("port", "sheet_entry", "harness_entry")
            for _record in ctx.records.get(
                (physical.logical_document_id, kind, uid), ()
            )
        ]
        if len(candidates) != 1 or candidates[0] == "harness_entry":
            continue
        kind = cast(dto.RecordKind, candidates[0])
        evidence = _record_evidence(ctx, page_ref, kind, uid)
        if not isinstance(evidence, dto.CompilationExactSource):
            continue
        island = islands.get((page_ref, native.id))
        if island is None:
            island = dto.CompilationIsland(
                id=f"harness-island:{page_ref}:{native.id}",
                page_ref=page_ref,
                name=native.name,
                qualified_name=native.name,
                aliases=list(native.aliases),
                contact_refs=[],
                net_binding=_net_binding(canonical.get(native.id, set())),
            )
            schematic.local_islands.append(island)
            islands[page_ref, native.id] = island
        identity = f"harness-member:{island.id}:{uid}"
        if identity in seen:
            continue
        seen.add(identity)
        contact = dto.CompilationContact(
            id=identity,
            page_ref=island.page_ref,
            source=evidence,
            role=cast(dto.CompilationContactRole, kind),
            name=endpoint.name,
            hardware_designation="",
            terminal_binding=dto.NotApplicable(
                reason="aggregate source interface member is not a physical component terminal"
            ),
        )
        schematic.contacts.append(contact)
        island.contact_refs.append(identity)
        members[native.id].append(contact)


def _retain_links(
    ctx: _Context,
    schematic: dto.CompilationSchematic,
    members: dict[str, list[dto.CompilationContact]],
) -> None:
    pages = {row.id: row for row in schematic.pages}
    links = {
        (row.parent_contact_ref, row.child_contact_ref)
        for row in schematic.hierarchy_links
    }
    for native in ctx.compiled.nets:
        if native.scope != "inter_sheet_link":
            continue
        visited_pages: set[str] = set()
        for child in members.get(native.child_net_id, ()):
            if child.role != "port":
                continue
            if child.page_ref in visited_pages:
                continue
            visited_pages.add(child.page_ref)
            children = [
                row
                for row in members[native.child_net_id]
                if row.role == "port" and row.page_ref == child.page_ref
            ]
            if len(children) != 1:
                schematic.issues.append(
                    dto.LocalIssue(
                        reason="aggregate hierarchy member endpoint pairing is ambiguous"
                    )
                )
                continue
            parent = pages[child.page_ref].parent
            if not isinstance(parent, dto.CompilationPageParent) or not isinstance(
                parent.sheet_symbol, dto.CompilationExactSource
            ):
                continue
            owner = _source_key(
                msgspec.to_builtins(parent.sheet_symbol.source_key.locator)
            )
            entries = []
            for entry in members.get(native.parent_net_id, ()):
                if entry.role != "sheet_entry" or entry.page_ref != parent.page_ref:
                    continue
                if not isinstance(entry.source, dto.CompilationExactSource):
                    continue
                # Shared member islands contain sibling entries: prove the owner.
                if entry.source.source_key.locator.owner_source_key != owner:
                    continue
                entries.append(entry)
            if len(entries) != 1:
                if len(entries) > 1:
                    schematic.issues.append(
                        dto.LocalIssue(
                            reason="aggregate hierarchy member endpoint pairing is ambiguous"
                        )
                    )
                continue
            entry = entries[0]
            if (entry.id, child.id) not in links:
                links.add((entry.id, child.id))
                schematic.hierarchy_links.append(
                    dto.CompilationHierarchyLink(
                        parent_contact_ref=entry.id, child_contact_ref=child.id
                    )
                )
