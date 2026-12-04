"""
Altium PrjPcb (Project) File Parser

Altium project files (.PrjPcb) are INI-style configuration files that define:
- Project settings and configuration
- Document list (SchDoc, PcbDoc, SchLib, PcbLib, OutJob, etc.)
- Output groups and configurations
- ERC rules and settings

File Format:
- INI-style with [Section] headers
- Key=Value pairs within sections
- Document sections: [Document1], [Document2], etc.
- Each document has DocumentPath and DocumentUniqueId fields
"""

from __future__ import annotations

import configparser
import io
import logging
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from enum import IntEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypedDict, cast

from .altium_text_semantics import altium_name_key, trim_altium_whitespace
from .altium_api_markers import public_api
from ._altium_multiboard_ini import decode_project_file, is_section_header
from ._altium_workspace_ini import (
    convert_to_bool,
    convert_to_int,
    fill_workspace_config,
    new_workspace_config,
    project_file_lines,
    read_options_boolean,
    scan_workspace_ini,
)
from ._logical_source_identity import (
    _logical_source_basename,
    _logical_source_identity_key,
    _normalize_project_document_identity as _normalize_logical_project_identity,
)
from ._prjpcb_documents import (
    collect_compile_documents,
    compile_document_key,
    host_document_path,
    project_reference_identity,
    project_reference_key,
)

log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from .altium_outjob_runner import OutJobRunResult


DocumentOption = tuple[str, str]
_ASCII_LOWER_TRANSLATION = str.maketrans(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz"
)


class DocumentEntry(TypedDict):
    path: str
    unique_id: str
    options: list[DocumentOption]


def _decode_prjpcb_text(raw: bytes, filepath: Path) -> tuple[str, str]:
    """
    Decode PrjPcb bytes as Altium's ``IniFileReader`` does.

    A byte order mark selects UTF-8, UTF-16, or UTF-32; without one the text is
    the ANSI code page, byte for byte, never UTF-8 first. ``filepath``
    names the file in diagnostics only.
    """
    del filepath
    return decode_project_file(raw)


def _parse_variant_key_values(value: str) -> dict[str, str]:
    """
    Parse Altium's pipe-separated project variant field format.
    """
    result: dict[str, str] = {}
    field_names: dict[str, str] = {}
    for pair in str(value or "").split("|"):
        if "=" not in pair:
            continue
        key, parsed_value = pair.split("=", 1)
        lookup_key = altium_name_key(key)
        selected_key = field_names.setdefault(lookup_key, key)
        result[selected_key] = parsed_value
    return result


def _build_parameter_override_map(
    param_variations: list[dict[str, str]],
) -> dict[str, dict[str, str]]:
    """
    Group parsed ParamVariation rows as designator -> parameter name -> value.
    """
    overrides: dict[str, dict[str, str]] = {}
    designator_names: dict[str, str] = {}
    parameter_names: dict[str, dict[str, str]] = {}
    for row in param_variations:
        designator = str(
            _variant_row_value(row, "ParamDesignator")
            or _variant_row_value(row, "Designator")
            or ""
        ).strip()
        parameter_name = str(_variant_row_value(row, "ParameterName") or "").strip()
        if not designator or not parameter_name:
            continue
        designator_key = altium_name_key(designator)
        selected_designator = designator_names.setdefault(designator_key, designator)
        selected_parameters = overrides.setdefault(selected_designator, {})
        selected_names = parameter_names.setdefault(designator_key, {})
        parameter_key = altium_name_key(parameter_name)
        selected_parameter = selected_names.setdefault(parameter_key, parameter_name)
        selected_parameters[selected_parameter] = str(
            _variant_row_value(row, "VariantValue") or ""
        )
    return overrides


def _variant_row_value(row: Mapping[str, str], name: str) -> str | None:
    lookup_key = altium_name_key(name)
    for key, value in reversed(tuple(row.items())):
        if altium_name_key(key) == lookup_key:
            return value
    return None


def _managed_variation_row(
    raw: str, *, overwrite_pcb_footprint: bool = True
) -> dict[str, object] | None:
    fields = raw.split("|")
    required = _managed_variation_required_fields(fields)
    if required is None:
        return None
    parameter_designator, unique_id, raw_kind, alternate = required
    designator = parameter_designator
    if not trim_altium_whitespace(unique_id):
        return None
    kind = _managed_variation_kind(raw_kind)
    raw_alternate_part = alternate if kind == "2" else ""
    alternate_part = raw_alternate_part
    alternate_library_link = (
        _managed_alternate_library_link(
            fields, overwrite_pcb_footprint=overwrite_pcb_footprint
        )
        if kind == "2"
        else None
    )
    if kind == "2" and not _managed_alternate_link_is_valid(fields):
        kind = "0"
    return {
        "Designator": designator,
        "UniqueId": unique_id,
        "Kind": kind,
        "AlternatePart": alternate_part,
        "_parameters": {},
        "_parameter_designator": parameter_designator,
        "_alternate_library_link": alternate_library_link,
    }


def _skipped_variation_row(
    raw: str, section: str, key: str, description: str
) -> tuple[str, str] | None:
    """The code and message of a VariationN row Altium logs as an error and skips
    (Altium's project reader (collect variations and parameters)), or None for a row
    `_managed_variation_row` keeps. Twin of Rust `admitted_variation_rows`."""
    place = f"[{section}] {key}"
    required = _managed_variation_required_fields(raw.split("|"))
    if required is None:
        return (
            "variation_row_malformed",
            f'{place}: Project file contains a broken definition of "{description}"'
            " ProjectVariant's Variation.",
        )
    designator, unique_id = required[0], required[1]
    if not trim_altium_whitespace(unique_id):
        return (
            "variation_row_without_unique_id",
            f"{place}: Variation {designator} ignored as it can't be created"
            " without a valid UniqueId.",
        )
    return None


def _skipped_variant_parameter_rows_from_lines(
    lines: list[str],
    header: int,
    section: str,
    description: str,
) -> list[tuple[str, str]]:
    """The (code, message) of each malformed `[Parameter..._...]` section
    following one variant header line, as Altium logs an error and skips it."""
    skipped: list[tuple[str, str]] = []
    for index in range(header + 1, len(lines)):
        line = lines[index]
        if _is_parameter_header(line) and "_" in line:
            if _parameter_pair_at(lines, index) is None:
                param_header = trim_altium_whitespace(line)
                skipped.append(
                    (
                        "variant_parameter_malformed",
                        f"[{section}] {param_header}: Project file contains a broken"
                        f' definition of "{description}" ProjectVariant\'s Parameter.',
                    )
                )
        elif line.startswith("["):
            break
    return skipped


def _skipped_variation_rows(
    config: configparser.ConfigParser,
    lines: list[str] | None = None,
) -> list[tuple[str, str]]:
    """The (code, message) of each VariationN row or variant `[Parameter..._...]`
    section `AltiumPrjPcb.variants` leaves out, in section and row order."""
    skipped: list[tuple[str, str]] = []
    for section in config.sections():
        if not section.startswith("ProjectVariant"):
            continue
        description = config.get(section, "Description", fallback="Unknown")
        count = _read_variant_count(config, section, "VariationCount")
        for index in range(1, count + 1):
            key = f"Variation{index}"
            if not config.has_option(section, key):
                continue
            row = _skipped_variation_row(
                config.get(section, key), section, key, description
            )
            if row is not None:
                skipped.append(row)
        if lines is not None:
            header = _section_header_line(lines, section)
            if header is not None:
                skipped.extend(
                    _skipped_variant_parameter_rows_from_lines(
                        lines, header, section, description
                    )
                )
    return skipped


def _managed_alternate_library_link(
    fields: list[str], *, overwrite_pcb_footprint: bool
) -> dict[str, object]:
    """Retain the exact link object created for an authored alternate row."""
    values: dict[str, object] = {
        "LibIdentifierKind": "NameWithType",
        "LibraryIdentifier": "",
        "SymbolReference": "",
        "DesignItemID": "",
        "UseLibraryName": False,
        "SourceLibraryName": "",
        "UseDBTableName": False,
        "DatabaseTableName": "",
        "VaultGUID": "",
        "ItemGUID": "",
        "RevisionGUID": "",
        "Footprint": "",
        "IsSameFootprint": False,
    }
    boolean_fields = {"UseLibraryName", "UseDBTableName", "IsSameFootprint"}
    for field in fields[4:]:
        parsed = _managed_field_value(field, "AltLibLink_")
        if parsed is None:
            continue
        name, separator, value = parsed.partition("=")
        if not separator or name not in values:
            continue
        if name == "LibIdentifierKind":
            values[name] = _managed_library_identifier_kind(value)
        elif name in boolean_fields:
            parsed = _parse_altium_bool(value, default=False)
            values[name] = (
                parsed or not overwrite_pcb_footprint
                if name == "IsSameFootprint"
                else parsed
            )
        else:
            values[name] = value if trim_altium_whitespace(value) else ""
    return values


def _managed_library_identifier_kind(value: str) -> str:
    kinds = {
        altium_name_key(label): name
        for label, name in (
            ("Any", "Any"),
            ("Library Name Only", "NameNoType"),
            ("Library Name And Type", "NameWithType"),
            ("Library Full Path", "FullPath"),
            ("Vault Name", "VaultName"),
        )
    }
    return kinds.get(altium_name_key(value), "NameWithType")


def _managed_alternate_link_is_valid(fields: list[str]) -> bool:
    identifiers = dict.fromkeys(
        ("LibraryIdentifier", "DesignItemID", "VaultGUID", "ItemGUID"), False
    )
    for index in range(4, len(fields)):
        field = _managed_field_value(fields[index], "AltLibLink_")
        if field is None:
            continue
        name, separator, value = field.partition("=")
        # Managed prefix matching ignores case; its field-name switch does not.
        if separator and name in identifiers:
            identifiers[name] = bool(trim_altium_whitespace(value))
    return (identifiers["LibraryIdentifier"] and identifiers["DesignItemID"]) or (
        identifiers["VaultGUID"] and identifiers["ItemGUID"]
    )


def _managed_variation_required_fields(
    fields: list[str],
) -> tuple[str, str, str, str] | None:
    if len(fields) < 4:
        return None
    parameter_designator = _managed_field_value(fields[0], "Designator=", anywhere=True)
    unique_id = _managed_field_value(fields[1], "UniqueId=")
    raw_kind = _managed_field_value(fields[2], "Kind=")
    alternate = _managed_field_value(fields[3], "AlternatePart=")
    values = (parameter_designator, unique_id, raw_kind, alternate)
    if any(value is None for value in values):
        return None
    return cast(tuple[str, str, str, str], values)


