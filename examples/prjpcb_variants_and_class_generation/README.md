# prjpcb_variants_and_class_generation

Inspect assembly variants (`admitted_variations`, `admitted_DNP`, variant
parameters), update and round-trip `AltiumPrjPcbClassGenerationOptions`, and
compare variant-scoped `Fab` BOMs on `RT_SUPER_C1.PrjPcb`.

## What It Shows

1. Opening a `.PrjPcb` with `AltiumPrjPcb(path)` and inspecting each declared
   assembly variant's `admitted_variations`, `admitted_DNP`, and `parameters`
2. Reading and mutating `AltiumPrjPcbClassGenerationOptions` via
   `prj.set_class_generation_options(...)` and verifying `.PrjPcb` save/reload
   round-trip
3. Comparing variant-scoped manufacturing BOMs from `pcbdoc.fab(variant=...).to_bom()`
4. Rendering a variant-applied board preview SVG

## Run

From the repository root:

```powershell
uv run python examples\prjpcb_variants_and_class_generation\prjpcb_variants_and_class_generation.py
```

## Output

The script writes:

```text
examples/prjpcb_variants_and_class_generation/output/RT_SUPER_C1_updated.PrjPcb
examples/prjpcb_variants_and_class_generation/output/variant_1v8_soic8.svg
examples/prjpcb_variants_and_class_generation/output/prjpcb_variants_manifest.json
```
