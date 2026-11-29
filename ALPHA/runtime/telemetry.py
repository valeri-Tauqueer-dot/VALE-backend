"""
VALE ALPHA - Telemetry, Policy and Learning Interface

File:
    ALPHA/runtime/telemetry.py

Purpose:
    1. TELEMETRY  - record what ALPHA really measures about itself and report
       it without embellishment (ALPHA spec, sections 3.8 / 12).
    2. POLICY     - hold ALPHA's few tunable parameters in a versioned,
       bounded, reversible store.
    3. LEARNING   - turn MEASURED evidence into change PROPOSALS (spec 3.12).

The principles, stated plainly:
    * No number is ever invented. A metric with no samples reports ``None``,
      never zero, never a "target". The latency ranges discussed for ALPHA
      (10-50 / 50-200 / 200-500 ms) are aspirations; this module reports
      what was measured and leaves the comparison to the reader.
    * Percentiles, not just averages: averages hide tail latency.
    * Learning NEVER applies a change by itself. It produces proposals with
      their evidence; a change takes effect only when explicitly approved,
      is bounded by hard limits, is versioned, and can be rolled back.
    * Learning can only touch the parameters listed in ``PolicyStore`` -
      it cannot change verification rules, authorisation, or anything that
      protects correctness.
"""

from __future__ import annotations

import copy
import statistics
import threading
import uuid
from collections import defaultdict, deque
from datetime import datetime, timezone
from typing import Any, Deque, Dict, List, Optional, Sequence


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# ============================================================================
# TELEMETRY
# ============================================================================


