"""Validate an altium-cruncher wheel alongside an altium-monkey wheel."""

from __future__ import annotations

import argparse
import hashlib
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path


PUBLIC_CRUNCHER_FORBIDDEN_PATHS = (
    "altium_cruncher/x3/",
    "altium_cruncher/altium_cruncher_cmd_easyeda_review.py",
    "altium_cruncher/altium_cruncher_cmd_easyeda_footprint_review.py",
)
REQUIRED_CRUNCHER_WHEEL_LICENSE_FILES = (
    "LICENSE",
    "NOTICE.md",
)


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wheel", type=Path, required=True)
    parser.add_argument("--monkey-wheel", type=Path, required=True)
    parser.add_argument("--python", required=True, dest="python_selector")
    parser.add_argument("--expected-version", default=None)
    parser.add_argument(
        "--sample-project",
        type=Path,
        default=None,
        help="Optional Altium .PrjPcb or .PcbDoc for end-to-end acr smoke tests.",
    )
    parser.add_argument(
        "--check-uv-tool",
        action="store_true",
        help="Also verify isolated `uv tool install` of altium-cruncher.",
    )
    return parser.parse_args(argv)


def _venv_python(venv_root: Path) -> Path:
    if os.name == "nt":
        return venv_root / "Scripts" / "python.exe"
    return venv_root / "bin" / "python"


def _venv_script(venv_root: Path, name: str) -> Path:
    if os.name == "nt":
        return venv_root / "Scripts" / f"{name}.exe"
    return venv_root / "bin" / name


def _clean_environment() -> dict[str, str]:
    environment = dict(os.environ)
    environment.pop("PYTHONPATH", None)
    environment["PYTHONNOUSERSITE"] = "1"
    environment["UV_LINK_MODE"] = "copy"
    return environment


def _run(command: list[str], *, cwd: Path, environment: dict[str, str]) -> None:
    print(f"[cruncher-wheel-validation] {cwd}> {' '.join(command)}", flush=True)
    subprocess.run(command, cwd=cwd, env=environment, text=True, check=True)


def _wheel_tags(wheel_path: Path) -> tuple[str, ...]:
    with zipfile.ZipFile(wheel_path) as archive:
        wheel_metadata = next(
            name for name in archive.namelist() if name.endswith(".dist-info/WHEEL")
        )
        lines = archive.read(wheel_metadata).decode("utf-8").splitlines()
    return tuple(
        line.removeprefix("Tag: ") for line in lines if line.startswith("Tag: ")
    )


def verify_cruncher_wheel_contents(wheel_path: Path) -> list[str]:
    """Verify required licenses are present and forbidden internal modules are absent."""

    with zipfile.ZipFile(wheel_path) as archive:
        names = [name.replace("\\", "/") for name in archive.namelist()]
    name_set = set(names)
    violations = [
        name
        for name in names
        if any(
            name == forbidden.rstrip("/") or name.startswith(forbidden)
            for forbidden in PUBLIC_CRUNCHER_FORBIDDEN_PATHS
        )
    ]
    if violations:
        raise SystemExit(
            f"cruncher wheel {wheel_path.name} contains forbidden paths: "
            f"{', '.join(violations[:5])}"
        )
    dist_info_prefix = next(
        (
            name.removesuffix("WHEEL")
            for name in name_set
            if name.endswith(".dist-info/WHEEL")
        ),
        None,
    )
    if dist_info_prefix is None:
        raise SystemExit(f"wheel is missing .dist-info/WHEEL: {wheel_path}")
    license_prefix = f"{dist_info_prefix}licenses/"
    missing = [
        rel
        for rel in REQUIRED_CRUNCHER_WHEEL_LICENSE_FILES
        if f"{license_prefix}{rel}" not in name_set
    ]
    if missing:
        raise SystemExit(
            f"cruncher wheel {wheel_path.name} is missing required license files: "
            f"{', '.join(missing)}"
        )
    return sorted(name for name in name_set if name.startswith(license_prefix))


def _expected_minor(python_selector: str) -> tuple[int, int]:
    pieces = python_selector.strip().split(".")
    if len(pieces) == 2 and all(piece.isdigit() for piece in pieces):
        return int(pieces[0]), int(pieces[1])
    raise SystemExit("--python must be an explicit major.minor selector such as 3.14")


