"""Portable identities from an admitted schematic source sequence."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from hashlib import sha256
from typing import cast

import msgspec
import rfc8785

from altium_monkey.altium_sch_json_object_types import (
    sch_json_object_type_from_record_type,
)

from . import generated as dto
from ._model import _source_key
from ._semantics import _string_utf16_units, _value_utf16_units


@dataclass(slots=True)
class _SourceLinkBudget:
    check_units: Callable[[int], None]
    units: int = 0

    def check(
        self,
        locator: dto.SourceLocator,
        kind: dto.RecordKind,
        unique_id: str | None,
    ) -> None:
        units = self.units + _link_output_units(locator, kind, unique_id)
        self.check_units(units)
        self.units = units


def source_links(
    source_objects: Sequence[object],
    parent_by_source_id: Mapping[int, object | None] | None,
    painted: set[int],
    *,
    portable_source_identity: bool,
) -> dict[int, dto.SourceLink | None]:
    """Resolve only painted sources while retaining complete owner ordinals."""
    return _resolve_source_links(
        source_objects,
        parent_by_source_id,
        painted,
        portable_source_identity=portable_source_identity,
        budget=None,
    )


def direct_source_links(
    source_objects: Sequence[object],
    parent_by_source_id: Mapping[int, object | None] | None,
    painted: set[int],
    *,
    portable_source_identity: bool,
    check_source_link_units: Callable[[int], None],
) -> dict[int, dto.SourceLink | None]:
    """Admit retained direct source links before locator encoding or hashing."""
    return _resolve_source_links(
        source_objects,
        parent_by_source_id,
        painted,
        portable_source_identity=portable_source_identity,
        budget=_SourceLinkBudget(check_source_link_units),
    )


def _resolve_source_links(
    source_objects: Sequence[object],
    parent_by_source_id: Mapping[int, object | None] | None,
    painted: set[int],
    *,
    portable_source_identity: bool,
    budget: _SourceLinkBudget | None,
) -> dict[int, dto.SourceLink | None]:
    if not portable_source_identity:
        return dict.fromkeys(painted)
    if not painted:
        return {}
    known = {id(source) for source in source_objects}
    sources = {id(source): source for source in source_objects if id(source) in painted}
    parents = _source_parents(sources, parent_by_source_id, known)
    ordinals = _source_ordinals(source_objects, parent_by_source_id, known, parents)
    identity_counts = _source_identity_counts(
        source_objects, sources, parent_by_source_id, known, parents
    )
    result: dict[int, dto.SourceLink | None] = {}
    active: set[int] = set()
    for source_id in painted:
        _source_link_for_id(
            source_id,
            sources,
            parents,
            ordinals,
            identity_counts,
            painted,
            known,
            result,
            active,
            budget,
        )
    return result


def _source_link_for_id(
    source_id: int,
    sources: Mapping[int, object],
    parents: Mapping[int, object | None],
    ordinals: Mapping[int, int],
    identity_counts: Mapping[tuple[int, str, str], int],
    painted: set[int],
    known: set[int],
    result: dict[int, dto.SourceLink | None],
    active: set[int],
    budget: _SourceLinkBudget | None = None,
) -> dto.SourceLink | None:
    if source_id in result:
        return result[source_id]
    if source_id in active or source_id not in sources:
        return None
    active.add(source_id)
    source = sources[source_id]
    kind = _source_record_kind(source)
    owner_id = _portable_owner_id(source_id, parents, known)
    owner_link = _owner_source_link(
        owner_id,
        sources,
        parents,
        ordinals,
        identity_counts,
        painted,
        known,
        result,
        active,
        budget,
    )
    locator, unique_id = _source_locator(
        source,
        kind,
        owner_id,
        owner_link,
        ordinals,
        identity_counts,
    )
    active.remove(source_id)
    if locator is None or kind is None:
        result[source_id] = None
        return None
    if budget is not None:
        budget.check(locator, kind, unique_id)
    locator_dict = cast(dict[str, object], msgspec.to_builtins(locator))
    link = dto.SourceLink(
        source_key=_source_key(locator_dict),
        locator=locator,
        record_kind=kind,
        unique_id=unique_id,
        part_id=None,
        display_mode=None,
        role=_source_role(str(kind)),
        extensions={},
    )
    result[source_id] = link
    return link


def _is_illegal_xml_or_surrogate(code: int) -> bool:
    return (
        0xD800 <= code <= 0xDFFF
        or code in (0xFFFE, 0xFFFF)
        or (code < 0x20 and code not in (0x09, 0x0A, 0x0D))
    )


def _sanitize_surrogates(value: str) -> str:
    if not any(_is_illegal_xml_or_surrogate(ord(ch)) for ch in value):
        return value
    return "".join(
        "\ufffd" if _is_illegal_xml_or_surrogate(ord(ch)) else ch for ch in value
    )


def _link_output_units(
    locator: dto.SourceLocator,
    kind: dto.RecordKind,
    unique_id: str | None,
) -> int:
    try:
        if isinstance(locator, dto.SourceOrdinalLocator):
            # Preserve RFC8785's safe-integer error before output admission.
            rfc8785.dumps(locator.source_ordinal)
        locator_units = _value_utf16_units(locator)
        link_units = _string_utf16_units(kind) + _string_utf16_units(
            _source_role(str(kind))
        )
        if unique_id is not None:
            link_units += _string_utf16_units(_sanitize_surrogates(unique_id))
    except (UnicodeEncodeError, rfc8785.CanonicalizationError) as error:
        invalid_error = error
    else:
        return (
            len("source:sha256:")
            + sha256().digest_size * 2
            + locator_units
            + link_units
        )
    # Leave the preliminary handler before replaying the original failure, so
    # its exception context/cause cannot inherit a different counting error.
    _source_key(cast(dict[str, object], msgspec.to_builtins(locator)))
    raise invalid_error


def _source_locator(
    source: object,
    record_kind: dto.RecordKind | None,
    owner_id: int | None,
    owner_link: dto.SourceLink | None,
    ordinals: Mapping[int, int],
    identity_counts: Mapping[tuple[int, str, str], int],
) -> tuple[dto.SourceLocator | None, str | None]:
    if record_kind is None or (owner_id is not None and owner_link is None):
        return None, None
    owner_key = None if owner_link is None else owner_link.source_key
    raw_unique_id = str(getattr(source, "unique_id", "") or "")
    unique_id = _sanitize_surrogates(raw_unique_id)
    identity = (owner_id or 0, str(record_kind), unique_id)
    if (
        _has_persisted_unique_id(source, raw_unique_id)
        and identity_counts[identity] == 1
    ):
        return dto.PersistedUidLocator(
            owner_source_key=owner_key,
            record_kind=record_kind,
            unique_id=unique_id,
        ), unique_id
    if not _is_uidless_parsed_source(source):
        return None, None
    return dto.SourceOrdinalLocator(
        owner_source_key=owner_key,
        record_kind=record_kind,
        source_ordinal=ordinals[id(source)],
    ), None


def _source_parents(
    sources: Mapping[int, object],
    parent_by_source_id: Mapping[int, object | None] | None,
    known: set[int],
) -> dict[int, object | None]:
    return {
        source_id: _known_parent(source, parent_by_source_id, known)
        for source_id, source in sources.items()
    }


def _known_parent(
    source: object,
    parent_by_source_id: Mapping[int, object | None] | None,
    known: set[int],
) -> object | None:
    parent = (
        parent_by_source_id.get(id(source))
        if parent_by_source_id is not None
        else getattr(source, "parent", None)
    )
    return parent if parent is not None and id(parent) in known else None


def _source_ordinals(
    source_objects: Sequence[object],
    parent_by_source_id: Mapping[int, object | None] | None,
    known: set[int],
    parents: Mapping[int, object | None],
) -> dict[int, int]:
    next_by_owner = dict.fromkeys(
        (0 if parent is None else id(parent) for parent in parents.values()), 0
    )
    result: dict[int, int] = {}
    for source in source_objects:
        parent = _known_parent(source, parent_by_source_id, known)
        owner_id = 0 if parent is None else id(parent)
        if owner_id not in next_by_owner:
            continue
        if id(source) in parents:
            # Complete input appearances consume ordinals, including invisible
            # siblings and repeated objects; a target keeps its last appearance.
            result[id(source)] = next_by_owner[owner_id]
        next_by_owner[owner_id] += 1
    return result


def _source_identity_counts(
    source_objects: Sequence[object],
    sources: Mapping[int, object],
    parent_by_source_id: Mapping[int, object | None] | None,
    known: set[int],
    parents: Mapping[int, object | None],
) -> dict[tuple[int, str, str], int]:
    result = {
        identity: 0
        for source_id, source in sources.items()
        if (identity := _source_identity(source, parents[source_id])) is not None
    }
    for source in source_objects:
        parent = _known_parent(source, parent_by_source_id, known)
        identity = _source_identity(source, parent)
        # UID collisions remain a complete-input observation, even when the
        # other record has no paint output or persisted-UID proof of its own.
        if identity is not None and identity in result:
            result[identity] += 1
    return result


def _source_identity(
    source: object, parent: object | None
) -> tuple[int, str, str] | None:
    record_kind = _source_record_kind(source)
    unique_id = _sanitize_surrogates(str(getattr(source, "unique_id", "") or ""))
    if record_kind is None or not unique_id:
        return None
    return (0 if parent is None else id(parent), str(record_kind), unique_id)


def _source_record_kind(source: object) -> dto.RecordKind | None:
    object_type = sch_json_object_type_from_record_type(
        getattr(source, "record_type", "")
    )
    if object_type is None:
        return None
    return cast(dto.RecordKind, object_type.name.lower())


def _portable_owner_id(
    source_id: int,
    parents: Mapping[int, object | None],
    known: set[int],
) -> int | None:
    parent = parents.get(source_id)
    # A known unpainted owner remains an owner: it cannot become a root merely
    # because the request-local source lookup retains painted targets only.
    if parent is None or id(parent) not in known:
        return None
    return id(parent)


def _owner_source_link(
    owner_id: int | None,
    sources: Mapping[int, object],
    parents: Mapping[int, object | None],
    ordinals: Mapping[int, int],
    identity_counts: Mapping[tuple[int, str, str], int],
    painted: set[int],
    known: set[int],
    result: dict[int, dto.SourceLink | None],
    active: set[int],
    budget: _SourceLinkBudget | None = None,
) -> dto.SourceLink | None:
    if owner_id is None:
        return None
    if owner_id not in painted:
        return None
    return _source_link_for_id(
        owner_id,
        sources,
        parents,
        ordinals,
        identity_counts,
        painted,
        known,
        result,
        active,
        budget,
    )


def _has_persisted_unique_id(source: object, unique_id: str) -> bool:
    if not unique_id:
        return False
    raw = getattr(source, "_raw_record", None)
    if not isinstance(raw, dict):
        return False
    plain = next(
        (value for key, value in raw.items() if str(key).casefold() == "uniqueid"),
        None,
    )
    if plain is not None:
        return str(plain) == unique_id
    has_utf8 = any(str(key).casefold() == "%utf8%uniqueid" for key in raw)
    return has_utf8 and _source_unique_id_snapshot(source) == unique_id


def _source_unique_id_snapshot(source: object) -> str:
    value = getattr(source, "_source_unique_id", None)
    if isinstance(value, tuple) and value:
        value = value[0]
    if isinstance(value, str):
        return value
    family = getattr(source, "_source_family_unique_id", None)
    return family if isinstance(family, str) else ""


def _is_uidless_parsed_source(source: object) -> bool:
    raw = getattr(source, "_raw_record", None)
    if not isinstance(raw, dict) or getattr(source, "unique_id", None):
        return False
    return not any(str(key).casefold() in {"uniqueid", "%utf8%uniqueid"} for key in raw)


def _source_role(kind: str) -> dto.SourceRole:
    if kind == "pin":
        return "pin"
    if kind in {"parameter", "designator"}:
        return "parameter"
    return "object"
