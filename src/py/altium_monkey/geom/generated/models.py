"""Generated strict msgspec bindings. Do not edit."""

from __future__ import annotations

from typing import Annotated, ClassVar, Literal, NamedTuple

from msgspec import Meta, Struct, field

from altium_monkey.geom.generated_support import GeneratedGeomModel

class GeomPoint2D(NamedTuple):
    x: int
    y: int

def _geom_coordinate_int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("Geom coordinates must be integers")
    if not -(2**63) <= value <= (2**63) - 1:
        raise ValueError("Geom coordinate is outside signed int64 range")
    return value

def _geom_point_pair(value: object) -> GeomPoint2D:
    # A point built in process is trusted; decoding converts and checks
    # the lists it reads, and the codec validates at the boundary.
    if type(value) is GeomPoint2D:
        return value
    if isinstance(value, (list, tuple)) and len(value) == 2:
        return GeomPoint2D(_geom_coordinate_int(value[0]), _geom_coordinate_int(value[1]))
    return GeomPoint2D(_geom_coordinate_int(getattr(value, "x")), _geom_coordinate_int(getattr(value, "y")))

type CoordinateInt64 = Annotated[int, Meta(description="Signed 64-bit integer coordinate in the unit declared by the owning domain.", ge=-9223372036854775808, le=9223372036854775807, extra={"x-wn-logical-type": "coordinate_int64"})]

type FiniteFloat64 = Annotated[float, Meta(description="Finite IEEE-754 double represented by a JSON number.", extra={"x-wn-logical-type": "finite_float64"})]

type GeomArea2D = Annotated[GeomAnnulus2D | GeomDisk2D | GeomRectangle2D | GeomCapsule2D | GeomRoundedRectangle2D | GeomChamferedRectangle2D | GeomTrapezoid2D | GeomPlanarRegion, Meta(description="Closed set of filled 2D area values.")]

type GeomDirection2D = Annotated[Literal["cw", "ccw"], Meta(description="Directed traversal in the canonical +Y-up plane.")]

type GeomPathSegment2D = Annotated[GeomPathSegmentLine | GeomPathSegmentCircularArc | GeomPathSegmentCircularArcByRadius | GeomPathSegmentEllipticalArc | GeomPathSegmentBezier, Meta(description="Strict topology segment union with one discriminator per payload shape.")]

type GeomRectangleCorner = Annotated[Literal["upper_left", "upper_right", "lower_right", "lower_left"], Meta(description="Selected corner of a chamfered rectangle.")]

type GeomSweptPathCap = Annotated[Literal["round", "butt", "square"], Meta(description="Swept-path end-cap rule.")]

type GeomSweptPathJoin = Annotated[Literal["round", "miter", "bevel"], Meta(description="Swept-path join rule.")]

type GeomValue = Annotated[GeomAffine2D | GeomArea2D | GeomArc2D | GeomBounds2D | GeomCircle2D | GeomEllipse2D | GeomEllipticalArc2D | GeomInfLine2D | GeomPath2D | GeomRing2D | GeomSweptPath2D, Meta(description="Schema-bundle projection entry point for every tagged Geom composed value.")]

type InfiniteLineAngleDegrees = Annotated[float, Meta(description="Canonical undirected infinite-line angle.", ge=0, lt=180, extra={"x-wn-logical-type": "finite_float64"})]

type NonnegativeInt64 = Annotated[int, Meta(description="Nonnegative signed 64-bit dimension.", le=9223372036854775807, ge=0)]

type PositiveInt64 = Annotated[int, Meta(description="Positive signed 64-bit dimension.", le=9223372036854775807, gt=0)]

type RotationDegrees = Annotated[float, Meta(description="Canonical finite rotation in degrees.", ge=0, lt=360, extra={"x-wn-logical-type": "finite_float64"})]

type StartAngleDegrees = Annotated[float, Meta(description="Canonical finite start angle in degrees.", ge=0, lt=360, extra={"x-wn-logical-type": "finite_float64"})]

type SweepAngleDegrees = Annotated[float, Meta(description="Signed finite sweep in degrees; model operations reject zero.", ge=-360, le=360, extra={"x-wn-logical-type": "finite_float64"})]

