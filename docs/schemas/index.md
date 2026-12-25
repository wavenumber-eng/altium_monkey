# JSON Schemas & TypeSpec

`altium-monkey` and `altium-cruncher` publish versioned JSON wire contracts for
compiled schematics, netlists, Paint IR display lists, multi-board system
netlists, PCB SVG enrichment, 3D GLB scene metadata, CLI configs, and asset
inventories. The `schema` string in each payload is the contract version; the
Python package version is release metadata and is intentionally separate from
these schema IDs.

Any payload-shape change requires a new schema ID unless the existing schema
already permits it without changing field meaning.

## Why TypeSpec?

Every new or revised wire contract is authored in **TypeSpec** (`.tsp`) and
compiled to standard **JSON Schema Draft 2020-12** (`.schema.json`), instead of
hand-writing verbose JSON Schema files.

When a library emits structured JSON for downstream tools (viewers, BOM
pipelines, DRC checkers, diff utilities, or web apps), maintaining raw JSON
Schema alongside Python serializers and docs leads to drift: fields flip
between optional and nullable, integer widths or tagged-union discriminators
diverge, and raw `$defs`/`anyOf`/`unevaluatedProperties` boilerplate becomes
hard to review. Authoring the wire shape once in TypeSpec avoids that drift.

### Wire Shape vs. Adapter Boundary

`altium-monkey` separates **wire shape** from **runtime behavior**:

```text
TypeSpec (.tsp): single source for wire shape
  ├── generated JSON Schema (.schema.json, Draft 2020-12)
  └── internal typed transport structs (strict decoding/encoding)
          │
          ▼
Handwritten Python adapters
  ├── JSON framing & safety limits (UTF-8/BOM, byte & nesting limits, duplicate keys)
  ├── semantic validation & schema migrations
  └── public Python APIs (AltiumDesign, AltiumCompilation, SchPaintIR, ...)
```

- **What TypeSpec owns**: exact JSON structure, field presence vs. nullability,
  literal schema version strings (`altium_monkey.compilation.c0`,
  `altium_monkey.sch_paint_ir.a0`, etc.), discriminated unions, integer ranges
  (such as signed 64-bit bounds), and open vs. closed objects.
- **What handwritten adapters own**: raw byte/UTF-8 framing, pre-materialization
  resource limits (`SchematicContractLimits`), duplicate-key rejection,
  cross-field consistency checks, and query methods.
- **What TypeSpec does not model**: raw Altium binary/OLE record structures,
  mutable `SchDoc`/`SchLib`/`PcbDoc`/`PcbLib` object trees, compiler internals,
  or live rendering state. Those stay handwritten Python models built for
  interactive editing and queries.

### Benefits for Downstream Consumers

1. **Readable specs**: The published
   [`.tsp` sources](altium_monkey/typespec/README.md) read like concise typed
   interfaces instead of thousands of lines of raw JSON Schema boilerplate.
2. **Standard JSON Schema for any language**: Every compiled `.schema.json`
   works with standard Draft 2020-12 validators and code generators in Python,
   TypeScript, Go, Java, or any other language — no TypeSpec compiler needed.
3. **Immutable published contracts**: Once a schema ID (such as
   `altium_monkey.design.b0` or `altium_monkey.netlist.a0`) is published, its
   `.schema.json` file is frozen byte-for-byte. Breaking semantic changes get a
   new schema ID (`a0` -> `b0` -> `c0`).
4. **Stable public Python API**: Generated transport structs stay internal;
   public Python callers work with handwritten classes (`AltiumDesign`,
   `AltiumCompilation`, `AltiumCompiledView`, `SchPaintIR`, `MbsSystemNetlist`,
   `FabView`).

## Revision Scheme

The leading letter is the major revision and changes for a breaking contract
change. Moving from `a` to `b` therefore marks an incompatible root shape. The
trailing number identifies an additive minor revision within that major family:
existing fields retain their meaning and required shape. Consumers should still
match a supported schema ID exactly unless they implement an explicit migration
or compatibility range.

