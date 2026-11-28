"""A board's Gerber files, as Altium's reference OutJob names and numbers
them (``GerberFilePlan.of``; Rust ``gerber::plan``).

The plan comes from the Fab view's layer matrix (``FabView.layers()``), in
its order: the copper, mask, paste and overlay layers, the copper numbered in
the board's physical order (each row's ``copper_index``), each solder mask
and paste layer's numbered films; then the mechanical layers of the OutJob's
plot set, the keep-out, the board profile, the pad masters and each of the
view's drill pairs (``FabView.drill_pairs()``). No output strings change the
matrix, so any view of the board's draw gives the plan. Each file draws one
key of the view, drawn for itself: the special strings Altium resolves at
output take the file's name, its printout name and the run's moment
(``BoardInputs.gerber_output_strings``). A layer the board uses that
the plot set leaves out is listed as omitted, with why.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from msgspec import UNSET

from altium_monkey.altium_pcb_layer_ref import PcbLayerRef
from altium_monkey.fab.output import FabOmitted
from altium_monkey.fab.view.drill_films import PcbDrillPair
from altium_monkey.fab.view.layer_matrix import is_numbered_film
from altium_monkey.fab.view.output_strings import PcbFabOutputStrings
from altium_monkey.fab.virtual import canonical_virtual_layer_key, virtual_layer_spec

if TYPE_CHECKING:
    from altium_monkey.fab.board_inputs import BoardInputs
    from altium_monkey.fab.view.drill_films import DrillFilmKind
    from altium_monkey.fab.view.queries import FabView
    from altium_monkey.fab_view_contracts.generated import (
        FabDrillPair,
        FabGerberOptions,
        FabLayer,
    )

# Altium's own Gerber file extensions, so our files sit beside Altium's.
_FIXED_EXTENSIONS = {
    "TOP": "GTL",
    "BOTTOM": "GBL",
    "TOPOVERLAY": "GTO",
    "BOTTOMOVERLAY": "GBO",
    "TOPPASTE": "GTP",
    "BOTTOMPASTE": "GBP",
    "TOPSOLDER": "GTS",
    "BOTTOMSOLDER": "GBS",
}
_NUMBERED_EXTENSIONS = (("MECHANICAL", "GM"), ("PLANE", "GP"), ("MID", "G"))
# The layer matrix's roles that have a Gerber of their own layer.
_OUTPUT_ROLES = frozenset({"conductor", "solder_mask", "paste", "silkscreen"})
_PROFILE_EXTENSION = "GM"
_KEEPOUT_EXTENSION = "GKO"
# The keep-out layer's display name, which its file's `.Printout_Name` draws.
_KEEPOUT_LAYER = "Keep-Out Layer"
_KEEPOUT_KEY = "KEEPOUT"
# The mechanical layers of the reference OutJob's plot set: Mechanical 1 to
# 32 (Plot.Set 16908289 to 16908320), the set every Altium OutJob seen saves.
_MECHANICAL_PLOT_SET = tuple(range(1, 33))
_OUTSIDE_PLOT_SET = (
    "the board uses it, but Altium's reference OutJob plots Mechanical 1 to "
    "32 only (its Plot.Set), so Altium writes no file for it"
)
# The pad masters: extension and the view's key.
_PAD_MASTERS = (("GPT", "TOPPADMASTER"), ("GPB", "BOTTOMPADMASTER"))
_DRILL_KEYS = {"drill_guide": "DRILLGUIDE", "drill_drawing": "DRILLDRAWING"}
_PROFILE_KEY = "PROFILE"
_LAST_MECHANICAL = 1024


def _normalize_extensions(extensions: Mapping[str, str] | None) -> dict[str, str]:
    """Validate and normalize custom Gerber extension overrides.

    Keys are stripped of whitespace and an optional leading ``.``, then
    uppercased. Values are plain extension tokens (optional leading ``.``
    stripped; path separators, ``..`` and control characters are rejected).
    """

    if not extensions:
        return {}
    normalized: dict[str, str] = {}
    for raw_key, raw_value in extensions.items():
        key = raw_key.strip().lstrip(".").upper()
        if not key:
            raise ValueError(
                f"Gerber extension override key {raw_key!r} must not be empty"
            )
        canonical = canonical_virtual_layer_key(key)
        if canonical is not None:
            key = canonical
        value = raw_value.strip().lstrip(".")
        if (
            not value
            or "/" in value
            or "\\" in value
            or ":" in value
            or ".." in value
            or any(ord(ch) < 32 or ch.isspace() for ch in value)
        ):
            raise ValueError(
                f"Gerber extension override for {raw_key!r} must be a plain "
                f"extension token, got {raw_value!r}"
            )
        previous = normalized.get(key)
        if previous is not None and previous != value:
            raise ValueError(
                f"conflicting Gerber extension overrides for {key!r}: "
                f"{previous!r} vs {value!r}"
            )
        normalized[key] = value
    return normalized


def _resolve_extension(
    extensions: Mapping[str, str], layer_key: str, default_ext: str
) -> str:
    """Resolve one file's Gerber extension from ``extensions`` (matching either
    its canonical ``FabLayerKey`` or its Altium default extension)."""

    if not extensions:
        return default_ext
    by_key = extensions.get(layer_key.upper())
    by_ext = extensions.get(default_ext.upper())
    if by_key is not None and by_ext is not None and by_key.lower() != by_ext.lower():
        raise ValueError(
            f"conflicting Gerber extension overrides for {layer_key} "
            f"(.{default_ext}): {by_key!r} vs {by_ext!r}"
        )
    if by_key is not None:
        return by_key
    if by_ext is not None:
        return by_ext
    return default_ext


def _parse_mechanical_number(token: str) -> int:
    """Parse one explicit mechanical layer selector (``MECHANICAL8``, ``GM8``, or ``8``)."""

    cleaned = token.strip().lstrip(".").upper()
    for prefix in ("MECHANICAL", "GM"):
        if cleaned.startswith(prefix):
            cleaned = cleaned[len(prefix) :]
            break
    if cleaned.isdigit():
        number = int(cleaned)
        if 1 <= number <= _LAST_MECHANICAL:
            return number
    raise ValueError(
        f"unsupported mechanical layer selector {token!r}; use 'MECHANICAL<n>', "
        f"'GM<n>', '<n>' (1..{_LAST_MECHANICAL}), or ['used']"
    )


def _check_unique_filenames(files: Sequence[PlannedFile]) -> None:
    """Ensure no two planned Gerber files collide case-insensitively."""

    seen: dict[str, PlannedFile] = {}
    for file in files:
        folded = file.name.lower()
        other = seen.get(folded)
        if other is not None:
            left = other.key or other.role
            right = file.key or file.role
            raise ValueError(
                f"duplicate Gerber filename {file.name!r} for {left} and {right}"
            )
        seen[folded] = file


def altium_mechanical_files(enabled: Collection[int]) -> tuple[int, ...]:
    """The mechanical layers whose ``.GM<n>`` files Altium's Gerber export writes.

    ``enabled`` is the Fab view's mechanical layers: those the board enables
    and those it places primitives on, which Altium plots enabled or not.
    Altium plots the layers of the OutJob's plot set (Mechanical 1 to 32)
    only: a layer outside it gets no file, used or not (Mechanical 44, a
    route guide's Mechanical 32767, coverlay outlines from 64530; every
    Altium OutJob seen saves a plot set of Mechanical 1 to 32 alone, and
    Altium's references of boards using layers above 32 have no file for
    them). In number order, a layer of ``enabled`` is always written;
    of the other layers in a row, the first is skipped, the next written,
    and so on. A board enabling only Mechanical 1 gets GM1, GM3, ..., GM31;
    enabling 1 and 2, GM1, GM2, GM4, ..., GM32, as Altium's Gerber export
    writes them (the layer stack interchange concern, "Mechanical layer
    files").
    """

    written: list[int] = []
    skip = True
    for number in _MECHANICAL_PLOT_SET:
        if number in enabled or not skip:
            written.append(number)
            skip = True
        else:
            skip = False
    return tuple(written)


def altium_copper_extensions(tokens: list[str]) -> dict[str, str]:
    """Altium's Gerber extension for each copper layer token, given in the
    board's physical order.

    Altium numbers inner signal (``.G<n>``) and plane (``.GP<n>``) Gerbers in
    that order, not by layer number: a stack of Mid-Layer 3, 1 and 2 writes
    them as G1, G2 and G3, and a rigid-flex board's branches in the order of
    its physical rows (each file's ``Layer_Physical_Order`` header).
    """

    extensions: dict[str, str] = {}
    counts = {"MID": 0, "PLANE": 0}
    for token in tokens:
        family = next((name for name in counts if token.startswith(name)), None)
        if family is None:
            extension = gerber_extension(token)
            if extension is not None:
                extensions[token] = extension
            continue
        counts[family] += 1
        prefix = "G" if family == "MID" else "GP"
        extensions[token] = f"{prefix}{counts[family]}"
    return extensions


def gerber_extension(token: str) -> str | None:
    """Altium's Gerber extension for a layer token, or None if it has none.

    Inner signal and plane layers are numbered here by their layer number;
    ``altium_copper_extensions`` numbers them in physical order, as Altium
    does.
    """
    fixed = _FIXED_EXTENSIONS.get(token)
    if fixed is not None:
        return fixed
    for prefix, extension in _NUMBERED_EXTENSIONS:
        number = token.removeprefix(prefix)
        if number != token and number.isdigit():
            return f"{extension}{int(number)}"
    return None


@dataclass(frozen=True)
class PlannedFile:
    """One Gerber file of the board: its name, the key of the view's layer
    it draws (None: the profile film), its role (``conductor``,
    ``solder_mask``, ``paste``, ``silkscreen``, ``mechanical``, ``keepout``,
    ``profile``, ``pad_master``, ``drill_guide`` or ``drill_drawing``), the
    strings it draws at output, and whether it is a numbered mask or paste
    film of a board of several substacks."""

    name: str
    key: str | None
    role: str
    output_strings: PcbFabOutputStrings | None = None
    numbered: bool = False


@dataclass(frozen=True)
class GerberFilePlan:
    """A board's Gerber files and the used layers Altium writes no file for."""

    files: tuple[PlannedFile, ...] = ()
    omitted: tuple[FabOmitted, ...] = ()

    @classmethod
    def of(
        cls,
        inputs: BoardInputs,
        view: FabView,
        stem: str,
        options: FabGerberOptions | None = None,
    ) -> GerberFilePlan:
        """Every Gerber file of the board, named ``<stem>.<extension>``,
        from the Fab view's layer matrix and drill pairs: the stack's
        layers, selected mechanical layers, optional keep-out, board profile,
        pad masters, and drill pairs' guide and drawing; with the used layers
        Altium writes no file for when using Altium's mechanical plot set."""

        ext_map = _normalize_extensions(
            options.extensions if options is not None else None
        )
        include_keepout = True if options is None else options.keepout
        include_profile = True if options is None else options.profile
        include_pad_masters = True if options is None else options.pad_masters
        include_drill_guide = True if options is None else options.drill_guide
        include_drill_drawing = True if options is None else options.drill_drawing
        mech_selection = UNSET if options is None else options.mechanical_layers

        rows = view.layers()
        files = _output_layer_files(rows, stem, inputs, ext_map)
        mechanical, omitted = _mechanical_files(
            rows, stem, inputs, mech_selection, ext_map
        )
        files += mechanical
        if include_keepout:
            keepout_ext = _resolve_extension(ext_map, _KEEPOUT_KEY, _KEEPOUT_EXTENSION)
            files.append(
                _layer_file(
                    inputs,
                    f"{stem}.{keepout_ext}",
                    _KEEPOUT_KEY,
                    _KEEPOUT_LAYER,
                    "keepout",
                )
            )
        if include_profile:
            profile_ext = _resolve_extension(ext_map, _PROFILE_KEY, _PROFILE_EXTENSION)
            files.append(PlannedFile(f"{stem}.{profile_ext}", None, "profile"))
        if include_pad_masters:
            files += [
                PlannedFile(
                    f"{stem}.{_resolve_extension(ext_map, key, extension)}",
                    key,
                    "pad_master",
                )
                for extension, key in _PAD_MASTERS
            ]
        if include_drill_guide or include_drill_drawing:
            files += _drill_film_files(
                view.drill_pairs(),
                stem,
                inputs,
                ext_map,
                include_guide=include_drill_guide,
                include_drawing=include_drill_drawing,
            )
        virtual_keys = () if options is None else options.virtual_layers
        if virtual_keys:
            seen_virtual: set[str] = set()
            for raw_key in virtual_keys:
                spec = virtual_layer_spec(raw_key)
                if spec.key in seen_virtual:
                    continue
                seen_virtual.add(spec.key)
                resolved = _resolve_extension(ext_map, spec.key, spec.default_extension)
                files.append(PlannedFile(f"{stem}.{resolved}", spec.key, spec.role))
        _check_unique_filenames(files)
        return cls(tuple(files), tuple(omitted))

    def output_strings(self) -> dict[str, PcbFabOutputStrings]:
        """Each file's output strings by the key of the view's layer it
        draws, for the context of the view its files are lowered from
        (``PcbFabViewContext.output_strings``)."""

        strings: dict[str, PcbFabOutputStrings] = {}
        for file in self.files:
            if file.key is not None and file.output_strings is not None:
                strings.setdefault(file.key, file.output_strings)
        return strings

    def drawn_in(self, view: FabView) -> GerberFilePlan:
        """The plan without the numbered mask and paste films the view's
        answers leave empty: of a board of several substacks, Altium writes
        a numbered mask or paste film only when it opens something."""

        def used(key: str | None) -> bool:
            if key is None:
                return False
            items = view.layer(key)
            return any(
                isinstance(members, tuple) and members
                for members in (items.lands, items.areas, items.strokes, items.clears)
            )

        return replace(
            self,
            files=tuple(
                file for file in self.files if not file.numbered or used(file.key)
            ),
        )


def _layer_file(
    inputs: BoardInputs,
    file_name: str,
    key: str,
    layer: str,
    role: str,
    numbered: bool = False,
) -> PlannedFile:
    """A layer's file, drawn for itself: the special strings Altium
    resolves at output take the file's name, the layer's name and the run's
    moment (``BoardInputs.gerber_output_strings``)."""

    strings = inputs.gerber_output_strings(file_name, layer, key)
    return PlannedFile(file_name, key, role, strings, numbered)


def _output_layer_files(
    rows: Sequence[FabLayer],
    stem: str,
    inputs: BoardInputs,
    ext_map: Mapping[str, str],
) -> list[PlannedFile]:
    """The copper, mask, paste and overlay files, in the layer matrix's
    order, inner copper numbered in the board's physical order; a mask or
    paste layer of a board of several substacks also has its numbered films
    (``.GTS1``), which ``drawn_in`` keeps only when they open something.
    The matrix states the eight standard layers on every board, listed or
    not."""

    stack = sorted(
        (row for row in rows if row.role == "conductor" and row.copper_index),
        key=lambda row: int(row.copper_index or 0),
    )
    extensions = altium_copper_extensions([row.key for row in stack])
    files: list[PlannedFile] = []
    for row in rows:
        if row.role in _OUTPUT_ROLES:
            found = _output_layer_file(row, extensions, stem, inputs, ext_map)
            if found is not None:
                files.append(found)
    return files


def _output_layer_file(
    row: FabLayer,
    extensions: dict[str, str],
    stem: str,
    inputs: BoardInputs,
    ext_map: Mapping[str, str],
) -> PlannedFile | None:
    """One stack row's file, or none for a layer Altium names no Gerber
    extension for."""

    film = 0
    token = row.key
    if is_numbered_film(row):
        token = str(row.base)
        film = int(row.key.removeprefix(token))
    extension = extensions.get(token) or gerber_extension(token)
    if extension is None:
        return None
    if film:
        extension = f"{extension}{film}"
    resolved = _resolve_extension(ext_map, row.key, extension)
    return _layer_file(
        inputs, f"{stem}.{resolved}", row.key, row.name, row.role, bool(film)
    )


def _mechanical_files(
    rows: Sequence[FabLayer],
    stem: str,
    inputs: BoardInputs,
    selection: tuple[str, ...] | object,
    ext_map: Mapping[str, str],
) -> tuple[list[PlannedFile], list[FabOmitted]]:
    """The mechanical files for the chosen selection:

    - ``UNSET``: Altium's reference OutJob (``altium_mechanical_files``), with
      each used layer outside Mechanical 1..32 reported as omitted.
    - ``()``: no mechanical files and no omissions.
    - ``("used",)``: every mechanical layer enabled or used on the board.
    - explicit list: only those mechanical layer numbers (``MECHANICAL<n>``,
      ``GM<n>``, or ``<n>``), deduplicated in given order.
    """

    names: dict[int, str] = {}
    for row in rows:
        number = PcbLayerRef.parse(row.key).number if row.role == "mechanical" else None
        if number is not None:
            names.setdefault(number, row.name)

    omitted: list[FabOmitted] = []
    if selection is UNSET:
        numbers: Sequence[int] = altium_mechanical_files(names)
        omitted = [
            FabOmitted(
                f"Gerber, Mechanical {number}",
                f"{stem}.{_resolve_extension(ext_map, f'MECHANICAL{number}', f'GM{number}')}",
                _OUTSIDE_PLOT_SET,
            )
            for number in sorted(n for n in names if n not in _MECHANICAL_PLOT_SET)
        ]
    else:
        assert isinstance(selection, tuple)
        if not selection:
            numbers = ()
        elif len(selection) == 1 and selection[0].strip().lower() == "used":
            numbers = tuple(sorted(names))
        else:
            parsed: list[int] = []
            seen: set[int] = set()
            for entry in selection:
                if entry.strip().lower() == "used":
                    raise ValueError(
                        "'used' cannot be combined with explicit mechanical layer selectors"
                    )
                num = _parse_mechanical_number(entry)
                if num not in seen:
                    seen.add(num)
                    parsed.append(num)
            numbers = tuple(parsed)

    files = [
        _layer_file(
            inputs,
            f"{stem}.{_resolve_extension(ext_map, f'MECHANICAL{number}', f'GM{number}')}",
            PcbLayerRef.mechanical(number).token,
            names.get(number, f"Mechanical {number}"),
            "mechanical",
        )
        for number in numbers
    ]
    return files, omitted


def _drill_pair(pair: FabDrillPair) -> PcbDrillPair:
    """A drill pair of the view as the draw numbers and names it."""

    start, end = pair.span_keys
    return PcbDrillPair(
        pair.id,
        (PcbLayerRef.parse(start), PcbLayerRef.parse(end)),
        pair.span,
        pair.kind,
    )


def _drill_film_files(
    pairs: Sequence[FabDrillPair],
    stem: str,
    inputs: BoardInputs,
    ext_map: Mapping[str, str],
    *,
    include_guide: bool = True,
    include_drawing: bool = True,
) -> list[PlannedFile]:
    """Each of the view's drill pairs (``FabView.drill_pairs()``, Altium's
    order and numbers): its guide (``.GG<n>``) and drawing (``.GD<n>``),
    each drawn for its file: the special strings Altium resolves at output
    take the file's name, the film's printout name
    (``PcbDrillPair.printout_name``) and the run's moment."""

    files: list[PlannedFile] = []
    films: list[tuple[DrillFilmKind, str]] = []
    if include_guide:
        films.append(("drill_guide", "GG"))
    if include_drawing:
        films.append(("drill_drawing", "GD"))
    for pair in map(_drill_pair, pairs):
        for kind, prefix in films:
            key = f"{_DRILL_KEYS[kind]}{pair.number}"
            default_ext = f"{prefix}{pair.number}"
            ext = _resolve_extension(ext_map, key, default_ext)
            file_name = f"{stem}.{ext}"
            strings = inputs.gerber_output_strings(file_name, pair.printout_name(kind))
            files.append(PlannedFile(file_name, key, kind, strings))
    return files
