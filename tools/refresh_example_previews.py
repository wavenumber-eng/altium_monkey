"""Refresh or verify committed SVG preview assets for example showcase pages.

Run from the repository root:

    uv run python tools/refresh_example_previews.py --check
    uv run python tools/refresh_example_previews.py
    uv run python tools/refresh_example_previews.py --only multiboard_system_netlist_and_c0
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path


PUBLIC_ROOT = Path(__file__).resolve().parents[1]
MANIFEST_PATH = PUBLIC_ROOT / "examples" / "manifest.toml"
PREVIEW_IMAGES_ROOT = PUBLIC_ROOT / "assets" / "images" / "examples"
MAX_PREVIEWS_PER_EXAMPLE = 10


def _svg_entries(manifest_path: Path) -> list[dict[str, object]]:
    raw = tomllib.loads(manifest_path.read_text(encoding="utf-8"))
    entries: list[dict[str, object]] = []
    for entry in raw.get("examples", []):
        if not isinstance(entry, dict):
            continue
        outputs = entry.get("outputs", [])
        if isinstance(outputs, list) and any(
            isinstance(item, str)
            and (item.lower().endswith(".svg") or "svg" in item.lower())
            for item in outputs
        ):
            entries.append(entry)
    return entries


def _committed_preview_svgs(public_root: Path, example_id: str) -> list[Path]:
    img_dir = public_root / "assets" / "images" / "examples" / example_id
    if img_dir.is_dir():
        return sorted(img_dir.rglob("*.svg"))
    return []


def check_previews(public_root: Path = PUBLIC_ROOT) -> list[str]:
    missing: list[str] = []
    for entry in _svg_entries(public_root / "examples" / "manifest.toml"):
        ex_id = str(entry.get("id", "")).strip()
        if not ex_id:
            continue
        if not _committed_preview_svgs(public_root, ex_id):
            missing.append(ex_id)
    return missing


def _cap_with_dark_pairs(svgs: list[Path], max_base: int) -> list[Path]:
    by_name = {p.name: p for p in svgs}
    paired_dark = {
        p.name
        for p in svgs
        if p.stem.endswith("_dark") and f"{p.stem[:-5]}.svg" in by_name
    }
    selected: list[Path] = []
    base_count = 0
    for svg in svgs:
        if svg.name in paired_dark:
            continue
        if base_count >= max_base:
            break
        selected.append(svg)
        base_count += 1
        dark = by_name.get(f"{svg.stem}_dark.svg")
        if dark is not None:
            selected.append(dark)
    return selected


def refresh_example(
    public_root: Path,
    entry: dict[str, object],
    *,
    keep_output: bool = False,
) -> list[Path]:
    ex_id = str(entry["id"]).strip()
    entrypoint = str(entry.get("entrypoint", "")).strip()
    script = public_root / "examples" / entrypoint
    if not script.is_file():
        raise FileNotFoundError(f"Missing example entrypoint: {script}")

    out_dir = public_root / "examples" / ex_id / "output"
    had_existing_output = out_dir.exists()

    proc = subprocess.run(
        [sys.executable, str(script)],
        cwd=str(public_root),
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"Example {ex_id} failed with exit code {proc.returncode}:\n{proc.stderr}"
        )

    svgs: list[Path] = []
    seen: set[Path] = set()
    outputs = entry.get("outputs", [])
    if isinstance(outputs, list):
        for raw_out in outputs:
            if isinstance(raw_out, str) and raw_out.lower().endswith(".svg"):
                cand = (public_root / "examples" / raw_out).resolve()
                if cand.is_file() and cand not in seen:
                    seen.add(cand)
                    svgs.append(cand)
    if out_dir.is_dir():
        for cand in sorted(out_dir.rglob("*.svg")):
            rc = cand.resolve()
            if rc not in seen:
                seen.add(rc)
                svgs.append(rc)
    svgs = _cap_with_dark_pairs(svgs, MAX_PREVIEWS_PER_EXAMPLE)

    target_dir = public_root / "assets" / "images" / "examples" / ex_id
    if target_dir.exists():
        shutil.rmtree(target_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    copied: list[Path] = []
    used_names: set[str] = set()
    resolved_out = out_dir.resolve()
    for svg in svgs:
        dest_name = svg.name
        if dest_name in used_names:
            try:
                rel = svg.relative_to(resolved_out)
                dest_name = "__".join(rel.parts)
            except ValueError:
                dest_name = f"{len(used_names)}_{svg.name}"
        used_names.add(dest_name)
        dest = target_dir / dest_name
        shutil.copy2(svg, dest)
        copied.append(dest)

    if out_dir.exists() and not keep_output and not had_existing_output:
        shutil.rmtree(out_dir)
    return copied


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Refresh or check committed example preview SVGs under assets/images/examples/."
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify every manifest example declaring SVG outputs has committed previews.",
    )
    parser.add_argument(
        "--only",
        action="append",
        default=[],
        help="Refresh only the named example id(s) (repeatable).",
    )
    parser.add_argument(
        "--missing-only",
        action="store_true",
        help="Refresh only examples that currently lack committed SVG previews.",
    )
    parser.add_argument(
        "--keep-output",
        action="store_true",
        help="Keep ephemeral examples/<id>/output/ directories after copying previews.",
    )
    args = parser.parse_args(argv)

    if args.check:
        missing = check_previews(PUBLIC_ROOT)
        if missing:
            print(
                "Examples declaring SVG outputs with no committed previews:",
                file=sys.stderr,
            )
            for ex_id in missing:
                print(f"  - {ex_id}", file=sys.stderr)
            return 1
        total = len(_svg_entries(MANIFEST_PATH))
        print(f"OK: all {total} SVG-producing examples have committed preview assets.")
        return 0

    only_set = set(args.only)
    entries = _svg_entries(MANIFEST_PATH)
    for entry in entries:
        ex_id = str(entry["id"]).strip()
        if only_set and ex_id not in only_set:
            continue
        if args.missing_only and _committed_preview_svgs(PUBLIC_ROOT, ex_id):
            continue
        copied = refresh_example(PUBLIC_ROOT, entry, keep_output=args.keep_output)
        print(f"Refreshed {ex_id}: {len(copied)} SVG(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