1. Moving from `a0` to `a1` added project-analysis fields without removing the
   established Design fields.
2. Moving from `a1` to `a2` introduced the compiled physical-page projection.
3. Moving from `a2` to `b0` removes that duplicated projection and requires the
   source-neutral compiled schematic graph. Because this is breaking, the major
   revision advances from `a` to `b`.
4. The `c0` compilation family (`compilation.c0`, `compiled_view.c0`,
   `structural_graph.c0`, and `paint_bindings.c0`) together with
   `compiled_schematic_graph.b0` introduces the checked recursive Design/System
   electrical and source-binding model alongside the existing `design.b0`
   payload.
5. Current public contracts use `a0`, `a1`, `a2`, `b0`, and `c0` depending on
   payload family.

## Contract Files

The explicit contract bundle is maintained under
[`docs/schemas/altium_monkey`](altium_monkey/SPEC.md).

Machine-readable entry points:

1. [`design_b0.schema.json`](altium_monkey/design_b0.schema.json)
2. [`compiled_schematic_graph_a0.schema.json`](altium_monkey/compiled_schematic_graph_a0.schema.json)
3. [`compiled_schematic_graph_b0.schema.json`](altium_monkey/compiled_schematic_graph_b0.schema.json)
4. [`compilation_c0.schema.json`](altium_monkey/compilation_c0.schema.json)
5. [`compiled_view_c0.schema.json`](altium_monkey/compiled_view_c0.schema.json)
6. [`structural_graph_c0.schema.json`](altium_monkey/structural_graph_c0.schema.json)
7. [`source_selection_c0.schema.json`](altium_monkey/source_selection_c0.schema.json)
8. [`realized_source_selection_c0.schema.json`](altium_monkey/realized_source_selection_c0.schema.json)
9. [`net_explanation_c0.schema.json`](altium_monkey/net_explanation_c0.schema.json)
10. [`net_sources_c0.schema.json`](altium_monkey/net_sources_c0.schema.json)
11. [`realized_net_sources_c0.schema.json`](altium_monkey/realized_net_sources_c0.schema.json)
12. [`paint_bindings_c0.schema.json`](altium_monkey/paint_bindings_c0.schema.json)
13. [`paint_occurrence_selection_c0.schema.json`](altium_monkey/paint_occurrence_selection_c0.schema.json)
14. [`paint_occurrences_for_net_c0.schema.json`](altium_monkey/paint_occurrences_for_net_c0.schema.json)
15. [`schematic_hierarchy_a1.schema.json`](altium_monkey/schematic_hierarchy_a1.schema.json)
16. [`netlist_b0.schema.json`](altium_monkey/netlist_b0.schema.json)
17. [`schematic_bom_a0.schema.json`](altium_monkey/schematic_bom_a0.schema.json)
18. [`schdoc_interop_a0.schema.json`](altium_monkey/schdoc_interop_a0.schema.json)
19. [`schlib_interop_a0.schema.json`](altium_monkey/schlib_interop_a0.schema.json)
20. [`compiled_design_model_b0.schema.json`](altium_monkey/compiled_design_model_b0.schema.json)
21. [`netlist_a0.schema.json`](altium_monkey/netlist_a0.schema.json), frozen predecessor
22. [`design_a2.schema.json`](altium_monkey/design_a2.schema.json), frozen predecessor
23. [`design_a1.schema.json`](altium_monkey/design_a1.schema.json), frozen predecessor
24. [`design_a0.schema.json`](altium_monkey/design_a0.schema.json), frozen predecessor
25. [`pcb_svg_enrichment_a0.schema.json`](altium_monkey/pcb_svg_enrichment_a0.schema.json)
26. [`embedded_assets_a0.schema.json`](altium_monkey/embedded_assets_a0.schema.json)
27. [`extractable_assets_a0.schema.json`](altium_monkey/extractable_assets_a0.schema.json)
28. [`sch_paint_ir_a0.schema.json`](altium_monkey/sch_paint_ir_a0.schema.json)

