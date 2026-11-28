"""IPC-2581B elements of prepared steps (``view_step.Step``), written as
text (``xml_writer.XmlText``): layers, stackup, padstacks, profile, step
repeats, packages, components and layer features. Only formatting: every
shape is the view's, every identifier the registry's (``identifiers``)."""

from __future__ import annotations

import math
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

from msgspec import UnsetType

from altium_monkey.fab.ipc2581.identifiers import IdentifierSnapshot
from altium_monkey.fab.ipc2581.identifiers import qualified_name
from altium_monkey.fab.ipc2581.identifiers import written_net_groups
from altium_monkey.fab.ipc2581.step_repeats import StepRepeatRow
from altium_monkey.fab.view.pcb_fab_view import chamfered_rectangle_region
from altium_monkey.fab_view_contracts.generated import (
    FabArea,
    FabComponent,
    FabHole,
    FabLand,
    FabNegativeStandoffs,
    FabPackage,
    FabPackagePin,
    FabSeverity,
)
from altium_monkey.altium_text_helpers import xml_boolean
from altium_monkey.geom.generated import (
    Coordinate2D,
    GeomAffine2D,
    GeomCapsule2D,
    GeomChamferedRectangle2D,
    GeomDisk2D,
    GeomPathSegmentLine,
    GeomPlanarRegion,
    GeomRectangle2D,
    GeomRoundedRectangle2D,
)

from .format_geometry import (
    _decimal_number,
    _nm,
    _placement_xform_attributes,
    _planar_standard_shape,
    _rigid_xform_attributes,
    _shape_source_id,
)
from .model import PcbIpc2581ExportError, _StandardShape
from .view_features import LayerItem, placed, write_items
from .view_shapes import point, ring, slot_polygon, square_hole_polygon
from .view_step import CONTENT_ORDER, PadStack, Step, WrittenLayer
from .xml_writer import XmlText, attrs, escaped

# A placement of no motion, for a hole stated in the board frame.
_IDENTITY = GeomAffine2D(a=1.0, b=0.0, c=0.0, d=1.0, tx=0.0, ty=0.0)
_POSITIVE = ' polarity="POSITIVE"'
_NO_LINE = ' lineEnd="NONE" lineWidth="0" lineProperty="SOLID"'
# Copper roles: their lands join a padstack's plating.
_COPPER = frozenset({"conductor", "plane"})


def land_shape(land: FabLand) -> _StandardShape:
    """A land's standard shape in its own frame: a disk a circle, a capsule
    an oval, a rectangle (rounded or not) as itself, a chamfered rectangle
    or a region its contour."""

    shape = land.shape
    if isinstance(shape, GeomDisk2D):
        return _StandardShape("circle", 2 * shape.radius, 2 * shape.radius)
    if isinstance(shape, GeomRectangle2D):
        return _StandardShape("rectangle", shape.width, shape.height)
    if isinstance(shape, GeomCapsule2D):
        return _StandardShape("oval", shape.length, shape.width)
    if isinstance(shape, GeomRoundedRectangle2D):
        return _StandardShape(
            "rounded_rectangle", shape.width, shape.height, shape.radius
        )
    if isinstance(shape, GeomChamferedRectangle2D):
        return _planar_standard_shape(
            chamfered_rectangle_region(shape), str(land.source)
        )
    if isinstance(shape, GeomPlanarRegion):
        return _planar_standard_shape(shape, str(land.source))
    raise PcbIpc2581ExportError(
        "unsupported_land_geometry",
        f"land {land.source!r} uses {type(shape).__name__}",
    )


def land_centre(land: FabLand) -> Coordinate2D:
    """Where a land's standard shape is placed: its centre, a contour's
    origin."""

    shape = land.shape
    if isinstance(shape, GeomPlanarRegion):
        return placed(land.placement, Coordinate2D(0, 0))
    centre = getattr(shape, "center", None)
    if not isinstance(centre, Coordinate2D):
        raise PcbIpc2581ExportError(
            "unsupported_land_geometry",
            f"land {land.source!r} uses {type(shape).__name__}",
        )
    return placed(land.placement, centre)


