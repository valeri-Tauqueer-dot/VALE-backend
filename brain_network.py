"""
VALE Brain Network
==================

Dynamic cognitive orchestration layer for VALE.

Important architectural rule:

    REGISTERED BRAIN != ACTIVE BRAIN

A brain is registered because it exists and is available.
A brain is executed only when the current task requires it.

The network provides:

    - shared task state
    - brain registration
    - brain-to-brain communication
    - capability-aware task planning
    - dynamic brain selection
    - optional Internet research
    - selected-brain execution
    - verification hooks
    - UNITY synthesis hooks
    - operational telemetry

Generation AI OS is NOT treated as a specialized brain here.
It is the operating/infrastructure layer around this network.
"""

from __future__ import annotations

from datetime import datetime, timezone
from threading import RLock
import re
from typing import Any, Dict, List, Optional, Set


from brain_state import VALEBrainState
from vale_connector import VALEConnector


_BULLISH_WORDS = {
    "rise", "rises", "rising", "rose", "rally", "rallies", "rallied", "gain",
    "gains", "gained", "climb", "climbs", "climbing", "climbed", "surge",
    "surges", "surged", "higher", "bullish", "soar", "soars", "soared", "jump",
    "jumps", "jumped", "strengthen", "strengthens", "strengthened", "advance",
    "advances", "advanced", "rebound", "rebounds", "rebounded", "uptrend",
}
_BEARISH_WORDS = {
    "fall", "falls", "falling", "fell", "drop", "drops", "dropped", "dropping",
    "decline", "declines", "declined", "declining", "slump", "slumps",
    "slumped", "lower", "bearish", "plunge", "plunges", "plunged", "sink",
    "sinks", "sank", "weaken", "weakens", "weakened", "slide", "slides",
    "slid", "crash", "crashes", "crashed", "selloff", "tumbles", "tumbled",
    "retreat", "retreats", "retreated", "downtrend",
}


