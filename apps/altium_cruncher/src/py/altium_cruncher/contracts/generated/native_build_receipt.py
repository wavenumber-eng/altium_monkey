"""Generated from src/tsp/altium_cruncher/outputs/native-build.tsp. Do not edit."""

from __future__ import annotations

from typing import Literal, Never, NotRequired
from typing_extensions import TypedDict

NativeBuildReceiptA0 = TypedDict("NativeBuildReceiptA0", {
    "schema": "Literal[\"altium_cruncher.native_build_receipt.a0\"]",
    "build": "ImportedNativeBuildInfoA0",
    "artifact": "NativeBuildFile",
    "packages": "list[NativeBuildPackage]",
    "licenses": NotRequired["list[NativeBuildFile]"],
    "companions": NotRequired["list[NativeBuildFile]"],
}, closed=True)

NativeBuildFile = TypedDict("NativeBuildFile", {
    "name": "str",
    "bytes": "Count",
    "sha256": "str",
}, closed=True)

NativeBuildPackage = TypedDict("NativeBuildPackage", {
    "package_id_sha256": "str",
    "features": "list[str]",
}, closed=True)

ImportedNativeBuildInfoA0 = TypedDict("ImportedNativeBuildInfoA0", {
    "schema": "Literal[\"altium_cruncher.native_build_info.a0\"]",
    "version": "str",
    "source": "ImportedNativeBuildInfoA0_NativeBuildSource",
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

ImportedNativeBuildInfoA0_NativeBuildSource = TypedDict("ImportedNativeBuildInfoA0_NativeBuildSource", {
    "commit": "str | None",
    "tree": "str | None",
    "state": "Literal[\"clean\"] | Literal[\"dirty\"] | Literal[\"unknown\"]",
}, closed=True)

Count = int