def _managed_variation_kind(raw: str) -> str:
    clean = raw.strip()
    if not re.fullmatch(r"[+-]?[0-9]+", clean):
        return "0"
    try:
        parsed = int(clean, 10)
    except ValueError:
        return "0"
    if not -(2**31) <= parsed < 2**31:
        return "0"
    return str(parsed) if parsed in {0, 1, 2} else "0"


def _managed_field_value(
    value: str,
    marker: str,
    *,
    anywhere: bool = False,
) -> str | None:
    normalized = altium_name_key(value)
    normalized_marker = altium_name_key(marker)
    index = normalized.find(normalized_marker) if anywhere else 0
    if index < 0 or not normalized[index:].startswith(normalized_marker):
        return None
    return value[index + len(marker) :]


def _managed_field_starts_with(value: str, marker: str) -> bool:
    return altium_name_key(value).startswith(altium_name_key(marker))


def _managed_variation_parameter(raw: str) -> tuple[str, str] | None:
    fields = raw.split("|")
    if len(fields) < 2:
        return None
    parameter_marker = "ParameterName="
    parameter_index = altium_name_key(fields[0]).find(altium_name_key(parameter_marker))
    if parameter_index < 0 or not _managed_field_starts_with(
        fields[1], "VariantValue="
    ):
        return None
    name = fields[0][parameter_index + len(parameter_marker) :]
    value = fields[1][len("VariantValue=") :]
    return name, value if trim_altium_whitespace(value) else ""


def _managed_variations_from_entries(
    entries: list[tuple[str, str]],
    *,
    overwrite_pcb_footprint: bool = True,
) -> list[dict[str, object]]:
    variations: list[dict[str, object]] = []
    for index, (key, raw) in enumerate(entries):
        if not _numbered_key(key, "Variation"):
            continue
        variation = _managed_variation_row(
            raw, overwrite_pcb_footprint=overwrite_pcb_footprint
        )
        if variation is None:
            continue
        _attach_managed_variation_parameters(entries, index + 1, variation)
        variations.append(variation)
    return variations


def _managed_variations_from_lines(
    lines: list[str], *, overwrite_pcb_footprint: bool = True
) -> list[dict[str, object]]:
    variations: list[dict[str, object]] = []
    current_variation: dict[str, object] | None = None
    for index, line in enumerate(lines):
        is_boundary, parsed_variation = _managed_variation_line(
            line, overwrite_pcb_footprint=overwrite_pcb_footprint
        )
        if is_boundary:
            current_variation = parsed_variation
            if parsed_variation is not None:
                variations.append(parsed_variation)
            continue
        _attach_managed_line_parameter(lines, index, current_variation)
    return variations


def _managed_variation_line(
    line: str,
    *,
    overwrite_pcb_footprint: bool = True,
) -> tuple[bool, dict[str, object] | None]:
    if not _managed_field_starts_with(line, "Variation"):
        return False, None
    key, separator, raw = line.partition("=")
    if not separator or not _numbered_key(key, "Variation"):
        return True, None
    return True, _managed_variation_row(
        raw, overwrite_pcb_footprint=overwrite_pcb_footprint
    )


def _attach_managed_line_parameter(
    lines: list[str],
    index: int,
    variation: dict[str, object] | None,
) -> None:
    if variation is None or index + 1 >= len(lines):
        return
    key, separator, raw = lines[index].partition("=")
    if not separator or not _numbered_key(key, "ParamVariation"):
        return
    designator = str(variation["_parameter_designator"])
    if not altium_name_key(lines[index + 1]).endswith(altium_name_key(designator)):
        return
    parsed = _managed_variation_parameter(raw)
    if parsed is not None:
        _set_managed_variation_parameter(variation, *parsed)


def _set_managed_variation_parameter(
    variation: dict[str, object],
    name: str,
    value: str,
) -> None:
    parameters = variation["_parameters"]
    if not isinstance(parameters, dict):
        return
    lookup_key = altium_name_key(name)
    selected_name = next(
        (
            str(candidate)
            for candidate in parameters
            if altium_name_key(str(candidate)) == lookup_key
        ),
        name,
    )
    parameters[selected_name] = value


def _attach_managed_variation_parameters(
    entries: list[tuple[str, str]],
    start: int,
    variation: dict[str, object],
) -> None:
    designator = str(variation["_parameter_designator"])
    parameters = variation["_parameters"]
    if not isinstance(parameters, dict):
        return
    parameter_names: dict[str, str] = {}
    for index in range(start, len(entries) - 1):
        key, raw = entries[index]
        if altium_name_key(key).startswith("VARIATION"):
            break
        if not _numbered_key(key, "ParamVariation"):
            continue
        next_key, next_value = entries[index + 1]
        next_line = f"{next_key}={next_value}"
        if not altium_name_key(next_line).endswith(altium_name_key(designator)):
            continue
        parsed = _managed_variation_parameter(raw)
        if parsed is not None:
            name, value = parsed
            lookup_key = altium_name_key(name)
            selected_name = parameter_names.setdefault(lookup_key, name)
            parameters[selected_name] = value


def _numbered_key(value: str, prefix: str) -> bool:
    normalized = altium_name_key(value)
    marker = altium_name_key(prefix)
    suffix = normalized[len(marker) :]
    return (
        normalized.startswith(marker)
        and bool(suffix)
        and ord(suffix[0]) <= 0xFFFF
        and suffix[0].isdecimal()
    )


def _managed_variant_source_lines(
    source_lines: list[str],
    variant_name: str,
) -> list[str] | None:
    target = altium_name_key(variant_name)
    for index, line in enumerate(source_lines):
        if not _managed_field_starts_with(line, "[ProjectVariant"):
            continue
        header = _managed_variant_header(source_lines, index)
        if header is None:
            continue
        description, description_index = header
        if altium_name_key(description) != target:
            continue
        end = _managed_variant_region_end(source_lines, description_index + 1)
        return source_lines[description_index + 1 : end]
    return None


def _managed_variant_region_end(source_lines: list[str], start: int) -> int:
    for index in range(start, len(source_lines)):
        line = source_lines[index]
        if line.startswith("[") and not _managed_variant_parameter_header(line):
            return index
    return len(source_lines)


def _managed_variant_parameter_header(line: str) -> bool:
    return _managed_field_starts_with(line, "[Parameter") and "_" in line


def _managed_variant_parameters_from_lines(lines: list[str]) -> dict[str, str]:
    parameters: dict[str, str] = {}
    for index, line in enumerate(lines):
        if not _managed_variant_parameter_header(line) or index + 2 >= len(lines):
            continue
        name = _managed_field_value(lines[index + 1], "Name=")
        value = _managed_field_value(lines[index + 2], "Value=")
        if name is None or value is None:
            continue
        lookup = altium_name_key(name)
        existing = next(
            (
                candidate
                for candidate in parameters
                if altium_name_key(candidate) == lookup
            ),
            None,
        )
        normalized = value if trim_altium_whitespace(value) else ""
        if existing is None:
            parameters[name] = normalized
        else:
            parameters[existing] = normalized
    return parameters


def _managed_variant_header(
    source_lines: list[str],
    header_index: int,
) -> tuple[str, int] | None:
    first_index = header_index + 1
    if first_index >= len(source_lines):
        return None
    description_index = first_index
    if _managed_field_starts_with(source_lines[first_index], "UniqueID="):
        description_index += 1
    if description_index >= len(source_lines):
        return None
    description = _managed_field_value(
        source_lines[description_index],
        "Description=",
    )
    if description is None:
        return None
    return description, description_index


def _managed_entries_description(entries: list[tuple[str, str]]) -> str | None:
    if not entries:
        return None
    description_index = int(
        altium_name_key(entries[0][0]) == altium_name_key("UniqueID")
    )
    if description_index >= len(entries):
        return None
    key, description = entries[description_index]
    if altium_name_key(key) != altium_name_key("Description"):
        return None
    return description


def _managed_config_value(
    config: configparser.ConfigParser,
    section_name: str,
    option_name: str,
) -> str | None:
    section_key = altium_name_key(section_name)
    option_key = altium_name_key(option_name)
    selected: str | None = None
    for section in config.sections():
        if altium_name_key(section) != section_key:
            continue
        entries = _raw_config_section_entries(config, section) or []
        for key, value in entries:
            if altium_name_key(key) == option_key:
                selected = value
        break
    return selected


def _selected_variant_section(
    config: configparser.ConfigParser,
    variant_name: str,
) -> str | None:
    target = altium_name_key(variant_name)
    for section in config.sections():
        if not _managed_field_starts_with(section, "ProjectVariant"):
            continue
        entries = _raw_config_section_entries(config, section)
        description = (
            _managed_entries_description(entries) if entries is not None else None
        )
        if description is not None and altium_name_key(description) == target:
            return section
    return None


def _raw_config_section_entries(
    config: configparser.ConfigParser,
    section: str,
) -> list[tuple[str, str]] | None:
    raw_sections = vars(config).get("_sections")
    if not isinstance(raw_sections, dict):
        return None
    raw_section = raw_sections.get(section)
    if not isinstance(raw_section, dict):
        return None
    return [
        (str(key), str(value))
        for key, value in raw_section.items()
        if key != "__name__" and value is not None
    ]


def _ascii_prefix_rest(line: str, marker: str) -> str | None:
    """The rest of `line` after `marker`, compared without ASCII case only."""
    if line[: len(marker)].translate(_ASCII_LOWER_TRANSLATION) != marker.lower():
        return None
    return line[len(marker) :]


def _is_parameter_header(line: str) -> bool:
    """Whether a line starts `[Parameter`, compared without ASCII case."""
    return _ascii_prefix_rest(line, "[Parameter") is not None


def _parameter_pair_at(lines: list[str], index: int) -> tuple[str, str] | None:
    """
    The name and value of the parameter header at `index` when Altium reads
    them: the next line starts `Name=` and the one after starts `Value=`
    (Altium's project reader, for parameters and for variations).
    """
    if index + 2 >= len(lines):
        return None
    name = _ascii_prefix_rest(lines[index + 1], "Name=")
    value = _ascii_prefix_rest(lines[index + 2], "Value=")
    if name is None or value is None:
        return None
    return name, value


