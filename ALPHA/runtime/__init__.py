"""
VALE ALPHA - brain runtime layer.

The modules here connect ALPHA's execution engine (Planning, Scheduling,
Parallel, Recovery, monitoring, execution) to the rest of VALE: they read
HEROIC's handoff, resolve capabilities against the live brain network,
analyse structure, plan verification, observe real evidence, and measure.

Nothing in this package changes how ALPHA is connected to the AI core.
"""

from .cache import CacheManager, Freshness
from .capabilities import ActivationSelector, CapabilityRegistry
from .dispatcher import Dispatcher
from .intake import MissionIntake
from .models import AlphaStatus, MissionSnapshot, Observed, Outcome, Resolution, Route, Structure, TaskView, jsonable
from .observer import EvidenceObserver
from .store import AlphaRun, RunStore
from .structure import StructureAnalyzer
from .telemetry import LearningInterface, PolicyError, PolicyStore, Telemetry
from .verification import VerificationPlanner, VerificationStatus

__all__ = [
    "ActivationSelector", "AlphaRun", "AlphaStatus", "CacheManager", "CapabilityRegistry", "Dispatcher",
    "EvidenceObserver", "Freshness", "LearningInterface", "MissionIntake", "MissionSnapshot", "Observed",
    "Outcome", "PolicyError", "PolicyStore", "Resolution", "Route", "RunStore", "Structure",
    "StructureAnalyzer", "TaskView", "Telemetry", "VerificationPlanner", "VerificationStatus", "jsonable",
]
