"""One serializer for Gerber documents."""

from __future__ import annotations

from .commands import (
    GerberAperture,
    GerberArc,
    GerberAttribute,
    GerberBlockAperture,
    GerberCircleAperture,
    GerberCommand,
    GerberContourArc,
    GerberDocument,
    GerberFlash,
    GerberLine,
    GerberObroundAperture,
    GerberMacroAperture,
    GerberMacroCircle,
    GerberMacroOutline,
    GerberMacroPrimitive,
    GerberMacroVectorLine,
    GerberPoint,
    GerberRectangleAperture,
    GerberRegion,
)

# Characters a field cannot hold as they are (3.4.3, 3.4.4).
_ESCAPED = {"%": "\\u0025", "*": "\\u002A", ",": "\\u002C", "\\": "\\u005C"}


def serialize(document: GerberDocument) -> str:
    """The document as Gerber text: header, apertures, then the commands in order."""

    notation = document.format
    decimals = notation.decimal_digits
    digits = f"{_integer_digits(document)}{decimals}"
    apertures = _aperture_numbers(document.commands)
    # Arcs are multi-quadrant: G75 once in the header, after the format and
    # units, as the specification's examples set it, never inside a region
    # statement, whose contours hold only D01, D02, G01, G02 and G03
    # (Gerber Layer Format 2026.05, 4.10).
    lines = [f"%FSLAX{digits}Y{digits}*%", f"%MO{notation.unit}*%", "G75*"]
    names = {name for name, _ in document.file_attributes}
    if document.file_polarity is not None and ".FilePolarity" not in names:
        lines.append(f"%TF.FilePolarity,{document.file_polarity}*%")
    lines.extend(f"%TF{attribute_text(item)}*%" for item in document.file_attributes)
    writer = _Writer(lines, apertures)
    for aperture, number in apertures.items():
        writer.define(aperture, number, decimals)
    lines.extend(("%LPD*%", "G01*"))
    writer.mode = "G01"
    writer.write(document.commands)
    lines.append("M02*")
    return "\n".join(lines) + "\n"


def field_text(value: str) -> str:
    """One attribute field: Gerber's delimiters, the escape character and
    every character outside printable ASCII escaped as ``\\uXXXX`` or
    ``\\UXXXXXXXX`` (3.4.3), so the file stays ASCII."""

    out = []
    for char in value:
        if char in _ESCAPED:
            out.append(_ESCAPED[char])
        elif 32 <= ord(char) <= 126:
            out.append(char)
        elif ord(char) <= 0xFFFF:
            out.append(f"\\u{ord(char):04X}")
        else:
            out.append(f"\\U{ord(char):08X}")
    return "".join(out)


def attribute_text(attribute: GerberAttribute) -> str:
    """``<name>[,<field>{,<field>}]`` with each field escaped."""

    name, fields = attribute
    return "".join((name, *(f",{field_text(field)}" for field in fields)))


def _integer_digits(document: GerberDocument) -> int:
    """The declared integer digits, widened when a coordinate needs more."""

    largest = 0
    for command in document.commands:
        for point in _points(command):
            largest = max(largest, abs(point.x), abs(point.y))
    needed = len(str(largest)) - document.format.decimal_digits
    return max(document.format.integer_digits, needed, 1)


def _points(command: GerberCommand) -> tuple[GerberPoint, ...]:
    if isinstance(command, GerberFlash):
        return (command.point,)
    if isinstance(command, GerberLine):
        return (command.start, command.end)
    if isinstance(command, GerberArc):
        return (command.start, command.end, command.center)
    return (command.start, *(segment.end for segment in command.segments))


def _aperture_numbers(commands: tuple[GerberCommand, ...]) -> dict[GerberAperture, int]:
    apertures: dict[GerberAperture, int] = {}
    for command in commands:
        if not isinstance(command, GerberRegion):
            apertures.setdefault(command.aperture, 10 + len(apertures))
    return apertures


