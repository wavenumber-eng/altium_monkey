"""
PCB special-string substitution helpers shared by SVG and IPC exporters.

PCB text primitives can include dot-prefixed special strings (for example
`.PCB_MIXDOWN`). A single-line text that starts with `.` is one special
string; in any other text, and in every text frame, each name is replaced in
place, a quoted name with its quotes. `+` is text, not an operator.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping

# The characters of an unquoted special-string name: Altium 26.10.1.6's
# name characters (digits, letters and [\]^_`; the Texts6 record notes,
# "Special Strings").
_NAME_CHARACTERS = frozenset(
    "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ[\\]^_`abcdefghijklmnopqrstuvwxyz"
)


def normalize_project_parameters(
    project_parameters: Mapping[str, object] | None,
) -> dict[str, str]:
    """
    Normalize project parameters into a case-insensitive map.

    Keys are lower-cased; values are stringified.
    """
    result: dict[str, str] = {}
    if not project_parameters:
        return result

    for key, value in project_parameters.items():
        if key is None or value is None:
            continue
        norm_key = str(key).strip().lower()
        if not norm_key:
            continue
        result[norm_key] = str(value)
    return result


# What Altium writes for a document's revision when it is not under version
# control, for `.VersionControl_RevNumber` and `.VersionControl_RevNumberShort`
# alike (Altium's Gerber and IPC-2581; the research note on output-time
# special strings).
NOT_IN_VERSION_CONTROL = "Not in version control"
_VERSION_CONTROL_TOKENS = frozenset(
    {"versioncontrol_revnumber", "versioncontrol_revnumbershort"}
)


def _resolve_token(
    token_name: str,
    params_ci: dict[str, str],
    forbidden_ci: frozenset[str] = frozenset(),
) -> str | None:
    key = token_name.lower()
    if key in forbidden_ci:
        return ""
    if key in params_ci:
        return params_ci[key]
    if key == "variantname":
        return "[No Variations]"
    if key in _VERSION_CONTROL_TOKENS:
        return NOT_IN_VERSION_CONTROL
    return None


def convert_special_string_names(
    text: str, resolve: Callable[[str], str | None]
) -> str:
    """
    Each special-string name in ``text`` replaced by its value, as Altium
    splits a Text into parts (the Texts6 record notes, "Special Strings"):

    - `'.` outside a name starts a quoted name, which runs to the next `'`
      and may hold any other character, such as spaces, dots and dashes;
      without a closing quote the `'` is text;
    - any other `.` starts a name of digits, letters and ``[\\]^_` ``,
      after any character; the first other character ends it and is read
      again (another `.` starts the next name);
    - everything else, double quotes included, is text.

    A name with a value draws its value, a quoted name without its quotes; a
    name with none draws as written, `.Name` or `'.Name'`. A `.` with no name
    after it draws as itself.
    """

    out: list[str] = []
    name: list[str] = []
    in_name = False
    count = len(text)

    def flush() -> None:
        if name:
            word = "".join(name)
            value = resolve(word)
            out.append(f".{word}" if value is None else value)
            name.clear()
        else:
            out.append(".")

    index = 0
    while index < count:
        char = text[index]
        if (
            not in_name
            and char == "'"
            and index <= count - 4
            and text[index + 1] == "."
        ):
            close = text.find("'", index + 2)
            if close >= 0:
                word = text[index + 2 : close]
                value = resolve(word) if word else None
                if not word:
                    out.append("'.'")
                else:
                    out.append(f"'.{word}'" if value is None else value)
                index = close + 1
                continue
        if char == ".":
            if in_name:
                flush()
                in_name = False
                if index != count - 1:
                    continue
            else:
                in_name = True
            if index == count - 1:
                out.append(".")
        elif in_name:
            if char not in _NAME_CHARACTERS:
                flush()
                in_name = False
                continue
            name.append(char)
            if index == count - 1:
                flush()
                in_name = False
        else:
            out.append(char)
        index += 1
    return "".join(out)


def _substitute_tokens_only(
    text: str,
    params_ci: dict[str, str],
    forbidden_ci: frozenset[str] = frozenset(),
) -> str:
    return convert_special_string_names(
        text, lambda word: _resolve_token(word, params_ci, forbidden_ci)
    )


def substitute_pcb_special_strings(
    text: str,
    params_ci: dict[str, str],
    *,
    multiline: bool = False,
    forbidden_names: Collection[str] = (),
) -> str:
    """
    Substitute PCB special strings from a case-insensitive parameter map, as
    Altium converts a Text's content (the Texts6 record notes, "Special
    Strings").

    Behavior:
    - Dot tokens resolve from `params_ci` (for example `.PCB_MIXDOWN`)
    - `.VariantName` defaults to `[No Variations]` when not provided
    - `.VersionControl_RevNumber` and `.VersionControl_RevNumberShort` default
      to `Not in version control`, as Altium writes them for a document not
      under version control
    - A single-line text (`multiline=False`) that starts with `.` is one
      special string: everything after the dot is its name, and a name with
      no value is drawn as written, so
      `.Hole_Count holes` draws as written; a lone `.` draws nothing
    - In any other text, and in every text frame (`multiline=True`), each
      name is replaced in place (`convert_special_string_names`):
      `Holes: .Hole_Count` draws as
      `Holes: 14`, `'.Hole_Count'.'.Pad_Count'` as `14.15`, `x.Hole_Count`
      as `x14` and `".Hole_Count"` as `"14"`
    - `+` is text, not an operator: `'Holes ' + .Hole_Count` draws as
      `'Holes ' + 14`, and a text frame of `.Pad_Count + '/' + .Hole_Count`
      as `15 + '/' + 14` (Altium 26.10.1.6's Gerber)
    - Unresolved names are drawn as written
    """
    if not text or "." not in text:
        return text

    forbidden_ci = (
        frozenset(
            cleaned
            for raw in forbidden_names
            if (cleaned := str(raw).strip(" \t\r\n").lstrip(".").lower())
        )
        if forbidden_names
        else frozenset()
    )

    if not multiline and text.startswith("."):
        if len(text) == 1:
            return ""
        resolved = _resolve_token(text[1:], params_ci, forbidden_ci)
        return resolved if resolved is not None else text

    return _substitute_tokens_only(text, params_ci, forbidden_ci)