def _news_direction(text: str) -> str:
    """
    A plain, free, keyword-count read of one piece of text's own
    direction - NOT real sentiment analysis, just counting a fixed,
    small list of common bullish/bearish market words. Used only to tag
    a news item as supports/contradicts before handing it to MCVL (see
    verify_results() below), never shown or used for anything stronger
    than that one yes/no tag. Returns "" (no opinion) on a tie or no
    match at all - never guesses.
    """
    words = set(re.findall(r"[a-z]+", (text or "").lower()))
    bulls = len(words & _BULLISH_WORDS)
    bears = len(words & _BEARISH_WORDS)
    if bulls > bears:
        return "bullish"
    if bears > bulls:
        return "bearish"
    return ""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class BrainNetwork:

    NETWORK_VERSION = "2.0"

    # ------------------------------------------------------------------
    # Brain categories
    # ------------------------------------------------------------------

    CORE_BRAINS = {
        "UNITY",
        "HEROIC",
        "ALPHA",
    }

    SPECIALIZED_BRAINS = {
        "LEGEND",
        "MARCO",
        "FEELING",
        "FEELINGS",
    }

    SUPPORTING_BRAINS = {
        "COGNITIVE",
    }

    BRAIN_ALIASES = {
        "FEELING": "FEELINGS",
        "FEEL": "FEELINGS",
    }

    OPERATIONAL_BRAINS = {
        "SUPERVISOR",
    }

    # ------------------------------------------------------------------
    # Capability mapping
    # ------------------------------------------------------------------

    CAPABILITY_TO_BRAINS = {
        "integration": {"UNITY"},
        "objective_intelligence": {"HEROIC"},
        "orchestration": {"ALPHA"},
        "performance": {"ALPHA"},
        "market_intelligence": {"LEGEND"},
        "trading_intelligence": {"LEGEND"},
        "market_data": {"LEGEND"},
        "strategy_intelligence": {"LEGEND"},
        "general_reasoning": {"MARCO"},
        "cross_domain_reasoning": {"MARCO"},
        "human_understanding": {"FEELING", "FEELINGS"},
        "emotional_context": {"FEELING", "FEELINGS"},
        "human_perspective": {"FEELING", "FEELINGS"},
        "cognitive_support": {"COGNITIVE"},
        "verification": {"COGNITIVE"},
        "system_monitoring": {"SUPERVISOR"},
    }

    # ------------------------------------------------------------------
    # Keyword routing
    # ------------------------------------------------------------------

    MARKET_KEYWORDS = {
        "btc",
        "bitcoin",
        "crypto",
        "cryptocurrency",
        "ethereum",
        "eth",
        "solana",
        "sol",
        "stock",
        "stocks",
        "share",
        "shares",
        "market",
        "markets",
        "trading",
        "trade",
        "trader",
        "forex",
        "price",
        "prices",
        "chart",
        "technical analysis",
        "market structure",
        "liquidity",
        "volatility",
        "regime",
        "support",
        "resistance",
        "portfolio",
        "strategy",
        "backtest",
        "backtesting",
        "drawdown",
        # Commodities - none of these were here before, so a plain
        # "should I buy gold" never even reached MARKET_INTELLIGENCE.
        "gold",
        "silver",
        "oil",
        "crude",
        "copper",
        "commodity",
        "commodities",
        "natural gas",
        # Currencies and pairs.
        "rupee",
        "dollar",
        "euro",
        "yen",
        "usd",
        "inr",
        "eur",
        "gbp",
        "jpy",
        "eurusd",
        "usdinr",
        "gbpusd",
        "currency pair",
        # Indices.
        "nifty",
        "sensex",
        "nasdaq",
        "dow jones",
        "s&p 500",
        "ftse",
        # Action/sentiment words - common in a trading question, and
        # already paired with the specific-instrument words above so a
        # bare "should I buy" alone still doesn't force this path.
        "buy",
        "sell",
        "invest",
        "investing",
        "investment",
        "bullish",
        "bearish",
    }

    HUMAN_KEYWORDS = {
        "feel",
        "feeling",
        "feelings",
        "emotion",
        "emotional",
        "relationship",
        "girlfriend",
        "boyfriend",
        "love",
        "romantic",
        "message",
        "apology",
        "apologize",
        "sorry",
        "sad",
        "angry",
        "frustrated",
        "confused",
        "anxious",
        "perspective",
        "empathy",
        "human",
    }

    # Emotional cues that should ALWAYS reach the feelings brain, even when
    # the message is also about markets ("I feel scared about my trade").
    # Matched as whole words (HUMAN_KEYWORDS above uses plain substrings).
    EMOTION_CUE_KEYWORDS = frozenset(
        {
            "feel", "feeling", "feelings", "felt", "emotion", "emotional",
            "sad", "angry", "frustrated", "frustrating", "confused",
            "anxious", "anxiety", "scared", "afraid", "worried", "worry",
            "nervous", "fear", "stressed", "stress", "panic", "panicking",
            "overwhelmed", "upset", "disappointed", "discouraged",
            "excited", "happy", "hopeless", "depressed", "lonely",
            "ashamed", "guilty", "regret", "regretting",
        }
    )

    GENERAL_REASONING_KEYWORDS = {
        "why",
        "explain",
        "compare",
        "reason",
        "reasoning",
        "analyze",
        "analysis",
        "logic",
        "cause",
        "causal",
        "problem",
        "decision",
        "plan",
        "design",
        "architecture",
        "system",
        "research",
        "evaluate",
        "evaluate",
        "pros",
        "cons",
    }

    # Questions that normally require fresh external information.
    EXTERNAL_INFORMATION_KEYWORDS = {
        "today",
        "today's",
        "now",
        "right now",
        "currently",
        "current",
        "latest",
        "recent",
        "news",
        "this week",
        "this month",
        "yesterday",
        "tomorrow",
        "live",
        "real time",
        "realtime",
        "price",
        "prices",
        "weather",
        "score",
        "scores",
        "election",
        "outage",
    }

    # ------------------------------------------------------------------
    # Construction
    # ------------------------------------------------------------------

    def __init__(
        self,
        connector: VALEConnector,
        max_brain_rounds: int = 3,
        max_events_per_task: int = 500,
    ):
        self.connector = connector

        self.brains: Dict[str, Any] = {}
        self.tasks: Dict[str, VALEBrainState] = {}

        self.max_brain_rounds = max(1, int(max_brain_rounds))
        self.max_events_per_task = max(50, int(max_events_per_task))

        self._lock = RLock()

    # ------------------------------------------------------------------
    # Registration
    # ------------------------------------------------------------------

    def register(self, brain: Any) -> Any:
        if brain is None:
            raise ValueError("Cannot register an empty brain.")

        name = str(
            getattr(brain, "brain_name", "")
            or getattr(brain, "name", "")
        ).strip().upper()

        if not name:
            raise ValueError(
                "Brain must expose brain_name or name."
            )

        with self._lock:
            if name in self.brains:
                raise ValueError(
                    f"Brain '{name}' is already registered."
                )

            self.brains[name] = brain

            attach = getattr(brain, "attach_network", None)

            if callable(attach):
                attach(self)

        return brain

    def unregister(self, brain_name: str) -> bool:
        name = brain_name.strip().upper()

        with self._lock:
            return self.brains.pop(name, None) is not None

    def get_brain(
        self,
        brain_name: str,
    ) -> Optional[Any]:

        return self.brains.get(
            brain_name.strip().upper()
        )

    def brain_names(self) -> List[str]:
        with self._lock:
            return list(self.brains.keys())

    # ------------------------------------------------------------------
    # Task state
    # ------------------------------------------------------------------

    def create_task(
        self,
        user_message: str,
        conversation: Optional[List[Dict[str, Any]]] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> VALEBrainState:

        state = VALEBrainState(
            user_message=user_message,
            conversation=conversation,
            metadata=metadata,
        )

        # Standard shared-state keys for the user's text. HEROIC (and any
        # future brain) reads these; before this, only state.user_message
        # held the text, so HEROIC reported "no user request".
        state.set("user_request", user_message)
        state.set("user_input", user_message)

        state.set(
            "network_version",
            self.NETWORK_VERSION,
        )

        state.set(
            "registered_brains",
            self.brain_names(),
        )

        state.set(
            "active_brains",
            [],
        )

        state.set(
            "internet_research_performed",
            False,
        )

        state.set(
            "external_information_required",
            False,
        )

        state.event(
            "task_created",
            "VALE_NETWORK",
            payload={
                "task_id": state.task_id,
                "registered_brain_count": len(self.brains),
            },
        )

        with self._lock:
            self.tasks[state.task_id] = state

        return state

    def get_task(
        self,
        task_id: str,
    ) -> Optional[VALEBrainState]:

        with self._lock:
            return self.tasks.get(task_id)

    def close_task(
        self,
        task_id: str,
    ) -> Optional[VALEBrainState]:

        with self._lock:
            return self.tasks.pop(task_id, None)

    # ------------------------------------------------------------------
    # Brain communication
    # ------------------------------------------------------------------

    def ask(
        self,
        source_brain: str,
        target_brain: str,
        message: str,
        state: VALEBrainState,
        payload: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:

        source = source_brain.strip().upper()
        target = target_brain.strip().upper()

        target_instance = self.get_brain(target)

        if target_instance is None:

            state.event(
                "brain_message_failed",
                source,
                target,
                {
                    "reason": "target_brain_not_found",
                    "message": message,
                },
            )

            return {
                "success": False,
                "source": source,
                "target": target,
                "error": (
                    f"Brain '{target}' is not registered."
                ),
            }

        state.event(
            "brain_message",
            source,
            target,
            {
                "message": message,
                "data": payload or {},
            },
        )

        receive = getattr(
            target_instance,
            "receive_message",
            None,
        )

        if not callable(receive):

            return {
                "success": False,
                "source": source,
                "target": target,
                "error": (
                    f"Brain '{target}' does not "
                    "implement receive_message()."
                ),
            }

        try:

            result = receive(
                message=message,
                state=state,
                source_brain=source,
                payload=payload or {},
            )

            state.event(
                "brain_message_completed",
                target,
                source,
                {
                    "message": message,
                },
            )

            return {
                "success": True,
                "source": source,
                "target": target,
                "result": result,
            }

        except Exception as exc:

            state.event(
                "brain_message_error",
                target,
                source,
                {
                    "error": str(exc),
                },
            )

            return {
                "success": False,
                "source": source,
                "target": target,
                "error": str(exc),
            }

    def broadcast(
        self,
        source_brain: str,
        message: str,
        state: VALEBrainState,
        payload: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:

        source = source_brain.strip().upper()

        return {
            name: self.ask(
                source,
                name,
                message,
                state,
                payload,
            )
            for name in self.brain_names()
            if name != source
        }

    # ------------------------------------------------------------------
    # Brain execution
    # ------------------------------------------------------------------

    def run_brain(
        self,
        brain_name: str,
        state: VALEBrainState,
    ) -> Dict[str, Any]:

        name = brain_name.strip().upper()

        brain = self.get_brain(name)

        if brain is None:

            return {
                "success": False,
                "brain": name,
                "error": "Brain not registered.",
            }

        think = getattr(
            brain,
            "think",
            None,
        )

        if not callable(think):

            return {
                "success": False,
                "brain": name,
                "error": (
                    "Brain does not implement think()."
                ),
            }

        state.event(
            "brain_think_started",
            name,
        )

        try:

            result = think(state)

            state.event(
                "brain_think_completed",
                name,
            )

            return {
                "success": True,
                "brain": name,
                "result": result,
            }

        except Exception as exc:

            state.event(
                "brain_think_error",
                name,
                payload={
                    "error": str(exc),
                },
            )

            return {
                "success": False,
                "brain": name,
                "error": str(exc),
            }

    def run_selected(
        self,
        brain_names: List[str],
        state: VALEBrainState,
    ) -> Dict[str, Any]:

        results: Dict[str, Any] = {}

        active: List[str] = []

        for raw_name in brain_names:

            name = str(raw_name).strip().upper()

            if not name:
                continue

            if name not in self.brains:
                state.event(
                    "brain_selection_skipped",
                    "VALE_NETWORK",
                    payload={
                        "brain": name,
                        "reason": "not_registered",
                    },
                )
                continue

            if name not in active:
                active.append(name)

            results[name] = self.run_brain(
                name,
                state,
            )

        state.set(
            "active_brains",
            active,
        )

        state.event(
            "selected_brains_completed",
            "VALE_NETWORK",
            payload={
                "brains": active,
                "count": len(active),
            },
        )

        return results

    def run_all(
        self,
        state: VALEBrainState,
    ) -> Dict[str, Any]:

        """
        Diagnostic/testing method only.

        This deliberately remains available so existing integration
        tests do not break.

        Production processing MUST use run_selected().
        """

        state.event(
            "run_all_requested",
            "VALE_NETWORK",
            payload={
                "warning": (
                    "run_all is a diagnostic method and is "
                    "not the normal cognitive pipeline."
                ),
            },
        )

        return {
            name: self.run_brain(
                name,
                state,
            )
            for name in self.brain_names()
        }

    # ------------------------------------------------------------------
    # Task understanding
    # ------------------------------------------------------------------

    @staticmethod
    def _normalise_text(
        text: str,
    ) -> str:

        return " ".join(
            (text or "").lower().strip().split()
        )

    def _has_emotion_cue(
        self,
        text: str,
    ) -> bool:

        words = set(
            re.findall(
                r"[a-z']+",
                (text or "").lower(),
            )
        )

        return bool(
            words & self.EMOTION_CUE_KEYWORDS
        )

    def _contains_any(
        self,
        text: str,
        keywords: Set[str],
    ) -> bool:

        return any(
            keyword in text
            for keyword in keywords
        )

    def _is_internal_vale_question(
        self,
        text: str,
    ) -> bool:

        internal_terms = {
            "vale",
            "unity",
            "heroic",
            "alpha",
            "legend",
            "marco",
            "feeling",
            "feelings",
            "supervisor",
            "cognitive",
            "generation ai os",
            "ai os",
            "brain network",
            "brain",
            "architecture",
        }

        question_markers = {
            "what is",
            "what does",
            "who is",
            "explain",
            "tell me about",
            "how does",
            "how are",
            "architecture",
            "design",
            "connected",
        }

        return (
            self._contains_any(
                text,
                internal_terms,
            )
            and self._contains_any(
                text,
                question_markers,
            )
        )

    def _requires_external_information(
        self,
        text: str,
    ) -> bool:

        return self._contains_any(
            text,
            self.EXTERNAL_INFORMATION_KEYWORDS,
        )

    def _detect_task_type(
        self,
        text: str,
    ) -> str:

        if self._is_internal_vale_question(text):
            return "VALE_INTERNAL"

        if self._contains_any(
            text,
            self.MARKET_KEYWORDS,
        ):
            return "MARKET_INTELLIGENCE"

        if self._contains_any(
            text,
            self.HUMAN_KEYWORDS,
        ):
            return "HUMAN_CONTEXT"

        if self._contains_any(
            text,
            self.GENERAL_REASONING_KEYWORDS,
        ):
            return "GENERAL_REASONING"

        return "GENERAL"

    # ------------------------------------------------------------------
    # Task planning
    # ------------------------------------------------------------------

    def build_task_plan(
        self,
        state: VALEBrainState,
    ) -> Dict[str, Any]:

        message = state.user_message or ""

        text = self._normalise_text(
            message
        )

        task_type = self._detect_task_type(
            text
        )

        external_required = (
            self._requires_external_information(
                text
            )
        )

        required_capabilities: List[str] = []
        required_brains: List[str] = []
        optional_brains: List[str] = []

        # --------------------------------------------------------------
        # Every normal cognitive task belongs to the unified system.
        # UNITY is therefore the integration entry point.
        # --------------------------------------------------------------

        required_capabilities.append(
            "integration"
        )

        required_brains.append(
            "UNITY"
        )

        # --------------------------------------------------------------
        # Internal VALE questions
        # --------------------------------------------------------------

        if task_type == "VALE_INTERNAL":

            required_capabilities.append(
                "general_reasoning"
            )

            # Internal architecture questions should not need Internet.
            external_required = False

        # --------------------------------------------------------------
        # Market / trading
        # --------------------------------------------------------------

        elif task_type == "MARKET_INTELLIGENCE":

            required_capabilities.extend(
                [
                    "objective_intelligence",
                    "orchestration",
                    "market_intelligence",
                ]
            )

            required_brains.extend(
                [
                    "HEROIC",
                    "ALPHA",
                    "LEGEND",
                ]
            )

            # A market question always benefits from current
            # information - it should not depend on the message
            # happening to contain one of the generic
            # EXTERNAL_INFORMATION_KEYWORDS ("today", "latest", ...).
            # Without this, DRIVER's whole search funnel (and
            # everything feeding it - the catalog, link_finder,
            # providers) never actually runs for an ordinary question
            # like "what's your read on gold?", since that sentence
            # contains none of those keywords.
            external_required = True

            # Cognitive support is useful for evidence,
            # uncertainty and verification.
            optional_brains.append(
                "COGNITIVE"
            )

         # --------------------------------------------------------------
        # Human / emotional context
        # --------------------------------------------------------------

        elif task_type == "HUMAN_CONTEXT":

            required_capabilities.extend(
                [
                    "objective_intelligence",
                    "human_understanding",
                ]
            )

            required_brains.extend(
                [
                    "HEROIC",
                    "FEELINGS",
                ]
            )

        # --------------------------------------------------------------
        # General reasoning
        # --------------------------------------------------------------

        elif task_type == "GENERAL_REASONING":

            required_capabilities.extend(
                [
                    "objective_intelligence",
                    "general_reasoning",
                ]
            )

            required_brains.extend(
                [
                    "HEROIC",
                    "MARCO",
                ]
            )

        # --------------------------------------------------------------
        # Unknown/general task
        # --------------------------------------------------------------

        else:

            required_capabilities.append(
                "objective_intelligence"
            )

            required_brains.append(
                "HEROIC"
            )

        # --------------------------------------------------------------
        # Emotional cues always reach the feelings brain.
        # --------------------------------------------------------------

        if (
            "FEELINGS" in self.brains
            and "FEELINGS" not in required_brains
            and self._has_emotion_cue(text)
        ):

            required_capabilities.append(
                "human_understanding"
            )

            required_brains.append(
                "FEELINGS"
            )

        # --------------------------------------------------------------
        # External information is a capability, not a universal step.
        # --------------------------------------------------------------

        if external_required:

            required_capabilities.append(
                "external_information"
            )

        # --------------------------------------------------------------
        # Verification for information-heavy tasks.
        # --------------------------------------------------------------

        if task_type in {
            "MARKET_INTELLIGENCE",
            "GENERAL_REASONING",
        }:

            required_capabilities.append(
                "verification"
            )

            optional_brains.append(
                "COGNITIVE"
            )

        # --------------------------------------------------------------
        # De-duplicate while preserving order.
        # --------------------------------------------------------------

        required_brains = list(
            dict.fromkeys(
                name.upper()
                for name in required_brains
            )
        )

        optional_brains = list(
            dict.fromkeys(
                name.upper()
                for name in optional_brains
            )
            )

        plan = {
            "task_type": task_type,
            "objective": message,
            "required_capabilities": list(
                dict.fromkeys(
                    required_capabilities
                )
            ),
            "required_brains": required_brains,
            "optional_brains": optional_brains,
            "external_information_required": external_required,
            "verification_required": (
                "verification"
                in required_capabilities
            ),
            "internet_research_allowed": external_required,
            "reasoning_depth": (
                "deep"
                if task_type in {
                    "MARKET_INTELLIGENCE",
                    "GENERAL_REASONING",
                }
                else "normal"
            ),
            "created_at": utc_now(),
        }

        state.set(
            "task_plan",
            plan,
        )

        state.set(
            "task_type",
            task_type,
        )

        state.set(
            "external_information_required",
            external_required,
        )

        state.event(
            "task_plan_created",
            "VALE_NETWORK",
            payload=plan,
        )

        return plan

    # ------------------------------------------------------------------
    # Dynamic selection
    # ------------------------------------------------------------------

    def select_brains(
        self,
        state: VALEBrainState,
        plan: Optional[Dict[str, Any]] = None,
    ) -> List[str]:

        if plan is None:
            plan = state.get(
                "task_plan",
                {},
            )

        selected: List[str] = []

        for name in plan.get(
            "required_brains",
            [],
        ):

            name = str(
                name
            ).strip().upper()

            # "FEELING" / "FEEL" are older spellings of the brain that is
            # registered as "FEELINGS".
            name = self.BRAIN_ALIASES.get(
                name,
                name,
            )

            if (
                name
                and name in self.brains
                and name not in selected
            ):
                selected.append(name)

        # Optional supporting cognition is activated only when available.
        # It is not automatically activated for every task.
        if plan.get(
            "verification_required",
            False,
        ):

            if (
                "COGNITIVE" in self.brains
                and "COGNITIVE" not in selected
            ):
                selected.append(
                    "COGNITIVE"
                )

        state.set(
            "selected_brains",
            selected,
        )

        state.event(
            "brains_selected",
            "VALE_NETWORK",
            payload={
                "selected": selected,
                "count": len(selected),
            },
        )

        return selected

    # ------------------------------------------------------------------
    # Internet / external information
    # ------------------------------------------------------------------

    def research_web(
        self,
        state: VALEBrainState,
        query: str,
        num_results: int = 8,
    ) -> List[Dict[str, Any]]:

        """
        Explicit external-information capability.

        IMPORTANT:

        This function is NOT called automatically for every request.

        The task planner must determine that external information
        is required before production processing calls it.
        """

        if not self.connector.internet_available():

            state.set(
                "internet_available",
                False,
            )

            state.set(
                "internet_research_performed",
                False,
            )

            state.event(
                "internet_research_skipped",
                "VALE_NETWORK",
                payload={
                    "reason": (
                        "connector_not_configured"
                    ),
                },
            )

            return []

        try:

            results = (
                self.connector.search_web(
                    query,
                    num_results=num_results,
                )
                or []
            )

        except Exception as exc:

            state.set(
                "internet_available",
                True,
            )

            state.set(
                "internet_research_performed",
                True,
            )

            state.set(
                "internet_error",
                str(exc),
            )

            state.event(
                "internet_research_error",
                "VALE_NETWORK",
                payload={
                    "error": str(exc),
                },
            )

            return []

        state.set(
            "internet_available",
            True,
        )

        state.set(
            "internet_research_performed",
            True,
        )

        state.set(
            "internet_results",
            results,
        )

        state.set(
            "internet_research_query",
            query,
        )

        state.event(
            "internet_research_completed",
            "VALE_NETWORK",
            payload={
                "result_count": len(results),
                "query": query,
            },
        )

        return results

    # ------------------------------------------------------------------
    # Verification
    # ------------------------------------------------------------------

    def verify_results(
        self,
        state: VALEBrainState,
        results: Dict[str, Any],
    ) -> Dict[str, Any]:

        """
        Verification hook.

        The full MCVL system can later replace/extend this method.

        For now it performs structural verification and records
        whether the selected cognitive path completed successfully.
        """

        successful_brains = []
        failed_brains = []

        for name, result in results.items():

            if (
                isinstance(result, dict)
                and result.get("success") is True
            ):
                successful_brains.append(name)
            else:
                failed_brains.append(name)

        verification = {
            "performed": True,
            "verification_level": "EXECUTION_ONLY",
            # A successful method call proves execution, not factual correctness.
            "verified_brains": [],
            "execution_successful_brains": successful_brains,
            "failed_brains": failed_brains,
            "all_selected_brains_succeeded": (
                len(failed_brains) == 0
            ),
            "semantic_verification_performed": False,
            "warning": (
                "This check confirms that selected brain methods returned "
                "successfully. It does not verify the truth, completeness, "
                "or quality of their conclusions."
            ),
            "internet_evidence_available": bool(
                state.get(
                    "internet_results",
                    [],
                )
            ),
            "timestamp": utc_now(),
        }

        # Real check, not just "did it run": does DRIVER's news agree or
        # disagree with LEGEND's own, price-based read? Uses the MCVL
        # system already built and tested inside the COGNITIVE brain
        # (COGNITIVE/systems/mcvl.py) - pure text comparison against
        # evidence already gathered THIS turn, so no new searching and
        # no real extra wait.
        #
        # This ONLY runs when the user's own question already asked about
        # a bullish or bearish phase - that is the one case where LEGEND
        # itself hands back a clean, explicit "bullish"/"bearish" word
        # (assessment.question_focus.direction, built by LEGEND's own
        # _focus() method) instead of its usual hedged, technical prose.
        # Tested directly in this sandbox: trying to guess a direction out
        # of LEGEND's general voice text with a plain word-list did NOT
        # work reliably, so rather than guess, this is skipped entirely
        # for a general question with no clean direction to check against.
        #
        # Each news item is tagged supports/contradicts by counting the
        # same small, free, plain word-list against ITS OWN text (not
        # real sentiment analysis, just common market words) and compared
        # against LEGEND's own direction - then handed to MCVL attached
        # directly to the claim (MCVL only ever counts an externally-
        # declared stance this way, confirmed by testing - evidence
        # passed any other way needs independent proof of being about the
        # very same claim, which none of this has).
        #
        # Never raises - any problem here just means no verdict gets
        # added, same as if this didn't exist.
        try:
            legend_result = (results.get("LEGEND") or {}).get("result")
            news_items = state.get("legend_external_evidence", []) or []

            legend_direction = str(
                (((legend_result or {}).get("assessment") or {}).get("question_focus") or {}).get("direction") or ""
            ).lower()

            if (
                isinstance(legend_result, dict)
                and legend_result.get("market_analysis_ready") is True
                and legend_direction in ("bullish", "bearish")
                and isinstance(news_items, list)
                and news_items
            ):
                claim_text = str(
                    legend_result.get("voice") or legend_result.get("message") or ""
                ).strip()

                tagged_news = []
                for item in news_items:
                    if not isinstance(item, dict):
                        continue
                    item_text = str(item.get("claim") or item.get("snippet") or "")
                    item_direction = _news_direction(item_text)
                    tagged = dict(item)
                    if item_direction and item_direction == legend_direction:
                        tagged["stance"] = "supports"
                    elif item_direction and item_direction != legend_direction:
                        tagged["stance"] = "contradicts"
                    tagged_news.append(tagged)

                if claim_text and tagged_news:
                    cognitive = self.brains.get("COGNITIVE")
                    mcvl = getattr(cognitive, "mcvl", None)

                    if mcvl is not None:
                        verdict = mcvl.verify_claim(
                            {"claim": claim_text, "producer": "LEGEND", "evidence": tagged_news}
                        )
                        verification["legend_vs_news"] = verdict.to_dict()
                        verification["semantic_verification_performed"] = True

        except Exception as error:
            print(
                f"VERIFY: legend-vs-news check failed: {type(error).__name__}: {error}",
                flush=True,
            )

        state.set(
            "verification_result",
            verification,
        )

        state.event(
            "execution_check_completed",
            "VALE_NETWORK",
            payload=verification,
        )

        return verification

    # ------------------------------------------------------------------
    # Main dynamic process
    # ------------------------------------------------------------------

    # Brains HEROIC may ask for after the keyword selection. ALPHA, UNITY and SUPERVISOR are never added late:
    # ALPHA must run before the specialists it schedules, and the other two run in their own place.
    PLANNED_ACTIVATION_ALLOWED = ("LEGEND", "MARCO", "COGNITIVE", "FEELINGS")

    def activate_planned_brains(
        self,
        state: VALEBrainState,
        selected_brains: List[str],
        results: Dict[str, Any],
        internet_results: List[Dict[str, Any]],
        user_message: str,
    ) -> List[str]:
        """Run the specialist brains HEROIC's plan needs but the keyword routing did not select.

        select_brains() reads English keywords, so a Hindi, Spanish or Chinese market question, or a crisis
        message such as "I want to die", can reach HEROIC (which understands them) and yet never reach LEGEND or
        FEELINGS. HEROIC lists the brains its mandatory tasks need in heroic_result["activation"]["required_brains"].
        Only when HEROIC says the plan can go ahead (PLAN_READY) are those brains run here, once, and only the
        specialists in PLANNED_ACTIVATION_ALLOWED; if the plan's mandatory first step is a web search that was not
        done, it is done first. Nothing is added when HEROIC asked a question or blocked the plan.
        """

        plan_result = state.get("heroic_result")

        if not isinstance(plan_result, dict) or plan_result.get("status") != "PLAN_READY":
            return []

        # The plan's mandatory first step may be a web search the keyword plan did not ask for (same English-only
        # reason). Do it once, before the late brains run, so they get the evidence like any other brain.
        if not state.get("internet_research_performed", False) and any(
            isinstance(t, dict)
            and t.get("target") == "TOOL:web_search"
            and t.get("mandatory")
            and t.get("state") == "READY"
            for t in plan_result.get("tasks") or []
        ):
            try:
                internet_results.extend(
                    self.research_web(state, user_message, num_results=8) or []
                )
                state.event(
                    "heroic_required_research_performed",
                    "VALE_NETWORK",
                    payload={"results": len(internet_results)},
                )

            except Exception as error:
                state.event(
                    "heroic_required_research_failed",
                    "VALE_NETWORK",
                    payload={"error": str(error)[:200]},
                )

        required = (plan_result.get("activation") or {}).get("required_brains") or []
        added: List[str] = []

        for raw_name in required:

            name = str(raw_name).strip().upper()

            if (
                name not in self.PLANNED_ACTIVATION_ALLOWED
                or name not in self.brains
                or name in results
            ):
                continue

            try:

                if name == "LEGEND" and internet_results:
                    try:
                        from DRIVER import bridge_to_legend

                        legend = self.get_brain("LEGEND")

                        if legend is not None:
                            bridge_to_legend.feed_results(
                                legend,
                                state,
                                user_message,
                                internet_results,
                            )

                    except Exception as error:
                        state.event(
                            "legend_bridge_error",
                            "VALE_NETWORK",
                            payload={"error": str(error)},
                        )

                results[name] = self.run_brain(name, state)

                selected_brains.append(name)
                added.append(name)

                state.event(
                    "heroic_required_brain_activated",
                    "VALE_NETWORK",
                    payload={"brain": name},
                )

            except Exception as error:

                state.event(
                    "heroic_required_brain_failed",
                    "VALE_NETWORK",
                    payload={"brain": name, "error": str(error)[:200]},
                )

        if added:

            state.set(
                "active_brains",
                list(state.get("active_brains", []) or []) + added,
            )

        return added

    def process(
        self,
        user_message: str,
        conversation: Optional[List[Dict[str, Any]]] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:

        state = self.create_task(
            user_message,
            conversation,
            metadata,
        )

        state.add_message(
            "user",
            user_message,
        )

        state.set(
            "round",
            1,
        )

        # --------------------------------------------------------------
        # 1. Understand task
        # --------------------------------------------------------------

        plan = self.build_task_plan(
            state
        )

        # --------------------------------------------------------------
        # 2. External information is conditional.
        # --------------------------------------------------------------

        internet_results: List[
            Dict[str, Any]
        ] = []

        if plan.get(
            "external_information_required",
            False,
        ):

            internet_results = self.research_web(
                state,
                user_message,
                num_results=8,
            )

        else:

            state.set(
                "internet_results",
                [],
            )

            state.set(
                "internet_research_performed",
                False,
            )

            state.event(
                "internet_research_not_required",
                "VALE_NETWORK",
                payload={
                    "task_type": plan.get(
                        "task_type"
                    ),
                },
            )

        # --------------------------------------------------------------
        # 3. Select only required brains.
        # --------------------------------------------------------------

        selected_brains = self.select_brains(
            state,
            plan,
        )

        # --------------------------------------------------------------
        # 3b. If LEGEND was selected and real web research already ran,
        #     hand it that evidence through its own add_evidence(), so
        #     by the time LEGEND thinks, the evidence is already there.
        #     Never a second search - internet_results already exists
        #     from step 2. Never raises: a problem here should not stop
        #     the rest of this request.
        # --------------------------------------------------------------

        if "LEGEND" in selected_brains and internet_results:

            try:
                from DRIVER import bridge_to_legend

                legend = self.get_brain("LEGEND")

                if legend is not None:

                    bridge_to_legend.feed_results(
                        legend,
                        state,
                        user_message,
                        internet_results,
                    )

            except Exception as error:

                state.event(
                    "legend_bridge_error",
                    "VALE_NETWORK",
                    payload={
                        "error": str(error),
                    },
                )

        # --------------------------------------------------------------
        # 3c. Turned off for now. LEGEND/confidence_engine.py called
        #     legend.create_context() / create_hypothesis() /
        #     assess_confidence() - methods the newer LEGEND/legend_brain.py
        #     no longer has (it now builds its own conclusion, hypotheses
        #     and spoken "voice" internally from real market data, through
        #     think()/_run() instead). That call was failing silently
        #     every time, caught by the try/except below, so it never
        #     crashed anything - it just never did anything useful either.
        #     brain_voices.py now reads LEGEND's own result["voice"]
        #     directly instead (see legend_native_voice() there), which
        #     matches how LEGEND actually works today. Left as None here
        #     so nothing downstream breaks if it's still read anywhere.
        # --------------------------------------------------------------

        legend_assessment = None

        # --------------------------------------------------------------
        # 4. Execute selected brains.
        # --------------------------------------------------------------

        results = self.run_selected(
            selected_brains,
            state,
        )

        # --------------------------------------------------------------
        # 4b. Follow HEROIC's plan: run the specialist brains its
        #     mandatory tasks need that keyword routing did not pick.
        # --------------------------------------------------------------

        self.activate_planned_brains(
            state,
            selected_brains,
            results,
            internet_results,
            user_message,
        )

        # --------------------------------------------------------------
        # 5. Verify selected work when requested.
        # --------------------------------------------------------------

        verification = None

        if plan.get(
            "verification_required",
            False,
        ):

            verification = self.verify_results(
                state,
                results,
            )

        # --------------------------------------------------------------
        # 5b. Close the mission loop. HEROIC planned the mission before
        #     the brains ran; hand it what they reported so the mission
        #     knows what was actually done. HEROIC reads facts only and
        #     can never break a request: any failure here is recorded
        #     and ignored. Brains without a reconcile() are untouched.
        # --------------------------------------------------------------

        heroic = self.get_brain("HEROIC")
        reconcile = getattr(heroic, "reconcile", None)

        if callable(reconcile):

            try:
                reconcile(state, results)

            except Exception as error:
                state.event(
                    "heroic_reconcile_failed",
                    "VALE_NETWORK",
                    payload={"error": str(error)[:200]},
                )

        # --------------------------------------------------------------
        # 6. Record pipeline completion.
        # --------------------------------------------------------------

        state.event(
            "network_round_completed",
            "VALE_NETWORK",
            payload={
                "round": 1,
                "task_type": plan.get(
                    "task_type"
                ),
                "selected_brain_count": len(
                    selected_brains
                ),
                "selected_brains": selected_brains,
                "internet_research_performed": state.get(
                    "internet_research_performed",
                    False,
                ),
                "internet_result_count": len(
                    internet_results
                ),
                "verification_performed": (
                    verification is not None
                ),
            },
        )

        return {
            "task_id": state.task_id,
            "success": True,
            "task_plan": plan,
            "selected_brains": selected_brains,
            "results": results,
            "internet_results": internet_results,
            "verification": verification,
            "legend_assessment": legend_assessment,
            "state": state,
        }

    # ------------------------------------------------------------------
    # Status
    # ------------------------------------------------------------------

    def status(self) -> Dict[str, Any]:

        return {
            "network": "VALE Brain Network",
            "version": self.NETWORK_VERSION,
            "status": "ONLINE",
            "brain_count": len(
                self.brains
            ),
            "brains": self.brain_names(),
            "active_tasks": len(
                self.tasks
            ),
            "brain_to_brain_communication": True,
            "shared_state": True,
            "shared_connector": True,
            "dynamic_brain_selection": True,
            "universal_internet_search": False,
            "conditional_external_research": True,
            "run_all_available_for_diagnostics": True,
            "generation_ai_os_as_brain": False,
            "connector": self.connector.status(),
            "checked": utc_now(),
        }