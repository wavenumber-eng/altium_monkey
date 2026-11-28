"""Version helpers for Altium Cruncher."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date
from importlib.metadata import PackageNotFoundError, distribution
from importlib.metadata import version as distribution_version
from pathlib import PurePosixPath
from typing import cast
from urllib.parse import unquote, urlsplit

__version__ = "2026.11.26"

_DISTRIBUTION_NAME = "altium-cruncher"
_CONTROLLED_DEPENDENCIES = (
    "altium-monkey",
    "wn-geometer",
)
_VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:\.(\d+))?$")


@dataclass(frozen=True, slots=True)
class Version:
    major: int
    minor: int
    patch: int
    string: str
    build: int | None = None

    @property
    def release_date(self) -> date:
        return date(self.major, self.minor, self.patch)


def version() -> Version:
    try:
        raw_version = distribution_version(_DISTRIBUTION_NAME)
    except PackageNotFoundError:
        raw_version = __version__
    return parse_version(raw_version)


def parse_version(raw_version: str) -> Version:
    match = _VERSION_RE.match(raw_version)
    if match is None:
        raise ValueError(f"Unsupported Altium Cruncher version: {raw_version!r}")

    major = int(match.group(1))
    minor = int(match.group(2))
    patch = int(match.group(3))
    build = int(match.group(4)) if match.group(4) is not None else None
    version_string = f"{major}.{minor}.{patch}"
    if build is not None:
        version_string = f"{version_string}.{build}"
    return Version(
        major=major,
        minor=minor,
        patch=patch,
        build=build,
        string=version_string,
    )


def cli_version_text() -> str:
    package_version = version().string
    source = _development_source(_DISTRIBUTION_NAME)
    if source is None:
        return f"altium-cruncher {package_version}"
    return f"altium-cruncher {package_version} ({source})"


def dependency_version_text(distribution_name: str) -> str:
    try:
        dependency_version = distribution_version(distribution_name)
    except PackageNotFoundError:
        dependency_version = "not installed"
    source = _development_source(distribution_name)
    if source is None:
        return f"{distribution_name} {dependency_version}"
    return f"{distribution_name} {dependency_version} ({source})"


def _development_source(distribution_name: str) -> str | None:
    direct_url = _direct_url(distribution_name)
    if direct_url is None:
        return None

    url = direct_url.get("url")
    if not isinstance(url, str):
        return None
    try:
        source_name = _source_name(url)
    except ValueError:
        return None

    vcs_source = _vcs_source(direct_url.get("vcs_info"), source_name)
    if vcs_source is not None:
        return vcs_source
    if _is_editable_source(direct_url.get("dir_info")):
        return f"dev: {source_name}, editable"
    return None


def _direct_url(distribution_name: str) -> dict[str, object] | None:
    try:
        direct_url_text = distribution(distribution_name).read_text("direct_url.json")
    except (OSError, PackageNotFoundError, UnicodeError):
        return None
    if direct_url_text is None:
        return None

    try:
        direct_url: object = json.loads(direct_url_text)
    except json.JSONDecodeError:
        return None
    if not isinstance(direct_url, dict):
        return None
    return cast(dict[str, object], direct_url)


def _vcs_source(vcs_info: object, source_name: str) -> str | None:
    if not isinstance(vcs_info, dict):
        return None
    typed_vcs_info = cast(dict[str, object], vcs_info)

    commit_id = typed_vcs_info.get("commit_id")
    revision = typed_vcs_info.get("requested_revision")
    source = source_name
    if isinstance(commit_id, str) and commit_id:
        source = f"{source}@{commit_id[:9]}"
    if _is_distinct_revision(revision, commit_id):
        return f"dev: {source}, ref {revision}"
    return f"dev: {source}"


def _is_distinct_revision(revision: object, commit_id: object) -> bool:
    if not isinstance(revision, str) or not revision:
        return False
    return not isinstance(commit_id, str) or not commit_id.startswith(revision)


def _is_editable_source(dir_info: object) -> bool:
    return isinstance(dir_info, dict) and dir_info.get("editable") is True


def _source_name(url: str) -> str:
    parsed_url = urlsplit(url)
    path = PurePosixPath(unquote(parsed_url.path).rstrip("/"))
    if parsed_url.scheme == "file" and path.parent.name == "apps":
        name = path.parent.parent.name
    else:
        name = path.name
    if name.endswith(".git"):
        name = name[:-4]
    return name or "direct source"


def cli_version_report() -> str:
    lines = [cli_version_text()]
    lines.extend(
        dependency_version_text(distribution_name)
        for distribution_name in _CONTROLLED_DEPENDENCIES
    )
    return "\n".join(lines)
