"""
Altium PCB Polygon Record (Polygon Pour)

Parse polygon pour definitions from Polygons6/Data stream.

Polygons are stored as:
- Outline vertices (VX0-VXn, VY0-VYn)
- Arc/curve information (KIND, CX, CY, EA, SA, R for curved segments)
- Pour settings (track width, thermal relief, etc.)

The polygon definition is NOT rendered - it's just the outline and settings.
The actual rendered copper is stored in ShapeBasedRegions6/Data (binary).
"""

import logging
from dataclasses import dataclass, field
from typing import Any, TYPE_CHECKING

from .altium_pcb_layer_ref import PcbLayerRef
from .altium_pcb_property_helpers import parse_pcb_int_token
from .altium_pcb_stream_helpers import format_bool_text
from .altium_pcb_text_codec import (
    decode_pcb_code_unit_list,
    encode_pcb_code_unit_list,
)

if TYPE_CHECKING:
    pass

log = logging.getLogger(__name__)


def _record_int(record: dict[str, Any], key: str, default: int) -> int:
    value = parse_pcb_int_token(record.get(key, ""))
    return default if value is None else value


@dataclass
class PcbPolygonVertex:
    """
    Single vertex in polygon outline or cutout.
    """

    x_mils: float
    y_mils: float
    kind: int = 0  # 0=line, 1=arc (to next vertex)
    radius_mils: float = 0.0  # Arc radius if kind=1
    start_angle: float = 0.0  # Arc start angle (degrees)
    end_angle: float = 0.0  # Arc end angle (degrees)
    center_x_mils: float = 0.0
    center_y_mils: float = 0.0
    has_center: bool = False