def _project_parameters_from_lines(lines: list[str]) -> dict[str, str]:
    """
    Project parameters as Altium's project reader (collect parameters) reads the lines.

    Each `[Parameter` line without `_` whose next two lines are `Name=` and
    `Value=` is one parameter, so a blank, comment or repeated line between
    them reads nothing and a repeated header is read again. A `*` value reads
    as empty. Names compare without case: the first spelling stays and the
    last value wins.
    """
    params: dict[str, str] = {}
    spellings: dict[str, str] = {}
    for index, line in enumerate(lines):
        if "_" in line or not _is_parameter_header(line):
            continue
        pair = _parameter_pair_at(lines, index)
        if pair is None:
            continue
        name, value = pair
        spelling = spellings.setdefault(altium_name_key(name), name)
        params[spelling] = "" if value == "*" else value
    return params


def _variant_parameter_rows_from_lines(
    lines: list[str],
    header: int,
) -> list[dict[str, str]]:
    """
    The parameter rows of the variant whose header line is `header`, as
    Altium's project reader (collect variations and parameters) scans on from it: each
    `[Parameter` line with a `_` gives its `Name=` and `Value=` lines, one
    without them is skipped, and any other `[` line ends the variant. Values
    stay as written.
    """
    rows: list[dict[str, str]] = []
    for index in range(header + 1, len(lines)):
        line = lines[index]
        if _is_parameter_header(line) and "_" in line:
            pair = _parameter_pair_at(lines, index)
            if pair is not None:
                rows.append({"Name": pair[0], "Value": pair[1]})
        elif line.startswith("["):
            break
    return rows


def _section_header_line(lines: list[str], section: str) -> int | None:
    """The first line that is the header of `section`, as the INI scan names it."""
    for index, line in enumerate(lines):
        header = trim_altium_whitespace(line)
        if (
            is_section_header(header)
            and trim_altium_whitespace(header[1:-1]) == section
        ):
            return index
    return None


def _config_project_parameter(
    config: configparser.ConfigParser,
    section: str,
) -> tuple[str, str] | None:
    """
    `(name, value key)` of a project parameter section as `save` writes it:
    a `Parameter...` header without `_` whose first two entries are `Name=`
    and `Value=`, the lines Altium's project reader (collect parameters) reads.
    """
    if "_" in section or _ascii_prefix_rest(section, "Parameter") is None:
        return None
    entries = _raw_config_section_entries(config, section)
    if entries is None or len(entries) < 2:
        return None
    (name_key, name), (value_key, _value) = entries[0], entries[1]
    if name_key.translate(_ASCII_LOWER_TRANSLATION) != "name":
        return None
    if value_key.translate(_ASCII_LOWER_TRANSLATION) != "value":
        return None
    return name, value_key


def _read_variant_count(
    config: configparser.ConfigParser,
    section: str,
    option: str,
) -> int:
    """
    Rows to read for a variant count key.

    Altium reads rows 1..count (Altium drops rows past the count) and never
    refuses the count: text that is not an Int32 reads as 0 (``int.TryParse``),
    and a negative count reads no rows.
    """
    return max(convert_to_int(config.get(section, option, fallback=None), 0), 0)


def _unused_variant_name(variants: Mapping[str, object], name: str) -> str:
    """``name``, or ``name_1``, ``name_2``, ... when it is already taken."""
    candidate = name
    index = 0
    while candidate in variants:
        index += 1
        candidate = f"{name}_{index}"
    return candidate


def _structure_record_fields(line: str) -> dict[str, str]:
    """One `.PrjPcbStructure` record line as lower-case field names."""
    fields: dict[str, str] = {}
    for part in line.split("|"):
        key, separator, value = part.partition("=")
        if separator:
            fields[key.strip().lower()] = value.strip()
    return fields


class NetIdentifierScope(IntEnum):
    """
    Net Identifier Scope for Altium projects.

    Controls how net names propagate across sheets in multi-sheet designs.
    Stored as HierarchyMode in the [Design] section of .PrjPcb files.
    """

    AUTOMATIC = 0  # eFlatten_Smart: Smart hierarchy (default for board projects)
    FLAT = 1  # eFlatten_Flat: Only ports global
    HIERARCHICAL = 2  # eFlatten_Hierarchical_GlobalPorts: Sheet entry/port connections
    GLOBAL = 3  # eFlatten_Global: Everything global (default for free documents)
    STRICT_HIERARCHICAL = 4  # eFlatten_Hierarchical_Strict: Strict hierarchical

    @classmethod
    def _missing_(cls, value: object) -> NetIdentifierScope | None:
        """
        Keep a HierarchyMode outside the named values as its raw integer.

        Altium keeps the stored integer without a range check and keeps any
        value other than Smart, so every named-mode comparison fails for it
        (the reader tolerance notes, "Projects"). The returned member equals
        no named member.
        """
        if not isinstance(value, int) or isinstance(value, bool):
            return None
        member = int.__new__(cls, value)
        member._name_ = f"HIERARCHY_MODE_{value}"
        member._value_ = value
        return member


class ChannelRoomNamingStyle(IntEnum):
    """
    Multichannel room naming style for Altium projects.

    Mirrors Altium's channel room naming style options. Stored as
    ChannelRoomNamingStyle in the [Design] section of .PrjPcb files and
    controls how compiled physical-document room names are suffixed
    (flat rank suffix vs hierarchical name path, numeric vs alpha rank).
    """

    FLAT_NUMERIC_WITH_NAMES = 0  # eChannelRoomNamingStyle_FlatNumericWithNames
    FLAT_ALPHA_WITH_NAMES = 1  # eChannelRoomNamingStyle_FlatAlphaWithNames
    NUMERIC_NAME_PATH = 2  # eChannelRoomNamingStyle_NumericNamePath
    ALPHA_NAME_PATH = 3  # eChannelRoomNamingStyle_AlphaNamePath
    MIXED_NAME_PATH = 4  # eChannelRoomNamingStyle_MixedNamePath


def _parse_altium_bool(value: object, *, default: bool = False) -> bool:
    """
    Parse an Altium boolean value from INI text.

    Altium project files commonly use `1`/`0`, but some project-adjacent
    formats use `TRUE`/`FALSE`. Unknown values return `default`.
    """
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    normalized = str(value).strip().lower()
    if normalized in {"1", "true", "t", "yes", "y", "on"}:
        return True
    if normalized in {"0", "false", "f", "no", "n", "off", ""}:
        return False
    return default


def _format_altium_bool(value: bool) -> str:
    """
    Format a project-file boolean using Altium's common `1`/`0` convention.
    """
    return "1" if bool(value) else "0"


def _option_value(
    options: list[DocumentOption],
    key: str,
    *,
    fallback: str | None = None,
) -> str | None:
    target = key.lower()
    for option_key, value in options:
        if option_key.lower() == target:
            return value
    return fallback


def _set_document_option(
    document: DocumentEntry,
    key: str,
    value: str,
) -> None:
    options = list(document.get("options", []))
    target = key.lower()
    for index, (option_key, _) in enumerate(options):
        if option_key.lower() == target:
            options[index] = (option_key, value)
            break
    else:
        options.append((key, value))
    document["options"] = options


@public_api
@dataclass(frozen=True, slots=True)
class AltiumPrjPcbClassGenerationOptions:
    """
    Project-wide class-generation policy from `.PrjPcb` `[PrjClassGen]`.

    These options control which schematic/user-defined classes Altium offers
    or pushes during compile/ECO workflows. They do not themselves create PCB
    classes; they preserve the policy that lets Altium transfer directive data
    such as schematic `ClassName` and `DifferentialPairClassName` parameters
    into PcbDoc `Classes6/Data`.

    Attributes map directly to Altium project keys:
    - `comp_class_manual_enabled`: `CompClassManualEnabled`
    - `comp_class_manual_room_enabled`: `CompClassManualRoomEnabled`
    - `net_class_auto_bus_enabled`: `NetClassAutoBusEnabled`
    - `net_class_auto_comp_enabled`: `NetClassAutoCompEnabled`
    - `net_class_auto_named_harness_enabled`: `NetClassAutoNamedHarnessEnabled`
    - `net_class_manual_enabled`: `NetClassManualEnabled`
    - `net_class_separate_for_bus_sections`: `NetClassSeparateForBusSections`
    """

    comp_class_manual_enabled: bool = False
    comp_class_manual_room_enabled: bool = False
    net_class_auto_bus_enabled: bool = True
    net_class_auto_comp_enabled: bool = False
    net_class_auto_named_harness_enabled: bool = False
    net_class_manual_enabled: bool = False
    net_class_separate_for_bus_sections: bool = False

    @classmethod
    def from_config(
        cls,
        config: configparser.ConfigParser,
    ) -> "AltiumPrjPcbClassGenerationOptions":
        """
        Build options from a project config, using observed Altium defaults when
        `[PrjClassGen]` is absent.

        Values read as Altium's project reader (collect project class gen options) reads
        them: an integer equal to 1 is true, any other integer false, and text
        that is not an integer gives the default.
        """

        def flag(key: str, default: bool) -> bool:
            return convert_to_bool(
                config.get("PrjClassGen", key, fallback=None), default
            )

        return cls(
            comp_class_manual_enabled=flag("CompClassManualEnabled", False),
            comp_class_manual_room_enabled=flag("CompClassManualRoomEnabled", False),
            net_class_auto_bus_enabled=flag("NetClassAutoBusEnabled", True),
            net_class_auto_comp_enabled=flag("NetClassAutoCompEnabled", False),
            net_class_auto_named_harness_enabled=flag(
                "NetClassAutoNamedHarnessEnabled", False
            ),
            net_class_manual_enabled=flag("NetClassManualEnabled", False),
            net_class_separate_for_bus_sections=flag(
                "NetClassSeparateForBusSections", False
            ),
        )

    def write_to_config(self, config: configparser.ConfigParser) -> None:
        """
        Write this policy to `[PrjClassGen]`.
        """
        section = "PrjClassGen"
        if not config.has_section(section):
            config.add_section(section)
        config.set(
            section,
            "CompClassManualEnabled",
            _format_altium_bool(self.comp_class_manual_enabled),
        )
        config.set(
            section,
            "CompClassManualRoomEnabled",
            _format_altium_bool(self.comp_class_manual_room_enabled),
        )
        config.set(
            section,
            "NetClassAutoBusEnabled",
            _format_altium_bool(self.net_class_auto_bus_enabled),
        )
        config.set(
            section,
            "NetClassAutoCompEnabled",
            _format_altium_bool(self.net_class_auto_comp_enabled),
        )
        config.set(
            section,
            "NetClassAutoNamedHarnessEnabled",
            _format_altium_bool(self.net_class_auto_named_harness_enabled),
        )
        config.set(
            section,
            "NetClassManualEnabled",
            _format_altium_bool(self.net_class_manual_enabled),
        )
        config.set(
            section,
            "NetClassSeparateForBusSections",
            _format_altium_bool(self.net_class_separate_for_bus_sections),
        )


