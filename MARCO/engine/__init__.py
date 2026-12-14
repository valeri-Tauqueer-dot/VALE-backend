"""
VALE MARCO - reasoning engine

Everything MARCO does is built from the modules below. They are plain Python,
need no network and no third-party library, and none of them imports another
brain. ``MARCO/marco_brain.py`` wraps them in the VALE brain interface behind
an import guard, so a fault here can never stop the server.

    models        shared vocabulary: labels, conclusion levels, JSON safety
    lexicon       the small domain lexicon and methodology guidance
    question      question analysis: intent, domain, relation, time, gaps
    temporal      dates, freshness, timelines
    sources       source evaluation: domain class, dates, relevance, independence
    evidence      numbers, contradictions, agreement
    ledger        the epistemic ledger (the eight labels, enforced)
    patterns      statistics on supplied series
    causal        competing explanations and the hypothesis engine
    scenarios     scenario, problem, comparison and analogy frameworks
    world         the light world model
    critic        the self-critic
    verification  verification requests out, verdicts in
    knowledge     the controlled knowledge store
    monitor       on-demand change detection (no background service)
    telemetry     measured counters and latencies
    store         the bounded analysis store
    synthesis     the lifecycle engine and the section-9 contract
"""

from .causal import CausalError, CausalScaffold, HypothesisEngine
from .critic import RULES as CRITIC_RULES, SelfCritic, downgrade
from .evidence import agreement_clusters, extract_numbers, find_contradictions, split_sentences
from .knowledge import KnowledgeError, KnowledgeStore
from .ledger import EpistemicLedger, LedgerError, evidence_quality, is_marco
from .models import ALL_LABELS, CONCLUSION_ORDER, Conclusion, Label, jsonable
from .monitor import ExternalIntelligenceMonitor, MonitorError
from .question import QuestionAnalyzer
from .scenarios import AnalogyChecklist, ComparisonFramework, ProblemStructurer, ScenarioBuilder
from .sources import SourceEvaluator
from .store import AnalysisStore
from .synthesis import CONTRACT_VERSION, GLOBAL_LIMITS, MarcoEngine
from .telemetry import Telemetry
from .temporal import build_timeline, extract_dates, freshness
from .verification import VerificationAdapter, VerificationError
from .world import WorldModel
from . import patterns

__all__ = [
    "ALL_LABELS", "AnalogyChecklist", "AnalysisStore", "CONCLUSION_ORDER", "CONTRACT_VERSION", "CRITIC_RULES", "CausalError", "CausalScaffold",
    "ComparisonFramework", "Conclusion", "EpistemicLedger", "ExternalIntelligenceMonitor", "GLOBAL_LIMITS", "HypothesisEngine", "KnowledgeError",
    "KnowledgeStore", "Label", "LedgerError", "MarcoEngine", "MonitorError", "ProblemStructurer", "QuestionAnalyzer", "ScenarioBuilder", "SelfCritic",
    "SourceEvaluator", "Telemetry", "VerificationAdapter", "VerificationError", "WorldModel", "agreement_clusters", "build_timeline", "downgrade",
    "evidence_quality", "extract_dates", "extract_numbers", "find_contradictions", "freshness", "is_marco", "jsonable", "patterns", "split_sentences",
]
