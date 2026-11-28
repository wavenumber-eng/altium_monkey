"""Region-local board surface semantics: each board region's outer rows.

They are read from the board's Fab view (``from_view``: each region's
substack rows in ``stackup()``). The index joins those rows to board regions
so the SVG renderer can avoid painting solder-mask film over flex regions
where no such film is authored.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
import re
from typing import TYPE_CHECKING, Iterable, Literal

from altium_monkey.altium_pcb_layer_ref import PcbLayerRef, PcbLayerResolutionError
from msgspec import UnsetType

from .pcb_board_region_envelope_index import (
    BoardRegionEnvelope,
    BoardRegionEnvelopeIndex,
    InvalidBoardRegion,
)

if TYPE_CHECKING:
    from altium_monkey.fab.view.queries import FabView
    from altium_monkey.fab_view_contracts.generated import FabStackRow, FabSubstack


_COLOR_RE = re.compile(r"^#(?P<digits>[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
# The surface a Fab view stack row's kind presents; any other row (an
# overlay or paste row of positive thickness) is unsupported.
_VIEW_SURFACE_KINDS = {
    "coverlay": "coverlay",
    "solder_mask": "solder_mask",
    "copper": "exposed_copper",
    "surface_finish": "exposed_copper",
    "dielectric": "exposed_substrate",
    "adhesive": "exposed_substrate",
    "stiffener": "exposed_substrate",
}


class BoardSurfaceKind(StrEnum):
    """Physical material presented at one side of a board region."""

    SOLDER_MASK = "solder_mask"
    COVERLAY = "coverlay"
    EXPOSED_COPPER = "exposed_copper"
    EXPOSED_SUBSTRATE = "exposed_substrate"
    UNSUPPORTED = "unsupported"


@dataclass(frozen=True)
class BoardSurfaceAppearance:
    """One region side's first positive-thickness physical row."""

    side: Literal["top", "bottom"]
    kind: BoardSurfaceKind
    layer_name: str
    layer_key: str
    material: str | None
    authored_color: str | None
    copper_layer_key: str
    copper_layer_ref: PcbLayerRef | None

    @property
    def has_film(self) -> bool:
        return self.kind in {
            BoardSurfaceKind.SOLDER_MASK,
            BoardSurfaceKind.COVERLAY,
        }


@dataclass(frozen=True)
class BoardRegionAppearance:
    """Surface and substrate facts for one valid board region."""

    region: BoardRegionEnvelope
    substrate_material: str | None
    substrate_authored_color: str | None
    top: BoardSurfaceAppearance
    bottom: BoardSurfaceAppearance

    def surface(self, side: Literal["top", "bottom"]) -> BoardSurfaceAppearance:
        return self.top if side == "top" else self.bottom


class BoardSurfaceAppearanceIndex:
    """Immutable source-aware appearance facts for all valid board regions."""

    def __init__(
        self,
        regions: Iterable[BoardRegionAppearance],
        *,
        invalid_regions: Iterable[InvalidBoardRegion] = (),
    ) -> None:
        self.regions = tuple(regions)
        self.invalid_regions = tuple(invalid_regions)

    @classmethod
    def from_view(
        cls, query: FabView, envelope_index: BoardRegionEnvelopeIndex
    ) -> "BoardSurfaceAppearanceIndex":
        """Each region of ``envelope_index`` (``BoardRegionEnvelopeIndex.
        from_view``) with the rows of the substack it holds as the board's
        Fab view states them (``stackup()``): each row's own kind, material
        and colour, the substack's colour for a row over the row's."""

        stackup = query.stackup()
        rows: dict[str, FabStackRow] = {}
        substacks: dict[str, FabSubstack] = {}
        if stackup is not None:
            rows = {row.id: row for row in stackup.rows}
            substacks = {
                substack.id: substack
                for substack in (
                    *stackup.substacks,
                    *_listed(stackup.service_substacks),
                )
            }
        held = {
            int(region.id.rsplit(".", 1)[1]): region.substack
            for region in query.regions()
        }
        appearances: list[BoardRegionAppearance] = []
        invalid = list(envelope_index.invalid_regions)
        for region in envelope_index.regions:
            substack = substacks.get(held.get(region.source_index, ""))
            own = _ViewRows.of(substack, rows)
            if not own.rows:
                invalid.append(
                    InvalidBoardRegion(
                        source_index=region.source_index,
                        name=region.name,
                        layerstack_id=region.layerstack_id,
                        reason="region has no enabled physical substack layers",
                        bounds_mils=region.bounds_mils,
                    )
                )
                continue
            material, colour = own.substrate()
            appearances.append(
                BoardRegionAppearance(
                    region=region,
                    substrate_material=material,
                    substrate_authored_color=colour,
                    top=own.surface("top"),
                    bottom=own.surface("bottom"),
                )
            )
        return cls(appearances, invalid_regions=invalid)


