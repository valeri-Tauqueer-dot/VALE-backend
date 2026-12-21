"""
VALE UNITY — Version / Rollback Manager (blueprint sections 3.10 and 12)

Evolution must not mean uncontrolled self-modification. This manager is the
only pathway UNITY offers for changing its own INTEGRATION configuration
(routes, thresholds, contract settings). It never rewrites code.

A change must be:
    PROPOSED    with a description, the evidence that motivated it, an apply
                action, and a rollback action;
    AUTHORIZED  by someone OTHER than the proposer (a component cannot approve
                its own change; "evolution must not bypass authorization");
    CHECKED     an optional check must pass before AND after the change;
    APPLIED     and, if the post-change check fails or the apply raises, it is
                ROLLED BACK automatically and the failure is recorded.

Every step is kept in a bounded change history.
"""

from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
from threading import RLock
from typing import Any, Callable, Deque, Dict, List, Optional

PROPOSED = "PROPOSED"
AUTHORIZED = "AUTHORIZED"
APPLIED = "APPLIED"
ROLLED_BACK = "ROLLED_BACK"
FAILED = "FAILED"
REJECTED = "REJECTED"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class ChangeRecord:
    def __init__(self, change_id: str, description: str, proposed_by: str,
                 evidence: List[Any], apply_fn: Callable[[], Any],
                 rollback_fn: Callable[[], Any],
                 check_fn: Optional[Callable[[], bool]], critical: bool) -> None:
        self.change_id = change_id
        self.description = description
        self.proposed_by = str(proposed_by).strip().upper()
        self.evidence = list(evidence)
        self.apply_fn = apply_fn
        self.rollback_fn = rollback_fn
        self.check_fn = check_fn
        self.critical = critical
        self.status = PROPOSED
        self.authorized_by: Optional[str] = None
        self.log: List[Dict[str, Any]] = []
        self.created_at = _now()

    def note(self, event: str, detail: str = "") -> None:
        self.log.append({"event": event, "detail": detail, "at": _now()})

    def to_dict(self) -> Dict[str, Any]:
        return {
            "change_id": self.change_id,
            "description": self.description,
            "proposed_by": self.proposed_by,
            "authorized_by": self.authorized_by,
            "critical": self.critical,
            "status": self.status,
            "evidence": list(self.evidence),
            "created_at": self.created_at,
            "log": list(self.log),
        }