def pin_shape(pin: FabPackagePin) -> tuple[_StandardShape, Coordinate2D]:
    """A package pin's standard shape and location in the package frame: a
    rectangle about its centre (a turned one's sides, its turn the pin's
    ``Xform``, ``pin_turn``), a contour at the origin; a pin that shows
    nothing a 0 x 0 rectangle at its anchor."""

    shape = pin.shape
    if isinstance(shape, UnsetType):
        anchor = Coordinate2D(round(pin.placement.tx), round(pin.placement.ty))
        return _StandardShape("rectangle", 0, 0), anchor
    if isinstance(shape, GeomRectangle2D):
        return _StandardShape("rectangle", shape.width, shape.height), shape.center
    if isinstance(shape, GeomPlanarRegion):
        turned = _turned_rectangle(shape)
        if turned is not None:
            return turned[0], turned[1]
        return _planar_standard_shape(shape, pin.name), Coordinate2D(0, 0)
    land = FabLand(kind="pad_land", shape=shape)
    return land_shape(land), land_centre(land)


# A ring's corners are whole nanometres: a turned rectangle's diagonals
# agree within this.
_CORNER_NM = 2


def pin_turn(pin: FabPackagePin) -> str | None:
    """The turn of a pin stated as a turned rectangle (its first edge's
    direction), as its ``Xform`` writes it: in degrees to a thousandth, the
    resolution Altium saves a pad's rotation in, which takes out the whole
    nanometre corners' rounding (AOD-073); None for any other pin, or one of
    no turn."""

    shape = pin.shape
    turned = _turned_rectangle(shape) if isinstance(shape, GeomPlanarRegion) else None
    if turned is None:
        return None
    rotation = round(turned[2] % 360.0, 3) % 360.0
    return None if rotation == 0.0 else _decimal_number(rotation)


def _turned_rectangle(
    region: GeomPlanarRegion,
) -> tuple[_StandardShape, Coordinate2D, float] | None:
    """A region of four straight sides and no holes whose diagonals are equal
    and bisect each other (a rectangle at any turn): its sides (the first
    edge's length, the second's) about its centre, and the first edge's
    direction in degrees; else None."""

    ring = region.outer
    if region.holes or len(ring.points) != 4:
        return None
    if not all(isinstance(segment, GeomPathSegmentLine) for segment in ring.segs):
        return None
    a, b, c, d = ((point.x, point.y) for point in ring.points)
    if (
        abs(math.dist(a, c) - math.dist(b, d)) > _CORNER_NM
        or math.dist((a[0] + c[0], a[1] + c[1]), (b[0] + d[0], b[1] + d[1]))
        > _CORNER_NM
    ):
        return None
    centre = Coordinate2D(round((a[0] + c[0]) / 2), round((a[1] + c[1]) / 2))
    sides = _StandardShape("rectangle", round(math.dist(a, b)), round(math.dist(b, c)))
    return sides, centre, math.degrees(math.atan2(b[1] - a[1], b[0] - a[0]))


def _location(x: int | float, y: int | float) -> str:
    return f' x="{_nm(x)}" y="{_nm(y)}"'


