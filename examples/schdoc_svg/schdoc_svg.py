from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

from altium_monkey import AltiumDesign, AltiumSchDoc
from altium_monkey.altium_prjpcb import AltiumPrjPcb


SAMPLE_DIR = Path(__file__).resolve().parent
EXAMPLES_DIR = SAMPLE_DIR.parent
ASSETS_DIR = EXAMPLES_DIR / "assets"
PROJECT_DIR = ASSETS_DIR / "projects" / "hydroscope"
INPUT_PRJPCB = PROJECT_DIR / "Hydroscope.PrjPcb"
OUTPUT_DIR = SAMPLE_DIR / "output"
OUTPUT_MANIFEST = OUTPUT_DIR / "svg_manifest.json"


def _project_relative(path: Path) -> str:
    return str(path.relative_to(PROJECT_DIR)).replace("\\", "/")


def _sample_relative(path: Path) -> str:
    return str(path.relative_to(SAMPLE_DIR)).replace("\\", "/")


def _render_standalone_svgs(
    schdoc_paths: list[Path],
    project_parameters: dict[str, str],
    output_dir: Path,
) -> list[dict[str, object]]:
    output_dir.mkdir(parents=True, exist_ok=True)
    written: list[dict[str, object]] = []

    for schdoc_path in schdoc_paths:
        schdoc = AltiumSchDoc(schdoc_path)
        output_path = output_dir / f"{schdoc_path.stem}.svg"
        output_path.write_text(
            schdoc.to_svg(project_parameters=project_parameters),
            encoding="utf-8",
        )
        written.append(
            {
                "source": _project_relative(schdoc_path),
                "svg": _sample_relative(output_path),
                "byte_count": output_path.stat().st_size,
            }
        )

    return written


def _render_variant_svgs(
    project_file: Path,
    variant_name: str,
    output_dir: Path,
) -> tuple[list[dict[str, object]], list[str]]:
    """Compile the PrjPcb with AltiumDesign and render physical pages for a variant."""
    design = AltiumDesign.from_prjpcb(project_file)
    assert design.project is not None
    design.project.set_current_variant(variant_name)
    design_json = design.to_json()

    output_dir.mkdir(parents=True, exist_ok=True)
    written: list[dict[str, object]] = []
    for page in design_json["physical_page_metadata"]:
        page_ref = str(page["page_occurrence_ref"])
        instance_path = str(page["physical_instance_path"])
        safe_name = instance_path.replace("\\", "__").replace("/", "__")
        output_path = output_dir / f"{safe_name}.svg"
        output_path.write_text(
            design.to_physical_svg(page_ref),
            encoding="utf-8",
        )
        written.append(
            {
                "page_occurrence_ref": page_ref,
                "physical_instance_path": instance_path,
                "svg": _sample_relative(output_path),
                "byte_count": output_path.stat().st_size,
            }
        )

    dnp_designators = sorted(
        comp["designator"]
        for comp in design_json["components"]
        if comp.get("dnp")
    )
    return written, dnp_designators


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Render all schematic sheets in Hydroscope.PrjPcb to SVG."
    )
    parser.add_argument(
        "--variant",
        default=None,
        help=(
            "Compile through AltiumDesign and render physical pages for the "
            "named assembly variant (for example --variant A or --variant B). "
            "Omit to render standalone logical sheets with project parameters."
        ),
    )
    args = parser.parse_args(argv)

    project = AltiumPrjPcb(INPUT_PRJPCB)
    schdoc_paths = project.get_reachable_schdoc_paths()
    if not schdoc_paths:
        raise RuntimeError(f"No schematic documents found in {INPUT_PRJPCB.name}")

    if OUTPUT_DIR.exists():
        shutil.rmtree(OUTPUT_DIR)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    project_parameters = dict(project.parameters)
    if args.variant:
        svgs, dnp_designators = _render_variant_svgs(
            INPUT_PRJPCB, args.variant, OUTPUT_DIR
        )
        manifest: dict[str, object] = {
            "project": str(INPUT_PRJPCB.relative_to(EXAMPLES_DIR)).replace("\\", "/"),
            "schematic_documents": [_project_relative(path) for path in schdoc_paths],
            "project_parameters": project_parameters,
            "variant_handling": args.variant,
            "dnp_designators": dnp_designators,
            "hierarchical_channel_handling": "compiled_physical_pages",
            "svg_count": len(svgs),
            "svgs": svgs,
        }
    else:
        svgs = _render_standalone_svgs(schdoc_paths, project_parameters, OUTPUT_DIR)
        manifest = {
            "project": str(INPUT_PRJPCB.relative_to(EXAMPLES_DIR)).replace("\\", "/"),
            "schematic_documents": [_project_relative(path) for path in schdoc_paths],
            "project_parameters": project_parameters,
            "variant_handling": "not_applied",
            "hierarchical_channel_handling": "not_applied",
            "svg_count": len(svgs),
            "svgs": svgs,
        }

    OUTPUT_MANIFEST.write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    print(f"Loaded project: {INPUT_PRJPCB.relative_to(EXAMPLES_DIR)}")
    print(f"Schematic documents: {len(schdoc_paths)}")
    print(f"Variant handling: {manifest['variant_handling']}")
    print(f"SVG files written: {manifest['svg_count']}")
    print(f"Wrote manifest: {OUTPUT_MANIFEST.relative_to(SAMPLE_DIR)}")


if __name__ == "__main__":
    main()
