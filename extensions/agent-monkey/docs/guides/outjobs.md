# Programmatic OutJobs (`create_outjob` & `run_outjob`)

Altium Output Job (`.OutJob`) files define fabrication, assembly, 3D STEP, BOM,
and PDF deliverables. Agent Monkey lets agents create clean `.OutJob` files from
presets and run any `.OutJob` silently — without popping CAMtastic, PDF viewers,
Excel, or overwrite prompts.

---

## Creating an OutJob (`create_outjob`)

`create_outjob` writes a clean Windows-CRLF `.OutJob` INI file with every
auto-open, overwrite-prompt, and add-to-project flag turned off (`OpenOutputs=0`,
`OpenGerberOutput=0`, `OpenNCDrillOutput=0`, `OpenODBOutput=0`,
`OpenIPCOutput=0`, `PromptOverwrite=0`, `AddToProject=0`,
`OpenExported=False`).

### Presets

| Preset | Included Outputs |
| --- | --- |
| `"fab_pack"` *(default)* | `gerber`, `nc_drill`, `pick_place`, `bom`, `step`, `schematic_pdf` |
| `"fabrication"` | `gerber`, `nc_drill`, `odb` |
| `"assembly"` | `pick_place`, `bom`, `step` |
| `"documentation"` | `schematic_pdf`, `pcb_pdf` |

You can also pass an explicit `outputs` list using any combination of: `gerber`,
`gerber_x2`, `nc_drill`, `odb`, `ipc2581`, `pick_place`, `bom`, `step`,
`schematic_pdf`, `pcb_pdf`.

```json
{
  "file_path": "C:\\Designs\\PowerStage\\FabPack.OutJob",
  "project_path": "C:\\Designs\\PowerStage\\PowerStage.PrjPcb",
  "preset": "fab_pack",
  "output_dir": "Outputs\\RevB",
  "add_to_project": false,
  "dry_run": false
}
```

When `project_path` is open in Altium, `create_outjob` finds the project's
`.PcbDoc` automatically (unless you pass `pcb_document` explicitly) and attaches
the new `.OutJob` to the project if `add_to_project: true`.

---

## Running an OutJob Without Popups (`run_outjob`)

`run_outjob` compiles the project in memory (`compile_first: true` by default),
**stages a sanitized temporary copy** of the `.OutJob` (leaving your tracked
`.OutJob` untouched), runs every matching output into `output_dir`, and returns
the full list of generated files:

```json
{
  "project_path": "C:\\Designs\\PowerStage\\PowerStage.PrjPcb",
  "outjob_path": "C:\\Designs\\PowerStage\\FabPack.OutJob",
  "output_dir": "C:\\Designs\\PowerStage\\.agent_monkey\\outputs\\rev_b",
  "outputs": ["Gerber", "Drill", "Pick", "BOM"],
  "compile_first": true
}
```

### Non-Modal Guarantees

- **Zero viewer popups:** Before Altium loads the temporary copy, Agent Monkey
  clears all `OpenOutputs*`, `OpenOutput*`, `OpenGerberOutput*`,
  `OpenNCDrillOutput*`, `OpenODBOutput*`, `OpenIPCOutput*`, `OpenExported`,
  `PromptOverwrite*`, `AddToProject*`, and `EnableReload*` flags.
- **Tracked `.OutJob` untouched:** Even if your team's `.OutJob` has *Open
  Outputs* checked, your tracked file on disk is never modified.
- **File list in the response:** Returns per-output status (`executed[]`) and
  every newly written or updated file (`generated_files[]`: `path`,
  `relative_path`, `bytes`).
- **Dry-run preview:** Pass `dry_run: true` to see which outputs match your
  `outputs` filter without generating files.

---

## Custom BOMs & Post-Processing with `uv` + `altium_monkey`

When you need custom BOM rollups, cost/sourcing scripts, variant diffs, or
specialized manufacturing reports that are awkward inside Altium's built-in
OutJob templates, pair `run_outjob` (or live `get_netlist` / `query_objects`)
with the public **`altium_monkey`** Python package via **`uv`** — then display
the resulting HTML report right inside Altium with `open_webview` or
`open_report`.
