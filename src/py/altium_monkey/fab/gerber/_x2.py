"""Gerber X2 attributes of the Fab view's items (Ucamco Gerber specification 2026.05).

Attributes label the image and never change it (5.1). Each one comes from a
item or its layer:
- the file's ``.FileFunction`` from the layer's role, side and copper index
  (5.6.3); ``.FilePolarity`` from its film (5.6.4); ``.SameCoordinates``,
  ``.GenerationSoftware`` and ``.CreationDate`` from the options (5.6.5 to
  5.6.7);
- each object's ``.AperFunction`` from its layer and item kind, and a pad
  land's from its role (5.6.10);
- ``.N`` from a copper object's net, ``.P`` from an outer copper pad land's
  component and pin, ``.C`` from a land's component (5.6.13 to 5.6.15).
"""

from __future__ import annotations

from datetime import UTC, datetime

from altium_monkey._version import __version__
from altium_monkey.fab.geometry.placed import (
    PLANE_CLEAR_KIND,
    PlacedArea,
    PlacedLand,
    PlacedLayer,
    PlacedItem,
)
from altium_monkey.gerber.commands import GerberAttribute

GENERATION_SOFTWARE = ("Wavenumber", "altium-monkey", __version__)
# Pad and via lands, flashed on copper (6.4).
PAD_KINDS = frozenset({"pad_land", "via_land"})
# Copper that is not a conductor: text (5.7).
_NON_CONDUCTOR_KINDS = frozenset({"text_stroke", "text_outline"})
# Layers whose .FileFunction is <value>,(Top|Bot).
_FACE_FUNCTIONS = {
    "solder_mask": "Soldermask",
    "paste": "Paste",
    "silkscreen": "Legend",
    "pad_master": "Pads",
}
_FACES = {"top": "Top", "bottom": "Bot"}
# Layers whose image is material, in a negative way on a mask (5.6.10).
_MATERIAL_ROLES = frozenset({"solder_mask", "paste", "silkscreen"})
_PAD_ROLE_FUNCTIONS = {
    "plated_pad": "ComponentPad",
    "non_plated_pad": "WasherPad",
    "via": "ViaPad",
}


def creation_date(moment: datetime | None) -> str:
    """ISO 8601 with its time zone (5.6.6): ``moment``, or now in UTC."""

    when = moment or datetime.now(UTC)
    if when.tzinfo is None:
        raise ValueError("A Gerber creation date needs a time zone")
    return when.isoformat(timespec="seconds")


def file_function(layer: PlacedLayer) -> tuple[str, ...] | None:
    """The layer's ``.FileFunction`` fields, or ``None`` for a copper layer
    whose place in the stack the view does not give."""

    face = _FACES.get(layer.side)
    if layer.role == "conductor":
        if layer.copper_index is None:
            return None
        fields = ("Copper", f"L{layer.copper_index}", face or "Inr")
        return (*fields, "Plane") if layer.plane else fields
    if layer.role in _FACE_FUNCTIONS and face is not None:
        return (_FACE_FUNCTIONS[layer.role], face)
    if layer.role == "drill_drawing":
        return ("Drillmap",)
    if layer.role == "profile":
        return ("Profile", "NP")
    if layer.role in (
        "mechanical",
        "drill_guide",
        "cutouts",
        "pin1",
        "diodes",
        "capacitors",
        "inductors",
        "resistors",
        "assembly_drawing",
        "pad_labels",
    ):
        return ("OtherDrawing", layer.name)
    return ("Other", layer.name)


def file_attributes(
    layer: PlacedLayer,
    film: str,
    same_coordinates: str | None,
    moment: datetime | None,
) -> tuple[GerberAttribute, ...]:
    """The header's file attributes; those fabrication data must have (6.2)
    always, ``.FileFunction`` when the view gives it."""

    function = file_function(layer)
    attributes: list[GerberAttribute] = []
    if function is not None:
        attributes.append((".FileFunction", function))
    attributes += [
        (".FilePolarity", (film,)),
        (".SameCoordinates", (same_coordinates,) if same_coordinates else ()),
        (".GenerationSoftware", GENERATION_SOFTWARE),
        (".CreationDate", (creation_date(moment),)),
    ]
    return tuple(attributes)


def aperture_function(layer: PlacedLayer, item: PlacedItem) -> str | None:
    """The object's ``.AperFunction``: a pad land's from its role on copper,
    a plane flash's ``AntiPad`` (an antipad) or ``ThermalReliefPad`` (a
    thermal relief's gap), as the view states it (``clear.function``; an
    antipad where they state none), ``Conductor`` or ``NonConductor`` for
    other copper, ``Material`` on mask, paste and legend films, ``Profile`` on
    the profile; drawings take none."""

    if layer.role in _MATERIAL_ROLES:
        return "Material"
    if layer.role == "profile":
        return "Profile"
    if layer.role != "conductor":
        return None
    if isinstance(item, PlacedLand) and item.kind in PAD_KINDS:
        return _pad_function(layer, item)
    if isinstance(item, PlacedArea) and item.kind == PLANE_CLEAR_KIND:
        return "ThermalReliefPad" if item.function == "thermal_relief" else "AntiPad"
    return "NonConductor" if item.kind in _NON_CONDUCTOR_KINDS else "Conductor"


def _pad_function(layer: PlacedLayer, land: PlacedLand) -> str:
    """A pad's function follows its role; a pad with no hole is an SMD pad
    on an outer layer, where alone the specification allows SMDPad."""

    if land.kind == "via_land":
        return "ViaPad"
    if land.role == "smd_pad":
        return "SMDPad,CuDef" if layer.side in _FACES else "OtherPad,InnerSMD"
    if land.role in _PAD_ROLE_FUNCTIONS:
        return _PAD_ROLE_FUNCTIONS[land.role]
    return "OtherPad,Unknown"


def object_attributes(
    layer: PlacedLayer, item: PlacedItem
) -> tuple[GerberAttribute, ...]:
    """``.N`` on every copper object (the empty net for none), ``.P`` on an
    outer copper pad land with a component and a pin, ``.C`` on a land with
    a component."""

    attributes: list[GerberAttribute] = []
    if layer.role == "conductor":
        attributes.append((".N", (item.net or "",)))
    if isinstance(item, PlacedLand) and item.component:
        if (
            layer.role == "conductor"
            and layer.side in _FACES
            and item.kind == "pad_land"
            and item.pin is not None
        ):
            attributes.append((".P", (item.component, item.pin)))
        attributes.append((".C", (item.component,)))
    return tuple(attributes)


__all__ = (
    "GENERATION_SOFTWARE",
    "PAD_KINDS",
    "aperture_function",
    "creation_date",
    "file_attributes",
    "file_function",
    "object_attributes",
)
