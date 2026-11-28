# pcbdoc_barcodes_1d_and_2d

Author all four Altium PCB barcode symbologies (`CODE_39`, `CODE_128`,
`QR_CODE`, `DATA_MATRIX`) with `AltiumPcbDoc.add_text(..., font_kind=PcbTextKind.BARCODE)`,
save and reload the `.PcbDoc`, and emit both Gerber X2 outputs and a preview SVG
through `Fab`.

## What It Shows

1. Placing 1D (`CODE_39`, `CODE_128`) and 2D (`QR_CODE`, `DATA_MATRIX`)
   barcodes on `TOP_OVERLAY` and `TOP` copper
2. Comparing `PcbBarcodeRenderMode.BY_MIN_WIDTH` vs. `BY_FULL_WIDTH`,
   human-readable captions (`barcode_show_text`), quiet-zone margins
   (`barcode_margin_mils`), and inverted boxes (`barcode_inverted`)
3. Verifying binary `.PcbDoc` save/reload round-trip on `AltiumPcbText.font_type == 2`
   and its barcode metadata fields
4. Flattening every barcode into Gerber X2 and SVG geometry via `pcbdoc.fab()`

## Run

From the repository root:

```powershell
uv run python examples\pcbdoc_barcodes_1d_and_2d\pcbdoc_barcodes_1d_and_2d.py
```

## Output

The script writes:

```text
examples/pcbdoc_barcodes_1d_and_2d/output/pcbdoc_barcodes_1d_and_2d.PcbDoc
examples/pcbdoc_barcodes_1d_and_2d/output/pcbdoc_barcodes_1d_and_2d.svg
examples/pcbdoc_barcodes_1d_and_2d/output/gerbers/
examples/pcbdoc_barcodes_1d_and_2d/output/barcodes_manifest.json
```
