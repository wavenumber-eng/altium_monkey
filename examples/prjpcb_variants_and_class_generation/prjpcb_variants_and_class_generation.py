from __future__ import annotations

import json
import shutil
from pathlib import Path

from altium_monkey import AltiumDesign
from altium_monkey.altium_prjpcb import (
    AltiumPrjPcb,
    AltiumPrjPcbClassGenerationOptions,
)

SAMPLE_DIR = Path(__file__).resolve().parent
EXAMPLES_DIR = SAMPLE_DIR.parent
SOURCE_PROJECT = (
    EXAMPLES_DIR / "assets" / "projects" / "rt_super_c1" / "RT_SUPER_C1.PrjPcb"
)
OUTPUT_DIR = SAMPLE_DIR / "output"
UPDATED_PROJECT = OUTPUT_DIR / "RT_SUPER_C1_updated.PrjPcb"
SVG_PATH = OUTPUT_DIR / "variant_1v8_soic8.svg"
MANIFEST_PATH = OUTPUT_DIR / "prjpcb_variants_manifest.json"


def _examples_relative(path: Path) -> str:
    return path.relative_to(EXAMPLES_DIR).as_posix()


def _sample_relative(path: Path) -> str:
    return path.relative_to(SAMPLE_DIR).as_posix()


def build_prjpcb_variants_example(output_dir: Path = OUTPUT_DIR) -> dict[str, object]:
    if output_dir.exists():
        shutil.rmtree(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    # 1. Read the project file and inspect variants, DNP/variations, and parameters.
    prj = AltiumPrjPcb(SOURCE_PROJECT)
    variant_summaries: list[dict[str, object]] = []
    for name, variant in prj.variants.items():
        variant_summaries.append(
            {
                "name": name,
                "variation_count": len(variant.get("admitted_variations", [])),
                "dnp_designators": sorted(variant.get("admitted_DNP", [])),
                "parameter_count": len(variant.get("parameters", [])),
                "parameters": list(variant.get("parameters", [])),
            }
        )

    original_opts = prj.class_generation_options

    # 2. Mutate class-generation options on a working copy, save, and reparse.
    working_path = output_dir / "RT_SUPER_C1_updated.PrjPcb"
    shutil.copy2(SOURCE_PROJECT, working_path)
    editable = AltiumPrjPcb(working_path)
    new_opts = AltiumPrjPcbClassGenerationOptions(
        comp_class_manual_enabled=True,
        comp_class_manual_room_enabled=True,
        net_class_auto_bus_enabled=True,
        net_class_auto_comp_enabled=True,
        net_class_auto_named_harness_enabled=True,
        net_class_manual_enabled=True,
        net_class_separate_for_bus_sections=False,
    )
    editable.set_class_generation_options(new_opts)
    editable.save(working_path)
    reparsed = AltiumPrjPcb(working_path)
    updated_opts = reparsed.class_generation_options

    if updated_opts != new_opts:
        raise RuntimeError(
            "Reparsed class generation options did not match saved values"
        )

    # 3. Compare variant-scoped Fab BOMs and emit a variant-applied board SVG.
    design = AltiumDesign.from_prjpcb(SOURCE_PROJECT)
    pcbdoc = design.load_pcbdoc()
    project_parameters = design.get_pcb_project_parameters()

    bom_by_variant: dict[str, dict[str, object]] = {}
    for variant_name in sorted(prj.variants):
        fab = pcbdoc.fab(variant=variant_name, parameters=project_parameters)
        bom_out = fab.to_bom()
        first_name = sorted(bom_out.keys())[0]
        csv_lines = [
            line for line in bom_out[first_name].text.splitlines() if line.strip()
        ]
        bom_by_variant[variant_name] = {
            "bom_file": first_name,
            "row_count": max(0, len(csv_lines) - 1),
        }

    # Render an SVG for the first declared variant.
    preview_variant = sorted(prj.variants)[0]
    preview_svg = pcbdoc.fab(
        variant=preview_variant, parameters=project_parameters
    ).to_svg(
        scale=8.0,
        layers=("PROFILE", "TOP", "TOPSOLDERCOVER", "TOPOVERLAY", "DRILLS"),
        layer_colours={
            "PROFILE": "#3A4A38",
            "TOP": "#EBC14A",
            "TOPSOLDERCOVER": "rgba(21, 92, 54, 0.85)",
            "TOPOVERLAY": "#F4F5F2",
            "DRILLS": "#181C20",
        },
        clip_to_outline=True,
        clip_holes=True,
        metadata=True,
    )
    svg_path = output_dir / "variant_1v8_soic8.svg"
    svg_path.write_bytes(preview_svg["board.svg"].data)

    def _opts_dict(opts: AltiumPrjPcbClassGenerationOptions) -> dict[str, bool]:
        return {
            "comp_class_manual_enabled": opts.comp_class_manual_enabled,
            "comp_class_manual_room_enabled": opts.comp_class_manual_room_enabled,
            "net_class_auto_bus_enabled": opts.net_class_auto_bus_enabled,
            "net_class_auto_comp_enabled": opts.net_class_auto_comp_enabled,
            "net_class_auto_named_harness_enabled": opts.net_class_auto_named_harness_enabled,
            "net_class_manual_enabled": opts.net_class_manual_enabled,
            "net_class_separate_for_bus_sections": opts.net_class_separate_for_bus_sections,
        }

    manifest: dict[str, object] = {
        "source_project": _examples_relative(SOURCE_PROJECT),
        "updated_project": _sample_relative(working_path),
        "document_count": len(prj.documents),
        "variants": variant_summaries,
        "class_generation_options": {
            "original": _opts_dict(original_opts),
            "updated_round_trip": _opts_dict(updated_opts),
        },
        "fab_bom_by_variant": bom_by_variant,
        "preview_variant": preview_variant,
        "preview_svg": _sample_relative(svg_path),
    }

    manifest_path = output_dir / "prjpcb_variants_manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return manifest


def main() -> None:
    manifest = build_prjpcb_variants_example()
    print(f"Source project: {manifest['source_project']}")
    print(f"Variants found: {len(manifest['variants'])}")
    for item in manifest["variants"]:
        print(
            f"  {item['name']}: {item['variation_count']} variations, "
            f"{len(item['dnp_designators'])} DNP, {item['parameter_count']} params"
        )
    print(f"Saved updated PrjPcb: {manifest['updated_project']}")
    print(f"Wrote SVG preview: {manifest['preview_svg']}")


if __name__ == "__main__":
    main()