@public_api
@dataclass(frozen=True, slots=True)
class AltiumPrjPcbDocumentClassGenerationOptions:
    """
    Per-document class-generation options from a `.PrjPcb` `DocumentN` section.

    These options are carried on individual source/library documents and control
    document-scoped class generation behavior during Altium compile/ECO flows.
    They are preserved as document options on save.

    Attributes map directly to Altium document keys:
    - `component_class_auto_enabled`: `ClassGenCCAutoEnabled`
    - `component_class_auto_room_enabled`: `ClassGenCCAutoRoomEnabled`
    - `net_class_auto_scope`: `ClassGenNCAutoScope`
    - `generate_class_cluster`: `GenerateClassCluster`
    """

    component_class_auto_enabled: bool = True
    component_class_auto_room_enabled: bool = False
    net_class_auto_scope: str = "None"
    generate_class_cluster: bool = False

    @classmethod
    def from_document_options(
        cls,
        options: list[DocumentOption],
    ) -> "AltiumPrjPcbDocumentClassGenerationOptions":
        """
        Build options from one `DocumentN` option list.
        """
        return cls(
            component_class_auto_enabled=_parse_altium_bool(
                _option_value(options, "ClassGenCCAutoEnabled", fallback="1"),
                default=True,
            ),
            component_class_auto_room_enabled=_parse_altium_bool(
                _option_value(options, "ClassGenCCAutoRoomEnabled", fallback="0"),
                default=False,
            ),
            net_class_auto_scope=str(
                _option_value(options, "ClassGenNCAutoScope", fallback="None") or "None"
            ),
            generate_class_cluster=_parse_altium_bool(
                _option_value(options, "GenerateClassCluster", fallback="0"),
                default=False,
            ),
        )

    def write_to_document(self, document: DocumentEntry) -> None:
        """
        Write this policy into one project document entry.
        """
        _set_document_option(
            document,
            "ClassGenCCAutoEnabled",
            _format_altium_bool(self.component_class_auto_enabled),
        )
        _set_document_option(
            document,
            "ClassGenCCAutoRoomEnabled",
            _format_altium_bool(self.component_class_auto_room_enabled),
        )
        _set_document_option(document, "ClassGenNCAutoScope", self.net_class_auto_scope)
        _set_document_option(
            document,
            "GenerateClassCluster",
            _format_altium_bool(self.generate_class_cluster),
        )


def _normalize_altium_path(path: str, is_directory: bool = False) -> str:
    """
    Normalize a path to Altium's expected format (Windows-style).

    Altium requires:
    - Backslashes as separators (not forward slashes)
    - Directory paths should end with backslash

    Args:
        path: Path string to normalize
        is_directory: If True, ensure path ends with backslash

    Returns:
        Normalized path string with Windows-style separators
    """
    if not path:
        return path

    # Convert forward slashes to backslashes
    normalized = path.replace("/", "\\")

    # Add trailing backslash for directories
    if is_directory and normalized and not normalized.endswith("\\"):
        normalized += "\\"

    return normalized


def _normalize_project_document_identity(path: str | Path) -> str:
    """Normalize one nonempty relative project identity without losing subpaths."""
    try:
        normalized = _normalize_logical_project_identity(str(path))
    except ValueError as exc:
        raise ValueError(f"invalid project document path {str(path)!r}: {exc}") from exc
    return normalized.replace("/", "\\")


def _altium_path_name(path: str | Path) -> str:
    """
    Return the final name from an Altium project path on any host platform.

    `.PrjPcb` paths use Windows separators even when parsed on macOS/Linux, so
    `Path(...).name` is not sufficient for project-relative paths.
    """
    return _altium_path_for_host(path).name


def _altium_path_for_host(path: str | Path) -> Path:
    """Convert Altium separators before using a project path on this host."""
    return Path(str(path).replace("\\", "/"))


def _numbered_section_index(section: str, prefix: str) -> int | None:
    match = re.fullmatch(rf"{re.escape(prefix)}(\d+)", section)
    if match is None:
        return None
    return int(match.group(1))


def _next_numbered_section_name(
    config: configparser.ConfigParser,
    prefix: str,
) -> str:
    highest_index = 0
    for section in config.sections():
        index = _numbered_section_index(section, prefix)
        if index is not None:
            highest_index = max(highest_index, index)
    return f"{prefix}{highest_index + 1}"


def _parse_altium_major_version(version: int | str) -> int:
    """
    Parse an Altium major version selector.

    Accepted inputs:
    - integer major version (e.g. 25)
    - "AD25"
    - "25"
    - "25.8.1" (major extracted as 25)
    """
    if isinstance(version, int):
        if version <= 0:
            raise ValueError(f"Invalid Altium major version: {version}")
        return version

    text = str(version).strip().upper()
    if text.startswith("AD"):
        text = text[2:].strip()

    match = re.match(r"^(\d+)", text)
    if not match:
        raise ValueError(f"Could not parse Altium version selector: {version!r}")
    major = int(match.group(1))
    if major <= 0:
        raise ValueError(f"Invalid Altium major version: {major}")
    return major


@public_api
class AltiumPrjPcbOutJob:
    """
    OutJob handle bound to a specific AltiumPrjPcb instance.

    This is a lightweight consumer API for running OutJobs directly from a
    loaded project object.
    """

    def __init__(self, project: AltiumPrjPcb, path: Path) -> None:
        self._project = project
        self._path = path.resolve()

    @property
    def path(self) -> Path:
        """
        Absolute path to the `.OutJob` file.
        """
        return self._path

    @property
    def name(self) -> str:
        """
        Filename of the `.OutJob` (including extension).
        """
        return self._path.name

    def run(
        self,
        preferred_version: int | str | None = None,
        *,
        timeout_seconds: float = 300.0,
        normalize_generated_paths: bool = True,
        default_generated_output_path: str | None = None,
        bind_pcbdoc_path: Path | str | None = None,
        auto_bind_pcbdoc: bool = False,
        stage_outjob_copy: bool = True,
        script_directory: Path | str | None = None,
        keep_script_artifacts: bool = False,
        poll_interval_seconds: float = 0.5,
        kill_after_run: bool = False,
    ) -> OutJobRunResult:
        """
        Run this OutJob.

        Args:
            preferred_version: Altium major version selector (e.g. 25 or "AD25");
                None uses `ALTIUM_PREFERRED_VERSION` when set, else the newest
                installation.
            timeout_seconds: Run timeout.
            normalize_generated_paths: Normalize generated output path fields before run.
            default_generated_output_path: Fallback relative path for generated outputs.
            bind_pcbdoc_path: Optional explicit `.PcbDoc` for DocumentPath rebinding.
            auto_bind_pcbdoc: If True, auto-discover the primary project
                `.PcbDoc` and bind it into embedded OutJob `DocumentPath=`
                tokens. Leave False for normal project-bound OutJobs.
            stage_outjob_copy: Run using a temporary staged copy of the OutJob.
            script_directory: Where to write temporary run artifacts.
            keep_script_artifacts: Keep generated script artifacts after run.
            poll_interval_seconds: Marker poll interval.
            kill_after_run: Require no pre-existing X2.exe processes, then
                force-terminate every X2.exe process after collecting the run
                marker/log. Useful for unattended automation when project
                compile can leave the project dirty in memory and interactive
                close prompts must be avoided. Without this option, opened
                documents may remain in the Altium session.

        Returns:
            `OutJobRunResult` from `altium_outjob_runner`.
        """
        if self._project.filepath is None:
            raise ValueError("Project has no filepath context; load from file first")

        from .altium_outjob_runner import AltiumOutJobRunner

        runner = AltiumOutJobRunner(
            preferred_version=(
                None
                if preferred_version is None
                else _parse_altium_major_version(preferred_version)
            )
        )
        return runner.run(
            self._project.filepath,
            outjob_path=self._path,
            timeout_seconds=timeout_seconds,
            normalize_generated_paths=normalize_generated_paths,
            default_generated_output_path=default_generated_output_path,
            bind_pcbdoc_path=bind_pcbdoc_path,
            auto_bind_pcbdoc=auto_bind_pcbdoc,
            stage_outjob_copy=stage_outjob_copy,
            script_directory=script_directory,
            keep_script_artifacts=keep_script_artifacts,
            poll_interval_seconds=poll_interval_seconds,
            kill_after_run=kill_after_run,
        )

    def __repr__(self) -> str:
        return f"AltiumPrjPcbOutJob(path={self._path})"