The reviewed [TypeSpec sources](altium_monkey/typespec/main.tsp) are published
with the schema bundle (see [Why TypeSpec?](#why-typespec) above for the
rationale behind authoring wire contracts in TypeSpec and how generated schemas
sit alongside handwritten Python adapters). They define both the established
schematic transport roots (Design b0, compiled-graph a0, hierarchy a1, Netlist
a0, Netlist b0, and schematic-BOM a0) and the new checked C0 / B0 contract
family (`structural-graph-c0.tsp`, `compiled-view-c0.tsp`, and
`compilation-c0.tsp`). Previously published schema artifacts, including Design
b0 and Netlist a0, are kept byte-for-byte stable even when a newer generator
would format equivalent definitions differently. A semantic shape change
requires a new schema ID.

The separately versioned schematic Paint IR a0 sources are published under
[`typespec/sch_paint_ir`](altium_monkey/typespec/sch_paint_ir/main.tsp). This
source-faithful analytic display list preserves final paint order, styles,
text, and self-contained image resources for portable adapters.

The compiled-design diagnostic schema is handwritten and versioned because it
describes the compiler-native model. Older Design and Netlist schemas remain
bundled only for consumers pinned to earlier contracts. Generated Python DTOs
are internal implementation details; public Python code should use the
handwritten emitters, wrappers, limits, and errors documented below.

The standalone roots use markers
`altium_monkey.compiled_schematic_graph.a0`,
`altium_monkey.schematic_hierarchy.a1`, `altium_monkey.netlist.b0`,
`altium_monkey.schematic_bom.a0`, and
`altium_monkey.sch.compiled_design_model.b0`. The diagnostic contract is a
strict, lower-level `AltiumCompiledDesign.to_dict()` transport with no
generated runtime DTO. `validate_compiled_design_payload(...)` validates this
diagnostic payload against its strict handwritten contract.

The low-level schematic document and library interchange contracts use
`altium_monkey.schdoc.interop.a0` and `altium_monkey.schlib.interop.a0`.

## `altium_monkey.design.b0`

Emitter: `AltiumDesign.to_json(...)`

Generator: `altium_monkey`

This is the full project/design analysis contract. It combines project metadata,
schematic sheet metadata, variant metadata, enriched schematic components,
compiled nets, the source-neutral compiled schematic graph, narrow Altium page
presentation metadata, and resolved hierarchy data.

Root field order:

```text
schema
generator
project
variants
options
compile
diagnostics
sheets
components
schematic_hierarchy
compiled_schematic_graph
physical_page_metadata
pnp
nets
indexes
```

`indexes` is optional and is controlled by
`AltiumDesign.to_json(include_indexes=...)`.

`pnp` is optional and appears only when `include_pnp=True` and the design has a
referenced PcbDoc that can provide pick-and-place placements. Use
`include_pnp=False` to keep Design JSON schematic-only and avoid parsing the
board.

`compile` and `diagnostics` are optional and appear only when
`AltiumDesign.to_json(include_compile_metadata=True)` is requested.

`compiled_schematic_graph` and `physical_page_metadata` are always present.

Important fields:

1. `schema`: always `altium_monkey.design.b0`.
2. `generator`: always `altium_monkey`.
3. `project`: project name, path-derived metadata, document paths, and project parameters.
4. `variants`: project variant definitions, including DNP lists and parameter overrides when available.
5. `options`: netlist and hierarchy-resolution options used to generate the payload.
6. `sheets`: reachable schematic documents and sheet-level metadata. Canonical
   decimal `SheetNumber` values are emitted as JSON numbers for compatibility;
   non-canonical Altium values such as part-number strings are emitted exactly
   as JSON strings.
7. `components`: schematic components enriched with sheet, pin-count, parameters, and `svg_id` where available.
8. `schematic_hierarchy`: resolved documents, sheet symbols, channels, hierarchy paths, sheet-entry links, harness bundle links, and unresolved hierarchy diagnostics.
9. `pnp`: optional PCB-backed pick-and-place data in millimeters.
10. `compile`: optional compact compiled-model metadata, including compiled schema,
    summary, compile options, annotation metadata, and statistics.
11. `diagnostics`: optional compile, annotation, document, sheet-symbol,
    component, and net diagnostics.
12. `compiled_schematic_graph`: authoritative variant-neutral graph with ten
    source-neutral definition, occurrence, topology, binding, and drawing-link
    collections.
13. `physical_page_metadata`: Altium channel, room, path, and document facts
    keyed by graph page occurrence IDs; it does not repeat graph
    components or nets.
14. `nets`: the established Design b0 embedded-net projection, using
    filename-only `source_sheets` plus aliases and optional name-source
    tracking. These rows are not standalone Netlist b0 rows, which use
    structured `source_pages` and additional component identity.
15. `indexes`: optional compatibility lookup maps for components, nets, pins,
    and unambiguous SVG IDs.

Compiled graph and drawing identity:

1. The graph schema is `altium_monkey.compiled_schematic_graph.a0` and the
   identity namespace is `sch.compiled_schematic_graph.a0`.
2. Its ten collections are `unit_definitions`, `page_definitions`,
   `unit_occurrences`, `page_occurrences`, `hierarchy_occurrences`,
   `component_occurrences`, `local_net_occurrences`, `terminal_occurrences`,
   `hierarchy_terminal_bindings`, and `graphical_artifact_links`.
3. A review-safe graphical identity is the tuple
   `(page_occurrence_ref, artifact_key, element_id)`.
4. Current schematic SVG/IR links use `artifact_key="sch.dwg_scene"`.
5. A bare SVG element id is not a realized identity in reused hierarchy.

The predecessor `altium_monkey.design.a2`
[`design_a2.schema.json`](altium_monkey/design_a2.schema.json) is retained for
archived physical-page payloads. `altium_monkey.design.a1`
[`design_a1.schema.json`](altium_monkey/design_a1.schema.json) is still bundled
for strict validators pinned to the pre-compiled-design project contract. The
first public design contract, `altium_monkey.design.a0`
[`design_a0.schema.json`](altium_monkey/design_a0.schema.json), is also
bundled. Current `AltiumDesign.to_json(...)` output uses
`altium_monkey.design.b0`. Graph-absent or unsupported-graph-schema schematic
payloads must be rejected with a migration error rather than reconstructed
from Design a2 `physical_pages`.

PNP fields:

1. `units`: currently `mm` in the design JSON contract.
2. `position_mode`: selected coordinate algorithm. Current design JSON emits
   `altium-pick-place`.
3. `source_pcbdoc`: source PcbDoc filename used for placements.
4. `placements`: list of component placements.

`altium-pick-place` matches Altium's Pick Place export by using the center of
the bounding box of component-owned pad anchor points, with component-origin
fallback for components that have no owned pads. Direct API callers can request
`component-origin` from `AltiumDesign.to_pnp(...)` when they need the footprint
placement origin instead.

PNP placement fields:

1. `designator`: component designator.
2. `comment`: schematic value/comment when available.
3. `layer`: normalized PCB layer, usually `top` or `bottom`.
4. `footprint`: PCB footprint name.
5. `center_x`: selected PnP position X in `pnp.units`.
6. `center_y`: selected PnP position Y in `pnp.units`.
7. `rotation`: rotation in degrees.
8. `description`: schematic or PCB component description.
9. `parameters`: component parameters.

The design contract does not contain a root `version` field. The `schema` field
is the contract version.

The design contract also does not contain `components_enriched`. The enriched
component list is the `components` field.

## `altium_monkey.netlist.b0`

Emitter: `Netlist.to_json(...)` and `AltiumDesign.to_netlist().to_json(...)`

Generator: `altium_monkey`

This is the current compiled schematic connectivity contract. It is smaller
than the full Design payload and supplies stable physical component and source
page identity for electrical-connectivity consumers.

Root fields:

```text
schema
generator
components
nets
```

Component fields:

1. `component_id`: nonempty stable compiled-component identity.
2. `designator`: resolved display designator.
3. `logical_designator`: required nullable source designator.
4. `physical_designator`: required nullable compiled annotation.
5. `source_page`: required nullable `{physical_document_id, source_sheet_file}`.
6. `value`, `footprint`, `library_ref`, and `description`: component metadata.
7. `parameters`: string-valued schematic component parameters.

Net fields:

1. `uid`: stable net identity within the emitted payload.
2. `name`: compiled net name.
3. `auto_named`: true when the compiler generated the net name.
4. `source_pages`: structured physical-document/source-sheet identities that
   contributed to the net. Python exposes each identity as an immutable
   `NetlistSourcePage`.
5. `terminals`: connected component pins.
6. `graphical`: related schematic SVG IDs grouped by record type.
7. `aliases`: alternate names discovered while merging connectivity.
8. `endpoints`: source-owned semantic trace endpoints for visualization.
9. `hierarchy_paths`: optional hierarchy paths for hierarchical or repeated-channel designs.

Terminal fields:

1. `component_id`: owning compiled-component identity.
2. `designator`: owning component display designator.
3. `pin`: pin designator.
4. `pin_name`: pin display name.
5. `pin_type`: closed electrical pin-type value.

Graphical net fields:

1. `wires`
2. `junctions`
3. `labels`
4. `power_ports`
5. `ports`
6. `sheet_entries`
7. `pins`

Endpoint rows always contain their full key set. Non-pin fields such as
`component_id`, `designator`, `pin`, `pin_name`, `pin_type`, and
`connection_point` use JSON null when they do not apply. Pin endpoints and
graphical pin references carry `component_id`. When a connection point is
present for a sheet or harness entry, its units are `altium_coord`.

`altium_monkey.netlist.a0` is retained as a frozen predecessor schema for
stored payloads. It used filename-only `source_sheets` and did not carry the b0
component identity fields. This release has no Netlist a0 emitter or
compatibility switch.

## `altium_monkey.schematic_bom.a0`

Emitter: `AltiumDesign.to_bom_payload()`

The immutable `SchematicBomPayload` wrapper exposes `rows`, `selected_variant`,
`to_json()`, `to_json_text()`, and `to_json_bytes()`. Its `from_json*()` class
methods validate stored payloads. Each component row carries stable component,
logical/physical designator, and structured source-page identity together with
metadata, string parameters, and inverse `fitted`/`dnp` flags. The established
list-returning `AltiumDesign.to_bom()` API remains available.

`SchematicContractLimits` lets callers lower JSON resource ceilings (all count
and byte ceilings default to uncapped `2^63 - 1`, matching Altium, while
`max_recursion_depth` stays `128` for stack safety);
`SchematicContractError` reports a stable `code`, JSON Pointer `path`, and
detail when an input violates schema, type, resource, or semantic rules.

## `altium_monkey.compilation.c0`, `compiled_view.c0`, and `structural_graph.c0`

Emitters: `AltiumCompilation` (`from_file`, `from_json`, `to_json`),
`AltiumCompiledView` (`from_json`, `to_json`), and `AltiumStructuralGraph`.

The C0 compilation contract family provides one shared checked electrical and
source-evidence model across single-board projects (`.PrjPcb` / `.SchDoc`) and
composed multiboard systems (`.PrjMbd`):

1. `altium_monkey.structural_graph.c0` (`structural_graph_c0.schema.json`):
   recursive electrical membership (`definitions`, `instances`, `terminals`,
   `nets`, `net_bridges` for Altium Net Tie components of kinds 3 and 4,
   transitive `bridged_groups`, and `gaps`). Net bridges record deliberate
   shorts beside the nets without merging them.
2. `altium_monkey.compiled_view.c0` (`compiled_view_c0.schema.json`): detached
   checked electrical and source relationship view over the structural graph,
   embedding `altium_monkey.compiled_schematic_graph.b0` for Design definitions
   and supporting `select_source(...)` (`altium_monkey.source_selection.c0`),
   `explain_net(...)` (`altium_monkey.net_explanation.c0`),
   `sources_for_net(...)` (`altium_monkey.net_sources.c0`), and
   `impacts_for_field(...)`.
3. `altium_monkey.compiled_schematic_graph.b0`
   (`compiled_schematic_graph_b0.schema.json`): the B0 schematic graph embedded
   in `CompiledViewC0`'s `DesignSource.schematic_graph`. Unlike `a0`, it holds
   realized `pages`, authored naming `fields` with physical contexts, exact
   `source_bindings` keyed by persisted UID or file-slot ordinal
   (`SchematicSourceKey`), `naming_gaps`, and `issues`, leaving Paint IR
   drawing linkage to `paint_bindings.c0`.
4. `altium_monkey.compilation.c0` (`compilation_c0.schema.json`): complete
   checked Design or System compilation adding engineering component metadata,
   variants, realized schematic pages/bodies/contacts/local islands/hierarchy
   links, board placements, and realized-page queries
   (`select_source` → `altium_monkey.realized_source_selection.c0`,
   `realized_sources_for_net` → `altium_monkey.realized_net_sources.c0`).
5. `altium_monkey.paint_bindings.c0` (`paint_bindings_c0.schema.json`): live
   drawing-to-source proof produced by `AltiumCompilation.schematic_graphics`
   and `schematic_graphics_with_options`, binding every Paint IR group
   `occurrence_id` (verified by `paint_sha256`) to exact `source_keys` and
   supporting `select_occurrence(...)`
   (`altium_monkey.paint_occurrence_selection.c0`) and
   `occurrences_for_net(...)` (`altium_monkey.paint_occurrences_for_net.c0`).

### Why Both `compiled_schematic_graph.a0` And `b0` Exist

Both schemas are actively generated from TypeSpec and emitted by two distinct
surfaces — **`compiled_schematic_graph.b0` is not a drop-in v2 of `a0`**.
`b0` is a narrower source-incidence sub-schema inside `CompiledViewC0` (while
electrical topology lives in `structural_graph.c0`, realized pages/bodies/contacts
live in `CompilationC0.definitions[].schematic`, and drawing links live in
`paint_bindings.c0`):

| Schema ID & TypeSpec | Emitted By | Role |
| --- | --- | --- |
| `altium_monkey.compiled_schematic_graph.a0` (`compiled-graph-a0.tsp`) | `AltiumDesign.to_json()` (embedded in `design.b0`) and `AltiumCompiledSchematicGraph.to_json()` | Legacy self-contained occurrence graph (`pages`, `components`, `local_nets`, `terminals`, `hierarchy_terminal_bindings`, `graphical_artifact_links`) kept schema-stable in `2026.11.26` for existing `design.b0` consumers. |
| `altium_monkey.compiled_schematic_graph.b0` (`compiled-view-c0.tsp`) | `AltiumCompiledView` (`compiled_view.c0`) and `AltiumCompilation` (`compilation.c0`) for single-board and multi-board `AltiumSystem` designs | Checked C0 source-binding and authored-field sub-schema (`pages`, authored `fields` with `FieldContext`, `source_bindings`, `naming_gaps`, `issues`) pairing with `structural_graph.c0` and `paint_bindings.c0`. |

> **Deprecation Note (`2026.12.25` / "santy claws"):** `altium_monkey.design.b0`
> (`AltiumDesign.to_json()`) and `altium_monkey.compiled_schematic_graph.a0`
> (`AltiumCompiledSchematicGraph`), previously slated for removal in
> `2026.12.25`, remain **retained and deprecated** in `2026.12.25` for existing
> consumers. New and migrating consumers should target `AltiumCompilation`
> (`altium_monkey.compilation.c0`) and `AltiumCompiledView`
> (`altium_monkey.compiled_view.c0`).

## `altium_monkey.pcb.svg.enrichment.a0`

Emitter: Altium Cruncher's `pcb-svg` and `toon`, with `global.include_metadata`.

This is document-level PCB SVG enrichment metadata. It exists so downstream
tools can inspect layer, net, net-class, component, board-outline, and drill
relationships without reparsing the PcbDoc.

The schema appears in three places:

1. root SVG attribute `data-enrichment-schema="altium_monkey.pcb.svg.enrichment.a0"`
2. metadata attribute `<metadata id="pcb-enrichment-a0" data-schema="altium_monkey.pcb.svg.enrichment.a0">`
3. JSON payload field `"schema": "altium_monkey.pcb.svg.enrichment.a0"`

The metadata element id remains `pcb-enrichment-a0`. That id is a DOM lookup
anchor, not the schema namespace.

Payload root fields:

```text
schema
source
board
view
layers
lookup
components
```

Important fields:

1. `source.pcbdoc_file`: source PcbDoc filename when known.
2. `board.centroid_mils`: board centroid in mils when known.
3. `board.centroid_relative_to_origin_mils`: centroid relative to the board origin in mils when known.
4. `view.kind`: view type such as `board`, `layer_set`, or `board_outline_only`.
5. `view.included_layer_ids`: renderer layer IDs for layer groups actually
   emitted in this SVG. These are legacy source IDs for native legacy layers
   and renderer-assigned IDs for derived layers, not serialized V7 saved layer
   IDs.
6. `view.includes_board_outline`: true when board-outline geometry is actually
   emitted.
7. `layers.all_layer_ids`: all known renderer layer IDs in the rendered board
   context; this is a discovery registry, not proof that each layer is emitted
   in the current SVG. These IDs use the same legacy/native or
   renderer-assigned derived-layer convention as `view.included_layer_ids`.
8. `layers.layer_id_to_key`: stable layer keys such as `L1`, `L32`, or `DRILLS`.
9. `layers.layer_id_to_name`: stable layer tokens such as `TOP`, `BOTTOM`, or `DRILLS`.
10. `layers.render_layers`: optional render-layer registry emitted when
    `include_render_layer_metadata=True`; entries classify native Altium layers
    and renderer-derived layers such as `DRILLS`.
11. `lookup.net_index_to_name`: net-index lookup table.
12. `lookup.net_name_to_classes`: net-class membership by net name.
13. `lookup.component_index_to_designator`: component-index lookup table.
14. `lookup.component_index_to_uid`: component unique IDs by component index.
15. `components`: component placement and parameter summaries used by SVG viewers.

`layers.render_layers` entries contain `id`, `key`, `name`, `display_name`,
`role`, `kind`, and `source`. Native source-backed entries use
`kind="native"` and `source="altium"`. Renderer-derived entries use
`kind="derived"` and `source="renderer"` and may include `derived_from`; the
current derived entry is `DRILLS` with id `9001`, role `drill`, and
`derived_from=["pad-hole", "via-hole"]`.

Element-level SVG metadata uses ordinary `data-*` attributes. Common attributes
include:

1. `data-layer-id`, `data-layer-key`, `data-layer-name`,
   `data-layer-display-name`, and `data-layer-role`
2. `data-net-index`, `data-net`, `data-net-class`, and `data-net-classes`
3. `data-component-index`, `data-component`, and `data-component-uid`
4. `data-feature="board-outline"` and `data-feature="board-cutout"`
5. `data-primitive="pad-hole"` or `data-primitive="via-hole"` for drill geometry
6. `data-hole-kind`, `data-hole-plating`, and `data-hole-render`
7. `data-overlay-kind="pad-designator"` and
   `data-overlay-kind="origin-datum"` for optional review overlays

## `altium_monkey.extractable_assets.a0`

Emitter: `AltiumAssetInventory.to_dict(...)`

This is the JSON-ready inventory contract for assets that can be selected from
one source document or library. The public Python containers that currently
emit it are `AltiumPcbDoc.asset_inventory(...)`,
`AltiumPcbLib.asset_inventory(...)`, `AltiumSchDoc.asset_inventory(...)`, and
`AltiumSchLib.asset_inventory(...)`.

Payload root fields:

```text
schema
source_kind
source_path
assets
```

Important fields:

1. `schema`: always `altium_monkey.extractable_assets.a0`.
2. `source_kind`: source container kind such as `pcbdoc`, `pcblib`, `schdoc`,
   or `schlib`.
3. `source_path`: source file path when the inventory came from a file-backed
   container; live unsaved containers may emit `null`.
4. `assets`: selectable asset summaries.

Each asset contains:

1. `ref`: the `AltiumAssetRef` handle to pass back to `extract_asset(...)` or a
   kind-specific extraction helper.
2. `kind`: A0 accepts `embedded_model`, `embedded_font`, `opaque_embedded`,
   `pcb_footprint`, and `sch_symbol`. The in-process API reserves `sch_image`
   for future image inventory work, but it is not valid in this A0 JSON schema
   until a future schema revision adds a matching typed details branch.
3. `name`: public display and exact-name selection value.
4. `extraction_filename`: suggested output filename, or `null` when no stable
   filename is available.
5. `native_extension`: native file extension without a leading dot, or `null`.
6. `can_extract`: true when this API can extract the asset from the current
   source.
7. `payload_available`: true when the selected asset has direct byte payload
   access. Footprint and symbol assets extract as library objects instead.
8. `payload_sha256`: optional SHA-256 over extracted payload bytes when hashes
   were requested and a byte payload is available.
9. `details`: typed per-kind detail object. Numeric counts remain JSON numbers,
   booleans remain booleans, and designator/index lists remain arrays.
10. `extras`: reserved extension object for non-contract annotations. A0
    requires `{}`.

File-backed refs are durable through normalized `source_path` identity. Refs
from live unsaved containers carry an opaque process-local
`source_instance_id`; they are valid only for that live source instance in the
current process and are not durable across reloads or serialization
boundaries.

## `altium_monkey.pcb.embedded_assets.a0`

Emitter: `EmbeddedAssetInventory.to_dict(...)` from
`AltiumPcbDoc.embedded_asset_inventory(...)` and
`AltiumPcbLib.embedded_asset_inventory(...)`.

This is the focused PCB/PcbLib embedded-binary inventory contract for preview,
dedupe, import dry-run, and extraction-planning consumers. Use it when the
consumer only needs embedded model/font/opaque payload metadata. Use
`altium_monkey.extractable_assets.a0` when the consumer also needs selectable
logical assets such as footprints or schematic symbols.

Payload root fields:

```text
schema
source_kind
source_path
models
fonts
opaque_assets
```

Important fields:

1. `schema`: always `altium_monkey.pcb.embedded_assets.a0`.
2. `source_kind`: `pcbdoc` or `pcblib`.
3. `source_path`: source file path when file-backed, otherwise `null` for live
   unsaved containers.
4. `models`: embedded 3D model summaries.
5. `fonts`: embedded TrueType font summaries. A0 currently emits typed fonts
   for PcbDoc only.
6. `opaque_assets`: preserved embedded streams that are not parsed as typed
   assets. A0 currently uses this for PcbLib `Library/EmbeddedFonts`.

Model summaries include `index`, `name`, `id`, `extraction_filename`,
`model_format`, `is_embedded`, compressed/decompressed sizes, payload
availability, optional SHA-256, optional Altium checksum, and PCB object
references. Font summaries include family/style names, extraction filename,
sizes, payload availability, optional SHA-256, and support status. Opaque
summaries include stream name, raw size, payload availability, optional SHA-256,
support status, and reason.

Hashes are only present when requested and when a payload is available. Corrupt
or unsupported payloads report `payload_available=false` and
`payload_sha256=null`.

## Altium Cruncher Config & Output Schemas

The table below is generated automatically from the compiled TypeSpec
`.schema.json` contracts under `docs/schemas/altium_cruncher/` during site
build, including the 3D GLB root scene metadata contract
(`altium_cruncher.board_3d.scene_meta.a0`, emitted by `acr glb` and `x3 glb` in
glTF `scenes[0].extras`) and the JSONC config/report schemas for `fab`, `vdoc`,
`step`/`glb`, `pcb-layer-step`, `pcb-svg`, `bom`/`pnp`, `dr`, and `x3`.

<!-- AUTO_SCHEMA_CATALOG:altium_cruncher -->
