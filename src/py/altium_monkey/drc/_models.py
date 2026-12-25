"""Typed data models for the extensible PCB Design Rule Check (DRC) engine."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal, Protocol

from altium_monkey.altium_pcb_enums import VelocitySource, ViaTimingMode

from ._streams import DrcBoardOptions

DEFAULT_DRC_TOLERANCE_NM = 100.0
DrcSeverity = Literal["error", "warning", "info"]
_PASSED_OVER_RULE_RE = re.compile(r"^([A-Za-z0-9_]+)\s+rule\s+(['\"])(.*?)\2\s")


@dataclass(frozen=True, slots=True)
class DrcObjectRef:
    """Reference to one board object involved in a DRC violation."""

    kind: str
    id: str
    source: tuple[str, int] | None = None
    layer: str | None = None
    net: str | None = None
    component: str | None = None
    pin: str | None = None

    def to_dict(self) -> dict[str, object]:
        out: dict[str, object] = {"kind": self.kind, "id": self.id}
        if self.source is not None:
            out["source"] = [self.source[0], self.source[1]]
        if self.layer is not None:
            out["layer"] = self.layer
        if self.net is not None:
            out["net"] = self.net
        if self.component is not None:
            out["component"] = self.component
        if self.pin is not None:
            out["pin"] = self.pin
        return out


@dataclass(frozen=True, slots=True)
class DrcViolation:
    """One design rule violation emitted by a DRC evaluator."""

    rule_kind: str
    rule_name: str
    severity: DrcSeverity
    message: str
    primary: DrcObjectRef
    layer: str | None = None
    measured_nm: float | None = None
    required_nm: float | None = None
    measured_ps: float | None = None
    required_ps: float | None = None
    location_nm: tuple[float, float] | None = None
    witness_a_nm: tuple[float, float] | None = None
    witness_b_nm: tuple[float, float] | None = None
    secondary: DrcObjectRef | None = None
    waived: bool = False

    def to_dict(self) -> dict[str, object]:
        out: dict[str, object] = {
            "rule_kind": self.rule_kind,
            "rule_name": self.rule_name,
            "severity": self.severity,
            "message": self.message,
        }
        if self.layer is not None:
            out["layer"] = self.layer
        if self.measured_nm is not None:
            out["measured_nm"] = self.measured_nm
        if self.required_nm is not None:
            out["required_nm"] = self.required_nm
        if self.measured_ps is not None:
            out["measured_ps"] = self.measured_ps
        if self.required_ps is not None:
            out["required_ps"] = self.required_ps
        if self.location_nm is not None:
            out["location_nm"] = [self.location_nm[0], self.location_nm[1]]
        if self.witness_a_nm is not None:
            out["witness_a_nm"] = [self.witness_a_nm[0], self.witness_a_nm[1]]
        if self.witness_b_nm is not None:
            out["witness_b_nm"] = [self.witness_b_nm[0], self.witness_b_nm[1]]
        out["primary"] = self.primary.to_dict()
        if self.secondary is not None:
            out["secondary"] = self.secondary.to_dict()
        out["waived"] = self.waived
        return out


@dataclass(frozen=True, slots=True)
class DrcRuleSummary:
    """Per-rule summary in a DRC report."""

    rule_kind: str
    rule_name: str
    enabled: bool
    violation_count: int
    waived_count: int = 0
    passed_over_count: int = 0

    def to_dict(self) -> dict[str, object]:
        out: dict[str, object] = {
            "rule_kind": self.rule_kind,
            "rule_name": self.rule_name,
            "enabled": self.enabled,
            "violation_count": self.violation_count,
        }
        if self.waived_count > 0:
            out["waived_count"] = self.waived_count
        out["passed_over_count"] = self.passed_over_count
        return out


@dataclass(frozen=True, slots=True)
class DrcCoverage:
    """Coverage accounting separating unevaluable rules from clean results."""

    rules_evaluated: int = 0
    rules_passed_over: int = 0
    unsupported_rule_kinds: tuple[str, ...] = ()
    passed_over_notes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "rules_evaluated": self.rules_evaluated,
            "rules_passed_over": self.rules_passed_over,
            "unsupported_rule_kinds": list(self.unsupported_rule_kinds),
            "passed_over_notes": list(self.passed_over_notes),
        }


@dataclass(frozen=True, slots=True)
class DrcOptions:
    """Configuration for a DRC run."""

    enabled_rule_kinds: tuple[str, ...] | None = None
    max_violations: int | None = None
    tolerance_nm: float = DEFAULT_DRC_TOLERANCE_NM
    board_path: str | None = None
    respect_board_drc_options: bool = False
    use_repoured_copper: bool = False
    via_timing_mode: ViaTimingMode = ViaTimingMode.ALTIUM
    velocity_source: VelocitySource = VelocitySource.AUTO
    force_check_bad_connections: bool = False


@dataclass(frozen=True, slots=True)
class DrcReport:
    """Complete structured DRC result for one board."""

    board_path: str | None
    violations: tuple[DrcViolation, ...]
    rule_summaries: tuple[DrcRuleSummary, ...]
    coverage: DrcCoverage
    truncated: bool
    elapsed_ms: int
    board_drc_options: DrcBoardOptions | None = None

    @property
    def error_count(self) -> int:
        return sum(
            1 for v in self.violations if not v.waived and v.severity == "error"
        )

    @property
    def active_violation_count(self) -> int:
        return sum(1 for v in self.violations if not v.waived)

    @property
    def waived_violation_count(self) -> int:
        return sum(1 for v in self.violations if v.waived)

    def to_dict(self) -> dict[str, object]:
        out: dict[str, object] = {}
        if self.board_path is not None:
            out["board_path"] = self.board_path
        out["violations"] = [v.to_dict() for v in self.violations]
        out["rule_summaries"] = [s.to_dict() for s in self.rule_summaries]
        out["coverage"] = self.coverage.to_dict()
        out["truncated"] = self.truncated
        out["elapsed_ms"] = self.elapsed_ms
        if self.board_drc_options is not None:
            out["board_drc_options"] = self.board_drc_options.to_dict()
        return out


@dataclass
class DrcEvalContext:
    """Mutable accumulation context passed to each DRC rule evaluator."""

    options: DrcOptions
    violations: list[DrcViolation] = field(default_factory=list)
    truncated: bool = False
    passed_over_by_rule: dict[str, int] = field(default_factory=dict)
    passed_over_by_rule_key: dict[tuple[str, str], int] = field(default_factory=dict)
    passed_over_notes: set[str] = field(default_factory=set)
    _dedup_index: dict[tuple[object, ...], int] = field(default_factory=dict)

    @property
    def tolerance_nm(self) -> float:
        return self.options.tolerance_nm

    def _dedup_key(self, violation: DrcViolation) -> tuple[object, ...] | None:
        psrc = violation.primary.source
        if psrc is None:
            return None
        if violation.rule_kind == "BoardOutlineClearance":
            sec_key: object = (
                violation.secondary.id if violation.secondary is not None else None
            )
            return (violation.rule_kind, violation.rule_name, psrc, sec_key)
        if violation.rule_kind == "Creepage":
            na = (violation.primary.net or "").strip().casefold()
            nb = (
                (violation.secondary.net or "").strip().casefold()
                if violation.secondary is not None
                else ""
            )
            if not na or not nb:
                return None
            net_pair = (na, nb) if na <= nb else (nb, na)
            return ("Creepage", violation.rule_name, net_pair)
        if violation.rule_kind in {"Clearance", "ShortCircuit"}:
            ssrc = violation.secondary.source if violation.secondary is not None else None
            if ssrc is None:
                return None
            p_tag = (psrc, violation.primary.kind == "Hole")
            s_tag = (
                ssrc,
                violation.secondary is not None and violation.secondary.kind == "Hole",
            )
            pair = (p_tag, s_tag) if p_tag <= s_tag else (s_tag, p_tag)
            return (violation.rule_kind, violation.rule_name, pair)
        return None

    def push_violation(self, violation: DrcViolation) -> bool:
        dkey = self._dedup_key(violation)
        if dkey is not None and dkey in self._dedup_index:
            prev_idx = self._dedup_index[dkey]
            prev = self.violations[prev_idx]
            if (
                violation.measured_nm is not None
                and (prev.measured_nm is None or violation.measured_nm < prev.measured_nm)
            ):
                self.violations[prev_idx] = violation
            return True
        limit = self.options.max_violations
        if limit is not None and len(self.violations) >= limit:
            self.truncated = True
            return False
        if dkey is not None:
            self._dedup_index[dkey] = len(self.violations)
        self.violations.append(violation)
        return True

    def record_passed_over(self, details: tuple[str, ...] | list[str]) -> None:
        for detail in details:
            self.passed_over_by_rule[detail] = (
                self.passed_over_by_rule.get(detail, 0) + 1
            )
            match = _PASSED_OVER_RULE_RE.match(detail)
            if match is not None:
                rkey = (match.group(1).casefold(), match.group(3).casefold())
                self.passed_over_by_rule_key[rkey] = (
                    self.passed_over_by_rule_key.get(rkey, 0) + 1
                )
            if len(self.passed_over_notes) < 64:
                self.passed_over_notes.add(detail)


class DrcRuleEvaluator(Protocol):
    """Protocol implemented by built-in and custom DRC rule evaluators."""

    @property
    def kind(self) -> str:
        """Canonical rule kind token handled by this evaluator."""
        ...

    def evaluate(self, scene: object, ctx: DrcEvalContext) -> None:
        """Run this evaluator against the prepared board scene."""
        ...
