"""
VALE ALPHA - Verification Planner

File:
    ALPHA/runtime/verification.py

Purpose:
    Decide WHERE verification must happen in an execution plan, state what
    evidence each checkpoint requires, and report honestly whether those
    checkpoints are planned, executed, missing or impossible.

Architectural boundary (ALPHA spec, section 3.11):
    ALPHA PLANS verification checkpoints. MCVL (or the designated verifier -
    COGNITIVE in the current network) PERFORMS the verification.

    Consequently this module will never say that a claim is "verified".
    The strongest statement it can make is that a verification CHECKPOINT
    was executed - which is a statement about a workflow step, not about
    the truth of the claims it examined.

Guarantees it states and enforces:
    * speed optimisation can never remove a mandatory checkpoint
      (``check_preserved``);
    * a mission that requires verification but has no verification task is
      reported as a GAP, not quietly accepted;
    * an unavailable verifier is reported as unavailable, never assumed to
      have run;
    * time-sensitive subjects are flagged so freshness evidence is required.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Sequence, Set

from .capabilities import CapabilityRegistry
from .models import Observed, TaskView

# Capabilities whose outputs go stale: verification must check freshness.
_TIME_SENSITIVE_CAPABILITIES = {"external_information", "market_data", "market_intelligence", "news_data"}

# Kinds that produce claims a verifier should look at.
_CLAIM_KINDS = {"REASONING", "KNOWLEDGE", "DATA", "BRAIN"}

RULES = (
    "speed optimisation never removes a mandatory verification checkpoint",
    "an unverified result is never presented as verified",
    "an unavailable verifier is reported as unavailable, never assumed to have run",
    "ALPHA plans checkpoints; MCVL / the designated verifier performs verification",
)


class VerificationStatus:
    NOT_REQUIRED = "NOT_REQUIRED"
    PLANNED = "PLANNED"                          # checkpoints exist; none executed yet
    REQUIRED_NOT_PLANNED = "REQUIRED_NOT_PLANNED"  # gap: required but the plan has no checkpoint
    VERIFIER_UNAVAILABLE = "VERIFIER_UNAVAILABLE"
    CHECKPOINT_EXECUTED = "CHECKPOINT_EXECUTED"  # every checkpoint ran (NOT the same as "claims verified")
    CHECKPOINT_FAILED = "CHECKPOINT_FAILED"
    CHECKPOINT_PARTIAL = "CHECKPOINT_PARTIAL"


class VerificationPlanner:
    VERSION = "1.0.0"
    DEFAULT_VERIFIER_CAPABILITY = "verification"

    # ------------------------------------------------------------------
    # PLAN
    # ------------------------------------------------------------------

    def plan(
        self,
        views: Sequence[TaskView],
        *,
        requires_verification: bool,
        registry: CapabilityRegistry,
    ) -> Dict[str, Any]:
        by_name = {v.name: v for v in views}
        verifier_tasks = [v for v in views if v.verification or v.kind == "VERIFICATION"]
        verifier_names = {v.name for v in verifier_tasks}

        checkpoints: List[Dict[str, Any]] = []
        for index, task in enumerate(verifier_tasks, start=1):
            subjects = [name for name in (task.depends_on + task.soft_depends_on) if name not in verifier_names]
            time_sensitive = [
                name for name in subjects
                if self._time_sensitive(by_name.get(name))
            ]
            requirements = ["provenance of each material claim", "uncertainty and confidence stated", "contradiction check across subjects"]
            if time_sensitive:
                requirements.append("freshness: timestamp and age of time-sensitive inputs")
            checkpoints.append({
                "id": f"vc{index}",
                "task": task.name,
                "origin": "PLAN",
                "verifier": task.provider or task.target,
                "verifier_available": task.available,
                "mandatory": task.mandatory,
                "subjects": subjects,
                "time_sensitive_subjects": time_sensitive,
                "evidence_requirements": requirements,
                "status": VerificationStatus.PLANNED if task.available else VerificationStatus.VERIFIER_UNAVAILABLE,
            })

        gaps: List[str] = []
        required = bool(requires_verification or checkpoints)

        if requires_verification and not checkpoints:
            gaps.append("verification is required but the plan contains no verification task")

        protected = self._protected(views, verifier_names)
        unprotected = [
            v.name for v in views
            if v.kind in _CLAIM_KINDS and v.name not in verifier_names and v.name not in protected
        ] if required else []
        if required and checkpoints and unprotected:
            gaps.append("claim-producing task(s) with no downstream verification checkpoint: " + ", ".join(unprotected))

        verifier_providers = registry.providers_for(self.DEFAULT_VERIFIER_CAPABILITY)
        unavailable_checkpoints = [c for c in checkpoints if not c["verifier_available"]]

        if not required:
            status = VerificationStatus.NOT_REQUIRED
        elif not checkpoints:
            status = VerificationStatus.REQUIRED_NOT_PLANNED
        elif unavailable_checkpoints and len(unavailable_checkpoints) == len(checkpoints):
            status = VerificationStatus.VERIFIER_UNAVAILABLE
        else:
            status = VerificationStatus.PLANNED

        return {
            "required": required,
            "status": status,
            "checkpoints": checkpoints,
            "verifier_capability": self.DEFAULT_VERIFIER_CAPABILITY,
            "verifier_providers": list(verifier_providers),
            "gaps": gaps,
            "unprotected_subjects": unprotected,
            "rules": list(RULES),
        }

    # ------------------------------------------------------------------
    # EVALUATION (from observed / executed task statuses)
    # ------------------------------------------------------------------

    def evaluate(self, plan: Dict[str, Any], statuses: Dict[str, str]) -> Dict[str, Any]:
        """
        Update checkpoint states from task statuses (name -> Observed.* or a
        Core task status string). Returns a new dict; never says "verified".
        """

        checkpoints = [dict(c) for c in plan.get("checkpoints", [])]
        ran = failed = 0

        for checkpoint in checkpoints:
            status = statuses.get(checkpoint["task"])
            if status in (Observed.COMPLETED_OBSERVED, "COMPLETED"):
                checkpoint["status"] = VerificationStatus.CHECKPOINT_EXECUTED
                ran += 1
            elif status in (Observed.FAILED_OBSERVED, Observed.UNAVAILABLE, "FAILED", "TIMED_OUT"):
                checkpoint["status"] = VerificationStatus.CHECKPOINT_FAILED
                failed += 1

        total = len(checkpoints)
        if not plan.get("required"):
            overall = VerificationStatus.NOT_REQUIRED
        elif plan.get("status") == VerificationStatus.REQUIRED_NOT_PLANNED:
            overall = VerificationStatus.REQUIRED_NOT_PLANNED
        elif total and ran == total:
            overall = VerificationStatus.CHECKPOINT_EXECUTED
        elif failed and not ran:
            overall = VerificationStatus.CHECKPOINT_FAILED
        elif ran or failed:
            overall = VerificationStatus.CHECKPOINT_PARTIAL
        else:
            overall = plan.get("status", VerificationStatus.PLANNED)

        updated = dict(plan)
        updated["checkpoints"] = checkpoints
        updated["status"] = overall
        updated["note"] = (
            "a checkpoint being executed does not mean the claims are true; "
            "that judgement belongs to the verifier and the domain brains"
        )
        return updated

    # ------------------------------------------------------------------
    # GUARD
    # ------------------------------------------------------------------

    def check_preserved(self, plan: Dict[str, Any], executable_task_names: Iterable[str]) -> List[str]:
        """
        Violations if any MANDATORY checkpoint is missing from what is about
        to be executed. Used before execution so optimisation can never
        silently drop verification.
        """

        present = set(executable_task_names)
        return [
            f"mandatory verification checkpoint {c['task']!r} was removed from the executable plan"
            for c in plan.get("checkpoints", [])
            if c.get("mandatory") and c["task"] not in present
        ]

    # ------------------------------------------------------------------
    # HELPERS
    # ------------------------------------------------------------------

    @staticmethod
    def _time_sensitive(view: Optional[TaskView]) -> bool:
        if view is None:
            return False
        return (view.capability in _TIME_SENSITIVE_CAPABILITIES) or view.kind == "DATA"

    @staticmethod
    def _protected(views: Sequence[TaskView], verifier_names: Set[str]) -> Set[str]:
        """Names of tasks that sit upstream of at least one verification task."""

        by_name = {v.name: v for v in views}
        protected: Set[str] = set()
        stack = list(verifier_names)
        while stack:
            current = by_name.get(stack.pop())
            if current is None:
                continue
            for prerequisite in current.depends_on + current.soft_depends_on:
                if prerequisite not in protected:
                    protected.add(prerequisite)
                    stack.append(prerequisite)
        return protected


__all__ = ["RULES", "VerificationPlanner", "VerificationStatus"]