def _dimension(value: int, decimals: int) -> str:
    whole, fraction = divmod(abs(value), 10**decimals)
    sign = "-" if value < 0 else ""
    if decimals == 0:
        return f"{sign}{whole}"
    return f"{sign}{whole}.{fraction:0{decimals}d}"


def _standard_aperture(aperture: GerberAperture, number: int, decimals: int) -> str:
    if isinstance(aperture, GerberCircleAperture):
        size = _dimension(aperture.diameter, decimals)
        if aperture.hole > 0:
            size += f"X{_dimension(aperture.hole, decimals)}"
        return f"%ADD{number}C,{size}*%"
    assert isinstance(aperture, GerberRectangleAperture | GerberObroundAperture)
    template = "R" if isinstance(aperture, GerberRectangleAperture) else "O"
    width = _dimension(aperture.width, decimals)
    height = _dimension(aperture.height, decimals)
    return f"%ADD{number}{template},{width}X{height}*%"


def _xy(point: GerberPoint, decimals: int) -> str:
    return f"{_dimension(point.x, decimals)},{_dimension(point.y, decimals)}"


def _macro_primitive(primitive: GerberMacroPrimitive, decimals: int) -> str:
    """One macro primitive (4.5.1), not rotated: a circle (code 1), a
    vector line (20) or an outline closed back to its start (4)."""

    exposure = 1 if primitive.exposure else 0
    if isinstance(primitive, GerberMacroCircle):
        diameter = _dimension(primitive.diameter, decimals)
        return f"1,{exposure},{diameter},{_xy(primitive.center, decimals)}*"
    if isinstance(primitive, GerberMacroVectorLine):
        width = _dimension(primitive.width, decimals)
        ends = f"{_xy(primitive.start, decimals)},{_xy(primitive.end, decimals)}"
        return f"20,{exposure},{width},{ends},0*"
    assert isinstance(primitive, GerberMacroOutline)
    ring = (*primitive.points, primitive.points[0])
    coordinates = ",".join(_xy(point, decimals) for point in ring)
    return f"4,{exposure},{len(primitive.points)},{coordinates},0*"


# An .AperFunction value is its fields joined by commas, as the
# specification writes them (5.6.10): ``SMDPad,CuDef``.


