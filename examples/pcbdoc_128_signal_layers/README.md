# pcbdoc_128_signal_layers

Build an AD 26.8 style PcbDoc with 128 copper signal layers and place one
vertical track on every signal layer.

The script creates a `.stackupx` file, imports it through
`AltiumLayerStackDocument.from_stackupx(...)`, applies it with
`PcbDocBuilder.set_layer_stack_document(...)`, and places tracks using
`PcbLayerRef.top()`, `PcbLayerRef.mid_layer(...)`, and `PcbLayerRef.bottom()`.

## What It Shows

1. Generating a 128-signal-layer `.stackupx` file programmatically
2. Importing it via `AltiumLayerStackDocument.from_stackupx(...)`
3. Applying it with `PcbDocBuilder.set_layer_stack_document(...)`
4. Authoring extended mid-layers up to `PcbLayerRef.mid_layer(126)` without
   collapsing to Bottom
5. Verifying save/reparse layer tokens, V7 saved IDs, and SVG metadata

## Run

From the repository root:

```powershell
uv run python examples\pcbdoc_128_signal_layers\pcbdoc_128_signal_layers.py
```

## Output

```text
examples/pcbdoc_128_signal_layers/output/pcbdoc_128_signal_layers.PcbDoc
examples/pcbdoc_128_signal_layers/output/ad26_128_signal.stackupx
examples/pcbdoc_128_signal_layers/output/pcbdoc_128_signal_layers.svg
examples/pcbdoc_128_signal_layers/output/pcbdoc_128_signal_layers.json
```
