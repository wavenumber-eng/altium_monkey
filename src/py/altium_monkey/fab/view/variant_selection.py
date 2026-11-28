"""Resolve explicit manufacturing variant selection and fitted decisions."""

from __future__ import annotations

import configparser
from dataclasses import dataclass
import hashlib
from pathlib import Path
import re
from typing import Literal
import uuid

from altium_monkey._altium_workspace_ini import (
    AltiumIniUnreadableError,
    convert_to_int,
    fill_workspace_config,
    new_workspace_config,
    scan_workspace_ini,
)
from altium_monkey.altium_prjpcb import (
    _altium_path_for_host,
    _decode_prjpcb_text,
    _parse_variant_key_values,
    _variant_row_value,
)
from altium_monkey.altium_text_semantics import (
    altium_name_key,
    trim_altium_whitespace,
)

from altium_monkey.fab.view.source_provenance import (
    LocatedSource,
    PcbDocSourceIndex,
    SourceProvenance,
    UnresolvedSource,
    source_occurrence_ref,
)

VariantSelectionKind = Literal["no_variations", "project_variant"]
VariationKind = Literal[0, 1, 2]
_PROJECT_VARIANT_SECTION = re.compile(r"ProjectVariant[0-9]+")
# Altium's variation kinds: none, not fitted, alternate.
_VARIATION_KINDS: tuple[VariationKind, ...] = (0, 1, 2)


@dataclass(eq=False)
class PcbFabVariantSelectionError(ValueError):
    """One stable failure while resolving fitted-state authority."""

    code: str
    detail: str


@dataclass(frozen=True)
class PcbComponentVariationDecision:
    """
    One ProjectVariant component decision keyed by source identity.

    ``kind`` is Altium's variation kind: 0 fitted, 1 not fitted, 2 fitted with
    the alternate part ``alternate_part``.
    """

    source_component_unique_id: str
    kind: VariationKind
    source: LocatedSource
    alternate_part: str = ""

    @property
    def fitted(self) -> bool:
        """Return the fitted state: every kind but Not Fitted is fitted."""

        return self.kind != 1


class PcbFabVariantSelection:
    """Immutable output selection bound to one exact PcbDoc revision."""

    __slots__ = (
        "_board_logical_path",
        "_board_revision_sha256",
        "_decisions",
        "_display_name",
        "_id",
        "_kind",
        "_project_variant_unique_id",
        "_source",
    )
    _kind: VariantSelectionKind

    def __init__(
        self,
        *,
        construction_token: object,
        selection_id: str,
        source: SourceProvenance,
        kind: VariantSelectionKind,
        display_name: str,
        board_revision_sha256: str,
        board_logical_path: str,
        project_variant_unique_id: str | None,
        decisions: tuple[PcbComponentVariationDecision, ...],
    ) -> None:
        if construction_token is not _SELECTION_CONSTRUCTION_TOKEN:
            raise TypeError("PcbFabVariantSelection must be created by its resolver")
        self._id = selection_id
        self._source = source
        self._kind = kind
        self._display_name = display_name
        self._board_revision_sha256 = board_revision_sha256
        self._board_logical_path = board_logical_path
        self._project_variant_unique_id = project_variant_unique_id
        self._decisions = decisions

    @property
    def id(self) -> str:
        return self._id

    @property
    def source(self) -> SourceProvenance:
        return self._source

    @property
    def kind(self) -> VariantSelectionKind:
        return self._kind

    @property
    def display_name(self) -> str:
        return self._display_name

    @property
    def project_variant_unique_id(self) -> str | None:
        return self._project_variant_unique_id

    @property
    def decisions(self) -> tuple[PcbComponentVariationDecision, ...]:
        return self._decisions

    def assert_applies_to(self, source_index: PcbDocSourceIndex) -> None:
        """Fail unless this selection is bound to the current exact PcbDoc."""

        source_index.assert_current()
        if (
            source_index.document_revision_sha256 != self._board_revision_sha256
            or source_index.logical_path != self._board_logical_path
        ):
            raise PcbFabVariantSelectionError(
                "variant_selection_board_mismatch",
                "variant selection is bound to a different PcbDoc revision",
            )

    def decision_for(
        self,
        source_component_unique_id: str,
    ) -> PcbComponentVariationDecision | None:
        """Return the exact named-variant row for one source component."""

        if self.kind == "no_variations":
            return None
        if not source_component_unique_id:
            raise PcbFabVariantSelectionError(
                "unresolved_component_identity",
                "named variant selection requires component source_unique_id",
            )
        # Altium's project variant keys variations by UniqueId ignoring case.
        wanted = altium_name_key(source_component_unique_id)
        return next(
            (
                row
                for row in self._decisions
                if altium_name_key(row.source_component_unique_id) == wanted
            ),
            None,
        )


