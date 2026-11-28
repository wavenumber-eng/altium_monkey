"""Detached naming facts and undecided proposals over Monkey's compiled view."""

from __future__ import annotations

from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path, PureWindowsPath
from collections.abc import Iterable
from typing import cast

import msgspec
from altium_monkey import AltiumCompiledView, AltiumDesign
from altium_monkey.altium_prepared_design import AltiumPreparedDesign
from altium_monkey.altium_system import AltiumSystem
from altium_monkey.sch_compiled_design.generated import models as dto
from altium_monkey.altium_schematic_contract import preflight_json_bytes

from .contracts.generated.public import decode_contract
from .contracts.generated.naming_review import ReviewObservation
from .contracts.generated.rename_proposal import RenameProposalA0

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class NamingReview:
    """Checked companion facts; importing them never opens CAD source files."""

    view: AltiumCompiledView
    selection: dto.SourceSelectionC0 | None
    explanations: tuple[dto.NetExplanationC0, ...]


def _plain(value: object) -> object:
    return msgspec.to_builtins(value)


def _read_review_json(path: Path) -> object:
    """Check bounded UTF-8 framing and duplicate keys before materializing JSON."""
    text, _ = preflight_json_bytes(path.read_bytes())
    return json.loads(text)


def _companion(document: Path, value: str) -> Path:
    path = Path(value.replace("\\", "/"))
    if path.is_absolute() or PureWindowsPath(value).drive:
        raise ValueError("JSON companion paths must be document-relative")
    return (document.parent / path).resolve()


def _relative_companion(target: Path, document: Path) -> str:
    try:
        return Path(
            os.path.relpath(target.resolve(), document.parent.resolve())
        ).as_posix()
    except ValueError as error:
        raise ValueError("JSON companions must be on the same volume") from error


def _write_json(path: Path, payload: object) -> None:
    path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=True) + "\n", encoding="utf-8"
    )


def prepare_review_view(source: Path) -> AltiumCompiledView:
    """Prepare CAD once, or import a detached view without CAD access."""
    suffix = source.suffix.casefold()
    if suffix == ".json":
        return AltiumCompiledView.from_json(source.read_bytes())
    if suffix == ".prjmbd":
        return AltiumSystem.from_file(source).compiled_view
    if suffix == ".prjpcb":
        return AltiumPreparedDesign(AltiumDesign.from_prjpcb(source)).compiled_view
    raise ValueError("JSON review requires a PrjMbd, PrjPcb or compiled-view JSON")


def _net_key(target: dto.NetOccurrence) -> tuple[tuple[str, ...], str]:
    return tuple(target.instance_path), target.net_ref


def _fields(
    explanations: Iterable[dto.NetExplanationC0],
) -> tuple[dto.FieldExplanation, ...]:
    fields: dict[bytes, dto.FieldExplanation] = {}
    for explanation in explanations:
        for field in explanation.fields:
            fields[msgspec.json.encode(field.key)] = field
    return tuple(fields.values())


def execution_selector_supported(key: dto.FieldKey) -> bool:
    """Admit existing scalar UID families; fresh native ownership is checked later."""
    locator = key.source_key.locator
    if not isinstance(locator, dto.PersistedUidLocator):
        return False
    expected_field = {
        "port": "Name",
        "sheet_entry": "Name",
        "harness_entry": "Name",
        "net_label": "Text",
        "power_port": "Text",
    }.get(locator.record_kind)
    return (
        bool(locator.unique_id)
        and expected_field is not None
        and key.field == expected_field
    )


def _observations(review: NamingReview) -> list[ReviewObservation]:
    rows: list[dict[str, object]] = []
    for explanation in review.explanations:
        rows.extend(_net_observations(explanation))
    for field in _fields(review.explanations):
        rows.extend(_field_observations(field))
    if review.selection is not None:
        for issue in review.selection.issues:
            row: dict[str, object] = {
                "code": "source_resolution_issue",
                "reason": issue.reason,
            }
            if not isinstance(issue.source, msgspec.UnsetType):
                row["source"] = _plain(issue.source)
            if not isinstance(issue.target, msgspec.UnsetType):
                row["target"] = _plain(issue.target)
            rows.append(row)
    return cast(list[ReviewObservation], rows)


def _net_observations(explanation: dto.NetExplanationC0) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    target = _plain(explanation.target)
    rows.append(
        {
            "code": "collision_unassessed",
            "target": target,
            "reason": "Read-only extraction has no native rename compilation witness.",
        }
    )
    for net in explanation.design_nets:
        rows.extend(_naming_observations(net))
    if len({field.raw_value for field in explanation.fields}) > 1:
        rows.append(
            {
                "code": "differing_authored_values",
                "target": target,
                "reason": "Connected contributors have differing raw names; this is not a collision.",
            }
        )
    if not explanation.fields:
        rows.append(
            {
                "code": "no_editable_field",
                "target": target,
                "reason": "No authored naming field was admitted; label insertion is not qualified.",
            }
        )
    return rows


def _naming_observations(net: dto.ChildNetSummary) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    if isinstance(net.naming.origin, dto.UnavailableNamingOrigin):
        rows.append(
            {
                "code": "naming_origin_unavailable",
                "target": _plain(net.target),
                "reason": net.naming.origin.reason,
            }
        )
    elif net.naming.origin.kind == "generated":
        rows.append(
            {
                "code": "generated_naming_origin",
                "target": _plain(net.target),
                "reason": "The retained compiler decision has generated naming origin.",
            }
        )
    if not net.naming_complete:
        rows.append(
            {
                "code": "incomplete_naming_coverage",
                "target": _plain(net.target),
                "reason": "Admitted naming gaps require review.",
            }
        )
    return rows


