"""
VALE UNITY — Lifecycle Package

Tracks where every component is in UNITY's integration lifecycle
(blueprint section 7) and where UNITY itself is (safe initialization,
degraded operation, shutdown).

The lifecycle layer RECORDS and EXPOSES state. It does not recover
components: operational recovery belongs to SUPERVISOR.
"""

from .lifecycle_coordinator import (
    COMPONENT_STATUSES,
    STAGES,
    SYSTEM_STATES,
    LifecycleCoordinator,
)

__all__ = [
    "COMPONENT_STATUSES",
    "STAGES",
    "SYSTEM_STATES",
    "LifecycleCoordinator",
]