class Telemetry:
    """Bounded, thread-safe metric store with honest percentile reporting."""

    def __init__(self, *, max_samples: int = 500) -> None:
        if max_samples < 1:
            raise ValueError("max_samples must be at least 1.")
        self.max_samples = max_samples
        self._lock = threading.Lock()
        self._samples: Dict[str, Deque[float]] = defaultdict(lambda: deque(maxlen=self.max_samples))
        self._counters: Dict[str, int] = defaultdict(int)
        self.started_at = _now()

    def record(self, metric: str, value: float, *, segment: Optional[str] = None) -> None:
        if value is None:
            return
        key = f"{metric}|{segment}" if segment else metric
        with self._lock:
            self._samples[key].append(float(value))

    def count(self, name: str, amount: int = 1, *, segment: Optional[str] = None) -> None:
        key = f"{name}|{segment}" if segment else name
        with self._lock:
            self._counters[key] += amount

    @staticmethod
    def _percentile(sorted_values: Sequence[float], pct: float) -> float:
        """Nearest-rank percentile (no interpolation: a reported value was really observed)."""

        rank = max(1, int(-(-pct / 100.0 * len(sorted_values) // 1)))
        return sorted_values[min(rank, len(sorted_values)) - 1]

    def summary(self, metric: str, *, segment: Optional[str] = None) -> Dict[str, Any]:
        key = f"{metric}|{segment}" if segment else metric
        with self._lock:
            values = sorted(self._samples.get(key, ()))
        if not values:
            return {"samples": 0, "mean": None, "min": None, "p50": None, "p95": None, "p99": None, "max": None}
        return {
            "samples": len(values),
            "mean": round(statistics.fmean(values), 4),
            "min": round(values[0], 4),
            "p50": round(self._percentile(values, 50), 4),
            "p95": round(self._percentile(values, 95), 4),
            "p99": round(self._percentile(values, 99), 4),
            "max": round(values[-1], 4),
        }

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            keys = list(self._samples.keys())
            counters = dict(self._counters)

        metrics: Dict[str, Any] = {}
        for key in keys:
            metric, _, segment = key.partition("|")
            entry = self.summary(metric, segment=segment or None)
            if segment:
                metrics.setdefault(metric, {}).setdefault("segments", {})[segment] = entry
            else:
                metrics.setdefault(metric, {}).update(entry)

        return {
            "since": self.started_at,
            "unit": "milliseconds unless the metric name says otherwise",
            "metrics": metrics,
            "counters": counters,
            "note": "values are measured; a metric with no samples reports null, never a target",
        }

    def reset(self) -> None:
        with self._lock:
            self._samples.clear()
            self._counters.clear()
            self.started_at = _now()


# ============================================================================
# POLICY (versioned, bounded, reversible)
# ============================================================================


class PolicyError(ValueError):
    """Raised when a proposed policy change is invalid."""


class PolicyStore:
    """
    ALPHA's tunable parameters. Deliberately tiny: learning can change only
    these, only within hard bounds, and every change is reversible.
    """

    DEFAULTS: Dict[str, Any] = {
        "parallel_min_gain": 1.15,
        "default_task_timeout_seconds": 30.0,
        "execution_timeout_seconds": 120.0,
        "target_timeouts": {},          # {"TARGET": seconds}
        "sequential_signatures": [],    # plan signatures measured not to benefit from parallelism
    }

    BOUNDS: Dict[str, tuple] = {
        "parallel_min_gain": (1.0, 3.0),
        "default_task_timeout_seconds": (1.0, 300.0),
        "execution_timeout_seconds": (5.0, 900.0),
    }
    TARGET_TIMEOUT_BOUNDS = (1.0, 300.0)
    MAX_TARGETS = 64
    MAX_SIGNATURES = 64

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._params: Dict[str, Any] = copy.deepcopy(self.DEFAULTS)
        self.version = 1
        self._history: List[Dict[str, Any]] = [
            {"version": 1, "at": _now(), "by": "system", "proposal_id": None, "change": "initial defaults", "params": copy.deepcopy(self._params)}
        ]

    # --- read ----------------------------------------------------------

    def get(self, name: str) -> Any:
        with self._lock:
            return copy.deepcopy(self._params[name])

    def timeout_for(self, target: Optional[str]) -> float:
        with self._lock:
            overrides = self._params["target_timeouts"]
            if target and target in overrides:
                return float(overrides[target])
            return float(self._params["default_task_timeout_seconds"])

    def is_sequential(self, signature: str) -> bool:
        with self._lock:
            return signature in self._params["sequential_signatures"]

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return {"version": self.version, "params": copy.deepcopy(self._params), "bounds": {k: list(v) for k, v in self.BOUNDS.items()}}

    def history(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [{k: v for k, v in h.items() if k != "params"} | {"params_digest": sorted(h["params"].keys())} for h in self._history]

    # --- write (always versioned) ---------------------------------------

    def apply(self, change: Dict[str, Any], *, by: str, proposal_id: Optional[str] = None) -> int:
        """Validate and apply ``change`` atomically. Returns the new version."""

        if not isinstance(change, dict) or not change:
            raise PolicyError("change must be a non-empty dict")

        with self._lock:
            candidate = copy.deepcopy(self._params)
            for name, value in change.items():
                self._apply_one(candidate, name, value)
            return self._commit(candidate, by=by, proposal_id=proposal_id, label=f"apply {sorted(change)}")

    def rollback(self, to_version: int, *, by: str) -> int:
        """Restore the parameters of an earlier version as a NEW version (history is never rewritten)."""

        with self._lock:
            for entry in self._history:
                if entry["version"] == to_version:
                    return self._commit(copy.deepcopy(entry["params"]), by=by, proposal_id=None, label=f"rollback to v{to_version}")
        raise PolicyError(f"unknown policy version: {to_version}")

    def _apply_one(self, params: Dict[str, Any], name: str, value: Any) -> None:
        if name in self.BOUNDS:
            low, high = self.BOUNDS[name]
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not (low <= float(value) <= high):
                raise PolicyError(f"{name} must be a number within [{low}, {high}] (got {value!r})")
            params[name] = float(value)
        elif name == "target_timeouts":
            if not isinstance(value, dict) or len(value) > self.MAX_TARGETS:
                raise PolicyError("target_timeouts must be a dict of at most %d targets" % self.MAX_TARGETS)
            low, high = self.TARGET_TIMEOUT_BOUNDS
            cleaned = {}
            for target, seconds in value.items():
                if not isinstance(target, str) or isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not (low <= float(seconds) <= high):
                    raise PolicyError(f"target timeout for {target!r} must be within [{low}, {high}] seconds")
                cleaned[target] = float(seconds)
            params["target_timeouts"] = cleaned
        elif name == "sequential_signatures":
            if not isinstance(value, list) or len(value) > self.MAX_SIGNATURES or not all(isinstance(v, str) for v in value):
                raise PolicyError("sequential_signatures must be a list of at most %d strings" % self.MAX_SIGNATURES)
            params["sequential_signatures"] = sorted(set(value))
        else:
            raise PolicyError(f"{name!r} is not a tunable parameter; learning cannot change it")

    def _commit(self, params: Dict[str, Any], *, by: str, proposal_id: Optional[str], label: str) -> int:
        self._params = params
        self.version += 1
        self._history.append({"version": self.version, "at": _now(), "by": by, "proposal_id": proposal_id, "change": label, "params": copy.deepcopy(params)})
        if len(self._history) > 100:
            del self._history[1:len(self._history) - 99]   # keep v1 plus the most recent 99
        return self.version


# ============================================================================
# LEARNING INTERFACE (proposals only)
# ============================================================================


class LearningInterface:
    """
    Converts measured execution evidence into PROPOSALS.

    It never applies anything: ``approve`` is the only door to a policy
    change, and it goes through ``PolicyStore`` validation and versioning.
    """

    VERSION = "1.0.0"

    MIN_TIMEOUTS_FOR_PROPOSAL = 2
    MIN_RUNS_FOR_PARALLEL_PROPOSAL = 3
    SPEEDUP_NOT_WORTH_IT = 1.05

    def __init__(self, policy: PolicyStore, *, max_proposals: int = 100) -> None:
        self.policy = policy
        self.max_proposals = max_proposals
        self._lock = threading.RLock()
        self._proposals: "Dict[str, Dict[str, Any]]" = {}
        self._order: List[str] = []
        self._timeouts: Dict[str, Dict[str, Any]] = defaultdict(lambda: {"count": 0, "max_ok_ms": 0.0})
        self._speedups: Dict[str, Deque[float]] = defaultdict(lambda: deque(maxlen=20))
        self._observed_runs = 0

    # --- evidence in ---------------------------------------------------

    def observe_execution(self, report: Dict[str, Any], *, signature: str, max_parallelism: int) -> List[str]:
        """Feed one finished execution report. Returns ids of NEW proposals."""

        created: List[str] = []
        with self._lock:
            self._observed_runs += 1

            for outcome in (report.get("tasks") or {}).values():
                target = outcome.get("target")
                if not target:
                    continue
                duration = outcome.get("duration_ms")
                if outcome.get("failure_type") == "TIMEOUT":
                    self._timeouts[target]["count"] += 1
                elif outcome.get("success") and isinstance(duration, (int, float)):
                    self._timeouts[target]["max_ok_ms"] = max(self._timeouts[target]["max_ok_ms"], float(duration))

            speedup = (report.get("timing_ms") or {}).get("parallel_speedup")
            if signature and max_parallelism > 1 and isinstance(speedup, (int, float)):
                self._speedups[signature].append(float(speedup))

            created += self._maybe_timeout_proposals()
            created += self._maybe_parallel_proposal(signature)
        return created

    def _maybe_timeout_proposals(self) -> List[str]:
        created: List[str] = []
        for target, data in self._timeouts.items():
            if data["count"] < self.MIN_TIMEOUTS_FOR_PROPOSAL or self._has_open("timeout", target):
                continue
            current = self.policy.timeout_for(target)
            suggested = round(min(self.policy.TARGET_TIMEOUT_BOUNDS[1], max(current * 1.5, data["max_ok_ms"] / 1000.0 * 2.0)), 1)
            if suggested <= current:
                continue
            overrides = dict(self.policy.get("target_timeouts"))
            overrides[target] = suggested
            created.append(self._create(
                kind="timeout", subject=target,
                evidence={"timeouts_observed": data["count"], "slowest_successful_ms": round(data["max_ok_ms"], 1), "current_timeout_seconds": current},
                change={"target_timeouts": overrides},
                rationale=f"{target} timed out {data['count']} times at {current}s; proposing {suggested}s",
            ))
        return created

    def _maybe_parallel_proposal(self, signature: str) -> List[str]:
        samples = self._speedups.get(signature)
        if not samples or len(samples) < self.MIN_RUNS_FOR_PARALLEL_PROPOSAL or self._has_open("parallelism", signature):
            return []
        if self.policy.is_sequential(signature):
            return []
        median = statistics.median(samples)
        if median >= self.SPEEDUP_NOT_WORTH_IT:
            return []
        current = list(self.policy.get("sequential_signatures"))
        return [self._create(
            kind="parallelism", subject=signature,
            evidence={"runs": len(samples), "median_measured_speedup": round(median, 3), "threshold": self.SPEEDUP_NOT_WORTH_IT},
            change={"sequential_signatures": current + [signature]},
            rationale=f"measured parallel speed-up was {median:.2f}x over {len(samples)} runs; parallel execution is not paying for its overhead",
        )]

    # --- proposals -----------------------------------------------------

    def _has_open(self, kind: str, subject: str) -> bool:
        return any(p["kind"] == kind and p["subject"] == subject and p["status"] == "PROPOSED" for p in self._proposals.values())

    def _create(self, *, kind: str, subject: str, evidence: Dict[str, Any], change: Dict[str, Any], rationale: str) -> str:
        proposal_id = uuid.uuid4().hex[:12]
        self._proposals[proposal_id] = {
            "proposal_id": proposal_id, "kind": kind, "subject": subject,
            "status": "PROPOSED", "created_at": _now(), "evidence": evidence,
            "change": change, "rationale": rationale, "reversible": True,
            "applied_version": None, "decided_by": None,
        }
        self._order.append(proposal_id)
        while len(self._order) > self.max_proposals:
            self._proposals.pop(self._order.pop(0), None)
        return proposal_id

    def list(self, status: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._lock:
            items = [copy.deepcopy(self._proposals[i]) for i in self._order if i in self._proposals]
        return [p for p in items if status is None or p["status"] == status]

    def get(self, proposal_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            p = self._proposals.get(proposal_id)
            return copy.deepcopy(p) if p else None

    def approve(self, proposal_id: str, *, by: str) -> Dict[str, Any]:
        """The ONLY way a proposal changes behaviour. Validated, versioned, reversible."""

        with self._lock:
            proposal = self._proposals.get(proposal_id)
            if proposal is None:
                raise PolicyError(f"unknown proposal: {proposal_id}")
            if proposal["status"] != "PROPOSED":
                raise PolicyError(f"proposal is already {proposal['status']}")
            version = self.policy.apply(proposal["change"], by=by, proposal_id=proposal_id)
            proposal.update({"status": "APPROVED", "applied_version": version, "decided_by": by, "decided_at": _now()})
            return copy.deepcopy(proposal)

    def reject(self, proposal_id: str, *, by: str, reason: str = "") -> Dict[str, Any]:
        with self._lock:
            proposal = self._proposals.get(proposal_id)
            if proposal is None:
                raise PolicyError(f"unknown proposal: {proposal_id}")
            if proposal["status"] != "PROPOSED":
                raise PolicyError(f"proposal is already {proposal['status']}")
            proposal.update({"status": "REJECTED", "decided_by": by, "decided_at": _now(), "reject_reason": reason[:200]})
            return copy.deepcopy(proposal)

    def summary(self) -> Dict[str, Any]:
        with self._lock:
            counts: Dict[str, int] = defaultdict(int)
            for p in self._proposals.values():
                counts[p["status"]] += 1
            return {
                "executions_observed": self._observed_runs,
                "proposals": dict(counts),
                "policy_version": self.policy.version,
                "auto_apply": False,
                "note": "proposals never take effect until explicitly approved; every change is versioned and reversible",
            }


__all__ = ["LearningInterface", "PolicyError", "PolicyStore", "Telemetry"]