@dataclass
class StepWriter:
    """Writes one prepared step's elements with the document's identifiers;
    each item with no IPC-2581 form is left out and reported (``report``)."""

    step: Step
    ids: IdentifierSnapshot
    shapes: dict[int, _StandardShape]
    standoffs: FabNegativeStandoffs
    report: Callable[[str, FabSeverity, str, str | None, str | None], None]
    written: int = 0
    written_components: dict[str, tuple[str, str, str, int]] = field(
        default_factory=dict
    )
    _roles: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self._roles = {
            key: layer.role for layer in self.step.layers for key in layer.keys
        } | {layer.key: layer.role for layer in self.step.layers}

    def layer_id(self, key: str) -> str:
        return escaped(self.ids.get("layer", key))

    def guard(
        self,
        w: XmlText,
        source: str | None,
        key: str | None,
        write: Callable[[XmlText], None],
    ) -> None:
        """One item's elements; an item with no IPC-2581 form is left out
        and reported, and the rest of the document is written."""

        scratch = w.scratch()
        try:
            write(scratch)
        except PcbIpc2581ExportError as error:
            self.report(
                "ipc2581_feature_not_written",
                "error",
                f"{error.code}: {error.detail}",
                key,
                source,
            )
            return
        self.written += 1
        w.extend(scratch)

    # The step element.

    def write(self, w: XmlText, repeats: list[StepRepeatRow]) -> None:
        w.open("Step", attrs({"name": self.ids.get("step", self.step.key)}))
        self._padstacks(w)
        w.empty("Datum", ' x="0" y="0"')
        self._profile(w)
        for row in repeats:
            self._step_repeat(w, row)
        written = self._packages(w)
        for key, package_key, component in self.step.components:
            if package_key not in written:
                self.report(
                    "ipc2581_feature_not_written",
                    "error",
                    f"component {component.designator!r}: its package is not "
                    "written, so the component is left out",
                    None,
                    component.id,
                )
                continue
            self.guard(
                w,
                component.id,
                None,
                lambda out, k=key, g=package_key, c=component: self._component(
                    out, k, g, c
                ),
            )
        self._layer_features(w)
        w.close("Step")

    def _packages(self, w: XmlText) -> set[str]:
        """Each package, and the keys of those written: a component names
        only a package the document holds."""

        written: set[str] = set()
        for key, package in self.step.packages:
            before = self.written
            self.guard(
                w,
                package.id,
                None,
                lambda out, k=key, g=package: self._package(out, k, g),
            )
            if self.written > before:
                written.add(key)
        return written

    def _profile(self, w: XmlText) -> None:
        w.open("Profile")
        profile = self.step.profile
        if profile is None:
            # A board the view states no profile of: a polygon of no extent
            # at its origin, so the step stays valid; the view says why.
            w.open("Polygon")
            w.empty("PolyBegin", ' x="0" y="0"')
            w.empty("PolyStepSegment", ' x="0" y="0"')
            w.close("Polygon")
        else:
            ring(w, profile.outer, "Polygon")
            for cutout in profile.cutouts:
                ring(w, cutout.ring, "Cutout")
        w.close("Profile")

    def _step_repeat(self, w: XmlText, row: StepRepeatRow) -> None:
        w.empty(
            "StepRepeat",
            f' stepRef="{escaped(self.ids.get("step", row.step_key))}"'
            f' x="{_nm(row.x_nm)}" y="{_nm(row.y_nm)}" nx="{row.nx}" ny="{row.ny}"'
            f' dx="{_nm(row.dx_nm)}" dy="{_nm(row.dy_nm)}" angle="{row.angle}"'
            f' mirror="{xml_boolean(row.mirror)}"',
        )

    # Padstacks.

    def _pin_refs(self) -> dict[str, str]:
        """Each owner's ``PinRef`` attributes: its component and its package
        pin, by the pin's name."""

        packages = dict(self.step.packages)
        found: dict[str, str] = {}
        step = self.step
        for key, package_key, component in step.components:
            if package_key not in packages:
                continue
            ref = self.ids.get("component", step.scoped(key))
            category = f"pin:{step.scoped(package_key)}"
            for pin in component.pins:
                if isinstance(pin.owner, str):
                    found[pin.owner] = attrs(
                        {"componentRef": ref, "pin": self._pin_id(category, pin.name)}
                    )
        return found

    def _pin_id(self, category: str, name: str) -> str:
        """A component pin's package pin, by its name; a name its package
        has no pin of is written as it is."""

        return self.ids.values.get((category, name), qualified_name(name))

    def _padstacks(self, w: XmlText) -> None:
        pins = self._pin_refs()
        for ordinal, stack in enumerate(self.step.padstacks, start=1):
            self.guard(
                w,
                stack.source,
                None,
                lambda out, o=ordinal, s=stack: self._padstack(
                    out, s, o, pins.get(s.source)
                ),
            )

    def _padstack(
        self, w: XmlText, stack: PadStack, ordinal: int, pin: str | None
    ) -> None:
        net = attrs({"net": self.ids.get("net", stack.net)}) if stack.net else ""
        w.open("PadStack", net)
        hole = stack.hole
        if hole is not None and isinstance(hole.shape, GeomDisk2D):
            self._layer_hole(w, stack, hole, ordinal)
        for key, land in stack.lands:
            shape = self.shapes.get(id(land))
            if shape is not None:
                self._layer_pad(w, key, land, shape, pin)
        w.close("PadStack")

    def _layer_pad(
        self,
        w: XmlText,
        key: str,
        land: FabLand,
        shape: _StandardShape,
        pin: str | None,
    ) -> None:
        location = land_centre(land)
        w.open("LayerPad", f' layerRef="{self.layer_id(key)}"')
        placement = land.placement
        if not isinstance(placement, UnsetType):
            xform = _rigid_xform_attributes(placement, str(land.source))
            if xform:
                w.empty("Xform", attrs(xform))
        w.empty("Location", _location(location.x, location.y))
        identifier = escaped(self.ids.get("shape", _shape_source_id(shape)))
        w.empty("StandardPrimitiveRef", f' id="{identifier}"')
        if pin is not None:
            w.empty("PinRef", pin)
        w.close("LayerPad")

    def _span(self, hole: FabHole) -> tuple[str, str] | None:
        for pair in self.step.view.drill_pairs():
            if pair.id == hole.drill_pair:
                return pair.span_keys
        return None

    def _layer_hole(
        self, w: XmlText, stack: PadStack, hole: FabHole, ordinal: int
    ) -> None:
        shape = hole.shape
        assert isinstance(shape, GeomDisk2D)
        centre = placed(hole.placement, shape.center)
        minus, plus = _tolerance(hole)
        w.open(
            "LayerHole",
            f' name="HOLE_{ordinal}" diameter="{_nm(2 * shape.radius)}"'
            f' platingStatus="{self._plating(stack, hole)}" plusTol="{plus}"'
            f' minusTol="{minus}" x="{_nm(centre.x)}" y="{_nm(centre.y)}"',
        )
        span = self._span(hole)
        if span is not None:
            w.empty(
                "Span",
                f' fromLayer="{self.layer_id(span[0])}"'
                f' toLayer="{self.layer_id(span[1])}"',
            )
        w.close("LayerHole")

    def _plating(self, stack: PadStack, hole: FabHole) -> str:
        """``VIA`` for a hole whose copper lands are all a via's; else
        plated or not, as the hole is."""

        kinds = {
            land.kind for key, land in stack.lands if self._roles.get(key) in _COPPER
        }
        if kinds == {"via_land"}:
            return "VIA"
        if kinds - {"pad_land"}:
            raise PcbIpc2581ExportError(
                "inconsistent_padstack_kind",
                f"hole {hole.id!r} has inconsistent land kinds",
            )
        return "PLATED" if hole.plated else "NONPLATED"

    # Packages and components.

    def _package(self, w: XmlText, key: str, package: FabPackage) -> None:
        scoped = self.step.scoped(key)
        points = _outline_points(package)
        w.open(
            "Package",
            attrs(
                {
                    "name": self.ids.get("package", scoped),
                    "type": "OTHER",
                    "pinOneOrientation": "LOWER_LEFT",
                    "height": _nm(package.height),
                }
            ),
        )
        w.open("Outline")
        w.open("Polygon")
        w.empty("PolyBegin", point(*points[0]))
        for x, y in points[1:]:
            w.empty("PolyStepSegment", point(x, y))
        w.close("Polygon")
        w.empty("LineDesc", _NO_LINE)
        w.close("Outline")
        thru = self._thru_pins(key)
        for index, pin in enumerate(package.pins):
            self._package_pin(w, scoped, pin, index in thru)
        w.close("Package")

    def _thru_pins(self, package_key: str) -> set[int]:
        """The pins of a package's first component whose owner has a hole or
        a package pad: written as through-hole pins."""

        for _, key, component in self.step.components:
            if key == package_key:
                return {
                    pin.package_pin
                    for pin in component.pins
                    if isinstance(pin.owner, str) and pin.owner in self.step.thru
                }
        return set()

    def _package_pin(
        self, w: XmlText, scoped: str, pin: FabPackagePin, thru: bool
    ) -> None:
        number = escaped(self.ids.get(f"pin:{scoped}", pin.name))
        shape, location = pin_shape(pin)
        w.open(
            "Pin",
            f' number="{number}" name="{number}"'
            f' type="{"THRU" if thru else "SURFACE"}" electricalType="ELECTRICAL"'
            ' mountType="SURFACE_MOUNT_PIN"',
        )
        turn = pin_turn(pin)
        if turn is not None:
            w.empty("Xform", f' rotation="{turn}"')
        w.empty("Location", _location(location.x, location.y))
        identifier = escaped(self.ids.get("shape", _shape_source_id(shape)))
        w.empty("StandardPrimitiveRef", f' id="{identifier}"')
        w.close("Pin")

    def _component(
        self, w: XmlText, key: str, package_key: str, component: FabComponent
    ) -> None:
        layer = component.placement_layer
        layer_key = (
            layer
            if isinstance(layer, str)
            else ("TOP" if component.side == "top" else "BOTTOM")
        )
        standoff = (
            component.standoff
            if self.standoffs == "as_saved"
            else max(0, component.standoff)
        )
        placement = component.placement
        ref_des = self.ids.get("component", self.step.scoped(key))
        package_ref = self.ids.get("package", self.step.scoped(package_key))
        layer_ref = self.ids.get("layer", layer_key)
        w.open(
            "Component",
            attrs(
                {
                    "refDes": ref_des,
                    "packageRef": package_ref,
                    "part": component.footprint,
                    "layerRef": layer_ref,
                    "mountType": "OTHER",
                    "weight": "0",
                    "height": _nm(component.height),
                    "standoff": _nm(standoff),
                }
            ),
        )
        xform = _placement_xform_attributes(placement, component.id)
        if xform:
            w.empty("Xform", attrs(xform))
        w.empty("Location", _location(placement.tx, placement.ty))
        w.close("Component")
        self.written_components[component.id] = (
            ref_des,
            package_ref,
            layer_ref,
            len(component.pins),
        )

    # Layer features.

    def _layer_features(self, w: XmlText) -> None:
        for role in CONTENT_ORDER:
            for layer in self.step.written(role):
                items = self.step.features.get(layer.key, ())
                if role in _COPPER:
                    self._copper_feature(w, layer, items)
                elif role in ("silkscreen", "document", "assembly"):
                    self._legend_feature(w, layer, items)
                elif items:
                    self._aperture_feature(w, layer, items)

    def _write(
        self,
        w: XmlText,
        layer: WrittenLayer,
        items: list[LayerItem],
        rect_fills: Callable[[FabArea | FabLand], bool],
    ) -> None:
        def guard(
            out: XmlText, item: LayerItem, write: Callable[[XmlText], None]
        ) -> None:
            self.guard(out, _source(item), layer.key, write)

        def note(
            code: str, severity: FabSeverity, message: str, item: LayerItem
        ) -> None:
            self.report(code, severity, message, layer.key, _source(item))

        write_items(w, items, rect_fills=rect_fills, guard=guard, note=note)

    def _net_sets(
        self,
        w: XmlText,
        layer: WrittenLayer,
        items: tuple[LayerItem, ...],
        rect_fills: Callable[[FabArea | FabLand], bool],
    ) -> None:
        """A ``Set`` per net, a net's items in it."""

        for net, group in self._net_groups(items).items():
            attributes = _POSITIVE
            if net is not None:
                attributes += f' net="{escaped(self.ids.get("net", net))}"'
            w.open("Set", attributes)
            self._write(w, layer, group, rect_fills)
            w.close("Set")

    def _copper_feature(
        self, w: XmlText, layer: WrittenLayer, items: tuple[LayerItem, ...]
    ) -> None:
        cavities = self.step.cavities.get(layer.key, ())
        if not items and not cavities:
            return
        w.open("LayerFeature", f' layerRef="{self.layer_id(layer.key)}"')
        self._net_sets(w, layer, items, _copper_fill)
        for ordinal, stack in cavities:
            w.open("Set")
            self.guard(
                w,
                stack.source,
                layer.key,
                lambda out, o=ordinal, s=stack: self._cavity(out, s, o),
            )
            w.close("Set")
        w.close("LayerFeature")

    def _legend_feature(
        self, w: XmlText, layer: WrittenLayer, items: tuple[LayerItem, ...]
    ) -> None:
        if not items:
            return
        w.open("LayerFeature", f' layerRef="{self.layer_id(layer.key)}"')
        w.open("Set", _POSITIVE)
        self._write(w, layer, list(items), _no_fill)
        w.close("Set")
        w.close("LayerFeature")

    def _aperture_feature(
        self, w: XmlText, layer: WrittenLayer, items: tuple[LayerItem, ...]
    ) -> None:
        w.open("LayerFeature", f' layerRef="{self.layer_id(layer.key)}"')
        self._net_sets(w, layer, items, _aperture_fill)
        w.close("LayerFeature")

    def _net_groups(
        self, items: tuple[LayerItem, ...]
    ) -> dict[str | None, list[LayerItem]]:
        grouped: dict[str | None, list[LayerItem]] = {}
        for item in items:
            net = item.net if isinstance(item.net, str) and item.net.strip() else None
            grouped.setdefault(net, []).append(item)
        return written_net_groups(grouped, self.ids)

    def _cavity(self, w: XmlText, stack: PadStack, ordinal: int) -> None:
        hole = stack.hole
        assert hole is not None
        minus, plus = _tolerance(hole)
        w.open(
            "SlotCavity",
            f' name="SLOT_{ordinal}" platingStatus="{self._plating(stack, hole)}"'
            f' plusTol="{plus}" minusTol="{minus}"',
        )
        w.open("Outline")
        _write_cavity(w, hole)
        w.empty("LineDesc", _NO_LINE)
        w.close("Outline")
        w.close("SlotCavity")