@public_api
class AltiumPrjPcb:
    """
    Parser and writer for Altium .PrjPcb project files.

    Attributes:
        filepath: Path to the project file
        config: ConfigParser object with project data
        documents: List of document paths
    """

    def __init__(self, filepath: Path | str | None = None) -> None:
        """
        Create an AltiumPrjPcb.

                Args:
                    filepath: Path to .PrjPcb file to parse.
                              If None, creates an empty project.
        """
        self.filepath = Path(filepath) if filepath is not None else None
        self.config = new_workspace_config()
        self.documents: list[DocumentEntry] = []
        # Document sections the compile reads but the project tree does not
        # (after a gap in DocumentN numbering, or another header case).
        self._compile_only_documents: list[DocumentEntry] = []
        self._document_source_sections: dict[int, str] = {}
        self._duplicate_document_source_sections: set[str] = set()
        self._new_indexing_of_sheet_symbols_default = True
        self._loaded_encoding: str | None = None
        self._source_lines: list[str] = []
        # Set by set_current_variant; overrides the saved CurrentVariant.
        self._current_variant_set = False
        # Set by parameter and variant edits; reads then scan the edited state.
        self._parameter_sections_edited = False

        if filepath is not None:
            self._load_from_file()

    def _load_from_file(self) -> None:
        """
        Parse the project file at self.filepath.
        """
        filepath = self.filepath
        if filepath is None or not filepath.exists():
            raise FileNotFoundError(f"Project file not found: {filepath}")
        text, encoding = _decode_prjpcb_text(filepath.read_bytes(), filepath)
        self._loaded_encoding = encoding
        self._source_lines = project_file_lines(text)
        fill_workspace_config(self.config, scan_workspace_ini(text, str(filepath)))
        self._extract_documents()
        # Altium's project import from its INI file uses the existing-project default.
        self._new_indexing_of_sheet_symbols_default = False

    def _extract_documents(self) -> None:
        """
        Extract document list from config (including full DocumentN options).

        The project tree reads `[Document1]`, `[Document2]`, ... up to the first missing
        number (Altium's project import from its INI file). Managed
        device sheets can be stored in `[DeviceSheetN]` sections rather than contiguous
        `[DocumentN]` sections. They are durable schematic references and must
        participate in project-level compile loading. Every DocumentPath form is
        accepted: relative, above the project folder, rooted, drive, UNC, or empty
        (Altium's full document path resolves them all; a missing file is only
        left out of the compile).
        """
        self.documents = []
        self._document_source_sections = {}
        self._duplicate_document_source_sections = set()
        identities: dict[str, str] = {}
        doc_num = 1

        while True:
            section = f"Document{doc_num}"
            if not self.config.has_section(section):
                break

            doc_path = self.config.get(section, "DocumentPath", fallback="")
            doc_id = self.config.get(section, "DocumentUniqueId", fallback="")
            options = [(key, value) for key, value in self.config.items(section)]
            normalized = project_reference_identity(doc_path)
            identity = _logical_source_identity_key(normalized)
            first_section = identities.get(identity)
            if first_section is not None:
                self._ignore_duplicate_document(section, first_section, normalized)
                doc_num += 1
                continue
            identities[identity] = section

            self.documents.append(
                {
                    "path": doc_path,
                    "unique_id": doc_id,
                    "options": options,
                }
            )

            doc_num += 1

        def _device_sheet_index(section: str) -> int:
            match = re.search(r"\d+", section)
            return int(match.group(0)) if match else 0

        device_sheet_sections = sorted(
            (
                section
                for section in self.config.sections()
                if re.fullmatch(r"DeviceSheet\d+", section, re.IGNORECASE)
            ),
            key=_device_sheet_index,
        )
        for section in device_sheet_sections:
            doc_path = self.config.get(section, "DocumentPath", fallback="")
            if not doc_path:
                continue
            normalized = project_reference_identity(doc_path)
            identity = _logical_source_identity_key(normalized)
            first_section = identities.get(identity)
            if first_section is not None:
                self._ignore_duplicate_document(section, first_section, normalized)
                continue
            identities[identity] = section
            options = [(key, value) for key, value in self.config.items(section)]
            document: DocumentEntry = {
                "path": doc_path,
                "unique_id": self.config.get(
                    section,
                    "DocumentUniqueId",
                    fallback="",
                ),
                "options": options,
            }
            self.documents.append(document)
            self._document_source_sections[id(document)] = section
        self._compile_only_documents = self._collect_compile_only_documents()

    def _collect_compile_only_documents(self) -> list[DocumentEntry]:
        """
        Documents the compile reads that the project tree does not.

        Altium's compile takes every `[Document*]` section (Altium's project
        reader (collect documents options)), including sections after a gap in
        the numbering and headers in another case, while the project tree stops
        at the first missing number.
        """
        if self.filepath is None:
            return []
        project_dir = self.filepath.parent
        tree_keys = {
            compile_document_key(project_dir, document["path"])
            for document in self.documents
        }
        extras: list[DocumentEntry] = []
        for found in collect_compile_documents(self._source_lines, project_dir):
            if compile_document_key(project_dir, found.path) in tree_keys:
                continue
            document: DocumentEntry = {
                "path": found.path,
                "unique_id": found.unique_id,
                "options": list(found.options),
            }
            if found.device_sheet:
                self._document_source_sections[id(document)] = "DeviceSheet"
            extras.append(document)
        return extras

    def _compile_documents(self) -> list[DocumentEntry]:
        return [*self.documents, *self._compile_only_documents]

    def _ignore_duplicate_document(
        self, section: str, first_section: str, normalized_path: str
    ) -> None:
        self._duplicate_document_source_sections.add(section)
        log.warning(
            "Ignoring duplicate PrjPcb document path %r in [%s]; using project member [%s]",
            normalized_path,
            section,
            first_section,
        )

    def add_document(self, path: str | Path, unique_id: str | None = None) -> None:
        """
        Add a document to the project.

        Args:
            path: Document path (relative to project).
                  Use backslashes for Windows compatibility.
            unique_id: Optional unique ID (generated if not provided)
        """
        path_str = _normalize_project_document_identity(path)
        identity = project_reference_key(path_str)
        for document in self.documents:
            if project_reference_key(document["path"]) == identity:
                raise ValueError(f"duplicate project document path: {path_str}")

        if unique_id is None:
            # Generate a unique ID similar to Altium's format (8 uppercase chars)
            unique_id = str(uuid.uuid4()).replace("-", "").upper()[:8]

        document: DocumentEntry = {
            "path": path_str,
            "unique_id": unique_id,
            "options": [
                ("DocumentPath", path_str),
                ("DocumentUniqueId", unique_id),
            ],
        }
        self.documents.append(document)

    def remove_all_documents(self) -> None:
        """
        Remove all documents from the project.
        """
        self.documents = []

        # Remove document sections from config
        doc_num = 1
        while True:
            section = f"Document{doc_num}"
            if not self.config.has_section(section):
                break
            self.config.remove_section(section)
            doc_num += 1

        self._remove_duplicate_document_sections()
        self._remove_compile_only_documents()

    def _remove_compile_only_documents(self) -> None:
        """Drop the document sections past the project tree with their rows."""
        for section in self.config.sections():
            if section.lower().startswith("document"):
                self.config.remove_section(section)
        for document in self._compile_only_documents:
            self._document_source_sections.pop(id(document), None)
        self._compile_only_documents = []

    def set_documents_from_directory(
        self, directory: Path, pattern: str = "*.SchDoc"
    ) -> None:
        """
        Set documents by scanning a directory for files.

        Args:
            directory: Directory to scan
            pattern: Path.glob pattern for files to include

        Matching directories are ignored. Results use a deterministic ASCII-
        lowercase filename order with exact spelling as the tie-breaker. The
        replacement is atomic and retains managed DeviceSheet sections.
        """
        directory = Path(directory)
        files = sorted(
            (path for path in directory.glob(pattern) if path.is_file()),
            key=lambda path: (
                path.name.translate(_ASCII_LOWER_TRANSLATION),
                path.name,
            ),
        )
        retained_devices = [
            document
            for document in self.documents
            if self._document_source_sections.get(id(document), "")
            .lower()
            .startswith("devicesheet")
        ]
        identities = {
            project_reference_key(document["path"]) for document in retained_devices
        }
        replacements: list[DocumentEntry] = []
        for file in files:
            path = _normalize_project_document_identity(file.name)
            identity = project_reference_key(path)
            if identity in identities:
                raise ValueError(f"duplicate project document path: {path}")
            identities.add(identity)
            unique_id = uuid.uuid4().hex.upper()[:8]
            replacements.append(
                {
                    "path": path,
                    "unique_id": unique_id,
                    "options": [
                        ("DocumentPath", path),
                        ("DocumentUniqueId", unique_id),
                    ],
                }
            )

        device_sections = {
            id(document): self._document_source_sections[id(document)]
            for document in retained_devices
        }
        doc_num = 1
        while self.config.remove_section(f"Document{doc_num}"):
            doc_num += 1
        self._remove_compile_only_documents()
        self.documents = [*replacements, *retained_devices]
        self._document_source_sections = device_sections

    def save(self, filepath: Path | str) -> None:
        """
        Save project to file.

        This is the canonical public write path for PrjPcb files.

                Args:
                    filepath: Output path.
        """
        self._write_to_file(Path(filepath))

    def _write_to_file(self, filepath: Path) -> None:
        """
        Internal write implementation.
        """
        filepath = Path(filepath)
        self._materialize_new_indexing_option()

        # Remove old document sections
        doc_num = 1
        while True:
            section = f"Document{doc_num}"
            if not self.config.has_section(section):
                break
            self.config.remove_section(section)
            doc_num += 1

        self._remove_duplicate_document_sections()

        # Add document sections
        writable_documents = (
            document
            for document in self.documents
            if not self._document_source_sections.get(id(document), "")
            .lower()
            .startswith("devicesheet")
        )
        for idx, doc in enumerate(writable_documents, start=1):
            section = f"Document{idx}"
            self.config.add_section(section)

            path_value = _normalize_altium_path(
                str(doc.get("path", "")),
                is_directory=False,
            )
            unique_id = str(doc.get("unique_id", ""))

            options = doc.get("options", [])
            wrote_path = False
            wrote_unique_id = False
            if isinstance(options, list):
                for item in options:
                    if not isinstance(item, tuple) or len(item) != 2:
                        continue
                    key, value = str(item[0]), str(item[1])
                    key_lower = key.lower()
                    if key_lower == "documentpath":
                        value = path_value
                        wrote_path = True
                    elif key_lower == "documentuniqueid":
                        value = unique_id
                        wrote_unique_id = True
                    self.config.set(section, key, value)

            if not wrote_path:
                self.config.set(section, "DocumentPath", path_value)
            if not wrote_unique_id:
                self.config.set(section, "DocumentUniqueId", unique_id)

        # Write to file with UTF-8 BOM (Altium standard)
        with open(filepath, "w", encoding="utf-8-sig") as f:
            self.config.write(f, space_around_delimiters=False)

    def _materialize_new_indexing_option(self) -> None:
        # Altium's project export to its INI file persists the initialized/imported
        # boolean, so a newly created project keeps its value when first reopened.
        if not self.config.has_section("Design"):
            self.config.add_section("Design")
        if not self.config.has_option("Design", "NewIndexingOfSheetSymbols"):
            self.config.set(
                "Design",
                "NewIndexingOfSheetSymbols",
                "1" if self._new_indexing_of_sheet_symbols_default else "0",
            )

    def _remove_duplicate_document_sections(self) -> None:
        for section in self._duplicate_document_source_sections:
            self.config.remove_section(section)
        self._duplicate_document_source_sections.clear()

    @classmethod
    def create_minimal(cls, name: str = "project") -> AltiumPrjPcb:
        """
        Create a minimal project file with default settings.

        Args:
            name: Project name

        Returns:
            AltiumPrjPcb instance with default settings
        """
        project = cls()

        # Add minimal required sections
        project.config.add_section("Design")
        project.config.set("Design", "Version", "1.0")
        project.config.set("Design", "HierarchyMode", "0")
        project.config.set("Design", "ChannelRoomNamingStyle", "0")
        project.config.set("Design", "ReleasesFolder", "")
        project.config.set(
            "Design", "ChannelDesignatorFormatString", "$Component_$RoomName"
        )
        project.config.set("Design", "ChannelRoomLevelSeperator", "_")
        project.config.set("Design", "OpenOutputs", "1")

        project.config.add_section("Preferences")
        project.config.set("Preferences", "PrefsVaultGUID", "")
        project.config.set("Preferences", "PrefsRevisionGUID", "")

        return project

    def set_parameter(self, name: str, value: str) -> None:
        """
        Set one project-level parameter.

        Project parameters are written as numbered `[ParameterN]` sections in
        the `.PrjPcb`, not as schematic document parameters. Every project
        parameter section whose name matches without case gets the value, so
        the read, which takes the last one, sees it; without a match a new
        section is appended.

        Args:
            name: Project parameter name, for example `PCB_CODENAME`.
            value: Project parameter value.
        """
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("project parameter name must not be blank")

        sections = self._project_parameter_sections(clean_name)
        for section, value_key in sections:
            self.config.set(section, value_key, str(value))
        if not sections:
            section = _next_numbered_section_name(self.config, "Parameter")
            self.config.add_section(section)
            self.config.set(section, "Name", clean_name)
            self.config.set(section, "Value", str(value))
        self._parameter_sections_edited = True

    def _project_parameter_sections(self, name: str) -> list[tuple[str, str]]:
        """
        `(section, value key)` of each project parameter section named `name`,
        compared without case as Altium's project reader (collect parameters) compares
        names. Variant `[ParameterV_N]` sections are never included.
        """
        lookup = altium_name_key(name)
        found: list[tuple[str, str]] = []
        for section in self.config.sections():
            parameter = _config_project_parameter(self.config, section)
            if parameter is not None and altium_name_key(parameter[0]) == lookup:
                found.append((section, parameter[1]))
        return found

    def set_parameters(self, parameters: Mapping[str, str]) -> None:
        """
        Set multiple project-level parameters.

        Existing parameters are updated case-insensitively; new parameters are
        appended as additional numbered `[ParameterN]` sections. All names are
        validated before mutation so an invalid later row cannot leave a
        partially updated project.
        """
        for name in parameters:
            if not name.strip():
                raise ValueError("project parameter name must not be blank")
        for name, value in parameters.items():
            self.set_parameter(name, value)

    def delete_parameter(self, name: str) -> bool:
        """
        Delete one project-level parameter by name.

        Every project parameter section of that name is removed, so no later
        one is read in its place; variant `[ParameterV_N]` sections stay.

        Args:
            name: Project parameter name. Matching is case-insensitive.

        Returns:
            `True` when a parameter section was removed, otherwise `False`.
        """
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("project parameter name must not be blank")

        sections = self._project_parameter_sections(clean_name)
        for section, _value_key in sections:
            self.config.remove_section(section)
        if sections:
            self._parameter_sections_edited = True
        return bool(sections)

    def set_current_variant(self, name: str | None) -> None:
        """
        Set or clear the current project variant.

        `=VariantName` resolves from this project-level setting, not from a
        schematic document parameter.
        """
        if not self.config.has_section("Design"):
            self.config.add_section("Design")
        self._current_variant_set = True
        if name is None:
            self.config.remove_option("Design", "CurrentVariant")
            return
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("current variant name must not be blank")
        self.config.set("Design", "CurrentVariant", clean_name)

    def add_variant(
        self,
        name: str,
        *,
        unique_id: str | None = None,
        allow_fabrication: bool = True,
        current: bool = False,
    ) -> str:
        """
        Add an empty project variant and optionally make it current.

        This creates the standard `[ProjectVariantN]` section used by Altium.
        Component-level fitted/not-fitted and alternate-part variation entries
        are intentionally outside this convenience method.

        Args:
            name: Variant description/name, for example `A`.
            unique_id: Optional Altium variant GUID. A GUID is generated when
                omitted.
            allow_fabrication: Whether the variant allows fabrication output.
            current: Also write `[Design] CurrentVariant` to this variant name.

        Returns:
            The variant unique ID.
        """
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("variant name must not be blank")

        target_name = clean_name.lower()
        for section in self.config.sections():
            if _numbered_section_index(section, "ProjectVariant") is None:
                continue
            existing_name = self.config.get(section, "Description", fallback="")
            if existing_name.lower() != target_name:
                continue
            if unique_id is not None:
                self.config.set(section, "UniqueId", unique_id)
            if not self.config.has_option(section, "UniqueId"):
                self.config.set(section, "UniqueId", str(uuid.uuid4()).upper())
            self.config.set(
                section,
                "AllowFabrication",
                "1" if allow_fabrication else "0",
            )
            for option, default in (
                ("ParameterCount", "0"),
                ("VariationCount", "0"),
                ("ParamVariationCount", "0"),
            ):
                if not self.config.has_option(section, option):
                    self.config.set(section, option, default)
            if current:
                self.set_current_variant(clean_name)
            self._parameter_sections_edited = True
            return self.config.get(section, "UniqueId")

        section = _next_numbered_section_name(self.config, "ProjectVariant")
        resolved_unique_id = unique_id or str(uuid.uuid4()).upper()
        self.config.add_section(section)
        self.config.set(section, "UniqueId", resolved_unique_id)
        self.config.set(section, "Description", clean_name)
        self.config.set(
            section,
            "AllowFabrication",
            "1" if allow_fabrication else "0",
        )
        self.config.set(section, "ParameterCount", "0")
        self.config.set(section, "VariationCount", "0")
        self.config.set(section, "ParamVariationCount", "0")
        if current:
            self.set_current_variant(clean_name)
        self._parameter_sections_edited = True
        return resolved_unique_id

    @property
    def parameters(self) -> dict[str, str]:
        """
        Get all project parameters, as Altium reads them.

        A project parameter is a `[Parameter...]` header line with no `_`
        followed at once by a `Name=` line and then a `Value=` line; each
        repeated header is read again. Sections such as `[Parameter2_1]`
        belong to the project variant before them. A `*` value reads as
        empty. Names are compared without case: the first spelling stays and
        the last value wins (Altium's project reader (collect parameters)). The lines
        are those of the loaded file until a parameter or variant edit, then
        those `save` writes.

        Returns:
            Dict mapping parameter names to their values
        """
        return _project_parameters_from_lines(self._parameter_lines())

    def _parameter_lines(self) -> list[str]:
        """
        The lines the parameter and variant readers scan, as Altium's project reader
        scans the project's file lines.

        A loaded project reads its own lines, which keep the blank lines and
        repeated headers and keys that the merged `config` drops. After a
        parameter or variant edit, and for a project built in memory, the
        readers scan the lines `save` writes from `config`.
        """
        if self._source_lines and not self._parameter_sections_edited:
            return self._source_lines
        text = io.StringIO()
        self.config.write(text, space_around_delimiters=False)
        return project_file_lines(text.getvalue())

    @property
    def variants(self) -> dict[str, dict]:
        """
        Get all project variants with their configuration and DNP lists.

        Project variants are stored in sections like [ProjectVariant1], [ProjectVariant2], etc.
        Each variant has a description, unique ID, and a list of component variations
        (e.g., Not Fitted, Alternate Part).

        Returns:
            Dict mapping variant description (name) to variant data:
            {
                'unique_id': str,
                'allow_fabrication': bool,
                'variation_count': int,
                'variations': list[dict],  # Raw variation data
                'admitted_variations': list[dict],  # The rows Altium keeps
                'parameter_count': int,
                'parameters': list[dict],  # [ParameterV_N] Name/Value rows
                'param_variation_count': int,
                'param_variations': list[dict],  # Per-variation parameter changes
                'parameter_overrides': dict[str, dict[str, str]],
                'DNP': list[str],          # Designators marked as Not Fitted (Kind=1)
                'admitted_DNP': list[str], # DNP of the admitted rows
            }

        `admitted_variations` are the variation rows Altium keeps (Altium's project
        reader (collect variations and parameters)): a row with at least four fields, in
        order `Designator=`, `UniqueId=`, `Kind=` and `AlternatePart=`, whose UniqueId
        is not blank. Altium logs and skips every other row; `variations` keeps them as
        the file has them.

        Of two sections with the same Description, Altium uses the first; its
        Save As keeps the second as `<name>_1`, so a later section is listed
        under the first unused `<name>_<n>`.

        A variant's parameters are the `[Parameter...]` sections with a `_` in their
        header that follow it, up to the first other section; each gives one `{"Name":
        ..., "Value": ...}` row with the value as written. A section whose header is not
        followed at once by the `Name=` and `Value=` lines is skipped (Altium's project
        reader (collect variations and parameters)). They are read from the same lines
        as `parameters`.
        """
        variants: dict[str, dict] = {}
        lines = self._parameter_lines()
        for section in self.config.sections():
            if not section.startswith("ProjectVariant"):
                continue
            description = self.config.get(section, "Description", fallback="Unknown")
            variants[_unused_variant_name(variants, description)] = self._variant_data(
                section, lines
            )
        return variants

    def _variant_rows(self, section: str, prefix: str, count: int) -> list[dict]:
        return [
            _parse_variant_key_values(self.config.get(section, f"{prefix}{index}"))
            for index in range(1, count + 1)
            if self.config.has_option(section, f"{prefix}{index}")
        ]

    def _admitted_variation_rows(self, section: str, count: int) -> list[dict]:
        """The `VariationN` rows `_managed_variation_row` keeps, parsed as
        `_variant_rows` parses them."""
        rows = []
        for index in range(1, count + 1):
            if not self.config.has_option(section, f"Variation{index}"):
                continue
            raw = self.config.get(section, f"Variation{index}")
            if _managed_variation_row(raw) is not None:
                rows.append(_parse_variant_key_values(raw))
        return rows

    @staticmethod
    def _variant_parameter_rows(section: str, lines: list[str]) -> list[dict]:
        """The `[Parameter..._...]` rows after one variant section's first header."""
        header = _section_header_line(lines, section)
        if header is None:
            return []
        return _variant_parameter_rows_from_lines(lines, header)

    def _param_variation_rows(self, section: str, count: int) -> list[dict]:
        """ParamVariationN rows; Altium indexes them in lockstep with
        ParamDesignatorN rows."""
        rows = []
        for index in range(1, count + 1):
            if not self.config.has_option(section, f"ParamVariation{index}"):
                continue
            row = _parse_variant_key_values(
                self.config.get(section, f"ParamVariation{index}")
            )
            designator = self.config.get(
                section, f"ParamDesignator{index}", fallback=None
            )
            if designator is not None:
                row["ParamDesignator"] = designator
                row.setdefault("Designator", designator)
            rows.append(row)
        return rows

    def _variant_data(self, section: str, lines: list[str]) -> dict:
        variation_count = _read_variant_count(self.config, section, "VariationCount")
        parameter_count = _read_variant_count(self.config, section, "ParameterCount")
        param_variation_count = _read_variant_count(
            self.config, section, "ParamVariationCount"
        )
        variations = self._variant_rows(section, "Variation", variation_count)
        admitted_variations = self._admitted_variation_rows(section, variation_count)
        param_variations = self._param_variation_rows(section, param_variation_count)
        return {
            "unique_id": self.config.get(section, "UniqueId", fallback=""),
            # Altium reads it as an options Boolean.
            "allow_fabrication": read_options_boolean(
                self.config.get(section, "AllowFabrication", fallback=None), False
            ),
            "overwrite_schematic_symbol": _parse_altium_bool(
                self.config.get(section, "OverwriteSchematicSymbol", fallback="True"),
                default=True,
            ),
            "variation_count": variation_count,
            "variations": variations,
            "admitted_variations": admitted_variations,
            "parameter_count": parameter_count,
            "parameters": self._variant_parameter_rows(section, lines),
            "param_variation_count": param_variation_count,
            "param_variations": param_variations,
            "parameter_overrides": _build_parameter_override_map(param_variations),
            # Kind=1 means Not Fitted.
            "DNP": [
                _variant_row_value(row, "Designator") or ""
                for row in variations
                if _variant_row_value(row, "Kind") == "1"
            ],
            "admitted_DNP": [
                _variant_row_value(row, "Designator") or ""
                for row in admitted_variations
                if _variant_row_value(row, "Kind") == "1"
            ],
        }

    def _managed_variant_data(self, variant_name: str) -> dict[str, object] | None:
        """Return the Altium Designer compiler projection for one named project variant."""
        source_lines = _managed_variant_source_lines(self._source_lines, variant_name)
        if source_lines is not None:
            overwrite = next(
                (
                    value
                    for line in reversed(source_lines)
                    if (
                        value := _managed_field_value(line, "OverwriteSchematicSymbol=")
                    )
                    is not None
                ),
                "True",
            )
            overwrite_pcb = next(
                (
                    value
                    for line in reversed(source_lines[:2])
                    if (value := _managed_field_value(line, "OverwritePCBFootprint="))
                    is not None
                ),
                "True",
            )
            overwrite_pcb_footprint = _parse_altium_bool(overwrite_pcb, default=True)
            return {
                "variations": _managed_variations_from_lines(
                    source_lines,
                    overwrite_pcb_footprint=overwrite_pcb_footprint,
                ),
                "overwrite_schematic_symbol": _parse_altium_bool(
                    overwrite, default=True
                ),
                "overwrite_pcb_footprint": overwrite_pcb_footprint,
                "parameters": _managed_variant_parameters_from_lines(source_lines),
            }
        selected_section = _selected_variant_section(self.config, variant_name)
        if selected_section is None:
            return None
        entries = _raw_config_section_entries(self.config, selected_section)
        if entries is None:
            return None
        overwrite = _managed_config_value(
            self.config, selected_section, "OverwriteSchematicSymbol"
        )
        overwrite_pcb_footprint = _parse_altium_bool(
            _managed_config_value(
                self.config, selected_section, "OverwritePCBFootprint"
            ),
            default=True,
        )
        return {
            "variations": _managed_variations_from_entries(
                entries,
                overwrite_pcb_footprint=overwrite_pcb_footprint,
            ),
            "overwrite_schematic_symbol": _parse_altium_bool(overwrite, default=True),
            "overwrite_pcb_footprint": overwrite_pcb_footprint,
            "parameters": {},
        }

    def _managed_current_variant(self) -> str | None:
        """Return the Altium Designer compiler current-variant spelling."""
        if self._current_variant_set:
            return (
                _managed_config_value(self.config, "Design", "CurrentVariant") or None
            )
        selected: str | None = None
        for line in self._source_lines:
            value = _managed_field_value(line, "CurrentVariant=")
            if value is not None:
                selected = value
        if selected is not None:
            return selected or None
        fallback = _managed_config_value(self.config, "Design", "CurrentVariant")
        return fallback or None

    def get_parameter(self, name: str) -> str | None:
        """
        Get project parameter value by name (case-insensitive).

        Args:
            name: Parameter name to look up

        Returns:
            Parameter value, or None if not found
        """
        lookup = altium_name_key(name)
        for key, value in self.parameters.items():
            if altium_name_key(key) == lookup:
                return value
        return None

    def get_current_variant(self) -> str | None:
        """
        Get the current variant name from the project's [Design] section.

        The current variant is stored as CurrentVariant=XXX in the [Design] section.
        This is used for parameter substitution (e.g., =VariantName in templates).

        Returns:
            Current variant name (e.g., "A0"), or None if not set.
        """
        if self.config.has_option("Design", "CurrentVariant"):
            return self.config.get("Design", "CurrentVariant")
        return None

    def get_schdoc_paths(self) -> list[Path]:
        """
        Get full paths to all SchDoc files in the project.

        Returns:
            List of absolute Path objects for each SchDoc referenced in the project.
            Paths are resolved relative to the project file's directory.

        Raises:
            ValueError: If project was not loaded from a file (no filepath context).
        """
        if not self.filepath:
            raise ValueError("Cannot get SchDoc paths: project has no filepath context")

        return self._get_document_paths_by_extension(".schdoc")

    def get_reachable_schdoc_paths(self) -> list[Path]:
        """
        Get the SchDoc paths Altium's compile reads, in project order.

        Every schematic document section counts, whatever its options: Altium
        compiles a sheet whose entry holds only `DocumentPath` and
        `DocumentUniqueId` (Altium's document list has no option
        filter), and every `[Document*]` section, including sections after a
        gap in the numbering (Altium's project reader (collect documents options)). A
        document whose file does not exist is left out
        (Altium's existing-document list).

        This method intentionally avoids transient `.PrjPcbStructure` files.

        Returns:
            List of absolute Path objects for compiled SchDocs in project order.
        """
        filepath = self.filepath
        if filepath is None:
            raise ValueError("Cannot get SchDoc paths: project has no filepath context")
        return self._existing_document_paths(self._compile_documents(), ".schdoc")

    def _existing_document_paths(
        self, documents: list[DocumentEntry], extension: str
    ) -> list[Path]:
        assert self.filepath is not None
        project_dir = self.filepath.parent
        paths: list[Path] = []
        seen: set[Path] = set()
        for document in documents:
            raw = str(document.get("path", ""))
            if not raw.lower().endswith(extension):
                continue
            path = host_document_path(project_dir, raw)
            if not path.is_file():
                continue
            resolved = path.resolve()
            if resolved not in seen:
                seen.add(resolved)
                paths.append(resolved)
        return paths

    def _saved_structure_schdoc_names(self) -> tuple[str | None, tuple[str, ...]]:
        if not self.filepath:
            return None, ()
        structure_path = self.filepath.with_suffix(".PrjPcbStructure")
        try:
            lines = structure_path.read_text(
                encoding="utf-8-sig",
                errors="replace",
            ).splitlines()
        except OSError:
            return None, ()

        top_level: str | None = None
        identities: list[str] = []
        seen: set[str] = set()
        for line in lines:
            fields = _structure_record_fields(line)
            record = fields.get("record", "").lower()
            raw_top = fields.get("filename", "")
            if record == "topleveldocument" and project_reference_identity(raw_top):
                top_level = _logical_source_basename(
                    project_reference_identity(raw_top)
                )
            for key in ("sourcedocument", "filename"):
                value = fields.get(key, "")
                if not value.lower().endswith(".schdoc"):
                    continue
                normalized = project_reference_identity(value)
                identity = _logical_source_identity_key(normalized)
                if identity not in seen:
                    seen.add(identity)
                    identities.append(normalized)
        return top_level, tuple(identities)

    def get_saved_structure_top_level_schdoc_name(self) -> str | None:
        """Get the saved `.PrjPcbStructure` top-level SchDoc file name."""
        top_level, _names = self._saved_structure_schdoc_names()
        return top_level

    def get_saved_structure_schdoc_paths(self) -> list[Path]:
        """
        Get SchDoc paths named by the saved `.PrjPcbStructure` file.

        The returned paths are resolved from the project document list so stale
        structure-only names do not introduce files outside the project. A
        bare file name that matches more than one project SchDoc is left
        unresolved: the structure file is a cache Altium rewrites on compile,
        and nothing in Altium refuses a project over it.
        """
        _top_level, names = self._saved_structure_schdoc_names()
        if not names or self.filepath is None:
            return []
        project_dir = self.filepath.parent
        exact: dict[str, Path] = {}
        by_name: dict[str, list[Path]] = {}
        for document in self._compile_documents():
            raw = str(document.get("path", ""))
            normalized = project_reference_identity(raw)
            path = host_document_path(project_dir, raw)
            if not normalized.lower().endswith(".schdoc") or not path.is_file():
                continue
            path = path.resolve()
            exact[_logical_source_identity_key(normalized)] = path
            name_key = _logical_source_identity_key(
                _logical_source_basename(normalized)
            )
            by_name.setdefault(name_key, []).append(path)

        resolved: list[Path] = []
        for identity in names:
            match = exact.get(_logical_source_identity_key(identity))
            if match is None:
                candidates = by_name.get(
                    _logical_source_identity_key(_logical_source_basename(identity)), []
                )
                match = candidates[0] if len(candidates) == 1 else None
            if match is not None:
                resolved.append(match)
        return resolved

    def get_pcbdoc_paths(self) -> list[Path]:
        """
        Get full paths to all PcbDoc files in the project.

        Returns:
            List of absolute Path objects for each PcbDoc referenced in the project.
            Paths are resolved relative to the project file's directory.

        Raises:
            ValueError: If project was not loaded from a file (no filepath context).
        """
        return self._get_document_paths_by_extension(".pcbdoc")

    def get_outjob_paths(self) -> list[Path]:
        """
        Get full paths to all OutJob files referenced in the project.

        Returns:
            List of absolute Path objects for each OutJob referenced in the project.
            Paths are resolved relative to the project file's directory.

        Raises:
            ValueError: If project was not loaded from a file (no filepath context).
        """
        return self._get_document_paths_by_extension(".outjob")

    def _get_document_paths_by_extension(self, extension: str) -> list[Path]:
        """
        Resolve project document paths by extension.

        Args:
            extension: File extension filter (e.g. '.schdoc').

        Returns:
            List of existing absolute paths in project order.
        """
        if not self.filepath:
            raise ValueError(
                "Cannot get document paths: project has no filepath context"
            )

        ext = extension.lower()
        project_dir = self.filepath.parent
        matched_paths: list[Path] = []
        for doc in self.documents:
            doc_path = doc["path"]
            if not doc_path.lower().endswith(ext):
                continue
            full_path = (project_dir / _altium_path_for_host(doc_path)).resolve()
            if full_path.exists():
                matched_paths.append(full_path)
        return matched_paths

    def outjob(self, name: str | Path | None = None) -> AltiumPrjPcbOutJob:
        """
        Resolve a project OutJob handle.

        Args:
            name: OutJob name/path. Accepts:
                - None: auto-select (prefer `reference_gen.OutJob`, else single outjob)
                - "reference_gen" or "reference_gen.OutJob"
                - relative or absolute `Path`

        Returns:
            Bound `AltiumPrjPcbOutJob` handle.

        Raises:
            ValueError: If no/some ambiguous OutJobs are available.
            FileNotFoundError: If the requested OutJob cannot be resolved.
        """
        if not self.filepath:
            raise ValueError("Cannot resolve OutJob: project has no filepath context")

        project_dir = self.filepath.parent
        known_paths: list[Path] = self.get_outjob_paths()

        # Include sibling .OutJob files so users can run generated outjobs even
        # before adding them to DocumentN entries.
        for candidate in sorted(
            project_dir.glob("*.OutJob"), key=lambda p: p.name.lower()
        ):
            resolved = candidate.resolve()
            if all(
                str(resolved).lower() != str(existing).lower()
                for existing in known_paths
            ):
                known_paths.append(resolved)

        if name is None:
            preferred = (project_dir / "reference_gen.OutJob").resolve()
            for candidate in known_paths:
                if str(candidate).lower() == str(preferred).lower():
                    return AltiumPrjPcbOutJob(self, candidate)
            if len(known_paths) == 1:
                return AltiumPrjPcbOutJob(self, known_paths[0])
            if len(known_paths) == 0:
                raise FileNotFoundError(
                    f"No .OutJob found for project: {self.filepath}"
                )
            names = ", ".join(path.name for path in known_paths)
            raise ValueError(f"Multiple OutJobs found; specify one explicitly: {names}")

        name_text = str(name)
        requested = Path(name_text)
        if requested.is_absolute():
            resolved = requested.resolve()
            if not resolved.is_file():
                raise FileNotFoundError(f"OutJob not found: {resolved}")
            return AltiumPrjPcbOutJob(self, resolved)

        requested_name = requested.name
        if requested.suffix.lower() != ".outjob":
            requested_name = f"{requested_name}.OutJob"

        for candidate in known_paths:
            if candidate.name.lower() == requested_name.lower():
                return AltiumPrjPcbOutJob(self, candidate)

        fallback = (project_dir / requested_name).resolve()
        if fallback.is_file():
            return AltiumPrjPcbOutJob(self, fallback)
        raise FileNotFoundError(f"OutJob not found for project: {requested_name}")

    @property
    def class_generation_options(self) -> AltiumPrjPcbClassGenerationOptions:
        """
        Get project-wide class-generation policy from `[PrjClassGen]`.

        This policy controls whether Altium transfers schematic/user-defined
        classes into PCB classes during compile/ECO workflows. For differential
        pair fixtures, `net_class_manual_enabled=True` is the project switch
        that lets schematic directive `ClassName` and
        `DifferentialPairClassName` values become PCB `Classes6/Data` records.
        """
        return AltiumPrjPcbClassGenerationOptions.from_config(self.config)

    def set_class_generation_options(
        self,
        options: AltiumPrjPcbClassGenerationOptions,
    ) -> None:
        """
        Set project-wide class-generation policy in `[PrjClassGen]`.

        Args:
            options: Complete class-generation policy to write.
        """
        options.write_to_config(self.config)

    @property
    def document_class_generation_options(
        self,
    ) -> dict[str, AltiumPrjPcbDocumentClassGenerationOptions]:
        """
        Get class-generation options for each project document by document path.

        The returned keys are the project-relative `DocumentPath` strings stored
        in the `.PrjPcb`.
        """
        return {
            document[
                "path"
            ]: AltiumPrjPcbDocumentClassGenerationOptions.from_document_options(
                document["options"]
            )
            for document in self.documents
        }

    def _resolve_document_index(self, document: int | str | Path) -> int:
        """
        Resolve a document index from either a zero-based index or document path.
        """
        if isinstance(document, int):
            if document < 0 or document >= len(self.documents):
                raise IndexError(
                    f"Document index {document} out of range for {len(self.documents)} documents"
                )
            return document

        requested = project_reference_identity(str(document))
        requested_key = _logical_source_identity_key(requested)
        requested_name = _logical_source_identity_key(_altium_path_name(requested))
        basename_matches: list[int] = []
        for index, entry in enumerate(self.documents):
            entry_path = project_reference_identity(str(entry.get("path", "")))
            if _logical_source_identity_key(entry_path) == requested_key:
                return index
            if (
                _logical_source_identity_key(_altium_path_name(entry_path))
                == requested_name
            ):
                basename_matches.append(index)
        if len(basename_matches) == 1:
            return basename_matches[0]
        if len(basename_matches) > 1:
            raise KeyError(f"Ambiguous project document name: {document}")
        raise KeyError(f"Project document not found: {document}")

    def get_document_class_generation_options(
        self,
        document: int | str | Path,
    ) -> AltiumPrjPcbDocumentClassGenerationOptions:
        """
        Get class-generation options for one project document.

        Args:
            document: Zero-based document index, project-relative path, or
                filename.
        """
        entry = self.documents[self._resolve_document_index(document)]
        return AltiumPrjPcbDocumentClassGenerationOptions.from_document_options(
            entry["options"]
        )

    def set_document_class_generation_options(
        self,
        document: int | str | Path,
        options: AltiumPrjPcbDocumentClassGenerationOptions,
    ) -> None:
        """
        Set class-generation options for one project document.

        Args:
            document: Zero-based document index, project-relative path, or
                filename.
            options: Complete document-level class-generation policy to write.
        """
        entry = self.documents[self._resolve_document_index(document)]
        options.write_to_document(entry)

    @property
    def net_identifier_scope(self) -> NetIdentifierScope:
        """
        Get the Net Identifier Scope (HierarchyMode) from the [Design] section.

        This controls how net names propagate across sheets:
        - AUTOMATIC (0): Smart hierarchy (default for board projects)
        - FLAT (1): Only ports are global across sheets
        - HIERARCHICAL (2): Sheet entry/port connections define scope
        - GLOBAL (3): All net identifiers are global (default for free documents)
        - STRICT_HIERARCHICAL (4): Strict hierarchical, ports only within hierarchy

        Returns:
            NetIdentifierScope enum value

        Read as Altium reads it (the reader tolerance notes, "Projects"):
        text that is not an integer gives AUTOMATIC, and an integer outside
        the named values is kept as it is (``NetIdentifierScope._missing_``).
        """
        return NetIdentifierScope(
            convert_to_int(self.config.get("Design", "HierarchyMode", fallback=None), 0)
        )

    @property
    def netlist_options(self) -> dict:
        """
        Get netlist-related project options from the [Design] section.

        These settings affect how netlists are generated:
        - net_identifier_scope: NetIdentifierScope enum (HierarchyMode)
        - allow_ports_to_name_nets: If True, ports can assign net names
        - allow_sheet_entries_to_name_nets: If True, sheet entries can assign net names
        - allow_single_pin_nets: If True, single-pin nets are included in output
        - append_sheet_numbers_to_local_nets: If True, sheet numbers prefix local nets
        - power_port_names_take_priority: If True, power ports override other naming
        - name_nets_hierarchically: If True, nets include hierarchy path

        Returns:
            Dict of settings for netlist generation
        """
        design = "Design"

        def flag(key: str, default: bool) -> bool:
            # Altium's project options read an integer: 1 is true.
            return convert_to_bool(self.config.get(design, key, fallback=None), default)

        return {
            "net_identifier_scope": self.net_identifier_scope,
            "allow_ports_to_name_nets": flag("AllowPortNetNames", False),
            "allow_sheet_entries_to_name_nets": flag("AllowSheetEntryNetNames", True),
            "allow_single_pin_nets": flag("NetlistSinglePinNets", False),
            "append_sheet_numbers_to_local_nets": flag(
                "AppendSheetNumberToLocalNets", False
            ),
            "power_port_names_take_priority": flag("PowerPortNamesTakePriority", False),
            "name_nets_hierarchically": flag("NameNetsHierarchically", False),
            "auto_sheet_numbering": flag("AutoSheetNumbering", False),
            "channel_designator_format": self.config.get(
                design, "ChannelDesignatorFormatString", fallback=""
            ),
        }

    def __getattr__(self, name: str) -> Any:
        """
        Convenience dynamic access for project OutJobs.

        Attribute form:
            `<stem>_outjob` -> resolves `<stem>.OutJob`
        """
        if name.endswith("_outjob"):
            stem = name[:-7]
            if stem:
                try:
                    return self.outjob(stem)
                except (FileNotFoundError, ValueError):
                    pass
        raise AttributeError(f"{self.__class__.__name__!s} has no attribute {name!r}")

    def __repr__(self) -> str:
        return (
            f"AltiumPrjPcb(filepath={self.filepath}, documents={len(self.documents)})"
        )
