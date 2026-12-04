# Known Limitations & Release Boundaries

This page summarizes the current support boundaries, known limitations, and
experimental surfaces for `altium-monkey` and `altium-cruncher` (`acr`).
For fabrication output differences against Altium Designer, see the
[Altium Output Differences (AOD)](altium_output_differences.md) register.

## File Format Support Matrix

| Format | Read | Write / Author | Notes |
| --- | --- | --- | --- |
| `.SchDoc` | Yes | Yes | Full `ObjectCollection` authoring, mutation, and Paint IR A0 SVG/PNG rendering |
| `.SchLib` | Yes | Yes | Symbol authoring, splitting, merging, extraction, and Paint IR SVG/PNG |
| `.PcbDoc` | Yes | Yes | Helper-oriented authoring (`add_*`), Fab/FabView manufacturing outputs, virtual-layer baking (`acr vdoc`) |
| `.PcbLib` | Yes | Yes | Footprint authoring, splitting, merging, custom pads, 3D models, embedded fonts, SVG rendering |
| `.PrjPcb` | Yes | Yes | Parameters, variants, reachability, class generation, project creation (`AltiumPrjPcbBuilder`), OutJob handle |
| `.IntLib` | Yes | Yes | Extraction (with source-stream fallback) and transactional authoring via `AltiumIntLib.create_from_libraries(...)`; see [IntLib](intlib.md) |
| `.OutJob` | Yes | Yes | INI parsing/authoring (`AltiumOutJob`); execution requires Windows + local `X2.EXE` (see below) |
| `.PCBDwf` | Experimental | Experimental | Blank drawings, notes, text, pictures, and board-assembly artwork; see [Draftsman](draftsman.md) |
| `.PrjMbd` / `.MbsDoc` | Experimental | No | Read-only Multi-Board Systems netlists, `AltiumSystem` C0 compilation, and scoped graphics; see [Multi-Board Systems](multiboard.md) |
| `.MbaDoc` | Experimental | Part poses | Read physical assembly metadata, transforms, mates, lazy component/STEP assets, and write targeted part poses by source UID (`AltiumMbaDoc`, `MbaTransform`); 3D geometry mesh decoding and mate solving are out of scope; see [Multi-Board Systems](multiboard.md) |

## API Shape & Mutation Boundaries

- **PcbDoc vs. SchDoc object model:** `AltiumSchDoc` and `AltiumSymbol` expose
  live `ObjectCollection` containers with `add_object(...)`,
  `insert_object(...)`, and `remove_object(...)`. `AltiumPcbDoc` and
  `AltiumPcbFootprint` remain helper-oriented (`add_*` methods plus typed record
  lists such as `pcbdoc.tracks`, `pcbdoc.pads`, `pcbdoc.vias`, and
  `pcbdoc.components`).
- **Generic PcbDoc deletion:** `AltiumPcbDoc` does not yet expose a public
  generic object-deletion API; direct record-list mutation should be treated as
  advanced usage. See [Core API Patterns](api_patterns/index.md).
- **SchLib `symbol.parameters` includes designator:** In Python,
  `symbol.parameters` includes the `AltiumSchDesignator` record alongside user
  parameters. Filter it out when clearing/rewriting user parameters; see
  [SchLib](schlib.md).

## Variants & Compiled Designs

- **Variant semantics:** Project variant processing supports Not-Fitted (DNP)
  handling (matched by `UniqueId`) and parameter overrides. Alternate fitted
  component replacement is not yet applied semantically.
- **Compiled design contracts (`design.b0` vs. C0):** `AltiumDesign.to_json()`
  emits `altium_monkey.design.b0` (with required `compiled_schematic_graph.a0`
  and opt-in compile metadata via `include_compile_metadata=True`). For strict
  recursive electrical membership, Net Tie bridges, authored field-impact
  tracing, and Paint IR occurrence bindings, use the checked C0 surface
  (`AltiumCompilation` / `AltiumCompiledView`). See
  [AltiumDesign & Compiled Design](altium_design.md).
- **Multi-channel physical pages:** Rich consumers of repeated hierarchical
  channels should select pages by canonical page occurrence ID from
  `compiled_schematic_graph` rather than assuming one source SVG ID maps to one
  physical component.

