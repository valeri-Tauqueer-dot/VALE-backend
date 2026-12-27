"""
VALE COGNITIVE — Evolution System (blueprint section 3.9)

Lets VALE improve through controlled learning, evaluation, versioning and
rollback, rather than uncontrolled self-modification.

    Telemetry     outcomes, errors, feedback and metrics are collected
    Candidates    an improvement is proposed as DATA (a configuration or
                  policy change). Code is never accepted: this system does not
                  rewrite code, deploy itself, or silently change trading policy.
    Evaluation    improvement must be MEASURED from samples the caller
                  supplies (baseline vs candidate). No samples, no claim.
    Gates         promotion needs: enough samples, a real improvement that is
                  statistically distinguishable from noise, no regression on
                  guarded metrics, approval by someone other than the proposer,
                  and (for trading policy) explicit human approval
    Stages        SHADOW -> CANARY -> FULL, in order, never skipped
    Rollback      the owner supplies apply() and rollback(); a failed apply
                  rolls back automatically; every promotion records a
                  rollback point
    Monitoring    recent behaviour is compared with the earlier baseline to
                  catch regression and drift

Observed performance is kept separate from assumed improvement. Everything is
auditable. Standard library only. Thread-safe.
"""

from __future__ import annotations

import math
import statistics
import threading
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Any, Callable, Deque, Dict, List, Mapping, Optional, Sequence, Tuple

from .contracts import Failure, bounded, clip, iso, new_id, stable_hash

# Lifecycle
PROPOSED, EVALUATING, EVALUATED, APPROVED = "PROPOSED", "EVALUATING", "EVALUATED", "APPROVED"
SHADOW, CANARY, PROMOTED = "SHADOW", "CANARY", "PROMOTED"
REJECTED, ROLLED_BACK, FAILED = "REJECTED", "ROLLED_BACK", "FAILED"
STAGE_ORDER = (SHADOW, CANARY, PROMOTED)

TARGET_CLASSES = ("PROMPT", "POLICY", "MODEL", "ROUTING", "MEMORY_POLICY", "COMPONENT", "TRADING_POLICY")
HUMAN_REQUIRED = ("TRADING_POLICY",)
_CODE_KEYS = ("code", "source_code", "script", "patch", "diff", "exec", "eval", "command", "shell")

IMPROVED, NO_CHANGE, REGRESSED, INSUFFICIENT = "IMPROVED", "NO_SIGNIFICANT_CHANGE", "REGRESSED", "INSUFFICIENT_DATA"


def _welch(a: Sequence[float], b: Sequence[float]) -> Tuple[float, float, float]:
    """(mean_a, mean_b, t) with Welch's t. t is 0 when variance is degenerate and means are equal."""

    mean_a, mean_b = statistics.fmean(a), statistics.fmean(b)
    var_a = statistics.variance(a) if len(a) > 1 else 0.0
    var_b = statistics.variance(b) if len(b) > 1 else 0.0
    se = math.sqrt(var_a / len(a) + var_b / len(b))

    if se == 0:
        return mean_a, mean_b, 0.0 if mean_a == mean_b else math.copysign(99.0, mean_b - mean_a)

    return mean_a, mean_b, (mean_b - mean_a) / se


@dataclass
class Evaluation:
    id: str
    candidate_id: str
    evaluator: str
    dataset_id: str
    metric: str
    n_baseline: int
    n_candidate: int
    baseline_mean: float
    candidate_mean: float
    delta: float
    t: float
    verdict: str
    guarded: Dict[str, Dict[str, Any]]
    change_hash: str
    at: str = field(default_factory=iso)
    notes: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return dict(self.__dict__)


