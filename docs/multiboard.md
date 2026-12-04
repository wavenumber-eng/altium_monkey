# Multi-Board Systems (Experimental)

> **Experimental:** All Multi-Board Systems modules (`.PrjMbd`,
> `.MbsDoc`, and `.MbaDoc`) remain **experimental**. Import classes from their
> dedicated submodules rather than the package root; type names, fields, and
> diagnostics may evolve before promotion out of experimental status.

`altium-monkey` provides **experimental** tools for working with Altium
multi-board projects (`.PrjMbd`), logical system design documents
(`.MbsDoc`), cross-board system netlists, full system-level C0 compiled
designs with schematic graphics, and physical 3D assemblies (`.MbaDoc`) with
typed transform math and targeted part-pose editing.

Logical `.PrjMbd` and `.MbsDoc` readers are read-only; `.MbaDoc` supports both
physical assembly inspection and targeted part-pose writes through
`altium_monkey.altium_mbadoc`.

## Architecture Overview

An Altium multi-board project is a manifest (`.PrjMbd`) that ties together a
logical system design document (`.MbsDoc`), an optional physical assembly
(`.MbaDoc`), optional harness members, and one or more ordinary child board
projects (`.PrjPcb`). Altium itself never builds a single global cross-board
netlist; `altium-monkey` derives it in two stages:

```text
  System.PrjMbd (INI manifest)  ──▶ AltiumPrjMbd
  System.MbsDoc (ZIP of JSON)   ──▶ AltiumMbsDoc
  System.MbaDoc (ZIP assembly)  ──▶ AltiumMbaDoc (opt-in via open_assembly() or from_file())
         │
         ▼  AltiumMultiboardProject.from_file("System.PrjMbd")
  Module resolution (lexically matches each module to a child .PrjPcb)
         │
         ├──▶ project.open_assembly()   ──▶ AltiumMbaDoc (MbaPart, MbaTransform, MbaMate)
         │
         ├──▶ project.system_netlist()  ──▶ MbsSystemNetlist (V1 JSON + aliases)
         │
         └──▶ AltiumSystem.from_file("System.PrjMbd")
                ├── system.structural_graph   (structural_graph.c0)
                ├── system.compiled_view      (compiled_view.c0 + explain_net)
                ├── system.compilation        (compilation.c0 + realized sources)
                ├── system.fields_for_net() / impacts_for_field()
                └── system.schematic_graphics(page_ref, instance_path=[...])
```

## Public Modules

| Module | Entry Point(s) | Role |
| --- | --- | --- |
| `altium_monkey.altium_mbadoc` | `AltiumMbaDoc`, `MbaTransform`, `MbaPart`, `MbaPartPose`, `MbaPartType`, `MbaEngineFamily`, `MbaSettings`, `MbaMate`, `MbaTreeNode`, `MbaComponentPlacement` | Read physical `.MbaDoc` metadata, mates, lazy component/STEP assets, validate row-vector mm transforms, and write targeted part poses by occurrence source UID |
| `altium_monkey.altium_prjmbd` | `AltiumPrjMbd`, `PrjMbdMember`, `PrjMbdMemberKind`, `PrjMbdPathForm`, `PrjMbdFileMatch` | Lenient `.PrjMbd` INI manifest reader, `altium_visible` contiguous `Document1..N` selection, path/existence checks, and managed GUID cross-checks |
| `altium_monkey.altium_mbsdoc` | `AltiumMbsDoc`, `MbsObjectRef`, `MbsModule`, `MbsConnection`, `MbsPinPair`, `MbsContainer`, … | Lenient `.MbsDoc` ZIP/JSON reader (format versions 1 & 2) modeling the complete `logical.json` connectivity graph with `json_pointer` locators |
| `altium_monkey.altium_multiboard` | `AltiumMultiboardProject`, `MbsModuleResolution`, `MultiboardDiagnostic`, `MultiboardDiagnosticCode` | Top-level project entry point cross-checking PrjMbd/MbsDoc/MbaDoc identity, deterministic module-to-child resolution, opt-in `open_assembly()`, and 51 typed diagnostic codes |
| `altium_monkey.altium_multiboard_netlist` | `MbsSystemNetlist`, `MbsSystemNet`, `MbsLink`, `MbsTerminal`, `MbsNetAlias`, `load_system_netlist_json`, `SYSTEM_NETLIST_SCHEMA` | Cross-board system netlist with Altium per-link nets, exact child-pin joins, rename-ready alias sources, and versioned `altium_monkey.multiboard.system_netlist.v1` JSON |
| `altium_monkey.altium_system` | `AltiumSystem`, `AltiumSystemEndpoint`, `AltiumSystemFieldImpact`, `AltiumSystemSourceField` | Unified C0 system compilation over retained child `AltiumPreparedDesign` snapshots, cross-board source-field impact tracing, and system-scoped Paint IR schematic graphics |