class VersionRollbackManager:
    MAX_CHANGES = 200

    def __init__(self, bridge: Any = None, contracts: Any = None) -> None:
        self.bridge = bridge
        self.contracts = contracts

        self._lock = RLock()
        self._changes: Dict[str, ChangeRecord] = {}
        self._order: Deque[str] = deque(maxlen=self.MAX_CHANGES)
        self._seq = 0

    # ------------------------------------------------------------------

    def propose(
        self,
        description: str,
        apply_fn: Callable[[], Any],
        rollback_fn: Callable[[], Any],
        proposed_by: str = "UNITY",
        evidence: Optional[List[Any]] = None,
        check_fn: Optional[Callable[[], bool]] = None,
        critical: bool = True,
    ) -> str:
        if not callable(apply_fn) or not callable(rollback_fn):
            raise ValueError("A change needs both an apply action and a rollback action.")

        with self._lock:
            self._seq += 1
            change_id = f"UNITY-CHANGE-{self._seq:04d}"

            record = ChangeRecord(change_id, description, proposed_by,
                                  evidence or [], apply_fn, rollback_fn,
                                  check_fn, critical)
            record.note("PROPOSED", description)

            if len(self._order) == self._order.maxlen:
                self._changes.pop(self._order[0], None)

            self._changes[change_id] = record
            self._order.append(change_id)

            return change_id

    def authorize(self, change_id: str, by: str) -> Dict[str, Any]:
        by = str(by).strip().upper()

        with self._lock:
            record = self._changes.get(change_id)

            if record is None:
                return {"ok": False, "status": "NOT_FOUND"}

            if record.status != PROPOSED:
                return {"ok": False, "status": record.status,
                        "detail": "only a PROPOSED change can be authorized"}

            if not by or by == record.proposed_by:
                record.note("AUTHORIZATION_REFUSED", f"'{by}' may not authorize its own change")
                return {"ok": False, "status": "DENIED",
                        "detail": "a change cannot be authorized by its proposer"}

            record.status = AUTHORIZED
            record.authorized_by = by
            record.note("AUTHORIZED", by)

            return {"ok": True, "status": AUTHORIZED, "authorized_by": by}

    def apply(self, change_id: str) -> Dict[str, Any]:
        with self._lock:
            record = self._changes.get(change_id)

            if record is None:
                return {"ok": False, "status": "NOT_FOUND"}

            if record.critical and record.status != AUTHORIZED:
                record.note("APPLY_REFUSED", f"status is {record.status}, not AUTHORIZED")
                return {"ok": False, "status": "NOT_AUTHORIZED",
                        "detail": "a critical change must be authorized before it is applied"}

            if record.status not in (AUTHORIZED, PROPOSED):
                return {"ok": False, "status": record.status, "detail": "already finished"}

            # pre-check
            if record.check_fn is not None:
                try:
                    if not record.check_fn():
                        record.status = REJECTED
                        record.note("PRE_CHECK_FAILED")
                        return {"ok": False, "status": REJECTED, "detail": "the pre-change check failed"}
                except Exception as exc:
                    record.status = REJECTED
                    record.note("PRE_CHECK_ERROR", str(exc))
                    return {"ok": False, "status": REJECTED, "detail": f"pre-check raised: {exc}"}

            try:
                record.apply_fn()
            except Exception as exc:
                record.note("APPLY_ERROR", f"{type(exc).__name__}: {exc}")
                return self._rollback_locked(record, f"apply raised {type(exc).__name__}: {exc}", FAILED)

            # post-check
            if record.check_fn is not None:
                try:
                    healthy = bool(record.check_fn())
                except Exception as exc:
                    healthy = False
                    record.note("POST_CHECK_ERROR", str(exc))

                if not healthy:
                    return self._rollback_locked(record, "the post-change check failed", FAILED)

            record.status = APPLIED
            record.note("APPLIED")

            return {"ok": True, "status": APPLIED, "change_id": change_id}

    def rollback(self, change_id: str, reason: str = "requested") -> Dict[str, Any]:
        with self._lock:
            record = self._changes.get(change_id)

            if record is None:
                return {"ok": False, "status": "NOT_FOUND"}

            if record.status != APPLIED:
                return {"ok": False, "status": record.status,
                        "detail": "only an APPLIED change can be rolled back"}

            return self._rollback_locked(record, reason, ROLLED_BACK)

    def _rollback_locked(self, record: ChangeRecord, reason: str, final: str) -> Dict[str, Any]:
        try:
            record.rollback_fn()
            record.note("ROLLED_BACK", reason)
            record.status = ROLLED_BACK if final == ROLLED_BACK else FAILED
            return {"ok": final == ROLLED_BACK, "status": record.status,
                    "detail": reason, "rolled_back": True}
        except Exception as exc:
            record.status = FAILED
            record.note("ROLLBACK_ERROR", f"{type(exc).__name__}: {exc}")
            return {"ok": False, "status": FAILED, "rolled_back": False,
                    "detail": f"{reason}; ROLLBACK ALSO FAILED: {exc} — manual attention required"}

    # ------------------------------------------------------------------

    def history(self, limit: int = 20) -> List[Dict[str, Any]]:
        with self._lock:
            ids = list(self._order)[-max(0, int(limit)):]
            return [self._changes[i].to_dict() for i in ids if i in self._changes]

    def versions(self) -> Dict[str, Any]:
        """Component and contract versions UNITY currently sees."""

        components: Dict[str, Any] = {}

        if self.bridge is not None:
            for name, manifest in self.bridge.manifests().items():
                components[name] = {
                    "version": manifest.version,
                    "contract_version": manifest.contract_version,
                }

        return {
            "components": components,
            "supported_contract_majors": list(getattr(self.contracts, "supported_majors", ())),
        }

    def diagnostics(self) -> Dict[str, Any]:
        with self._lock:
            by_status: Dict[str, int] = {}

            for record in self._changes.values():
                by_status[record.status] = by_status.get(record.status, 0) + 1

            return {"changes": len(self._changes), "by_status": by_status}

    def validate(self) -> Dict[str, Any]:
        warnings: List[str] = []

        with self._lock:
            for record in self._changes.values():
                if record.status == FAILED:
                    warnings.append(f"{record.change_id}: failed ({record.log[-1]['detail']})")

        return {"valid": True, "errors": [], "warnings": warnings}