@dataclass
class Candidate:
    id: str
    target_class: str
    target: str
    description: str
    change: Dict[str, Any]
    proposed_by: str
    baseline_version: str
    metric: str
    higher_is_better: bool
    guarded_metrics: Dict[str, bool]          # metric -> higher_is_better
    status: str = PROPOSED
    stage: Optional[str] = None
    change_hash: str = ""
    created_at: str = field(default_factory=iso)
    evaluations: List[Dict[str, Any]] = field(default_factory=list)
    approvals: List[Dict[str, Any]] = field(default_factory=list)
    rollback_point: Optional[Dict[str, Any]] = None
    audit: List[Dict[str, Any]] = field(default_factory=list)

    def log(self, actor: str, action: str, detail: str = "") -> None:
        self.audit.append({"at": iso(), "actor": actor, "action": action, "detail": clip(detail, 240)})

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id, "target_class": self.target_class, "target": self.target, "description": self.description,
            "change": bounded(self.change, depth=3), "proposed_by": self.proposed_by, "baseline_version": self.baseline_version,
            "metric": self.metric, "higher_is_better": self.higher_is_better, "status": self.status, "stage": self.stage,
            "created_at": self.created_at, "evaluations": list(self.evaluations), "approvals": list(self.approvals),
            "rollback_point": self.rollback_point, "audit": list(self.audit),
        }


class Telemetry:
    """Bounded collection of metrics, outcomes, errors and feedback."""

    def __init__(self, per_metric: int = 500) -> None:
        self._lock = threading.RLock()
        self._series: Dict[str, Deque[Tuple[str, float]]] = defaultdict(lambda: deque(maxlen=per_metric))
        self._events: Deque[Dict[str, Any]] = deque(maxlen=500)
        self._counters: Dict[str, int] = defaultdict(int)

    def record(self, metric: str, value: float) -> None:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return

        if number != number or number in (float("inf"), float("-inf")):
            return

        with self._lock:
            self._series[metric].append((iso(), number))

    def count(self, name: str, n: int = 1) -> None:
        with self._lock:
            self._counters[name] += n

    def outcome(self, kind: str, ok: bool, task_id: Optional[str] = None, detail: str = "") -> None:
        with self._lock:
            self._counters[f"outcome.{kind}.{'ok' if ok else 'fail'}"] += 1
            self._events.append({"at": iso(), "type": "outcome", "kind": kind, "ok": bool(ok), "task_id": task_id, "detail": clip(detail, 160)})

    def error(self, source: str, message: str, task_id: Optional[str] = None) -> None:
        with self._lock:
            self._counters[f"error.{source}"] += 1
            self._events.append({"at": iso(), "type": "error", "source": source, "task_id": task_id, "message": clip(message, 200)})

    def feedback(self, rating: float, comment: str = "", task_id: Optional[str] = None) -> None:
        with self._lock:
            self._events.append({"at": iso(), "type": "feedback", "rating": rating, "comment": clip(comment, 200), "task_id": task_id})

        self.record("feedback.rating", rating)

    def values(self, metric: str) -> List[float]:
        with self._lock:
            return [v for _, v in self._series.get(metric, ())]

    def summary(self) -> Dict[str, Any]:
        with self._lock:
            metrics = {}

            for name, series in self._series.items():
                values = [v for _, v in series]

                if values:
                    metrics[name] = {"n": len(values), "mean": round(statistics.fmean(values), 4), "last": values[-1],
                                     "min": min(values), "max": max(values)}

            return {"metrics": metrics, "counters": dict(self._counters), "recent_events": list(self._events)[-20:]}