class _Writer:
    """Statements for commands, tracking the graphics state the file sets."""

    def __init__(self, lines: list[str], apertures: dict[GerberAperture, int]) -> None:
        self.lines = lines
        self.apertures = apertures
        self.polarity = "dark"
        self.mode = ""
        self.aperture: GerberAperture | None = None
        self.at: GerberPoint | None = None
        self.objects: dict[str, str] = {}
        self.region_function: str | None = None

    # Apertures -----------------------------------------------------------------

    def define(self, aperture: GerberAperture, number: int, decimals: int) -> None:
        """An aperture's definition with its .AperFunction, cleared again so
        the next aperture does not take it (an AD or AB snapshots the
        attribute dictionary, 5.3)."""

        function = aperture.aperture_function
        if function is not None:
            self.lines.append(
                f"%TA{attribute_text(('.AperFunction', tuple(function.split(','))))}*%"
            )
        if isinstance(aperture, GerberMacroAperture):
            name = f"MACRO{number}"
            primitives = [
                _macro_primitive(item, decimals) for item in aperture.primitives
            ]
            self.lines.append(f"%AM{name}*")
            self.lines.extend(primitives[:-1])
            self.lines.append(f"{primitives[-1]}%")
            self.lines.append(f"%ADD{number}{name}*%")
        elif isinstance(aperture, GerberBlockAperture):
            self.lines.append(f"%ABD{number}*%")
            self._region(aperture.region)
            self.lines.append("%AB*%")
            # After a block the current point is undefined (4.11.2).
            self.at = None
        else:
            self.lines.append(_standard_aperture(aperture, number, decimals))
        if function is not None:
            self.lines.append("%TD.AperFunction*%")

    # Commands --------------------------------------------------------------------

    def write(self, commands: tuple[GerberCommand, ...]) -> None:
        for command in commands:
            if command.polarity != self.polarity:
                self.polarity = command.polarity
                self.lines.append("%LPD*%" if self.polarity == "dark" else "%LPC*%")
            self._object_attributes(command.attributes)
            if isinstance(command, GerberRegion):
                self._region_function(command.aperture_function)
                self._region(command)
                continue
            self._select(command.aperture)
            if isinstance(command, GerberFlash):
                self.lines.append(f"X{command.point.x}Y{command.point.y}D03*")
                self.at = command.point
            elif isinstance(command, GerberLine):
                self._set_mode("G01")
                self._move(command.start)
                self.lines.append(f"X{command.end.x}Y{command.end.y}D01*")
                self.at = command.end
            else:
                self._set_mode("G02" if command.clockwise else "G03")
                self._move(command.start)
                self._arc(command.start, command.end, command.center)

    def _object_attributes(self, attributes: tuple[GerberAttribute, ...]) -> None:
        """Set the dictionary's object attributes to exactly ``attributes``
        (5.4, 5.5): delete those it no longer holds, set the changed ones.

        ``.C`` is never deleted by name: the specification's grammar reads
        the name ``.C`` only before a comma (3.5, ``'.C' &','``, so that it
        does not take ``.CRot``), so ``%TD.C*%`` does not parse, though 5.5
        allows ``%TD<name>*%``, and Ucamco's reference viewer stops there.
        The whole dictionary is cleared with ``%TD*%`` instead, as KiCad
        does, and what the object keeps is set again (a region's
        ``.AperFunction`` too, by ``_region_function``)."""

        wanted = {name: attribute_text((name, fields)) for name, fields in attributes}
        stale = [name for name in self.objects if name not in wanted]
        if ".C" in stale:
            self.lines.append("%TD*%")
            self.objects.clear()
            self.region_function = None
            stale = []
        for name in stale:
            self.lines.append(f"%TD{name}*%")
            del self.objects[name]
        for name, text in wanted.items():
            if self.objects.get(name) != text:
                self.lines.append(f"%TO{text}*%")
                self.objects[name] = text

    def _region_function(self, function: str | None) -> None:
        """A region takes .AperFunction from the dictionary (5.3.1); set it
        outside the region statement, where attribute commands are allowed."""

        if function == self.region_function:
            return
        if function is None:
            self.lines.append("%TD.AperFunction*%")
        else:
            self.lines.append(
                f"%TA{attribute_text(('.AperFunction', tuple(function.split(','))))}*%"
            )
        self.region_function = function

    def _select(self, aperture: GerberAperture) -> None:
        if aperture != self.aperture:
            self.lines.append(f"D{self.apertures[aperture]}*")
            self.aperture = aperture

    def _set_mode(self, mode: str) -> None:
        if mode != self.mode:
            self.lines.append(f"{mode}*")
            self.mode = mode

    def _move(self, point: GerberPoint) -> None:
        if point != self.at:
            self.lines.append(f"X{point.x}Y{point.y}D02*")

    def _arc(self, start: GerberPoint, end: GerberPoint, center: GerberPoint) -> None:
        i, j = center.x - start.x, center.y - start.y
        self.lines.append(f"X{end.x}Y{end.y}I{i}J{j}D01*")
        self.at = end

    def _region(self, region: GerberRegion) -> None:
        self.lines.append("G36*")
        self.at = None
        self._move(region.start)
        previous = region.start
        for segment in region.segments:
            if isinstance(segment, GerberContourArc):
                self._set_mode("G02" if segment.clockwise else "G03")
                self._arc(previous, segment.end, segment.center)
            else:
                self._set_mode("G01")
                self.lines.append(f"X{segment.end.x}Y{segment.end.y}D01*")
            previous = segment.end
        self.lines.append("G37*")
        self.at = None
