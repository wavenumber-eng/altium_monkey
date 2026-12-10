"""Export a project-bound PCB assembly to GLB in pure Python via Geometer."""

from __future__ import annotations

import argparse

from altium_cruncher._board_3d_cli import add_board_options, run_board_3d


def register_parser(subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
    parser = subparsers.add_parser(
        "glb",
        help="Export a textured or geometry-mode populated PCB to GLB.",
        description="Export a populated PCB to binary glTF 2.0 (default directory ./output/glb).",
        epilog=(
            "Examples:\n"
            "  acr glb\n"
            "  acr glb --compression draco --html -o output/glb-draco\n"
            "  acr glb --surface-mode geometry --no-component-models"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    add_board_options(parser, "./output/glb")
    parser.add_argument(
        "--inner-copper",
        dest="inner_copper",
        action="store_true",
        default=None,
        help="Include internal copper layers (applies to geometry mode).",
    )
    parser.add_argument(
        "--no-inner-copper",
        dest="inner_copper",
        action="store_false",
        default=argparse.SUPPRESS,
        help="Omit internal copper (default in GLB; applies to geometry mode).",
    )
    parser.add_argument(
        "--compression",
        choices=("plain", "draco"),
        help="Mesh compression (default plain).",
    )
    parser.add_argument(
        "--surface-mode",
        choices=("texture", "geometry"),
        help="Board face representation: baked PNG textures or 3D geometry (default texture).",
    )
    density = parser.add_mutually_exclusive_group()
    density.add_argument(
        "--texture-ppm",
        type=float,
        metavar="PX_PER_MM",
        help="Baked face texture density in pixels per mm (1..500, default 40).",
    )
    density.add_argument(
        "--texture-ppi",
        type=float,
        metavar="PX_PER_INCH",
        help="Baked face texture density in pixels per inch (25..12700; 1016 ppi = 40 ppm).",
    )
    parser.add_argument(
        "--texture-max-size",
        type=int,
        metavar="PIXELS",
        help="Maximum width/height in pixels for baked face textures (16..8192, default 4096).",
    )
    parser.add_argument(
        "--metadata",
        choices=("minimal", "component"),
        help="glTF node extras richness (default component).",
    )
    parser.add_argument(
        "--html",
        dest="html",
        action="store_true",
        default=None,
        help="Write a minimal standalone HTML viewer (<board>.html) with the GLB embedded inline.",
    )
    parser.add_argument(
        "--no-html",
        dest="html",
        action="store_false",
        default=argparse.SUPPRESS,
        help="Do not write a standalone HTML viewer (default).",
    )
    parser.set_defaults(handler=run_board_3d)
    return parser
