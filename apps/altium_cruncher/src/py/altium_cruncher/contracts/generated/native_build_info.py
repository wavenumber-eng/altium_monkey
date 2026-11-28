"""Generated from src/tsp/altium_cruncher/outputs/native-build.tsp. Do not edit."""

from __future__ import annotations

from typing import Literal, Never, NotRequired
from typing_extensions import TypedDict

NativeBuildInfoA0 = TypedDict("NativeBuildInfoA0", {
    "schema": "Literal[\"altium_cruncher.native_build_info.a0\"]",
    "version": "str",
    "source": "NativeBuildSource",
    "compiler": "str",
    "target": "str",
    "profile": "str",
    "opt_level": "str",
    "debug_assertions": "bool",
    "overflow_checks": "bool",
    "static_crt": "bool",
    "cargo_lock_sha256": "str",
    "toolchain_file_sha256": "str",
    "rust_flags_sha256": "str",
}, closed=True)

NativeBuildSource = TypedDict("NativeBuildSource", {
    "commit": "str | None",
    "tree": "str | None",
    "state": "Literal[\"clean\"] | Literal[\"dirty\"] | Literal[\"unknown\"]",
}, closed=True)