def _source(item: LayerItem) -> str | None:
    return item.source if isinstance(item.source, str) else None


def _copper_fill(item: FabArea | FabLand) -> bool:
    return item.kind == "fill"


def _aperture_fill(item: FabArea | FabLand) -> bool:
    return item.kind in ("solder_mask_fill", "paste_fill") and isinstance(
        item.net, UnsetType
    )


def _no_fill(item: FabArea | FabLand) -> bool:
    return False


def _tolerance(hole: FabHole) -> tuple[str, str]:
    """A hole's minus and plus tolerances; 0 where it states none."""

    tolerance = hole.tolerance
    if isinstance(tolerance, UnsetType):
        return "0", "0"
    return _nm(tolerance.minus), _nm(tolerance.plus)


def _write_cavity(w: XmlText, hole: FabHole) -> None:
    """A slot's outline: its cavity ring where the view states one
    (``outline_arcs: altium_chords``), else its capsule or rectangle."""

    placement = hole.placement
    transform = placement if not isinstance(placement, UnsetType) else _IDENTITY
    if not isinstance(hole.cavity, UnsetType):
        ring(w, hole.cavity, "Polygon", transform)
        return
    shape = hole.shape
    if isinstance(shape, GeomCapsule2D):
        slot_polygon(w, shape, transform, hole.id)
    elif isinstance(shape, GeomRectangle2D):
        square_hole_polygon(w, shape, transform)
    else:
        raise PcbIpc2581ExportError(
            "unsupported_hole_geometry",
            f"hole {hole.id!r} uses {type(shape).__name__}",
        )