def _field_observations(field: dto.FieldExplanation) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    key = _plain(field.key)
    if any(impact.effective_value != field.raw_value for impact in field.impacts):
        rows.append(
            {
                "code": "transformed_authored_value",
                "field": key,
                "reason": "An effective compiled value differs from the authored value.",
            }
        )
    if len({_net_key(impact.target) for impact in field.impacts}) > 1:
        rows.append(
            {
                "code": "shared_source_impacts",
                "field": key,
                "reason": "One authored field affects multiple net occurrences; all require explicit intent.",
            }
        )
    if not execution_selector_supported(field.key):
        rows.append(
            {
                "code": "unsupported_execution_selector",
                "field": key,
                "reason": "Execution requires an admitted persisted UID and an existing scalar Name/Text family; unsupported/ordinal selectors remain readable.",
            }
        )
    return rows


def write_naming_review(
    source: Path,
    output: Path,
    *,
    net_id: str | None = None,
    source_selection: dto.SourceOccurrence | None = None,
) -> Path:
    """Export complete relationship facts and bounded derived naming explanations."""
    if output.exists():
        raise FileExistsError("JSON review output must be a fresh directory")
    if net_id is not None and source_selection is not None:
        raise ValueError("Select a net or source, not both")
    view = prepare_review_view(source)
    selection = None
    if source_selection is not None:
        selection = view.select_source(
            source_selection.source_key, instance_path=source_selection.instance_path
        )
        targets = selection.nets
    elif net_id is not None:
        targets = [dto.NetOccurrence(instance_path=[], net_ref=net_id)]
    else:
        root = next(
            row
            for row in view.to_dto().definitions
            if row.id == view.to_dto().root_definition_ref
        )
        targets = [
            dto.NetOccurrence(instance_path=[], net_ref=net.id) for net in root.nets
        ]
    log.info("Explaining %d system/design nets", len(targets))
    explanations: list[dto.NetExplanationC0] = []
    for position, target in enumerate(targets, start=1):
        explanations.append(view.explain_net(target))
        if position % 100 == 0:
            log.info("Explained %d/%d nets", position, len(targets))
    review = NamingReview(view, selection, tuple(explanations))
    payload: dict[str, object] = {
        "schema": "altium_cruncher.naming_review.a0",
        "compiled_view_file": "compiled-view.json",
        "explanations": [_plain(row) for row in review.explanations],
        "observations": _observations(review),
    }
    if selection is not None:
        payload["selection"] = _plain(selection)
    checked = decode_contract("naming_review", payload)
    output.mkdir(parents=True)
    (output / "compiled-view.json").write_bytes(view.to_json())
    path = output / "review.json"
    _write_json(path, checked)
    write_rename_proposal_template(path, output / "proposal.json")
    return path


def load_naming_review(path: Path) -> NamingReview:
    """Validate facts against their complete detached view, without CAD reads."""
    payload = decode_contract("naming_review", _read_review_json(path))
    view = AltiumCompiledView.from_json(
        _companion(path, payload["compiled_view_file"]).read_bytes()
    )
    explanations = tuple(
        msgspec.convert(row, type=dto.NetExplanationC0)
        for row in payload["explanations"]
    )
    if len({_net_key(row.target) for row in explanations}) != len(explanations):
        raise ValueError("Duplicate review net explanation")
    for explanation in explanations:
        if explanation != view.explain_net(explanation.target):
            raise ValueError("Review explanation disagrees with its compiled view")
    selection = None
    if "selection" in payload:
        selection = msgspec.convert(payload["selection"], type=dto.SourceSelectionC0)
        actual = view.select_source(
            selection.selected.source_key,
            instance_path=selection.selected.instance_path,
            page_ref=selection.page_ref,
        )
        if selection != actual or {_net_key(row.target) for row in explanations} != {
            _net_key(row) for row in selection.nets
        }:
            raise ValueError("Review selection disagrees with its compiled view")
    result = NamingReview(view, selection, explanations)
    if payload["observations"] != _observations(result):
        raise ValueError("Review observations disagree with admitted facts")
    return result


def write_rename_proposal_template(review_path: Path, output: Path) -> None:
    """Write undecided intent for every contributor and reverse-impact target."""
    review = load_naming_review(review_path)
    targets: dict[tuple[tuple[str, ...], str], dto.NetOccurrence] = {}
    for explanation in review.explanations:
        for net in explanation.design_nets:
            targets[_net_key(net.target)] = net.target
    fields = _fields(review.explanations)
    for field in fields:
        for impact in field.impacts:
            targets[_net_key(impact.target)] = impact.target
    payload = decode_contract(
        "rename_proposal",
        {
            "schema": "altium_cruncher.rename_proposal.a0",
            "review_file": _relative_companion(review_path, output),
            "net_decisions": [
                {"target": _plain(target), "new_name": None}
                for target in targets.values()
            ],
            "field_decisions": [
                {"key": _plain(field.key), "action": "undecided", "new_value": None}
                for field in fields
            ],
        },
    )
    _write_json(output, payload)


def load_rename_proposal(path: Path) -> tuple[NamingReview, RenameProposalA0]:
    payload = decode_contract("rename_proposal", _read_review_json(path))
    return load_naming_review(_companion(path, payload["review_file"])), payload
