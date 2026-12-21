"""
VALE UNITY — Memory / Knowledge Gateway and MCVL Integration Adapter

Memory, Knowledge and MCVL are SUPPORTING systems; none of them is a main brain
and none lives inside UNITY. These gateways give the rest of VALE one stable way
to reach them as soon as they are connected — and one honest answer until then.

What they enforce (blueprint 3.7, 3.9):

  Memory / Knowledge
    * records must carry provenance and a confidence;
    * an unverified HYPOTHESIS can never be written as ESTABLISHED knowledge;
    * with no provider connected the answer is UNAVAILABLE, never invented.

  MCVL
    * only an explicit VERIFIED verdict from the verifier counts as verified;
      any other reply is UNCERTAIN (the existing gateway defaults the same way);
    * the identity of the verifier travels with every result.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional


class MemoryKnowledgeGateway:
    KINDS = ("memory", "knowledge")

    def __init__(self, bridge: Any, fabric: Any) -> None:
        self.bridge = bridge
        self.fabric = fabric

    def provider(self, kind: str) -> Optional[str]:
        """The live component serving `kind`, or None."""

        kind = str(kind).strip().lower()

        for candidate in (kind.upper(), *self.bridge.providers(kind)):
            resolved = self.bridge.resolve_name(candidate)

            if resolved in self.bridge.adapters():
                return resolved

        return None

    def retrieve(
        self,
        kind: str,
        query: Any,
        requester: str,
        task_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        kind = str(kind).strip().lower()

        if kind not in self.KINDS:
            return {"ok": False, "status": "REJECTED", "detail": f"unknown kind '{kind}'"}

        provider = self.provider(kind)

        if provider is None:
            return {
                "ok": False,
                "status": "UNAVAILABLE",
                "kind": kind,
                "detail": f"no {kind.upper()} component is connected; nothing was retrieved",
            }

        delivery = self.fabric.send_message(
            requester,
            provider,
            "COGNITIVE_REQUEST",
            payload={"type": "retrieve", "kind": kind, "query": query,
                     "message": f"{kind} retrieval request"},
            task_id=task_id,
        )

        return {
            "ok": delivery.status == "DELIVERED",
            "status": delivery.status,
            "kind": kind,
            "provider": provider,
            "processed": delivery.processed,
            "response": delivery.response,
            "error": delivery.error,
            "provenance": {"provider": provider, "requested_by": str(requester).upper()},
        }

    def contribute(
        self,
        kind: str,
        record: Dict[str, Any],
        requester: str,
        task_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        kind = str(kind).strip().lower()

        problems: List[str] = []

        if kind not in self.KINDS:
            problems.append(f"unknown kind '{kind}'")

        if not isinstance(record, dict) or "content" not in record:
            problems.append("a record needs 'content'")
            record = record if isinstance(record, dict) else {}

        if not record.get("provenance"):
            problems.append("a record needs provenance (where did this come from?)")

        confidence = record.get("confidence")

        if not isinstance(confidence, (int, float)) or isinstance(confidence, bool) \
                or not 0.0 <= float(confidence) <= 1.0:
            problems.append("a record needs a confidence between 0 and 1")

        status = str(record.get("status", "HYPOTHESIS")).strip().upper()
        verification = record.get("verification")
        verified = isinstance(verification, dict) and str(verification.get("status", "")).upper() == "VERIFIED"

        if status == "ESTABLISHED" and not verified:
            problems.append(
                "an unverified record cannot be stored as ESTABLISHED; store it "
                "as HYPOTHESIS or attach a VERIFIED verification result"
            )

        if problems:
            return {"ok": False, "status": "REJECTED", "kind": kind, "problems": problems}

        provider = self.provider(kind)

        if provider is None:
            return {
                "ok": False,
                "status": "UNAVAILABLE",
                "kind": kind,
                "detail": f"no {kind.upper()} component is connected; nothing was stored",
            }

        delivery = self.fabric.send_message(
            requester,
            provider,
            "COGNITIVE_REQUEST",
            payload={"type": "store", "kind": kind, "record": dict(record, status=status),
                     "message": f"{kind} store request"},
            task_id=task_id,
        )

        return {
            "ok": delivery.status == "DELIVERED" and delivery.processed,
            "status": delivery.status,
            "kind": kind,
            "provider": provider,
            "processed": delivery.processed,
            "error": delivery.error,
        }

    def status(self) -> Dict[str, Any]:
        return {
            kind: (self.provider(kind) or "UNAVAILABLE")
            for kind in self.KINDS
        }

    def validate(self) -> Dict[str, Any]:
        warnings = [
            f"no {kind.upper()} component is connected"
            for kind, provider in self.status().items()
            if provider == "UNAVAILABLE"
        ]

        return {"valid": True, "errors": [], "warnings": warnings}

    diagnostics = status


class MCVLIntegrationAdapter:
    """
    Presents a connected verification provider to UNITY's VerificationGateway.

    The gateway calls verify(request); this adapter relays it to the provider
    through the fabric and converts the reply into a verdict, trusting ONLY an
    explicit VERIFIED / REJECTED status.
    """

    CAPABILITY = "verification"

    def __init__(self, bridge: Any, fabric: Any) -> None:
        self.bridge = bridge
        self.fabric = fabric

    def provider(self) -> Optional[str]:
        exact = self.bridge.resolve_name("MCVL")

        if exact in self.bridge.adapters():
            return exact

        live = self.bridge.providers(self.CAPABILITY)

        return live[0] if live else None

    def verify(self, request: Dict[str, Any]) -> Dict[str, Any]:
        provider = self.provider()

        if provider is None:
            return {
                "status": "UNCERTAIN",
                "confidence": 0.0,
                "uncertainty": 1.0,
                "findings": ["no verification provider is connected"],
                "provenance": [{"verifier": None}],
            }

        delivery = self.fabric.send_message(
            "UNITY",
            provider,
            "VERIFICATION_REQUEST",
            payload={"type": "verify", "request": request,
                     "message": "verification request"},
            task_id=request.get("task_id"),
        )

        identity = {"verifier": provider, "delivery": delivery.status}

        response = delivery.response if isinstance(delivery.response, dict) else {}
        verdict = str(response.get("status", "")).strip().upper()

        if delivery.status == "DELIVERED" and delivery.processed and verdict in ("VERIFIED", "REJECTED"):
            return {
                "status": verdict,
                "confidence": response.get("confidence", 0.0),
                "uncertainty": response.get("uncertainty", 1.0),
                "evidence": response.get("evidence"),
                "findings": response.get("findings"),
                "contradictions": response.get("contradictions"),
                "provenance": [identity],
            }

        reason = (
            delivery.error
            or "the provider did not return an explicit VERIFIED/REJECTED verdict"
        )

        return {
            "status": "UNCERTAIN",
            "confidence": 0.0,
            "uncertainty": 1.0,
            "findings": [f"not verified: {reason}"],
            "provenance": [identity],
        }

    __call__ = verify