class EvolutionSystem:
    def __init__(self, *, bus: Any = None, min_samples: int = 20, min_improvement: float = 0.02,
                 max_regression: float = 0.01, min_t: float = 2.0, max_candidates: int = 500) -> None:
        self._lock = threading.RLock()
        self.telemetry = Telemetry()
        self._candidates: Dict[str, Candidate] = {}
        self._versions: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        self._bus = bus
        self._rollback_fns: Dict[str, Callable[[Mapping[str, Any]], Any]] = {}
        self.min_samples = int(min_samples)
        self.min_improvement = float(min_improvement)
        self.max_regression = float(max_regression)
        self.min_t = float(min_t)
        self.max_candidates = int(max_candidates)
        self._stats = {"proposed": 0, "rejected_proposals": 0, "evaluated": 0, "approved": 0, "promotions": 0,
                       "promotion_blocked": 0, "rollbacks": 0, "apply_failures": 0, "regressions_detected": 0}

    def _emit(self, event_type: str, payload: Dict[str, Any]) -> None:
        if self._bus is None:
            return

        try:
            self._bus.publish(event_type, payload, source="COGNITIVE.EVOLUTION")
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Versions
    # ------------------------------------------------------------------
    def register_version(self, component: str, version: str, meta: Optional[Mapping[str, Any]] = None) -> None:
        with self._lock:
            self._versions[component].append({"version": str(version), "at": iso(), "meta": bounded(meta or {}, depth=2)})

    def current_version(self, component: str) -> Optional[str]:
        with self._lock:
            rows = self._versions.get(component) or []
            return rows[-1]["version"] if rows else None

    # ------------------------------------------------------------------
    # Propose
    # ------------------------------------------------------------------
    def propose(self, *, target_class: str, target: str, description: str, change: Mapping[str, Any], proposed_by: str,
                metric: str = "quality", higher_is_better: bool = True,
                guarded_metrics: Optional[Mapping[str, bool]] = None) -> Dict[str, Any]:
        """Register an improvement candidate. `change` must be data, never code."""

        target_class = str(target_class).upper()

        def refuse(reason: str) -> Dict[str, Any]:
            with self._lock:
                self._stats["rejected_proposals"] += 1

            return {"ok": False, "status": "REJECTED", "reason": reason}

        if target_class not in TARGET_CLASSES:
            return refuse(f"unknown target class '{target_class}' (use {', '.join(TARGET_CLASSES)})")

        if not str(proposed_by or "").strip():
            return refuse("a proposer identity is required")

        if not isinstance(change, Mapping) or not change:
            return refuse("a change description (data) is required")

        flat = " ".join(str(k).lower() for k in _walk_keys(change))

        if any(key in flat.split() for key in _CODE_KEYS):
            return refuse("code changes are not accepted: propose a configuration or policy change and let the owner apply it")

        with self._lock:
            if len(self._candidates) >= self.max_candidates:
                return refuse(f"{Failure.BLOCKED}: too many open candidates")

            candidate = Candidate(
                id=new_id("evo"), target_class=target_class, target=str(target), description=clip(description, 300),
                change=dict(change), proposed_by=str(proposed_by), baseline_version=self.current_version(target) or "unversioned",
                metric=metric, higher_is_better=bool(higher_is_better),
                guarded_metrics=dict(guarded_metrics or {"error_rate": False}), change_hash=stable_hash(change),
            )
            candidate.log(proposed_by, "proposed", description)
            self._candidates[candidate.id] = candidate
            self._stats["proposed"] += 1

        self._emit("evolution.proposed", {"candidate_id": candidate.id, "target": target, "target_class": target_class})
        return {"ok": True, "status": PROPOSED, "candidate_id": candidate.id, "baseline_version": candidate.baseline_version}

    # ------------------------------------------------------------------
    # Evaluate (measured, from supplied samples)
    # ------------------------------------------------------------------
    def record_evaluation(self, candidate_id: str, *, evaluator: str, dataset_id: str, baseline: Sequence[float],
                          candidate: Sequence[float],
                          guarded: Optional[Mapping[str, Tuple[Sequence[float], Sequence[float]]]] = None) -> Dict[str, Any]:
        """
        Compare per-item scores of the baseline and the candidate on the SAME
        offline dataset. This system never fabricates a score: with too few
        samples the verdict is INSUFFICIENT_DATA.
        """

        with self._lock:
            cand = self._candidates.get(candidate_id)

            if cand is None:
                return {"ok": False, "reason": "no such candidate"}

            if cand.status in (REJECTED, ROLLED_BACK, PROMOTED):
                return {"ok": False, "reason": f"candidate is {cand.status}"}

            cand.status = EVALUATING

        try:
            base = [float(x) for x in baseline]
            cand_vals = [float(x) for x in candidate]
        except (TypeError, ValueError):
            return {"ok": False, "reason": "samples must be numbers"}

        notes: List[str] = []
        guarded_out: Dict[str, Dict[str, Any]] = {}

        if len(base) < self.min_samples or len(cand_vals) < self.min_samples:
            verdict = INSUFFICIENT
            mean_b = statistics.fmean(base) if base else 0.0
            mean_c = statistics.fmean(cand_vals) if cand_vals else 0.0
            t = 0.0
            notes.append(f"need at least {self.min_samples} samples for each side; got {len(base)} and {len(cand_vals)}")
        else:
            mean_b, mean_c, t = _welch(base, cand_vals)
            gain = (mean_c - mean_b) * (1 if cand.higher_is_better else -1)
            significant = abs(t) >= self.min_t

            if gain >= self.min_improvement and significant:
                verdict = IMPROVED
            elif gain <= -self.min_improvement and significant:
                verdict = REGRESSED
            else:
                verdict = NO_CHANGE
                notes.append("any difference is within what noise could produce")

            for name, pair in (guarded or {}).items():
                try:
                    g_base, g_cand = [float(x) for x in pair[0]], [float(x) for x in pair[1]]
                except (TypeError, ValueError, IndexError):
                    continue

                if len(g_base) < self.min_samples or len(g_cand) < self.min_samples:
                    guarded_out[name] = {"status": "INSUFFICIENT_DATA"}
                    continue

                gb, gc, gt = _welch(g_base, g_cand)
                better_high = cand.guarded_metrics.get(name, True)
                worse_by = (gb - gc) if better_high else (gc - gb)
                guarded_out[name] = {"baseline": round(gb, 4), "candidate": round(gc, 4), "worse_by": round(worse_by, 4),
                                     "regressed": worse_by > self.max_regression and abs(gt) >= self.min_t}

        evaluation = Evaluation(
            id=new_id("evl"), candidate_id=candidate_id, evaluator=str(evaluator), dataset_id=str(dataset_id),
            metric=cand.metric, n_baseline=len(base), n_candidate=len(cand_vals), baseline_mean=round(mean_b, 5),
            candidate_mean=round(mean_c, 5), delta=round(mean_c - mean_b, 5), t=round(t, 3), verdict=verdict,
            guarded=guarded_out, change_hash=cand.change_hash, notes=notes,
        )

        with self._lock:
            cand.evaluations.append(evaluation.to_dict())
            cand.status = EVALUATED
            cand.log(evaluator, "evaluated", f"{verdict}: {mean_b:.4f} -> {mean_c:.4f} (n={len(base)}/{len(cand_vals)})")
            self._stats["evaluated"] += 1

        self._emit("evolution.evaluated", {"candidate_id": candidate_id, "verdict": verdict})
        return {"ok": True, "evaluation": evaluation.to_dict()}

    # ------------------------------------------------------------------
    # Approve and promote
    # ------------------------------------------------------------------
    def approve(self, candidate_id: str, *, by: str, human: bool = False, note: str = "") -> Dict[str, Any]:
        with self._lock:
            cand = self._candidates.get(candidate_id)

            if cand is None:
                return {"ok": False, "reason": "no such candidate"}

            if not str(by or "").strip():
                return {"ok": False, "reason": "an approver identity is required"}

            if str(by).strip().lower() == cand.proposed_by.strip().lower():
                return {"ok": False, "reason": f"{Failure.BLOCKED}: the proposer cannot approve their own change"}

            if cand.status not in (EVALUATED, APPROVED):
                return {"ok": False, "reason": f"the candidate must be evaluated first (it is {cand.status})"}

            latest = cand.evaluations[-1] if cand.evaluations else None

            if not latest or latest["verdict"] != IMPROVED:
                return {"ok": False, "reason": f"{Failure.BLOCKED}: the latest evaluation is {latest['verdict'] if latest else 'missing'}, not IMPROVED"}

            if latest["change_hash"] != cand.change_hash:
                return {"ok": False, "reason": "the evaluation is for a different version of this change"}

            cand.approvals.append({"by": str(by), "human": bool(human), "note": clip(note, 200), "at": iso()})
            cand.status = APPROVED
            cand.log(by, "approved", f"human={human}")
            self._stats["approved"] += 1

        self._emit("evolution.approved", {"candidate_id": candidate_id})
        return {"ok": True, "status": APPROVED}

    def promote(self, candidate_id: str, *, by: str, stage: str, apply: Callable[[Mapping[str, Any]], Any],
                rollback: Callable[[Mapping[str, Any]], Any]) -> Dict[str, Any]:
        """
        Move an approved candidate to the next stage. The OWNER of the target
        supplies apply() and rollback(); a promotion without both is refused.
        If apply() fails the change is rolled back at once.
        """

        stage = str(stage).upper()

        with self._lock:
            cand = self._candidates.get(candidate_id)

            def blocked(reason: str) -> Dict[str, Any]:
                self._stats["promotion_blocked"] += 1

                if cand:
                    cand.log(by, "promotion_blocked", reason)

                return {"ok": False, "status": "BLOCKED", "reason": reason}

            if cand is None:
                return {"ok": False, "status": "NOT_FOUND", "reason": "no such candidate"}

            if stage not in STAGE_ORDER:
                return blocked(f"unknown stage '{stage}'")

            if not callable(apply) or not callable(rollback):
                return blocked("both apply() and rollback() are required, so that every change can be undone")

            if cand.status not in (APPROVED, SHADOW, CANARY):
                return blocked(f"the candidate is {cand.status}; it must be APPROVED first")

            current = cand.stage
            expected = STAGE_ORDER[0] if current is None else (
                STAGE_ORDER[STAGE_ORDER.index(current) + 1] if current != STAGE_ORDER[-1] else None)

            if stage != expected:
                return blocked(f"stages cannot be skipped: expected {expected}, got {stage}")

            latest = cand.evaluations[-1] if cand.evaluations else None

            if not latest or latest["verdict"] != IMPROVED or latest["change_hash"] != cand.change_hash:
                return blocked("there is no current IMPROVED evaluation for this exact change")

            if any(g.get("regressed") for g in latest["guarded"].values()):
                return blocked("a guarded metric regressed in the evaluation")

            if cand.target_class in HUMAN_REQUIRED and not any(a["human"] for a in cand.approvals):
                return blocked(f"{cand.target_class} changes need explicit human approval")

            if cand.rollback_point is None:
                cand.rollback_point = {"component": cand.target, "previous_version": cand.baseline_version, "at": iso()}

            change = dict(cand.change)

        # Owner code runs outside the lock.
        try:
            apply(change)
        except Exception as exc:
            try:
                rollback(change)
                rolled = True
            except Exception:
                rolled = False

            with self._lock:
                self._stats["apply_failures"] += 1
                cand.status = ROLLED_BACK if rolled else FAILED
                cand.log(by, "apply_failed", f"{type(exc).__name__}: {clip(exc, 160)}; rollback {'done' if rolled else 'FAILED'}")

            self._emit("evolution.rolled_back", {"candidate_id": candidate_id, "reason": "apply_failed"})
            return {"ok": False, "status": cand.status, "reason": f"apply failed: {type(exc).__name__}: {clip(exc, 160)}",
                    "rolled_back": rolled}

        with self._lock:
            cand.stage = stage
            cand.status = PROMOTED if stage == PROMOTED else stage
            cand.log(by, "promoted", stage)
            self._stats["promotions"] += 1
            self._rollback_fns[candidate_id] = rollback

            if stage == PROMOTED:
                self.register_version(cand.target, f"{cand.baseline_version}+{cand.id}", {"candidate": cand.id, "change_hash": cand.change_hash})

        self._emit("evolution.promoted", {"candidate_id": candidate_id, "stage": stage})
        return {"ok": True, "status": cand.status, "stage": stage, "rollback_point": cand.rollback_point}

    def rollback(self, candidate_id: str, *, by: str, reason: str) -> Dict[str, Any]:
        with self._lock:
            cand = self._candidates.get(candidate_id)

            if cand is None:
                return {"ok": False, "reason": "no such candidate"}

            fn = self._rollback_fns.get(candidate_id)
            change = dict(cand.change)

        if fn is None:
            return {"ok": False, "reason": "no rollback action is registered for this candidate"}

        try:
            fn(change)
        except Exception as exc:
            with self._lock:
                cand.log(by, "rollback_failed", f"{type(exc).__name__}: {clip(exc, 160)}")

            return {"ok": False, "reason": f"rollback failed: {type(exc).__name__}: {clip(exc, 160)}"}

        with self._lock:
            cand.status = ROLLED_BACK
            cand.stage = None
            cand.log(by, "rolled_back", reason)
            self._stats["rollbacks"] += 1

        self._emit("evolution.rolled_back", {"candidate_id": candidate_id, "reason": clip(reason, 80)})
        return {"ok": True, "status": ROLLED_BACK}

    def reject(self, candidate_id: str, *, by: str, reason: str) -> Dict[str, Any]:
        with self._lock:
            cand = self._candidates.get(candidate_id)

            if cand is None:
                return {"ok": False, "reason": "no such candidate"}

            if cand.status in (PROMOTED, SHADOW, CANARY):
                return {"ok": False, "reason": "a live candidate must be rolled back, not rejected"}

            cand.status = REJECTED
            cand.log(by, "rejected", reason)

        return {"ok": True, "status": REJECTED}

    # ------------------------------------------------------------------
    # Monitoring
    # ------------------------------------------------------------------
    def detect_regression(self, metric: str, *, higher_is_better: bool = True, window: int = 30,
                          min_points: int = 10, tolerance: float = 0.10) -> Dict[str, Any]:
        """Compare the most recent window with the window before it."""

        values = self.telemetry.values(metric)

        if len(values) < 2 * min_points:
            return {"metric": metric, "status": INSUFFICIENT, "points": len(values)}

        recent, earlier = values[-window:], values[-2 * window:-window] or values[: len(values) // 2]

        if len(recent) < min_points or len(earlier) < min_points:
            return {"metric": metric, "status": INSUFFICIENT, "points": len(values)}

        mean_e, mean_r, t = _welch(earlier, recent)
        change = mean_r - mean_e
        worse = (-change if higher_is_better else change)
        scale = max(abs(mean_e), 1e-9)
        regressed = worse / scale > tolerance and abs(t) >= self.min_t

        if regressed:
            with self._lock:
                self._stats["regressions_detected"] += 1

            self._emit("evolution.regression", {"metric": metric, "earlier": round(mean_e, 4), "recent": round(mean_r, 4)})

        return {"metric": metric, "status": "REGRESSED" if regressed else "STABLE", "earlier_mean": round(mean_e, 4),
                "recent_mean": round(mean_r, 4), "t": round(t, 2), "points": len(values)}

    # ------------------------------------------------------------------
    def get(self, candidate_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            cand = self._candidates.get(candidate_id)
            return cand.to_dict() if cand else None

    def candidates(self, status: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._lock:
            return [c.to_dict() for c in self._candidates.values() if not status or c.status == status.upper()]

    def stats(self) -> Dict[str, Any]:
        with self._lock:
            return {**self._stats, "candidates": len(self._candidates), "telemetry": {
                "metrics": len(self.telemetry._series), "counters": len(self.telemetry._counters)}}


def _walk_keys(value: Any, depth: int = 4) -> List[str]:
    if depth < 0:
        return []

    keys: List[str] = []

    if isinstance(value, Mapping):
        for k, v in value.items():
            keys.append(str(k))
            keys.extend(_walk_keys(v, depth - 1))
    elif isinstance(value, (list, tuple)):
        for item in value[:50]:
            keys.extend(_walk_keys(item, depth - 1))

    return keys


__all__ = ["EvolutionSystem", "Telemetry", "Candidate", "Evaluation", "TARGET_CLASSES", "STAGE_ORDER",
           "IMPROVED", "NO_CHANGE", "REGRESSED", "INSUFFICIENT"]