def _outline_points(package: FabPackage) -> list[tuple[int, int]]:
    """A package's outline, closed: its own of lines, else the box of its
    pins' shapes."""

    region = package.outline
    if not isinstance(region, UnsetType):
        return _region_points(package.id, region)
    bounds = [box for pin in package.pins for box in _pin_bounds(pin)]
    if not bounds:
        raise PcbIpc2581ExportError(
            "unsupported_package_outline", f"{package.id} has no pins or outline"
        )
    left, bottom, right, top = _box(bounds)
    if left >= right or bottom >= top:
        raise PcbIpc2581ExportError(
            "unsupported_package_outline", "pin envelope is degenerate"
        )
    return [(left, bottom), (left, top), (right, top), (right, bottom), (left, bottom)]


def _box(bounds: list[tuple[int, int, int, int]]) -> tuple[int, int, int, int]:
    """The box holding every box of ``bounds``."""

    lefts, bottoms, rights, tops = zip(*bounds, strict=True)
    return min(lefts), min(bottoms), max(rights), max(tops)


def _region_points(name: str, region: GeomPlanarRegion) -> list[tuple[int, int]]:
    """A package's own outline, closed; one of lines only."""

    if not all(isinstance(seg, GeomPathSegmentLine) for seg in region.outer.segs):
        raise PcbIpc2581ExportError(
            "unsupported_package_outline", f"{name} outline needs lines"
        )
    points = [(p.x, p.y) for p in region.outer.points]
    if len(points) < 3:
        raise PcbIpc2581ExportError(
            "unsupported_package_outline", f"{name} outline is degenerate"
        )
    return [*points, points[0]]


