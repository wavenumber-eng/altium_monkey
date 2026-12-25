# Altium COM Behavior: Internal Engineering Probe Notes

> **Internal engineering reference** (not published to the end-user docs site).
> User- and agent-facing guidance lives in `docs/guides/object-model.md`,
> `docs/guides/pcb-editing.md`, and `docs/guides/multiboard.md`.

Agent Monkey's live PCB, library, and Multi-Board edit tools rest on these
measured Altium SDK findings from hidden-desktop host runs on disposable
fixture copies (`Altium 26.1.1`, `Altium 26.3.0.6`, and `Altium 26.12.2`).

The original PCB probe ran via the transport-only `host_test_pcb_probe`
operation (`pcb-probe` suite) on `tests/fixtures/rt_super_c1`:

```
cd tools/host-runner
uv run --no-project python -m agent_monkey_host pcb-probe --altium-root "C:\Program Files\Altium\Altium26"
```

Each run writes `findings.json` under `artifacts/host-tests/pcb-probe-<time>/`.

| Host | Result |
| --- | --- |
| Altium Designer 26.3.0.6 (.NET 8) | All three sessions pass (2026-11-21). |
| Altium Designer 26.12.2 (.NET 10) | All three sessions pass, with the same findings (2026-11-21). |

## Recommendations for the edit tools

- **Group each call with the board's process messages**, not
  `PreProcess`/`PostProcess`. Messages give one Undo step whichever document is
  current; the server calls do only when the board is current.
- **Name objects by their GUID** (see Identity below). Free primitives have no
  unique id, and a bare union index is Altium's union membership, not a free
  field.
- **Find a union by its name, never by index**, across sessions.
- **Remove a union with `RemoveUnion`**, in the same grouping as any objects
  removed with it.
- **Enabling a mechanical layer is outside Undo.** Say so in the receipt.
- **PCB Design Rules (`IPCB_Rule`) are outside `PCB:Undo`.** Measured on
  Altium Designer 26.12.2: `PCB:Undo` reverts geometric primitives, not rules
  added via `AddPCBObject`. Use `dry_run: true` to preview, `export_rul` to
  snapshot before bulk edits, or close without saving to discard. Also avoid
  `IPCB_BoardEx.SaveRulesToFile`, which pops a modal `TSelectDesignRulesForm`;
  serialize via `Export_ToParameters` / `Import_FromParameters` instead.

## Creating objects

Create each object with `PCBServer.PCBObjectFactory(kind, eNoDimension,
eCreate_Default)`. Set its state and `SetState_V7Layer`, then call
`board.AddPCBObject`.

| Kind | State the probe set | Reported kind |
| --- | --- | --- |
| Track | `X1`, `Y1`, `X2`, `Y2`, `Width` | Track |
| Arc | `CenterX`, `CenterY`, `Radius`, `StartAngle`, `EndAngle` (degrees), `LineWidth` | Arc |
| Stroke text | `XLocation`, `YLocation`, `Size`, `Width`, `UseTTFonts(false)`, `Text` | Text |
| TrueType text | `XLocation`, `YLocation`, `Size`, `UseTTFonts(true)`, `FontName`, `Text` | Text |
| Fill | `X1Location`, `Y1Location`, `X2Location`, `Y2Location` | Fill |
| Region | an outline from `PCBContourFactory()` and `AddPoint`, set with `SetOutlineContour` | PolyRegion |

- All six kinds work on a mechanical layer (Mechanical 13) and on copper (Top
  Layer).
- Coordinates are internal units, 10,000 per mil. The probe drew relative to
  `GetState_XOrigin` and `GetState_YOrigin`.
- Not measured: mirrored text on the bottom side.

## The edit tools

`create_objects`, `update_objects` and `delete_objects` follow the
recommendations above: board messages around each call, objects named by GUID,
and unions created with `CreateEmptyUnion` and members given their index before
`AddPCBObject`. The host runner's `edits` test checks this on Altium Designer 26.3.0.6 and
26.12.2 (2026-11-25), with a save and a fresh reopen. The first
board edit tools, which drew in named groups, measured the same on both hosts
(2026-11-24) before the object tools replaced them.

## Reading a board

`query_objects` rests on these. Its first host runs read rt_super_c1's 2,850
tracks, 476 pads, 158 components and the rest as the first board read tools
did, at the same places, in about a second, on Altium Designer 26.3.0.6 and
26.12.2 (2026-11-25); the host runner's `objects` test checks it.
- **The PCB server starts with a board.** `PCB.GlobalVars.PCBServer` is null
  until a board is opened. `IClient.OpenDocument("PCB", path)` opens it without
  showing it and starts the server; `LoadPCBBoardByPath` alone cannot, since it
  is a method of that server. Opening leaves the board unmodified.
