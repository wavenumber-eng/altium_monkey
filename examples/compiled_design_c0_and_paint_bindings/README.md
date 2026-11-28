# compiled_design_c0_and_paint_bindings

Compile the multi-sheet `Hydroscope.PrjPcb` project with `AltiumCompilation`,
inspect the C0 compiled view (`explain_net`, `sources_for_net`,
`impacts_for_field`, `realized_sources_for_net`), and generate a schematic page
SVG paired with its `paint_bindings.c0` hit-test map.

## What It Shows

1. Compiling a multi-sheet project into `AltiumCompilation` (`compilation.c0`)
2. Opening `compilation.compiled_view()` and `view.structural_graph()`
3. Explaining a compiled net (`view.explain_net(...)`), tracing its logical and
   realized schematic sources (`sources_for_net`, `realized_sources_for_net`),
   and querying downstream field-edit impacts (`impacts_for_field`)
4. Rendering a physical schematic page with `compilation.schematic_graphics(...)`
   and querying `graphics.occurrences_for_net(...)` against `paint_bindings.c0`

## Run

From the repository root:

```powershell
uv run python examples\compiled_design_c0_and_paint_bindings\compiled_design_c0_and_paint_bindings.py
```

## Output

The script writes:

```text
examples/compiled_design_c0_and_paint_bindings/output/page_preview.svg
examples/compiled_design_c0_and_paint_bindings/output/paint_bindings_c0.json
examples/compiled_design_c0_and_paint_bindings/output/compiled_design_c0_manifest.json
```
