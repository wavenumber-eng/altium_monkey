"""Extensible PCB Design Rule Check (DRC) engine for Altium PcbDocs."""

from __future__ import annotations

from ._board_outline import BoardOutlineClearanceEvaluator
from ._connectivity import (
    NetConnectivityBreak,
    NetConnectivitySummary,
    UnRoutedNetEvaluator,
    analyze_copper_connectivity,
)
from ._creepage import CreepageEvaluator
from ._evaluators import (
    ClearanceEvaluator,
    DrcEngine,
    ModifiedPolygonEvaluator,
    ShortCircuitEvaluator,
    run_drc,
)
from ._fab_copper import AcuteAngleEvaluator, NetAntennaeEvaluator
from ._fab_drill import (
    HoleSizeEvaluator,
    HoleToHoleClearanceEvaluator,
    MinimumAnnularRingEvaluator,
    WidthEvaluator,
)
from ._models import (
    DEFAULT_DRC_TOLERANCE_NM,
    DrcCoverage,
    DrcEvalContext,
    DrcObjectRef,
    DrcOptions,
    DrcReport,
    DrcRuleEvaluator,
    DrcRuleSummary,
    DrcSeverity,
    DrcViolation,
)
from ._scene import (
    DrcBoardEdge,
    DrcCopperItem,
    DrcHoleItem,
    DrcLayerScene,
    DrcPolygonState,
    DrcScene,
)
from ._timing import (
    BackDrillingEvaluator,
    LengthEvaluator,
    MatchedLengthsEvaluator,
)

__all__ = (
    "AcuteAngleEvaluator",
    "BackDrillingEvaluator",
    "BoardOutlineClearanceEvaluator",
    "ClearanceEvaluator",
    "CreepageEvaluator",
    "DEFAULT_DRC_TOLERANCE_NM",
    "DrcBoardEdge",
    "DrcCopperItem",
    "DrcCoverage",
    "DrcEngine",
    "DrcEvalContext",
    "DrcHoleItem",
    "DrcLayerScene",
    "DrcObjectRef",
    "DrcOptions",
    "DrcPolygonState",
    "DrcReport",
    "DrcRuleEvaluator",
    "DrcRuleSummary",
    "DrcScene",
    "DrcSeverity",
    "DrcViolation",
    "HoleSizeEvaluator",
    "HoleToHoleClearanceEvaluator",
    "LengthEvaluator",
    "MatchedLengthsEvaluator",
    "MinimumAnnularRingEvaluator",
    "ModifiedPolygonEvaluator",
    "NetAntennaeEvaluator",
    "NetConnectivityBreak",
    "NetConnectivitySummary",
    "ShortCircuitEvaluator",
    "UnRoutedNetEvaluator",
    "WidthEvaluator",
    "analyze_copper_connectivity",
    "run_drc",
)