## Quick Start

### 1. Inspect Project Membership, Resolve Modules & Build the System Netlist

```python
from altium_monkey.altium_multiboard import AltiumMultiboardProject
from altium_monkey.altium_multiboard_netlist import load_system_netlist_json

mb = AltiumMultiboardProject.from_file("System.PrjMbd")

# Inspect module-to-child-project resolution (never compiles child boards)
for res in mb.resolve_modules():
    path = res.member.normalized_path if res.member else "<unresolved>"
    print(res.module_ref.full_id, res.status, res.rule, path)

# Compile each resolved child board once and compute cross-board system nets
netlist = mb.system_netlist()
print("Complete:", netlist.connectivity_complete, "Nets:", len(netlist.nets))

for net in netlist.nets_with_alias("SPI_CLK"):
    print(f"System net #{net.index}: names={net.names}")
    for alias in net.aliases:
        print(" ", alias.origin, alias.name, alias.source)

# Serialize and validate as altium_monkey.multiboard.system_netlist.v1 JSON
raw_json = netlist.to_json()
dto = load_system_netlist_json(raw_json)
```

### 2. Full C0 System Compilation, Impact Tracing & Scoped Schematic Graphics

```python
from altium_monkey.altium_system import AltiumSystem
from altium_monkey.sch_compiled_design.generated import NetOccurrence

system = AltiumSystem.from_file("System.PrjMbd")

# Same C0 compiled-design stack used by single-board AltiumDesign
compilation = system.compilation          # AltiumCompilation (compilation.c0)
view = system.compiled_view               # AltiumCompiledView (compiled_view.c0)
graph = system.structural_graph           # AltiumStructuralGraph (structural_graph.c0)

# Trace every authored schematic field contributing to a system net across all boards
root_def = graph.to_dto().definitions[0]
for net in root_def.nets:
    fields = system.fields_for_net(net.id)
    if fields:
        print(net.id, len(fields), "source fields across boards")
        # See every board occurrence impacted by editing one authored field
        first = fields[0]
        impacts = system.impacts_for_field(first.definition_id, first.source_field)
        print("  impacts:", [(i.module_source_key, i.net_id) for i in impacts])
        break

# Render a child schematic page scoped to one specific board occurrence
first_instance = root_def.instances[0]
child_def = next(
    d for d in compilation.to_dto().definitions if d.id == first_instance.definition_ref
)
page_ref = child_def.schematic.pages[0].id
gfx = system.schematic_graphics(page_ref, instance_path=[first_instance.id])
# gfx.svg (bytes) / gfx.bindings_json (bytes) / gfx.select_occurrence(...)
```

## Key Semantics

### Module Resolution Rules

`AltiumMultiboardProject.resolve_modules(mapping=None)` resolves each module
occurrence deterministically without opening or compiling child boards:

1. The module's `sourceProject` path matches a `.PrjPcb` member in `.PrjMbd`
   (relative paths resolve against the `.MbsDoc` folder, matching Altium).
2. The project name or `sourceProject` file stem matches exactly one board
   project member.
3. An explicit caller `mapping` maps the module's `full_id` (or designator) to
   a member path relative to the `.PrjMbd` folder.