@dataclass
class AltiumPcbPolygon:
    """
    PCB polygon pour definition.

    Represents a copper pour region with outline, cutouts, and pour settings.
    The polygon is NOT rendered - just the definition. Actual copper fill
    is computed by Altium based on these settings and stored in ShapeBasedRegions6.

    Attributes:
        # Geometry
        outline: List of vertices defining polygon outline
        cutouts: List of vertex lists defining cutout regions

        # Properties
        net: Zero-based net index, or None for a pour with no net (no NET key)
        layer: Layer name ("TOP", "BOTTOM", "MID1", etc.)
        polygon_type: "Polygon" or "Cutout"
        name: Polygon name

        # Pour settings
        track_width_mils: Copper track width for hatched fills
        hatch_style: "Solid", "Hatched", "None"
        arc_resolution_mils: Arc approximation resolution

        # Thermal relief settings
        min_prim_length_mils: Minimum primitive length
        neck_width_threshold_mils: Neck width threshold
        remove_dead: Remove dead copper
        remove_necks: Remove narrow necks
        remove_islands_by_area: Remove small islands
        area_threshold: Area threshold for island removal

        # Advanced settings
        pour_index: Pour priority/order
        union_index: Union group index
        keepout: Is this a keepout region
        locked: Is polygon locked
        shelf: Is polygon shelved

        # Raw record for passthrough
        _raw_record: Complete raw record dict

        # Access geometry
        for v in poly.outline:
            print(f"Vertex: ({v.x_mils}, {v.y_mils})")

        # Serialize back
        record = poly.to_record()
    """

    # Geometry
    outline: list[PcbPolygonVertex] = field(default_factory=list)
    cutouts: list[list[PcbPolygonVertex]] = field(default_factory=list)

    # Properties
    net: int | None = None
    layer: str = "TOP"
    polygon_type: str = "Polygon"
    name: str = ""

    # Pour settings
    track_width_mils: float = 10.0
    hatch_style: str = "Solid"
    arc_resolution_mils: float = 0.5
    grid_size_mils: float = 20.0

    # Thermal relief
    min_prim_length_mils: float = 3.0
    neck_width_threshold_mils: float = 5.0
    remove_dead: bool = True
    remove_necks: bool = True
    remove_islands_by_area: bool = True
    area_threshold: float = 250000000000.0

    # Advanced
    pour_index: int = 0
    union_index: int = 0
    keepout: bool = False
    locked: bool = False
    shelved: bool = False
    polygon_outline: bool = False
    primitive_lock: bool = True
    obey_polygon_cutout: bool = True
    user_routed: bool = True
    pour_over: bool = False
    pour_over_style: int = 2
    use_octagons: bool = False
    ignore_violations: bool = False
    selection: bool = False
    restore_layer: str = "UNKNOWN"
    restore_net: str = ""
    copper_invalidate: bool = False
    arc_pour_mode: bool = False
    neck_width_from_rule: bool = False
    optimal_void_rotation: bool = False
    avoid_obstacles: bool = True
    auto_name: bool = False
    dead_copper_indices: str = ""

    # Raw record
    _raw_record: dict[str, Any] = field(default_factory=dict)
    # The record payload this object was read from; unchanged fields are
    # written back with its bytes.
    _source_payload: bytes | None = field(default=None, repr=False, compare=False)

    @classmethod
    def from_record(
        cls, record: dict[str, Any], source: bytes | None = None
    ) -> "AltiumPcbPolygon":
        """
        Parse polygon from Polygons6/Data text record.

        Args:
            record: Text record fields from `decode_pcb_text_records`.
            source: The record payload the fields were read from.

        Returns:
            AltiumPcbPolygon instance
        """
        poly = cls(_raw_record=record.copy(), _source_payload=source)

        # Numeric fields that are not numbers read as their defaults and stay
        # in the raw record; no evidence Altium drops the polygon for them.
        # Altium saves NET only for a pour with a net; 0 is the first net.
        poly.net = parse_pcb_int_token(record.get("NET", ""))
        poly.layer = record.get("LAYER", "TOP")
        poly.polygon_type = record.get("POLYGONTYPE", "Polygon")

        # NAME is a list of UTF-16 code units ("97" is "a").
        name_str = str(record.get("NAME", ""))
        decoded_name = decode_pcb_code_unit_list(name_str)
        poly.name = name_str if decoded_name is None else decoded_name

        # Parse pour settings
        poly.track_width_mils = cls._parse_dimension(record.get("TRACKWIDTH", "10mil"))
        poly.hatch_style = record.get("HATCHSTYLE", "Solid")
        poly.arc_resolution_mils = cls._parse_dimension(
            record.get("ARCRESOLUTION", "0.5mil")
        )
        poly.grid_size_mils = cls._parse_dimension(record.get("GRIDSIZE", "20mil"))

        # Parse thermal relief settings
        poly.min_prim_length_mils = cls._parse_dimension(
            record.get("MINPRIMLENGTH", "3mil")
        )
        poly.neck_width_threshold_mils = cls._parse_dimension(
            record.get("NECKWIDTHTHRESHOLD", "5mil")
        )
        poly.remove_dead = record.get("REMOVEDEAD", "TRUE") == "TRUE"
        poly.remove_necks = record.get("REMOVENECKS", "TRUE") == "TRUE"
        poly.remove_islands_by_area = (
            record.get("REMOVEISLANDSBYAREA", "TRUE") == "TRUE"
        )

        area_str = record.get("AREATHRESHOLD", "250000000000.000000")
        try:
            poly.area_threshold = float(area_str)
        except ValueError:
            poly.area_threshold = 250000000000.0

        # Parse advanced settings
        poly.pour_index = _record_int(record, "POURINDEX", 0)
        poly.union_index = _record_int(record, "UNIONINDEX", 0)
        poly.keepout = record.get("KEEPOUT", "FALSE") == "TRUE"
        poly.locked = record.get("LOCKED", "FALSE") == "TRUE"
        poly.shelved = record.get("SHELVED", "FALSE") == "TRUE"
        poly.polygon_outline = record.get("POLYGONOUTLINE", "FALSE") == "TRUE"
        poly.primitive_lock = record.get("PRIMITIVELOCK", "TRUE") == "TRUE"
        poly.obey_polygon_cutout = record.get("OBEYPOLYGONCUTOUT", "TRUE") == "TRUE"
        poly.user_routed = record.get("USERROUTED", "TRUE") == "TRUE"
        poly.pour_over = record.get("POUROVER", "FALSE") == "TRUE"
        legacy_pour_over_style = 1 if poly.pour_over else 0
        poly.pour_over_style = _record_int(record, "POUROVERSTYLE", legacy_pour_over_style)
        poly.use_octagons = record.get("USEOCTAGONS", "FALSE") == "TRUE"
        poly.ignore_violations = record.get("IGNOREVIOLATIONS", "FALSE") == "TRUE"
        poly.selection = record.get("SELECTION", "FALSE") == "TRUE"
        poly.restore_layer = record.get("RESTORELAYER", "UNKNOWN")
        poly.restore_net = record.get("RESTORENET", "")
        poly.copper_invalidate = record.get("COPPERINVALIDATE", "FALSE") == "TRUE"
        poly.arc_pour_mode = record.get("ARCPOURMODE", "FALSE") == "TRUE"
        poly.neck_width_from_rule = record.get("NECKWIDTHFROMRULE", "FALSE") == "TRUE"
        poly.optimal_void_rotation = record.get("OPTIMALVOIDROTATION", "FALSE") == "TRUE"
        poly.avoid_obstacles = record.get("AVOIDOBSTACLES", "TRUE") != "FALSE"
        poly.auto_name = record.get("AUTONAME", "FALSE") == "TRUE"
        poly.dead_copper_indices = str(record.get("DEADCOPPERINDICES", ""))

        # Parse outline vertices (VX0-VXn, VY0-VYn, KIND0-KINDn, etc.). CXn/CYn are the
        # same segment's arc centre, not a cutout contour, so a read polygon has no
        # cutouts.
        poly.outline = cls._parse_vertices(record, prefix="V")

        return poly

    @staticmethod
    def _parse_dimension(value: str) -> float:
        """
        Parse dimension string to mils (e.g., '10mil' -> 10.0).
        """
        if not value:
            return 0.0

        # Remove 'mil' suffix
        value = value.replace("mil", "").strip()

        try:
            return float(value)
        except ValueError:
            return 0.0

    @classmethod
    def _parse_vertices(
        cls, record: dict[str, Any], prefix: str
    ) -> list[PcbPolygonVertex]:
        """
        Parse vertices from record.

        Args:
            record: Text record dict
            prefix: 'V' for outline, 'C' for cutout

        Returns:
            List of PcbPolygonVertex objects
        """
        vertices = []

        # Find how many vertices we have
        i = 0
        while f"{prefix}X{i}" in record:
            # A missing coordinate reads as 0: any indexed field anchors a
            # row, and no evidence Altium drops the polygon.
            x_mils = cls._parse_dimension(record.get(f"{prefix}X{i}", ""))
            y_mils = cls._parse_dimension(record.get(f"{prefix}Y{i}", ""))

            # Parse arc information if present
            kind = _record_int(record, f"KIND{i}", 0)
            radius_mils = cls._parse_dimension(record.get(f"R{i}", "0mil"))

            # Parse angles (format: " 0.00000000000000E+0000")
            sa_str = record.get(f"SA{i}", "0.0")
            ea_str = record.get(f"EA{i}", "0.0")

            try:
                start_angle = float(sa_str.strip())
            except ValueError:
                start_angle = 0.0

            try:
                end_angle = float(ea_str.strip())
            except ValueError:
                end_angle = 0.0

            cx_key = f"CX{i}"
            cy_key = f"CY{i}"
            has_center = cx_key in record and cy_key in record
            center_x_mils = cls._parse_dimension(record.get(cx_key, "0mil"))
            center_y_mils = cls._parse_dimension(record.get(cy_key, "0mil"))

            vertex = PcbPolygonVertex(
                x_mils=x_mils,
                y_mils=y_mils,
                kind=kind,
                radius_mils=radius_mils,
                start_angle=start_angle,
                end_angle=end_angle,
                center_x_mils=center_x_mils,
                center_y_mils=center_y_mils,
                has_center=has_center,
            )
            vertices.append(vertex)

            i += 1

        return vertices

    @property
    def layer_ref(self) -> PcbLayerRef | None:
        """
        The polygon's layer: `LAYER_V7` when saved, otherwise `LAYER`.

        Altium saves `LAYER_V7` beside `LAYER=UNKNOWN` when the legacy token
        cannot name the layer, as on a coverlay outline.
        None when neither is saved.
        """
        token = str(self._raw_record.get("LAYER_V7") or self.layer or "")
        if not token:
            return None
        return PcbLayerRef.parse(token, allow_native_tokens=True)

    def _write_optional_bool_flags(self, record: dict[str, Any]) -> None:
        optional_flags: tuple[tuple[str, bool, bool], ...] = (
            ("COPPERINVALIDATE", self.copper_invalidate, False),
            ("ARCPOURMODE", self.arc_pour_mode, False),
            ("NECKWIDTHFROMRULE", self.neck_width_from_rule, False),
            ("OPTIMALVOIDROTATION", self.optimal_void_rotation, False),
            ("AVOIDOBSTACLES", self.avoid_obstacles, True),
            ("AUTONAME", self.auto_name, False),
        )
        for key, value, default in optional_flags:
            if value != default or key in record:
                record[key] = format_bool_text(value)

    def to_record(self) -> dict[str, Any]:
        """
        Serialize polygon to Polygons6/Data text record format.

        Returns:
            Text record dict
        """
        record = self._raw_record.copy()

        # Update basic properties
        if self.net is not None:
            record["NET"] = str(self.net)
        elif parse_pcb_int_token(record.get("NET", "")) is not None:
            # Disconnected since load; a value that is not a number stays.
            record.pop("NET")
        record["LAYER"] = self.layer
        record["POLYGONTYPE"] = self.polygon_type

        if self.name:
            record["NAME"] = encode_pcb_code_unit_list(self.name)

        # Update pour settings
        record["TRACKWIDTH"] = f"{self.track_width_mils}mil"
        record["HATCHSTYLE"] = self.hatch_style
        record["ARCRESOLUTION"] = f"{self.arc_resolution_mils}mil"
        record["GRIDSIZE"] = f"{self.grid_size_mils}mil"

        # Update thermal relief
        record["MINPRIMLENGTH"] = f"{self.min_prim_length_mils}mil"
        record["NECKWIDTHTHRESHOLD"] = f"{self.neck_width_threshold_mils}mil"
        record["AREATHRESHOLD"] = f"{self.area_threshold:.14E}"

        # Update advanced settings
        record["POURINDEX"] = str(self.pour_index)
        record["UNIONINDEX"] = str(self.union_index)
        record["POUROVERSTYLE"] = str(self.pour_over_style)
        record["RESTORELAYER"] = self.restore_layer
        record["RESTORENET"] = self.restore_net

        required_flags: tuple[tuple[str, bool], ...] = (
            ("REMOVEDEAD", self.remove_dead),
            ("REMOVENECKS", self.remove_necks),
            ("REMOVEISLANDSBYAREA", self.remove_islands_by_area),
            ("KEEPOUT", self.keepout),
            ("LOCKED", self.locked),
            ("SHELVED", self.shelved),
            ("POLYGONOUTLINE", self.polygon_outline),
            ("PRIMITIVELOCK", self.primitive_lock),
            ("OBEYPOLYGONCUTOUT", self.obey_polygon_cutout),
            ("USERROUTED", self.user_routed),
            ("POUROVER", self.pour_over),
            ("USEOCTAGONS", self.use_octagons),
            ("IGNOREVIOLATIONS", self.ignore_violations),
            ("SELECTION", self.selection),
        )
        for key, value in required_flags:
            record[key] = format_bool_text(value)

        self._write_optional_bool_flags(record)
        if self.dead_copper_indices:
            record["DEADCOPPERINDICES"] = self.dead_copper_indices

        # Serialize outline vertices
        self._serialize_vertices(record, self.outline, prefix="V")

        # Serialize cutout vertices
        if self.cutouts:
            for cutout in self.cutouts:
                self._serialize_vertices(record, cutout, prefix="C")

        return record

    @staticmethod
    def _serialize_vertices(
        record: dict[str, Any],
        vertices: list[PcbPolygonVertex],
        prefix: str,
    ) -> None:
        """
        Serialize vertices to record.

        Args:
            record: Text record dict to update
            vertices: List of PcbPolygonVertex objects
            prefix: 'V' for outline, 'C' for cutout
        """
        for i, v in enumerate(vertices):
            record[f"{prefix}X{i}"] = f"{v.x_mils}mil"
            record[f"{prefix}Y{i}"] = f"{v.y_mils}mil"
            record[f"KIND{i}"] = str(v.kind)
            record[f"R{i}"] = f"{v.radius_mils}mil"
            record[f"SA{i}"] = f" {v.start_angle:.14E}"
            record[f"EA{i}"] = f" {v.end_angle:.14E}"
            record[f"CX{i}"] = f"{v.center_x_mils}mil"
            record[f"CY{i}"] = f"{v.center_y_mils}mil"

    def __repr__(self) -> str:
        """
        String representation.
        """
        return (
            f"AltiumPcbPolygon(name='{self.name}', net={self.net}, "
            f"layer='{self.layer}', vertices={len(self.outline)}, "
            f"cutouts={len(self.cutouts)})"
        )