@dataclass(frozen=True)
class _ViewRows:
    """A Fab view substack's rows in stack order and the colours it saves
    for its rows over theirs."""

    rows: tuple[FabStackRow, ...]
    colours: dict[str, str]

    @staticmethod
    def of(substack: FabSubstack | None, rows: dict[str, FabStackRow]) -> _ViewRows:
        if substack is None:
            return _ViewRows((), {})
        return _ViewRows(
            tuple(rows[row] for row in substack.rows if row in rows),
            {item.row: item.colour for item in _listed(substack.colours)},
        )

    def colour(self, row: FabStackRow) -> str | None:
        colour = self.colours.get(row.id, _text(row.colour))
        return _normalize_authored_color(colour)

    def surface(self, side: Literal["top", "bottom"]) -> BoardSurfaceAppearance:
        """One side's first row of positive thickness and first copper row."""
        ordered = self.rows if side == "top" else tuple(reversed(self.rows))
        positive = [row for row in ordered if row.thickness > 0]
        copper = next((row for row in positive if row.kind == "copper"), None)
        copper_key = _row_key(copper)
        if not positive:
            return BoardSurfaceAppearance(
                side=side,
                kind=BoardSurfaceKind.UNSUPPORTED,
                layer_name="",
                layer_key="",
                material=None,
                authored_color=None,
                copper_layer_key=copper_key,
                copper_layer_ref=_parsed_ref(copper_key),
            )
        return self._row_surface(side, positive[0], copper_key)

    def _row_surface(
        self, side: Literal["top", "bottom"], layer: FabStackRow, copper_key: str
    ) -> BoardSurfaceAppearance:
        return BoardSurfaceAppearance(
            side=side,
            kind=BoardSurfaceKind(_VIEW_SURFACE_KINDS.get(layer.kind, "unsupported")),
            layer_name=layer.name,
            layer_key=_row_key(layer),
            material=_text(layer.material) or None,
            authored_color=self.colour(layer),
            copper_layer_key=copper_key,
            copper_layer_ref=_parsed_ref(copper_key),
        )

    def substrate(self) -> tuple[str | None, str | None]:
        """The first dielectric row's material and colour that saves either."""
        for row in self.rows:
            if row.kind != "dielectric":
                continue
            material = _text(row.material) or None
            colour = self.colour(row)
            if material or colour:
                return material, colour
        return None, None


def _listed[T](values: tuple[T, ...] | UnsetType) -> tuple[T, ...]:
    return () if isinstance(values, UnsetType) else values


def _text(value: str | UnsetType) -> str | None:
    return None if isinstance(value, UnsetType) else value


def _row_key(row: FabStackRow | None) -> str:
    """A stack row's layer key, empty for none or a row naming none."""
    if row is None:
        return ""
    return _text(row.layer_key) or ""


def _parsed_ref(key: str) -> PcbLayerRef | None:
    """A copper row's layer key as a layer ref, none for no key."""
    if not key:
        return None
    try:
        return PcbLayerRef.parse(key)
    except PcbLayerResolutionError:
        return None


def _normalize_authored_color(value: object) -> str | None:
    match = _COLOR_RE.match(str(value or "").strip())
    if match is None:
        return None
    digits = match.group("digits")
    # WPF persists #AARRGGBB. SVG accepts #RRGGBB, while film opacity is a
    # separate public style and therefore remains independently controlled.
    if len(digits) == 8:
        digits = digits[2:]
    return f"#{digits.upper()}"


__all__ = [
    "BoardRegionAppearance",
    "BoardSurfaceAppearance",
    "BoardSurfaceAppearanceIndex",
    "BoardSurfaceKind",
]