A GUID alone never resolves a module. Modules without a source are marked
`not_applicable`. `system_netlist()` runs rules (1) and (2) with no caller
mapping so unresolvable modules are reported rather than guessed.

### System Nets vs. Altium Per-Link Nets

- **Per-link nets (`netlist.links`)**: Altium compiles one net per pin pair
  (named by its defined name, or else its pins' runtime `ExternalNetName`
  values joined with `/` in stored order, resolving harness far-end names
  iteratively with cycle detection).
- **Cross-board system nets (`netlist.nets`)**: `altium-monkey` computes
  connected components across board-to-board links, harness internal
  conductors, and compiled child nets joined by exact pin matches. **Equal net
  names alone never merge nets**, and **unequal net names on an explicit link
  stay connected**.
- **Exact child-pin joins**: System components pair with child connectors
  (`System=Connector` first; unmarked or `System=Block` connectors still pair
  by stored IDs with a `child_connector_unmarked` warning), and system pins
  pair 1-to-1 with child pins by unique ID (`SourceId` / `PinUniqueId`) with no
  name or pin-number fallback.
- **Rename-ready aliases (`net.aliases`)**: Every alias identifies its exact
  authoring target:
  - `MbsLinkAliasSource` — link defined or derived name
  - `MbsTerminalAliasSource` — system pin stored `ExternalNetName` snapshot
  - `MbsChildNetAliasSource` — compiled child net
  - `MbsChildContributorAliasSource` — child net label, port, or power port
    with `document_path` and `object_unique_id`

### `AltiumSystem` Composition & Repeated Board Instances

When a single child `.PrjPcb` backs multiple module occurrences (for example,
four identical sensor boards in one system):

- `AltiumSystem` compiles each unique child `.PrjPcb` **once** and retains its
  `AltiumPreparedDesign` snapshot — subsequent `compilation`, `compiled_view`,
  and `schematic_graphics(...)` calls never recompile or reread files from disk.
- `system.structural_graph` keeps both cross-board nets and every board's
  internal child nets distinct per module occurrence.
- `system.impacts_for_field(definition_id, source_field)` reports every module
  occurrence affected when editing a single shared schematic sheet.
- `system.schematic_graphics(realized_page_ref, instance_path=[instance_id])`
  scopes `paint_bindings.c0` hit-testing to that exact board occurrence so
  clicks on repeated boards never confuse sibling instances.

### Lenient Diagnostics & `connectivity_complete`

Malformed or partial inputs produce structured `MultiboardDiagnostic` records
(51 catalog codes across `info`, `warning`, `error`, and `fatal`) rather than
exceptions; only unreadable files raise `OSError`. Always check
`connectivity_complete` on `AltiumMbsDoc` and `MbsSystemNetlist` before running
automated actions that assume the whole system is present (such as automated
net refactoring).

## Physical Assemblies (`.MbaDoc`) & Pose Editing

`AltiumMbaDoc` inspects physical assemblies (`.MbaDoc`) and writes targeted
part-pose updates using validated row-vector transforms (`MbaTransform`, 16
`float32` elements in assembly millimeters with translation in `M41..M43`).

### Multi-Board Assembly (`.MbaDoc`) Coverage Matrix