def validate_cruncher_wheel(
    wheel_path: Path,
    monkey_wheel_path: Path,
    *,
    python_selector: str,
    expected_version: str | None,
    sample_project: Path | None = None,
    check_uv_tool: bool = False,
) -> None:
    wheel_path = wheel_path.resolve()
    monkey_wheel_path = monkey_wheel_path.resolve()
    for path, label in (
        (wheel_path, "cruncher wheel"),
        (monkey_wheel_path, "monkey wheel"),
    ):
        if not path.is_file() or path.suffix != ".whl":
            raise SystemExit(f"{label} does not exist: {path}")

    digest = hashlib.sha256(wheel_path.read_bytes()).hexdigest()
    license_members = verify_cruncher_wheel_contents(wheel_path)
    print(f"wheel: {wheel_path.name}")
    print(f"sha256: {digest}")
    print(f"tags: {', '.join(_wheel_tags(wheel_path))}")
    print(f"licenses: {len(license_members)} verified")

    expected_minor = _expected_minor(python_selector)
    environment = _clean_environment()
    with tempfile.TemporaryDirectory(prefix="altium_cruncher_wheel_") as tmp:
        validation_root = Path(tmp)
        venv_root = validation_root / "venv"
        _run(
            ["uv", "venv", "--python", python_selector, str(venv_root)],
            cwd=validation_root,
            environment=environment,
        )
        python_path = _venv_python(venv_root)
        _run(
            [
                str(python_path),
                "-c",
                (
                    "import sys\n"
                    f"assert sys.version_info[:2] == {expected_minor!r}, sys.version\n"
                    "print(sys.executable)\n"
                ),
            ],
            cwd=validation_root,
            environment=environment,
        )
        _run(
            [
                "uv",
                "pip",
                "install",
                "--python",
                str(python_path),
                "--no-cache",
                "--no-build",
                str(monkey_wheel_path),
                str(wheel_path),
            ],
            cwd=validation_root,
            environment=environment,
        )
        version_assert = (
            ""
            if expected_version is None
            else f"assert dist_version('altium-cruncher') == {expected_version!r}\n"
        )
        _run(
            [
                str(python_path),
                "-c",
                (
                    "from importlib.metadata import version as dist_version\n"
                    "import altium_cruncher\n"
                    "import altium_monkey\n"
                    f"{version_assert}"
                    "print(dist_version('altium-cruncher'), dist_version('altium-monkey'))\n"
                ),
            ],
            cwd=validation_root,
            environment=environment,
        )
        _run(
            ["uv", "pip", "check", "--python", str(python_path)],
            cwd=validation_root,
            environment=environment,
        )
        acr_exe = str(_venv_script(venv_root, "acr"))
        for cmd in (
            [acr_exe, "version"],
            [acr_exe, "--help"],
            [acr_exe, "fab", "--help"],
            [acr_exe, "vdoc", "--help"],
            [acr_exe, "pcb-svg", "--help"],
            [acr_exe, "dr", "--help"],
            [acr_exe, "mco", "--help"],
            [acr_exe, "bom", "--help"],
            [str(_venv_script(venv_root, "altium-cruncher")), "--help"],
            [str(_venv_script(venv_root, "ad")), "--help"],
        ):
            _run(cmd, cwd=validation_root, environment=environment)

        if sample_project is not None:
            resolved_sample = sample_project.resolve()
            if not resolved_sample.exists():
                raise SystemExit(f"sample project does not exist: {resolved_sample}")
            smoke_out = validation_root / "smoke_out"
            smoke_out.mkdir(parents=True, exist_ok=True)
            if resolved_sample.suffix.lower() == ".prjpcb":
                _run(
                    [acr_exe, "bom", str(resolved_sample), "--output", str(smoke_out / "bom.csv")],
                    cwd=validation_root,
                    environment=environment,
                )
                if not (smoke_out / "bom.csv").is_file():
                    raise SystemExit("acr bom smoke test did not produce bom.csv")
            if resolved_sample.suffix.lower() == ".pcbdoc":
                _run(
                    [acr_exe, "vdoc", str(resolved_sample), "--dry-run"],
                    cwd=validation_root,
                    environment=environment,
                )

        if check_uv_tool:
            tool_env = dict(environment)
            tool_dir = validation_root / "uv_tools"
            tool_bin = validation_root / "uv_bin"
            tool_env["UV_TOOL_DIR"] = str(tool_dir)
            tool_env["UV_TOOL_BIN_DIR"] = str(tool_bin)
            _run(
                [
                    "uv",
                    "tool",
                    "install",
                    "--python",
                    python_selector,
                    "--no-cache",
                    "--from",
                    str(wheel_path),
                    "--with",
                    str(monkey_wheel_path),
                    "altium-cruncher",
                ],
                cwd=validation_root,
                environment=tool_env,
            )
            installed_acr = tool_bin / ("acr.exe" if os.name == "nt" else "acr")
            if not installed_acr.is_file():
                raise SystemExit(f"uv tool install did not create {installed_acr}")
            _run([str(installed_acr), "version"], cwd=validation_root, environment=tool_env)


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    validate_cruncher_wheel(
        args.wheel,
        args.monkey_wheel,
        python_selector=args.python_selector,
        expected_version=args.expected_version,
        sample_project=args.sample_project,
        check_uv_tool=args.check_uv_tool,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