- **Layer names.** `IPCB_LayerUtils.AsString` gives `Top Layer`, `Mid Layer 1`,
  `Top Solder Mask`, `Keep Out Layer` and `Multi Layer`, and `FromString` takes
  them back. It refuses `Top Solder`, `Keep-Out Layer` and `Multi-Layer`. The
  object tools name layers by token: `TOP`, `MID1`, `TOPSOLDER`,
  `MECHANICAL13`.
- **Mechanical layers 1 to 1024 all exist.** `GetState_LayerObject_V7` returns
  a mechanical layer object for every number, enabled or not, so the tools list
  the disabled ones only up to 32, plus any that hold objects.
- **Components and their objects.** The tools skip any object the board
  iterator returns that reports `GetState_InComponent`, and reach a component's
  objects through its `GroupIterator_Create` instead, so each comes once, after
  its component; the test finds every id unique and every parent a listed
  component. Objects in polygon pours, dimensions and coordinates are skipped
  the same way.
- **Units.** Coordinates are 10,000 per mil, so mils are exact; a millimetre is
  393.7 mils, and a coordinate is 2.54 nm. Objects drawn at mil offsets from the
  user origin read back at exactly those mils.

## Layers

Layers are V7 layers (`Basic.TV7_Layer`).

- **Runtime IDs:**
  - Top Layer is 1 and Bottom Layer is 32.
  - Inner layers don't follow stack order (2 to 5 on the fixture), so read them
    from the stack.
  - Mechanical 1 to 16 are 57 to 72. Mechanical 17 and up are
    `0x04000000 + n`.
  - A through via reports 74 (Multi-Layer).
- **Names to IDs:** `PCBServer.LayerUtils()` gives `MechanicalLayer(n)`,
  `FromString("Top Layer")` (0 when unknown) and `AsString`.
- **Copper:** `board.GetState_LayerStack_V7()` walks the copper layers with
  `FirstLayer` and `NextLayer`.
- **Mechanical:** `GetState_LayerObject_V7(id) as IPCB_MechanicalLayer` gives
  each layer, disabled ones included. It has the name, `MechLayerEnabled` and
  `Kind` (for example `mlAssemblyTop`).
- **Disabled layers:**
  - Adding an object to a disabled mechanical layer enables it. Undo removes
    the objects and leaves the layer enabled.
  - `SetState_MechLayerEnabled(true)` with `ViewManager_UpdateLayerTabs()`
    enables a layer, and Undo doesn't revert it either.
- **Not on the layer object:**
  - Plot settings. Outputs choose their layers in the OutJob or the
    Gerber/ODB++ setup.
  - `GetState_LayerIsDisplayed` reads true for every disabled mechanical layer,
    so it can't be trusted for those layers.

## Undo

`DXP.Utils.RunCommand("PCB:Undo", "")` undoes synchronously, in the active
editor tab. Each case below drew six objects in one call, then ran one Undo.

| Grouping | Current document | Objects left after one Undo |
| --- | --- | --- |
| `PreProcess`/`PostProcess` | the board | 0 |
| `PreProcess`/`PostProcess` | a schematic | 6, and no Undo reaches them |
| board messages | the board | 0 |
| board messages | a schematic | 0 |
| none | the board | 6, even after six more Undos |

- **Board messages:** `board.DispatchMessage(IntPtr.Zero, IntPtr.Zero, id,
  IntPtr.Zero)`. Send ProcessStart (7) before the change, then ProcessEnd (8)
  and YieldToRobots (10) after it. This is the SDK's `ComponentMoveUndoGroup`
  pattern.
- **Removal:** call `RemovePCBObject` on objects found again later, inside a
  grouping. One Undo restores all of them.

## Identity

Measured by the host runner's `handle-probe` test on Altium Designer 26.3.0.6 and
26.12.2 (2026-11-25), on rt_super_c1; both give the same results.

- **`IPCB_Primitive2.GetGUID`** gives every object a GUID: the board's 4,348
  objects of every kind, each different. Altium's own board comparison reads it
  the same way (`Altium.Comparison.Helpers.PcbHandles.GetGuidStr`) and prefers
  it to the unique id, except for the board outline, board regions and objects
  inside dimensions and coordinates.
- **It lasts.** A drawn object keeps its GUID through a move, the move's Undo
  and the Undo of its removal, and a fresh Altium reads the same GUIDs after a
  save. Two fresh sessions on copies of one board agree on every GUID except
  the 59 DRC violations, which Altium recomputes, and 2 of its 20 classes.