## Fabrication & Rendering Boundaries

- **Fabrication outputs on `FabView`:** Gerber X2/X1, NC Drill, IPC-2581B
  (including `<Bom>`/`<Avl>` and documentation layers), **ODB++Design v8.1u4**
  (see [ODB++ (v8.1u4)](odbpp.md)), PCB/footprint SVGs, Pick & Place, and PCB
  BOM all lower through `Fab` / `FabView` in both Python and Rust. The
  `unconnected_inner_lands="omit"` option is reserved and not yet enabled
  (`"draw"` is the default).
- **Schematic Paint IR SVG fallback font embedding:** By default,
  `schdoc.to_svg(options=SchPaintSvgOptions())` emits compact SVG `<text>`
  elements. Pass `text_mode="paths"` to outline text when target viewers lack
  the selected font. `embed_bundled_fallback_fonts=True` is unsupported in Paint
  IR SVG.
- **Headless Linux PNG rasterization (`skia-python`):** `import altium_monkey`
  and all SVG / Gerber / IPC-2581B / ODB++ / BOM / PnP / `acr vdoc` workflows work on
  headless Linux without GPU or Mesa libraries (`skia` is loaded lazily). Direct
  PNG rasterization (`to_paint_png` / `SkiaRasterSurface`) and `text_mode="paths"`
  require system EGL/GL runtime libraries on Linux (for example `libegl1` and
  `libgl1`).
- **Cross-platform fonts:** On Linux and macOS, common Windows fonts (Arial,
  Times New Roman, Courier New) substitute bundled open-source metric equivalents
  (Arimo, Tinos, Cousine), or you can supply custom font paths via
  `ALTIUM_FONT_DIRS`. See [Text & Font Rendering](fonts.md).

## Desktop Altium (`X2.EXE`) & OutJob Automation

Prefer headless `board.fab()` whenever possible. `prj.outjob().run(...)` drives
local Windows Altium Designer through its legacy scripting API and carries
inherent desktop-automation constraints:

- **Scope:** Verified for folder-based `GeneratedFiles` manufacturing outputs
  (Gerber, NC Drill, ODB++, IPC-2581, and some netlists). PDF/Publish
  containers, schematic/PCB prints, Draftsman prints, and mixed-media OutJobs
  are not reliably supported; use Altium's OutJob editor or Project Releaser for
  those containers.
- **Project membership:** The `.OutJob` must be a registered `[DocumentN]`
  member of the `.PrjPcb`. When running inside a disposable project copy, pass
  `stage_outjob_copy=False`.
- **Artifact verification:** `OutJobRunResult.success == True` only confirms the
  runner script finished without a script exception; automation must explicitly
  check that every expected output file was created.

See [Launcher & OutJobs](launcher_outjob.md) for the full operational details
and tracked reports ([#33](https://github.com/wavenumber-eng/altium_monkey/issues/33),
[#34](https://github.com/wavenumber-eng/altium_monkey/issues/34),
[#61](https://github.com/wavenumber-eng/altium_monkey/issues/61)).

## Platform & Python Support

- **Python versions:** Standard GIL-enabled CPython **3.12 through 3.14** for
  both `altium-monkey` and `altium-cruncher`. Free-threaded Python builds are
  not currently part of the support contract.
- **Binary wheel platforms (`wn-geometer`):** Windows `amd64`, macOS `arm64`,
  and Linux `x86_64`/`aarch64` (`manylinux_2_35`).
- **Validation coverage:** Windows is the primary oracle validation platform
  against desktop Altium Designer captures; Linux and macOS are covered by
  automated clean-wheel tests and cross-platform font/rendering checks.

## Compatibility & Reporting Issues

We strive to maintain compatibility for documented public APIs between releases
and document any breaking changes and migration steps in
[Release Notes](releases/index.md). No tool can guarantee perfect compatibility
with every historical Altium file — if you encounter a parsing, serialization,
rendering, or interoperability issue, please open an issue on
[GitHub](https://github.com/wavenumber-eng/altium_monkey/issues) with the
smallest representative file that reproduces it.