_SELECTION_CONSTRUCTION_TOKEN = object()


def resolve_no_variations_selection(
    source_index: PcbDocSourceIndex,
    *,
    authority_source: SourceProvenance,
) -> PcbFabVariantSelection:
    """Bind an explicit `[No Variations]` decision to one exact PcbDoc."""

    source_index.assert_current()
    if isinstance(authority_source, UnresolvedSource):
        raise PcbFabVariantSelectionError(
            "unresolved_variant_authority",
            "[No Variations] requires located or governed runtime authority",
        )
    return PcbFabVariantSelection(
        construction_token=_SELECTION_CONSTRUCTION_TOKEN,
        selection_id=source_occurrence_ref("variant_selection", authority_source),
        source=authority_source,
        kind="no_variations",
        display_name="[No Variations]",
        board_revision_sha256=source_index.document_revision_sha256,
        board_logical_path=source_index.logical_path,
        project_variant_unique_id=None,
        decisions=(),
    )


def resolve_project_variant_selection(
    source_index: PcbDocSourceIndex,
    *,
    project_path: Path | str,
    pcbdoc_path: Path | str,
    variant_name: str,
    project_logical_path: str | None = None,
) -> PcbFabVariantSelection:
    """Resolve one named project variant with exact file and UniqueId evidence."""

    source_index.assert_current()
    project_file = Path(project_path).resolve()
    board_file = Path(pcbdoc_path).resolve()
    if not project_file.is_file():
        raise FileNotFoundError(f"project file not found: {project_file}")
    if not board_file.is_file():
        raise FileNotFoundError(f"PcbDoc file not found: {board_file}")
    project_bytes = project_file.read_bytes()
    config = _parse_project_config(project_bytes, project_file)
    _require_project_board_membership(config, project_file, board_file)
    if hashlib.sha256(board_file.read_bytes()).hexdigest() != (
        source_index.document_revision_sha256
    ):
        raise PcbFabVariantSelectionError(
            "variant_selection_board_mismatch",
            "project PcbDoc bytes do not match the manufacturing source revision",
        )
    sections = _matching_variant_sections(config, variant_name)
    if not sections:
        raise PcbFabVariantSelectionError(
            "unknown_project_variant",
            f"no ProjectVariant named {variant_name!r}",
        )
    # Of two variants with one name, Altium uses the first (reader probe runs
    # 20260928T185010-reader-probes-projects-b3 and ...-b4).
    section = sections[0]
    project_sha256 = hashlib.sha256(project_bytes).hexdigest()
    variant_unique_id = _variant_unique_id(config, section, project_sha256)
    logical_path = project_logical_path or project_file.name
    selection_source = LocatedSource(
        document_revision_sha256=project_sha256,
        logical_path=logical_path,
        stream_name=section,
        record_index=0,
        persistent_uid=variant_unique_id,
    )
    decisions = _component_decisions(
        config,
        section=section,
        project_sha256=project_sha256,
        project_logical_path=logical_path,
    )
    return PcbFabVariantSelection(
        construction_token=_SELECTION_CONSTRUCTION_TOKEN,
        selection_id=source_occurrence_ref("variant_selection", selection_source),
        source=selection_source,
        kind="project_variant",
        display_name=variant_name,
        board_revision_sha256=source_index.document_revision_sha256,
        board_logical_path=source_index.logical_path,
        project_variant_unique_id=variant_unique_id,
        decisions=decisions,
    )


def _parse_project_config(
    project_bytes: bytes,
    project_path: Path,
) -> configparser.ConfigParser:
    text, _encoding = _decode_prjpcb_text(project_bytes, project_path)
    config = new_workspace_config()
    try:
        scan = scan_workspace_ini(text, str(project_path))
    except AltiumIniUnreadableError as exc:
        raise PcbFabVariantSelectionError(
            "invalid_project_variant_authority",
            str(exc),
        ) from exc
    fill_workspace_config(config, scan)
    return config