| Area | Status | What Is Covered |
| --- | --- | --- |
| **Root assembly metadata** | Supported (Experimental) | `settings` (`version`, `subversion`, `engine_family`: `C3D` / `OCC` / `UNKNOWN`, `measurement_system`), `document_unique_id` (`docdata.json`), `projection_type` (`0` = perspective, `1` = orthographic from `view.configjson`), `tree` (`tree.treejson`), and `mates` (`mates.matesjson`, resolving file-local `InternalUID` to occurrence `source_uid`) |
| **Part occurrences (`parts`)** | Supported (Experimental) | PCB (`MbaPartType.PCB`), nested assembly (`MBA`), and standalone STEP (`STEP`) occurrences (`MbaPart`, alias `MbaPartPose`) with `member_name`, `folder_name`, `source_uid`, `designator`, `internal_uid`, `design_file_name`, `document_path`, `parent_mba_unique_id`, `title`, `is_locked`, `is_visible`, `is_transparent`, `unit`, `pcb_initial_offset_iu`, `transform`, and 16-element `pose` |
| **Lookups & project integration** | Supported (Experimental) | `part_by_source_uid()`, `parts_by_designator()`, `mates_for_part()`, plus opt-in lazy `AltiumMultiboardProject.open_assembly()` (with `docdata.json` `UniqueId` vs `.PrjMbd` `DocumentUniqueId` cross-check) and `assembly_part_for_module()` |
| **Lazy per-part assets** | Supported (Experimental) | On-demand `part_components(source_uid)` (`MbaComponentPlacement` with component transforms and generic `model_ids`) and `list_step_models(source_uid)` / `read_step_model_bytes(source_uid, member_or_id)` (scoped strictly to that part's archived `.stp`/`.step` payloads) |
| **Transform math & validation** | Supported (Experimental) | Immutable `MbaTransform` (`identity`, `from_row_major_mm`, `from_raw_matrix`, `from_translation_mm`, `from_rotation_translation_mm`, `from_euler_xyz_deg`, `from_axis_angle_deg`, `translated_mm`, `compose`, `inverse`, `transform_point_mm`, `is_identity`, `is_rigid`). High-level constructors require valid finite right-handed rigid/affine matrices (`M14..M34 = 0`, `M44 = 1`, `det > 0`); use `from_raw_matrix` when you need an arbitrary finite 4×4 matrix |
| **Targeted pose writes** | Supported (Experimental) | Immutable `with_poses()`, `to_bytes()`, `write_poses()`, and atomic `save()` keyed by exact `source_uid`. Splices only the top-level `Transform` JSON object, regenerates all derived matrix vectors/flags cleanly with `+0.0` (no `-0.0`), preserves UTF-8 BOMs and literal archive entry names, and copies untouched ZIP entries (`.stp`, `.c3d`, `geometry.bin`, root files) raw without re-compressing |
| **Diagnostics & tolerance** | Supported (Experimental) | Lenient `diagnostics` reporting malformed JSON/fields, disagreements between `M11..M44` and derived matrix properties, missing required C3D part members (`geometry.bin`, `STEP\version.txt`), and `.PrjMbd` vs `docdata.json` `UniqueId` mismatches |
| **3D mesh decoding, STEP insertion, mate solving** | Out of Scope | Decoding `geometry.bin`/`.c3d`/`.xbf` into 3D meshes, inserting or deleting STEP/PCB parts, authoring mechanical mates, and running a constraint solver |

> **Locked parts, mates, and engine versions:**
> - **Locked parts & mates:** `with_poses()` and `write_poses()` allow
>   repositioning parts whose `is_locked` flag is `True` (treating `IsLocked`
>   as an interactive editor guard rather than a hard API block) and preserve
>   all `mates.matesjson` entries verbatim without solving constraints. Inspect
>   `part.is_locked` and `assembly.mates_for_part(part)` before editing if your
>   workflow should skip locked or constrained parts.
> - **Coordinate convention:** `MbaTransform` acts on **row vectors**
>   (`p_assembly = p_part * transform`) in **assembly millimeters**, with
>   translation in `M41..M43` (indices `12, 13, 14`). `from_euler_xyz_deg`
>   applies right-handed rotations in `Rx`, then `Ry`, then `Rz` order, followed
>   by translation. `MbaPart.pcb_initial_offset_iu` retains the child PCB
>   origin in Altium internal units (`1 mil = 10,000 IU`).
> - **Engine coverage:** Verified against C3D 2.3 assemblies (PCB boards and
>   standalone STEP hardware). Open CASCADE 3.0 assemblies are recognized via
>   `settings.engine_family`, while OCC write round-trips remain unverified
>   against a live OCC-saved archive.

### Open from a Project & Reposition Parts with `MbaTransform` (Python)

```python
from altium_monkey.altium_mbadoc import AltiumMbaDoc, MbaPartType, MbaTransform
from altium_monkey.altium_multiboard import AltiumMultiboardProject

# Opt-in lazy load from .PrjMbd (also cross-checks docdata.json UniqueId)
project = AltiumMultiboardProject.from_file("System.PrjMbd")
assembly = project.open_assembly()
assert assembly is not None

# Inspect settings, projection mode, mates, and parts
print("Engine:", assembly.settings, "Projection:", assembly.projection_type)
for part in assembly.parts:
    mates = assembly.mates_for_part(part)
    print(part.designator, part.part_type, part.design_file_name, "locked=", part.is_locked, "mates=", len(mates))

# Join logical modules from .MbsDoc to physical .MbaDoc parts
if project.system_document is not None:
    for module in project.system_document.modules:
        phys = project.assembly_part_for_module(module.ref, assembly)
        print("Module", module.designator, "->", phys.design_file_name if phys else None)

# Shift board M2 by +5 mm along assembly X and rotate a STEP part 90 deg about Z
m2 = assembly.parts_by_designator("M2")[0]
assert m2.source_uid is not None and m2.transform is not None
moved_m2 = m2.transform.translated_mm(5.0, 0.0, 0.0)

screw = next(p for p in assembly.parts if p.part_type is MbaPartType.STEP)
assert screw.source_uid is not None
rotated_screw = MbaTransform.from_axis_angle_deg((0.0, 0.0, 1.0), 90.0, (12.0, -7.0, 9.0))

# Immutable chaining and atomic save (untouched STEP/geometry ZIP members copy raw)
updated = assembly.with_poses({m2.source_uid: moved_m2, screw.source_uid: rotated_screw})
updated.save("System-positioned.MbaDoc")
```

### Lazy Component Placements & Embedded STEP Extraction (Python)

```python
from altium_monkey.altium_mbadoc import AltiumMbaDoc

assembly = AltiumMbaDoc.from_file("System.MbaDoc")
part = assembly.parts[0]
assert part.source_uid is not None

# Decoded on demand so pose reads stay fast on large boards
components = assembly.part_components(part.source_uid)
print("Components:", len(components))

# Extract raw STEP bytes directly from the assembly archive
for member in assembly.list_step_models(part.source_uid):
    step_bytes = assembly.read_step_model_bytes(part.source_uid, member)
    print(member, len(step_bytes), "bytes")
```

`with_poses` and `write_poses` key updates by exact `source_uid` (identifying a
specific occurrence even when several parts share one PCB or STEP file).
Unknown or ambiguous source UIDs and non-finite matrix elements fail before the
destination file is modified.

## Logical design and geometry scope

- **Logical design files**: Writing or editing `.PrjMbd` or `.MbsDoc`
  files is out of scope (use `MbsObjectRef.full_id` and `json_pointer` if your
  tool owns edits).
- **`.MbaDoc` 3D geometry & mates**: See the `.MbaDoc` Coverage Matrix above
  for supported assembly operations vs. out-of-scope 3D mesh, STEP authoring,
  and mate-solving features.
- **No `.MbsDoc` drawing rendering**: Drawing pages are listed in
  `AltiumMbsDoc.container` only; `logical.json` is the connectivity authority.
- **No harness/drawing sub-project parsing**: `.PrjHar`, `.WirDoc`, `.LdrDoc`,
  `.HarDwf`, `.MbDwf`, and `.PrjMbdStructure` are inventoried as members only.
- **No system ERC or automated renaming**: The netlist and `AltiumSystem`
  expose the exact edit targets and diagnostics; downstream tools own ERC and
  write-back.

For shared C0 compilation and cross-board source tracing, see
[AltiumDesign & Compiled Design](altium_design.md#c0-compilation-and-compiled-view),
[JSON Schemas & TypeSpec](schemas/index.md), and the runnable
[`multiboard_system_netlist_and_c0`](../examples/multiboard_system_netlist_and_c0/README.md)
example.