class Coordinate2D(GeneratedGeomModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=False, omit_defaults=True):
    """Canonical object-form 2D coordinate."""
    x: CoordinateInt64
    y: CoordinateInt64

    @classmethod
    def from_mm(cls, x_mm: float, y_mm: float) -> "Coordinate2D":
        return cls(round(x_mm * 1_000_000), round(y_mm * 1_000_000))

    @classmethod
    def from_mils(cls, x_mils: float, y_mils: float) -> "Coordinate2D":
        return cls(round(x_mils * 25_400), round(y_mils * 25_400))

    @classmethod
    def from_inch(cls, x_inch: float, y_inch: float) -> "Coordinate2D":
        return cls(round(x_inch * 25_400_000), round(y_inch * 25_400_000))

    @property
    def x_mm(self) -> float:
        return self.x / 1_000_000

    @property
    def y_mm(self) -> float:
        return self.y / 1_000_000

    @property
    def x_mils(self) -> float:
        return self.x / 25_400

    @property
    def y_mils(self) -> float:
        return self.y / 25_400

    @property
    def x_inch(self) -> float:
        return self.x / 25_400_000

    @property
    def y_inch(self) -> float:
        return self.y / 25_400_000

    def to_mm(self) -> tuple[float, float]:
        return (self.x_mm, self.y_mm)

    def to_mils(self) -> tuple[float, float]:
        return (self.x_mils, self.y_mils)

    def to_inch(self) -> tuple[float, float]:
        return (self.x_inch, self.y_inch)

    def to_point_json(self) -> list[int]:
        return [self.x, self.y]

class GeomAffine2D(GeneratedGeomModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=False, omit_defaults=True, tag="geom.affine2d", tag_field="type"):
    """Affine 2D transform in the canonical column-vector coefficient form."""
    TYPE: ClassVar[str] = "geom.affine2d"
    a: FiniteFloat64
    b: FiniteFloat64
    c: FiniteFloat64
    d: FiniteFloat64
    tx: FiniteFloat64
    ty: FiniteFloat64

    @classmethod
    def identity(cls) -> "GeomAffine2D":
        return cls(1.0, 0.0, 0.0, 1.0, 0.0, 0.0)

    @classmethod
    def translation(cls, tx: float, ty: float) -> "GeomAffine2D":
        return cls(1.0, 0.0, 0.0, 1.0, float(tx), float(ty))

    @classmethod
    def scale(cls, sx: float, sy: float) -> "GeomAffine2D":
        return cls(float(sx), 0.0, 0.0, float(sy), 0.0, 0.0)

    @classmethod
    def rot_deg(cls, angle_deg: float) -> "GeomAffine2D":
        from altium_monkey.geom.affine_semantic_kernel import affine_rotation_degrees
        return affine_rotation_degrees(angle_deg)

    def compose(self, child: "GeomAffine2D") -> "GeomAffine2D":
        from altium_monkey.geom.affine_semantic_kernel import affine_compose
        return affine_compose(self, child)

    def apply_to_point(self, point: Coordinate2D) -> Coordinate2D:
        from altium_monkey.geom.affine_semantic_kernel import affine_transform_point
        return affine_transform_point(self, point)

class GeomAnnulus2D(GeneratedGeomModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=False, omit_defaults=True, tag="geom.annulus2d", tag_field="type"):
    """Filled annulus."""
    TYPE: ClassVar[str] = "geom.annulus2d"
    center: Coordinate2D
    inner_radius: NonnegativeInt64
    outer_radius: PositiveInt64

class GeomArc2D(GeneratedGeomModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=False, omit_defaults=True, tag="geom.arc2d", tag_field="type"):
    """Center-parametric analytic circular or elliptical arc."""
    TYPE: ClassVar[str] = "geom.arc2d"
    center: Coordinate2D
    rx: PositiveInt64
    ry: PositiveInt64
    start_angle: StartAngleDegrees
    sweep_angle: SweepAngleDegrees
    x_rot: RotationDegrees