def _require_project_board_membership(
    config: configparser.ConfigParser,
    project_path: Path,
    board_path: Path,
) -> None:
    candidates = [
        (project_path.parent / _altium_path_for_host(path)).resolve()
        for section in config.sections()
        if re.fullmatch(r"Document[0-9]+", section)
        for path in [config.get(section, "DocumentPath", fallback="")]
        if path.lower().endswith(".pcbdoc")
    ]
    # A board listed in more than one section is still one member
    # (Altium's project reader merges document rows by path).
    if board_path not in candidates:
        raise PcbFabVariantSelectionError(
            "variant_selection_board_mismatch",
            "PcbDoc is not an exact document member of the selected project",
        )


def _matching_variant_sections(
    config: configparser.ConfigParser,
    variant_name: str,
) -> list[str]:
    clean_name = _require_stable_text(variant_name, "variant_name")
    if clean_name == "[No Variations]":
        raise PcbFabVariantSelectionError(
            "invalid_project_variant_authority",
            "[No Variations] is an output sentinel, not a named ProjectVariant",
        )
    return [
        section
        for section in config.sections()
        if _PROJECT_VARIANT_SECTION.fullmatch(section)
        and config.get(section, "Description", fallback="") == clean_name
    ]


def _variant_unique_id(
    config: configparser.ConfigParser,
    section: str,
    project_sha256: str,
) -> str:
    """
    The variant UniqueId, or a generated one when the section has none.

    Altium's project reader gives a variant without a UniqueID
    line a new GUID (``Guid.NewGuid``, upper case), so any generated id is
    what Altium does; Monkey derives it from the project bytes and section so
    outputs repeat. A blank UniqueId stays empty, as the
    ``ProjectVariant`` constructor maps white space to empty.
    """
    stored = config.get(section, "UniqueId", fallback=None)
    if stored is not None:
        return trim_altium_whitespace(stored) and stored
    name = f"altium-monkey:project-variant:{project_sha256}:{section}"
    return str(uuid.uuid5(uuid.NAMESPACE_URL, name)).upper()


def _component_decisions(
    config: configparser.ConfigParser,
    *,
    section: str,
    project_sha256: str,
    project_logical_path: str,
) -> tuple[PcbComponentVariationDecision, ...]:
    """
    Component decisions of one variant, as Altium's variant loader reads them.

    Rows Variation1..VariationCount are read (reader probe runs
    20260928T185010-reader-probes-projects-b3 and ...-b4 ignore rows past the
    count); a count that is not an Int32 reads as 0. A missing row or a row
    with a blank UniqueId is skipped, a repeated UniqueId keeps the later row,
    and a Kind outside the variation kinds reads as 0.
    """
    count = max(
        convert_to_int(config.get(section, "VariationCount", fallback=None), 0), 0
    )
    decisions: dict[str, PcbComponentVariationDecision] = {}
    for index in range(1, count + 1):
        raw = config.get(section, f"Variation{index}", fallback=None)
        if raw is None:
            continue
        fields = _parse_variant_key_values(raw)
        unique_id = _variant_row_value(fields, "UniqueId") or ""
        if not trim_altium_whitespace(unique_id):
            continue
        kind = _variation_kind(_variant_row_value(fields, "Kind"))
        decisions[altium_name_key(unique_id)] = PcbComponentVariationDecision(
            source_component_unique_id=unique_id,
            kind=kind,
            source=LocatedSource(
                document_revision_sha256=project_sha256,
                logical_path=project_logical_path,
                stream_name=section,
                record_index=index,
                persistent_uid=unique_id,
            ),
            alternate_part=(
                (_variant_row_value(fields, "AlternatePart") or "") if kind == 2 else ""
            ),
        )
    return tuple(decisions.values())


def _variation_kind(value: str | None) -> VariationKind:
    number = convert_to_int(value, 0)
    for kind in _VARIATION_KINDS:
        if kind == number:
            return kind
    return 0


def _require_stable_text(value: str, field_name: str) -> str:
    if not value or value != value.strip() or "\x00" in value:
        raise PcbFabVariantSelectionError(
            "invalid_project_variant_authority",
            f"{field_name} must be nonempty, trimmed text",
        )
    return value


__all__ = (
    "PcbComponentVariationDecision",
    "PcbFabVariantSelection",
    "PcbFabVariantSelectionError",
    "VariantSelectionKind",
    "resolve_no_variations_selection",
    "resolve_project_variant_selection",
)