def _pin_bounds(pin: FabPackagePin) -> Iterator[tuple[int, int, int, int]]:
    """The box of a package pin's shape in the package frame."""

    if isinstance(pin.shape, GeomPlanarRegion):
        xs = [point.x for point in pin.shape.outer.points]
        ys = [point.y for point in pin.shape.outer.points]
        yield min(xs), min(ys), max(xs), max(ys)
        return
    shape, location = pin_shape(pin)
    half_x, half_y = shape.width_nm / 2, shape.height_nm / 2
    yield (
        math.floor(location.x - half_x),
        math.floor(location.y - half_y),
        math.ceil(location.x + half_x),
        math.ceil(location.y + half_y),
    )


def shape_id(shape: _StandardShape) -> str:
    """A standard shape's registry source (``format_geometry._shape_source_id``)."""

    return _shape_source_id(shape)


def layer_row(ids: IdentifierSnapshot, layer: WrittenLayer) -> dict[str, str]:
    """A ``Layer`` declaration's attributes."""

    return {
        "name": ids.get("layer", layer.key),
        "layerFunction": layer.function,
        "side": layer.side,
        "polarity": "POSITIVE",
    }


def stackup_group(w: XmlText, ids: IdentifierSnapshot, step: Step) -> None:
    """A step's ``StackupGroup``: each physical layer it declares, in the
    matrix order, as thick as its stackup row (0 where none lists it)."""

    rows = step.stackup.rows if step.stackup is not None else ()
    thickness = {
        row.layer_key: row.thickness for row in rows if isinstance(row.layer_key, str)
    }
    total = step.stackup.thickness if step.stackup is not None else 0
    name = qualified_name(f"{ids.get('step', step.key)}_AllStackupLayers")
    w.open(
        "StackupGroup",
        f' name="{escaped(name)}" thickness="{_nm(total)}" tolPlus="0" tolMinus="0"',
    )
    physical = [
        layer for layer in step.layers if layer.role not in ("document", "assembly")
    ]
    for sequence, layer in enumerate(physical, start=1):
        w.empty(
            "StackupLayer",
            f' layerOrGroupRef="{escaped(ids.get("layer", layer.key))}"'
            f' thickness="{_nm(thickness.get(layer.key, 0))}" tolPlus="0"'
            f' tolMinus="0" sequence="{sequence}"',
        )
    w.close("StackupGroup")


def content_layers(step: Step) -> list[str]:
    """The layer keys a step's content names: its copper, then each overlay,
    mask and paste layer it writes anything on."""

    landed = {key for stack in step.padstacks for key, _ in stack.lands}
    keys: list[str] = []
    for role in CONTENT_ORDER:
        for layer in step.written(role):
            if role in _COPPER or step.features.get(layer.key) or layer.key in landed:
                keys.append(layer.key)
    return keys


__all__ = [
    "StepWriter",
    "content_layers",
    "land_centre",
    "land_shape",
    "layer_row",
    "pin_shape",
    "shape_id",
    "stackup_group",
]