- **`GetState_Handle`** is the board's unique id and the object's
  (`PHOBRBXQ\BTUTECXN`), and is empty where the object has no unique id. Only
  pads, components, nets, classes, rules and differential pairs have one.
- **Union indexes don't last.** In this probe Altium allocated another index
  when Undo brought a union back, and on reopen; in the `pcb-probe` run (Tags,
  below) Undo of a removal brought it back at the old one. So `union:N` names a
  union only until an Undo or a reopen; a union's name lasts.

## Tags

- **No unique ID:** Tracks, arcs, texts, fills, regions and vias have an empty
  `GetState_UniqueId`, before and after a save. They do have a GUID (see
  Identity above).
- **Union index alone:** `UnionIndex` survives save and reopen, but it is
  Altium's own union membership. A chosen index can collide with the board's
  unions.
- **Named user union (the carrier):**
  - **Getting the manager:** cast the board to `IPCB_BoardUnionManager2`. No
    call returns one.
  - **Creating:**
    1. `FindUnusedUnionIndex()` allocates the index.
    2. `CreateEmptyUnion(TSmartUnionObjectType.eUnknown, index, name)` makes the
       union.
    3. Each object gets `SetState_UnionIndex(index)` before `AddPCBObject`.

    `GetAllObjectsInUnion(index)` then counts the members.
  - **Finding:** walk `GetAllUnions()` and match `IPCB_Union.GetState_Name`.
  - **Undo:**
    - One Undo removes the objects and the union.
    - Removing the objects and calling `RemoveUnion(index)` is also one Undo
      step, and Undo brings both back at the old index.
  - **Save:** after a save, a fresh Altium finds the union by name with the same
    six objects (kind, layer and bounds).

## Copper on a net, polygons, board outline & component synthesis (updated 2026-12-01)

Live co-design authoring (`pcb-authoring`, `verification`, `design-rules`,
`multiboard` suites on `Altium 26.1.1` and `Altium 26.12.2`) verified the
following additional COM behaviors beyond the initial probe:

- **Net connectivity & online DRC:** After adding or modifying net-assigned
  tracks, arcs, vias, pads, fills, regions, or polygons, call
  `board.AnalyzeNet(net)` on each touched net followed by
  `board.ConnectivelyValidateNets()`. `run_drc` and `get_unrouted` immediately
  see the updated copper.
- **Polygon & BoardOutline `Rebuild()` must run outside `LiveBoard.Grouped()`:**
  `IPCB_Polygon.Rebuild()` and `IPCB_BoardOutline.Rebuild()` emit their own
  internal PCB process messages (`ProcessStart`/`ProcessEnd`). Calling either
  inside an outer `LiveBoard.Grouped(...)` bracket causes the outer
  `ProcessEnd` to throw `COMException (0x8000FFFF / E_UNEXPECTED)`. Always run
  `Rebuild()` (and `board.UpdateBoardOutline()`) *after* `Grouped()` finishes.
- **Component-owned child primitives on a board:** Adding a primitive (`pad`,
  `track`, etc.) to a placed `IPCB_Component` via `AddPCBObject` expects
  **board-absolute** coordinates (unlike `.PcbLib` footprints which are centered
  at `(0, 0)`). `BoardEdit` translates component-relative inputs by adding
  `ownerComp.GetState_XLocation()` / `GetState_YLocation()`.
- **Disk-loaded footprints (`LoadCompFromLibrary`):** Always destroy temporary
  `IPCB_LibComponent` instances returned by `PCBServer.LoadCompFromLibrary` via
  `PCBServer.DestroyPCBLibComp(fp)` in a `finally` block so Altium does not
  leak unmanaged footprint objects.
- **Design rule & class deletion:** Snapshot rule/class properties
  (`SnapshotRulesResult` in `PcbRulesAndDrc.cs` / `SnapshotResult` in
  `PcbClassesOperations.cs`) *before* calling `board.RemovePCBObject(...)` —
  reading COM getters after removal risks stale/invalid COM state.
- **Multi-Board document kinds & 3D poses:**
  - `.MbsDoc` uses Altium editor kind `"SdDoc"` (hosted by
    `SystemDesignerDrawing`, not `SchServer`).
  - `.MbaDoc` uses Altium editor kind `"MultiBoardAssembly"` (`RT_MBA2.SDK`).
    `TMBAMat4` uses SharpDX **row-vector** convention (`M30/M31/M32` =
    translation in mm; transposed rotation block).

## Save and files

- `DoSafeFileSave("Binary")` saves the board.
- **Unsaved sessions:** without a save, the design files are byte-identical
  after a session's edits and Undos.
- **Report file:** opening the fixture board makes Altium rewrite
  `RT_SUPER_C1.PCBdoc.htm`, its report on saving in an older format. So the
  host test compares design files only.