class GeomBounds2D(GeneratedGeomModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=False, omit_defaults=True, tag="geom.bounds2d", tag_field="type"):
    """Axis-aligned 2D bounds."""
    TYPE: ClassVar[str] = "geom.bounds2d"
    min: Coordinate2D
    max: Coordinate2D

    @classmethod
    def from_extents(cls, min_x: int, min_y: int, max_x: int, max_y: int) -> "GeomBounds2D":
        return cls(Coordinate2D(min_x, min_y), Coordinate2D(max_x, max_y))

    @property
    def min_x(self) -> int:
        return self.min.x

    @property
    def min_y(self) -> int:
        return self.min.y

    @property
    def max_x(self) -> int:
        return self.max.x

    @property
    def max_y(self) -> int:
        return self.max.y

    @property
    def width(self) -> int:
        return self.max.x - self.min.x

    @property
    def height(self) -> int:
        return self.max.y - self.min.y

    @property
    def center(self) -> Coordinate2D:
        return Coordinate2D((self.min.x + self.max.x) // 2, (self.min.y + self.max.y) // 2)

class GeomCapsule2D(GeneratedGeomModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=False, omit_defaults=True, tag="geom.capsule2d", tag_field="type"):
    """Filled capsule with total length greater than width."""
    TYPE: ClassVar[str] = "geom.capsule2d"
    center: Coordinate2D
    length: PositiveInt64
    width: PositiveInt64

class GeomChamferedRectangle2D(GeneratedGeomModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=False, omit_defaults=True, tag="geom.chamfered_rectangle2d", tag_field="type"):
    """Filled rectangle with selected equal chamfers."""
    TYPE: ClassVar[str] = "geom.chamfered_rectangle2d"
    center: Coordinate2D
    width: PositiveInt64
    height: PositiveInt64
    chamfer: PositiveInt64
    corners: Annotated[list[GeomRectangleCorner], Meta(min_length=1, max_length=4)]

    def __post_init__(self) -> None:
        if len(set(self.corners)) != len(self.corners):
            raise ValueError("GeomChamferedRectangle2D corners must be unique")

class GeomCircle2D(GeneratedGeomModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=False, omit_defaults=True, tag="geom.circle2d", tag_field="type"):
    """Outline circle."""
    TYPE: ClassVar[str] = "geom.circle2d"
    center: Coordinate2D
    radius: PositiveInt64

class GeomDisk2D(GeneratedGeomModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=False, omit_defaults=True, tag="geom.disk2d", tag_field="type"):
    """Filled disk."""
    TYPE: ClassVar[str] = "geom.disk2d"
    center: Coordinate2D
    radius: PositiveInt64

class GeomEllipse2D(GeneratedGeomModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=False, omit_defaults=True, tag="geom.ellipse2d", tag_field="type"):
    """Full analytic ellipse."""
    TYPE: ClassVar[str] = "geom.ellipse2d"
    center: Coordinate2D
    rx: PositiveInt64
    ry: PositiveInt64
    x_rot: RotationDegrees

class GeomEllipticalArc2D(GeneratedGeomModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=False, omit_defaults=True, tag="geom.elliptical_arc2d", tag_field="type"):
    """Standalone endpoint-authored elliptical arc."""
    TYPE: ClassVar[str] = "geom.elliptical_arc2d"
    start: Coordinate2D
    end: Coordinate2D
    rx: PositiveInt64
    ry: PositiveInt64
    x_rot: RotationDegrees
    direction: GeomDirection2D
    major_arc: bool

class GeomInfLine2D(GeneratedGeomModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=False, omit_defaults=True, tag="geom.inf_line2d", tag_field="type"):
    """Infinite analytic line."""
    TYPE: ClassVar[str] = "geom.inf_line2d"
    anchor: Coordinate2D
    angle_deg: InfiniteLineAngleDegrees

class GeomPath2D(GeneratedGeomModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=False, omit_defaults=True, tag="geom.path2d", tag_field="type"):
    """Open topology-first path."""
    TYPE: ClassVar[str] = "geom.path2d"
    points: Annotated[list[GeomPoint2D], Meta(min_length=2)]
    segs: Annotated[list[GeomPathSegment2D], Meta(min_length=1)]

    def __post_init__(self) -> None:
        self.points = [_geom_point_pair(point) for point in self.points]

    @classmethod
    def from_points(cls, points: list[object]) -> "GeomPath2D":
        pairs = [_geom_point_pair(point) for point in points]
        if len(pairs) < 2:
            raise ValueError("GeomPath2D requires at least 2 distinct points")
        count = len(pairs) - 1
        return cls(points=pairs, segs=[GeomPathSegmentLine() for _ in range(count)])

class GeomPathSegmentBezier(GeneratedGeomModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=False, omit_defaults=True, tag="bezier", tag_field="kind"):
    """Quadratic or cubic Bezier segment."""
    kind: ClassVar[str] = "bezier"
    control_points: Annotated[list[GeomPoint2D], Meta(min_length=1, max_length=2)]

    def __post_init__(self) -> None:
        self.control_points = [_geom_point_pair(point) for point in self.control_points]

class GeomPathSegmentCircularArc(GeneratedGeomModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=False, omit_defaults=True, tag="circular_arc", tag_field="kind"):
    """Center-authored circular segment."""
    kind: ClassVar[str] = "circular_arc"
    center: GeomPoint2D
    direction: GeomDirection2D
    major_arc: bool

    def __post_init__(self) -> None:
        self.center = _geom_point_pair(self.center)

class GeomPathSegmentCircularArcByRadius(GeneratedGeomModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=False, omit_defaults=True, tag="circular_arc_by_radius", tag_field="kind"):
    """Endpoint/radius-authored circular segment."""
    kind: ClassVar[str] = "circular_arc_by_radius"
    radius: PositiveInt64
    direction: GeomDirection2D
    major_arc: bool

class GeomPathSegmentEllipticalArc(GeneratedGeomModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=False, omit_defaults=True, tag="elliptical_arc", tag_field="kind"):
    """Endpoint-authored elliptical segment resolved with the SVG 2 algorithm."""
    kind: ClassVar[str] = "elliptical_arc"
    rx: PositiveInt64
    ry: PositiveInt64
    x_rot: RotationDegrees
    direction: GeomDirection2D
    major_arc: bool

class GeomPathSegmentLine(GeneratedGeomModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=False, omit_defaults=True, tag="line", tag_field="kind"):
    """Straight segment whose endpoints are owned by the parent path or ring."""
    kind: ClassVar[str] = "line"
    pass

class GeomPlanarRegion(GeneratedGeomModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=False, omit_defaults=True, tag="geom.region", tag_field="type"):
    """Filled planar region with canonical outer/hole winding."""
    TYPE: ClassVar[str] = "geom.region"
    outer: GeomRing2D
    holes: Annotated[list[GeomRing2D], Meta(min_length=1)] = field(default_factory=list)

class GeomRectangle2D(GeneratedGeomModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=False, omit_defaults=True, tag="geom.rect2d", tag_field="type"):
    """Filled axis-aligned rectangle."""
    TYPE: ClassVar[str] = "geom.rect2d"
    center: Coordinate2D
    width: PositiveInt64
    height: PositiveInt64

class GeomRing2D(GeneratedGeomModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=False, omit_defaults=True, tag="geom.ring2d", tag_field="type"):
    """Closed topology-first ring."""
    TYPE: ClassVar[str] = "geom.ring2d"
    points: Annotated[list[GeomPoint2D], Meta(min_length=2)]
    segs: Annotated[list[GeomPathSegment2D], Meta(min_length=2)]

    def __post_init__(self) -> None:
        self.points = [_geom_point_pair(point) for point in self.points]

    @classmethod
    def from_points(cls, points: list[object]) -> "GeomRing2D":
        pairs = [_geom_point_pair(point) for point in points]
        if len(pairs) > 1 and pairs[0] == pairs[-1]:
            pairs.pop()
        if len(pairs) < 3:
            raise ValueError("GeomRing2D requires at least 3 distinct points")
        count = len(pairs)
        return cls(points=pairs, segs=[GeomPathSegmentLine() for _ in range(count)])

class GeomRoundedRectangle2D(GeneratedGeomModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=False, omit_defaults=True, tag="geom.rounded_rectangle2d", tag_field="type"):
    """Filled rounded rectangle."""
    TYPE: ClassVar[str] = "geom.rounded_rectangle2d"
    center: Coordinate2D
    width: PositiveInt64
    height: PositiveInt64
    radius: PositiveInt64

class GeomSweptPath2D(GeneratedGeomModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=False, omit_defaults=True, tag="geom.sweep2d", tag_field="type"):
    """Filled area swept around an open path centerline."""
    TYPE: ClassVar[str] = "geom.sweep2d"
    path: GeomPath2D
    width: PositiveInt64
    cap: GeomSweptPathCap
    join: GeomSweptPathJoin

class GeomTrapezoid2D(GeneratedGeomModel, Struct, forbid_unknown_fields=True, frozen=False, kw_only=False, omit_defaults=True, tag="geom.trapezoid2d", tag_field="type"):
    """Filled axis-aligned trapezoid parameterized by one taper delta."""
    TYPE: ClassVar[str] = "geom.trapezoid2d"
    center: Coordinate2D
    width: PositiveInt64
    height: PositiveInt64
    delta_x: CoordinateInt64
    delta_y: CoordinateInt64

WN_MODEL_OPS: dict[str, tuple[object, ...]] = {
}

WN_SCHEMA_ROOTS: dict[object, str] = {
    GeomValue: "urn:dm:schema:geom.a0",
}

__all__ = ("GeomPoint2D", "CoordinateInt64", "FiniteFloat64", "Coordinate2D", "GeomAffine2D", "GeomAnnulus2D", "GeomArc2D", "GeomArea2D", "GeomBounds2D", "GeomCapsule2D", "GeomChamferedRectangle2D", "GeomCircle2D", "GeomDirection2D", "GeomDisk2D", "GeomEllipse2D", "GeomEllipticalArc2D", "GeomInfLine2D", "GeomPath2D", "GeomPathSegment2D", "GeomPathSegmentBezier", "GeomPathSegmentCircularArc", "GeomPathSegmentCircularArcByRadius", "GeomPathSegmentEllipticalArc", "GeomPathSegmentLine", "GeomPlanarRegion", "GeomRectangle2D", "GeomRectangleCorner", "GeomRing2D", "GeomRoundedRectangle2D", "GeomSweptPath2D", "GeomSweptPathCap", "GeomSweptPathJoin", "GeomTrapezoid2D", "GeomValue", "InfiniteLineAngleDegrees", "NonnegativeInt64", "PositiveInt64", "RotationDegrees", "StartAngleDegrees", "SweepAngleDegrees", "WN_MODEL_OPS", "WN_SCHEMA_ROOTS",)
