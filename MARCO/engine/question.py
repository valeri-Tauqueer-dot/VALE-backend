"""
VALE MARCO - Question Analyzer (UNDERSTAND and SCOPE)

File:
    MARCO/engine/question.py

Purpose (MARCO architecture, section 6, stages 1-2):
    Work out what is being asked, which domains it touches, how time
    sensitive it is, what relationship it names, and - crucially - what
    CRITICAL INFORMATION IS MISSING, so that MARCO can say so instead of
    guessing ("MARCO must never guess missing critical information").

How it works, honestly:
    Deterministic LEXICAL pattern matching. There is no language model.
    It can therefore misjudge idiom, irony, heavy ambiguity and anything
    that is not English; every result carries a confidence that reflects
    that, and the limitation is stated in the output. It is deliberately
    CONSERVATIVE about gaps: it flags a missing input only when the
    pattern is unambiguous (for example "compare two theories" with no
    theory named), because a false alarm would block a valid question.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from .lexicon import COMPARE_NOUNS, DOMAIN_GUIDANCE, DOMAIN_TERMS, GENERIC_GUIDANCE, INTENT_EVIDENCE, NUMBER_WORDS, STOPWORDS
from .models import Sensitivity
from .temporal import extract_dates

_TOKEN = re.compile(r"[A-Za-z][A-Za-z'\-]*|\d+(?:\.\d+)?")

# ---------------------------------------------------------------------------
# intent patterns
# ---------------------------------------------------------------------------

_I = re.I
INTENT_PATTERNS: List[Tuple[str, List[re.Pattern]]] = [
    ("COMPARE", [re.compile(p, _I) for p in (
        r"\bcompar(?:e|es|ed|ing|ison)\b", r"\b(?:vs\.?|versus)\b", r"\bdifferences?\s+between\b",
        r"\b(?:better|worse)\s+than\b", r"\bsimilarit(?:y|ies)\b", r"\bcontrast\b")]),
    ("CAUSAL", [re.compile(p, _I) for p in (
        r"\bwhy\b", r"\bwhat\s+(?:causes?|caused|drives?|drove|leads?\s+to|led\s+to)\b",
        r"\bwhat\s+(?:was|were|is|are)\s+the\s+(?:main\s+)?(?:cause|reason|effect|impact|consequence)s?\b",
        r"\b(?:affects?|influences?|impacts?|causes?|drives?|results?\s+in|leads?\s+to|due\s+to|because\s+of)\b")]),
    ("ANALOGY", [re.compile(p, _I) for p in (
        r"\bcould\s+it\s+happen\b", r"\bhappen\s+again\b", r"\bsimilar\s+to\b", r"\blessons?\s+from\b",
        r"\b(?:could|can|would)\b.{0,40}\bhappen\s+to\b")]),
    ("FORECAST", [re.compile(p, _I) for p in (
        r"\bwill\b", r"\bgoing\s+to\b", r"\bforecast\b", r"\bpredict(?:ion|s)?\b", r"\boutlook\b",
        r"\bproject(?:ion|ed)\b", r"\bnext\s+(?:week|month|quarter|year|decade)\b")]),
    ("SCENARIO", [re.compile(p, _I) for p in (
        r"\bwhat\s+if\b", r"\bsuppose\b", r"\bscenarios?\b", r"\bassuming\b", r"\bif\b.{2,80}\b(?:then|would|will)\b")]),
    ("PATTERN", [re.compile(p, _I) for p in (
        r"\bpatterns?\b", r"\btrends?\b", r"\bcorrelat(?:e|es|ed|ion)\b", r"\brelationship\s+between\b",
        r"\bseasonal(?:ity)?\b", r"\banomal(?:y|ies)\b", r"\bcycles?\b")]),
    ("EVALUATE", [re.compile(p, _I) for p in (
        r"\bshould\s+(?:i|we)\b", r"\bis\s+it\s+(?:a\s+)?(?:good|wise|safe|worth)\b", r"\bgood\s+time\b", r"\bbest\b")]),
    ("HISTORICAL", [re.compile(p, _I) for p in (
        r"\b(?:why|how|when)\s+did\b", r"\bwho\s+(?:was|were)\b", r"\bhistor(?:y|ical)\b")]),
    ("PROBLEM", [re.compile(p, _I) for p in (
        r"\bsolve\b", r"\bfix\b", r"\bproblem\b", r"\bissue\b", r"\btroubleshoot\b")]),
    ("HOWTO", [re.compile(p, _I) for p in (r"\bhow\s+(?:do|can|to|should)\s+(?:i|we|you)\b", r"\bsteps\s+to\b")]),
    ("EXPLAIN", [re.compile(p, _I) for p in (
        r"\bexplain\b", r"\bhow\s+(?:does|do|did|is|are)\b", r"\bdescribe\b")]),
    ("DEFINE", [re.compile(p, _I) for p in (r"\bwhat\s+(?:is|are)\b", r"\bdefine\b", r"\bmeaning\s+of\b", r"\bwhat\s+does\b.{1,40}\bmean\b")]),
    ("FACT", [re.compile(p, _I) for p in (
        r"\bwhat\s+is\s+the\s+(?:capital|population|currency|height|distance|date|year|name|number|largest|smallest)\b",
        r"\b(?:who|where)\s+(?:is|are|was)\b", r"\bwhat\s+(?:was|were)\b", r"\bwhen\s+(?:did|was|were)\b", r"\bhow\s+(?:much|many)\b")]),
]

_PRIORITY = ["COMPARE", "CAUSAL", "ANALOGY", "FORECAST", "SCENARIO", "PATTERN", "EVALUATE", "HISTORICAL",
             "PROBLEM", "HOWTO", "EXPLAIN", "DEFINE", "FACT"]

# ---------------------------------------------------------------------------
# relation patterns
# ---------------------------------------------------------------------------

_V = (r"(?:affects?|influences?|impacts?|causes?|drives?|determines?|changes?|shapes?|moves?|alters?|"
      r"leads?\s+to|results?\s+in|matters?\s+for|contributes?\s+to|depends?\s+on)")
_END = r"(?=\s+(?:and|but|while|so|then|or)\s+|[?.!,;:]|$)"

_REL_PATTERNS: List[Tuple[str, re.Pattern]] = [
    ("causal", re.compile(rf"\b(?:why|how)\s+(?:does|do|did|will|would|can|could)\s+(?P<a>.+?)\s+(?P<v>{_V})\s+(?P<b>.+?){_END}", _I)),
    ("causal", re.compile(rf"\b(?:explain|describe|tell\s+me|show)\s+(?:me\s+)?(?:why|how)\s+(?P<a>.+?)\s+(?P<v>{_V})\s+(?P<b>.+?){_END}", _I)),
    ("causal", re.compile(rf"\b(?:why|how)\s+(?:is|are|was|were)\s+(?P<b>.+?)\s+(?:affected|influenced|driven|caused|determined|shaped)\s+by\s+(?P<a>.+?){_END}", _I)),
    ("causal", re.compile(rf"\b(?:the\s+)?(?:effects?|impacts?|influence|consequences?)\s+of\s+(?P<a>.+?)\s+(?:on|for)\s+(?P<b>.+?){_END}", _I)),
    ("association", re.compile(rf"\b(?:the\s+)?(?:relationship|correlation|link|connection|association)\s+between\s+(?P<a>.+?)\s+and\s+(?P<b>.+?){_END}", _I)),
    ("causal", re.compile(rf"\bwhat\s+(?:causes?|caused|drives?|drove)\s+(?P<b>.+?){_END}", _I)),
    ("causal", re.compile(rf"\b(?P<a>[\w\-' ]{{3,40}}?)\s+(?P<v>affects?|influences?|impacts?|causes?|drives?|determines?)\s+(?P<b>[\w\-' ]{{3,40}}?){_END}", _I)),
]

_LEADING = re.compile(r"^(?:(?:does|do|did|is|are|was|were|can|could|will|would|why|how|what|explain|describe|tell\s+me|show\s+me|"
                      r"the|a|an|of|their|its|his|her|our|some|any|that|this|these|those|and|then)\b\s*)+", _I)

# ---------------------------------------------------------------------------
# time patterns
# ---------------------------------------------------------------------------

_CURRENT = re.compile(
    r"\b(?:now|today|tonight|currently|latest|recently|right\s+now|at\s+the\s+moment|this\s+(?:week|month|year|quarter|morning)|"
    r"as\s+of\s+(?:today|now|yesterday)|up\s+to\s+date|nowadays|these\s+days|current\s+(?:price|level|value|rate|state|situation|status|events|news|market|conditions))\b",
    _I)
_FUTURE = re.compile(
    r"\b(?:will|going\s+to|forecast|predict(?:ion|s)?|projection|projected|outlook|next\s+(?:week|month|quarter|year|decade)|"
    r"by\s+20[2-9]\d|in\s+the\s+(?:future|coming\s+(?:years|months)))\b", _I)
_HIST_WORDS = re.compile(
    r"\b(?:ancient|medieval|empire|dynasty|century|centuries|history|historical|colonial|renaissance|revolution|"
    r"(?:decades?|years|centuries)\s+ago|era)\b", _I)
_SOFT_PRESENT = re.compile(r"(?:today|nowadays|these\s+days|now|this\s+year)", re.I)
_HIST_PAST_Q = re.compile(r"\b(?:why|how|when|who|what)\s+(?:did|was|were|had)\b", _I)
_HORIZON = re.compile(r"\b(?:next\s+(?:week|month|quarter|year|decade)|by\s+(?:the\s+end\s+of\s+)?20\d\d|in\s+\d+\s+(?:days|weeks|months|years)|within\s+\w+\s+(?:months|years)|short[- ]term|long[- ]term)\b", _I)
_DEICTIC = re.compile(r"\b(?:it|this|that|they|them|these|those|he|she|there)\b", _I)
_COMPARE_KW = re.compile(r"\b(?:compare|contrast|comparison|versus|vs\.?|differences?\s+between|similarit(?:y|ies)\s+between)\b", _I)
_QTY = re.compile(rf"\b(?P<n>two|three|four|five|2|3|4|5|both)\s+(?:(?:[\w\-]+)\s+){{0,3}}?(?P<noun>{'|'.join(COMPARE_NOUNS)})\b", _I)
_ENGLISH_FUNCTION = frozenset("the of and to in is are was were what why how does do did can will with for on that this me about it you i he she we they my your his her our their be been have has had not no yes tell show".split())
_NOT_ENTITY = frozenset("explain why what how when who where which is are was were does do did can could will would should compare "
                        "describe tell show give list define please i we you it they the a an and or but if then".split())
_COND_QUESTION_WORDS = frozenset("compare explain describe define".split())


def tokenize(text: str) -> List[str]:
    return [t.lower() for t in _TOKEN.findall(text or "")]


def stem(word: str) -> str:
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def content_terms(text: str) -> List[str]:
    return [stem(t) for t in tokenize(text) if t not in STOPWORDS and len(t) > 1]


def _clean_phrase(phrase: str) -> str:
    phrase = (phrase or "").strip()
    phrase = _LEADING.sub("", phrase)
    phrase = re.sub(r"[\s?.!,;:\"']+$", "", phrase)
    phrase = re.sub(r"^[\s\"']+", "", phrase)
    words = phrase.split()
    return " ".join(words[:6]).lower() if words else ""


# ---------------------------------------------------------------------------
# result container
# ---------------------------------------------------------------------------


@dataclass
class QuestionAnalysis:
    text: str
    intents: List[Dict[str, str]] = field(default_factory=list)
    primary_intent: Optional[str] = None
    domains: List[Dict[str, Any]] = field(default_factory=list)
    cross_domain: bool = False
    entities: List[Dict[str, str]] = field(default_factory=list)
    relation: Optional[Dict[str, Any]] = None
    comparison: Optional[Dict[str, Any]] = None
    time: Dict[str, Any] = field(default_factory=dict)
    gaps: List[Dict[str, Any]] = field(default_factory=list)
    evidence_types_needed: List[Dict[str, str]] = field(default_factory=list)
    methodology: Dict[str, Any] = field(default_factory=dict)
    terms: List[str] = field(default_factory=list)
    language: str = "en"
    analysable: bool = True
    confidence: float = 0.0
    basis: str = "lexical pattern matching; no language model"
    limitations: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "text": self.text[:500], "intents": self.intents, "primary_intent": self.primary_intent,
            "domains": self.domains, "cross_domain": self.cross_domain, "entities": self.entities,
            "relation": self.relation, "comparison": self.comparison, "time": self.time, "gaps": self.gaps,
            "evidence_types_needed": self.evidence_types_needed, "methodology": self.methodology,
            "terms": self.terms[:24], "language": self.language, "analysable": self.analysable,
            "confidence": round(self.confidence, 2), "basis": self.basis, "limitations": self.limitations,
        }

    def has_intent(self, name: str) -> bool:
        return any(i["type"] == name for i in self.intents)


# ---------------------------------------------------------------------------
# analyzer
# ---------------------------------------------------------------------------


class QuestionAnalyzer:
    VERSION = "1.0.0"

    def __init__(self) -> None:
        self._term_domains: Dict[str, List[str]] = {}
        for domain, terms in DOMAIN_TERMS.items():
            for term in terms:
                self._term_domains.setdefault(term, []).append(domain)
        # A term also matches its simple plural ("recession" -> "recessions"); nothing else is stemmed.
        self._term_patterns = [
            (term, re.compile(rf"\b{re.escape(term)}{'' if term.endswith('s') else '(?:s|es)?'}\b", _I))
            for term in sorted(self._term_domains, key=len, reverse=True)
        ]

    def analyze(self, text: str) -> QuestionAnalysis:
        raw = (text or "").strip()
        result = QuestionAnalysis(text=raw)
        result.limitations = ["lexical analysis (no language model): idiom, irony and heavy ambiguity can be misjudged"]

        if not raw:
            result.analysable = False
            result.confidence = 0.0
            result.gaps.append(self._gap("EMPTY_QUESTION", "no question was provided", material=True,
                                         resolve="ask the user what they want to know"))
            return result

        tokens = tokenize(raw)
        result.terms = content_terms(raw)
        result.language = self._language(raw, tokens)
        if result.language != "en":
            result.limitations.append("the question may not be English; MARCO's lexical analysis is English-only")
            result.gaps.append(self._gap("LANGUAGE_UNSUPPORTED", "the question does not look like English text", material=False,
                                         resolve="ask for the question in English or use a translated form"))

        result.intents = self._intents(raw)
        result.primary_intent = next((p for p in _PRIORITY if any(i["type"] == p for i in result.intents)), None)
        result.domains = self._domains(raw)
        result.cross_domain = len(result.domains) >= 2 and result.domains[1]["weight"] >= 1.0
        result.relation = self._relation(raw)
        result.comparison = self._comparison(raw)
        result.time = self._time(raw, result)
        result.entities = self._entities(raw, result)
        result.gaps.extend(self._gaps(raw, tokens, result))
        self._guidance(result)
        result.analysable = bool(result.terms) and (bool(result.intents) or len(result.terms) >= 2)
        result.confidence = self._confidence(result)
        return result

    # --- pieces --------------------------------------------------------

    @staticmethod
    def _language(raw: str, tokens: List[str]) -> str:
        letters = [c for c in raw if c.isalpha()]
        if not letters:
            return "en"
        ascii_ratio = sum(1 for c in letters if c.isascii()) / len(letters)
        stop_hits = sum(1 for t in tokens if t in _ENGLISH_FUNCTION)
        if ascii_ratio < 0.85 or (len(tokens) >= 6 and stop_hits == 0):
            return "unknown"
        return "en"

    @staticmethod
    def _intents(raw: str) -> List[Dict[str, str]]:
        found: List[Dict[str, str]] = []
        for name, patterns in INTENT_PATTERNS:
            for pattern in patterns:
                match = pattern.search(raw)
                if match:
                    found.append({"type": name, "matched": match.group(0).strip()})
                    break
        names = {i["type"] for i in found}
        # "what is the capital of X" is a fact lookup, not an open definition request
        if "FACT" in names and "DEFINE" in names:
            found = [i for i in found if i["type"] != "DEFINE"]
        # a bare "will" inside an analogy/hypothetical is not a forecast request
        if "ANALOGY" in names and "FORECAST" in names and not re.search(r"\b(?:forecast|predict|outlook|next\s+\w+)\b", raw, _I):
            found = [i for i in found if i["type"] != "FORECAST"]
        return found

    def _domains(self, raw: str) -> List[Dict[str, Any]]:
        weights: Dict[str, float] = {}
        matched: Dict[str, List[str]] = {}
        spans: List[Tuple[int, int]] = []
        for term, pattern in self._term_patterns:
            match = pattern.search(raw)
            if not match:
                continue
            if any(match.start() >= s and match.end() <= e for s, e in spans):
                continue                       # a longer phrase already covered this word
            spans.append(match.span())
            owners = self._term_domains[term]
            for domain in owners:
                weights[domain] = weights.get(domain, 0.0) + 1.0 / len(owners)
                matched.setdefault(domain, []).append(term)
        ranked = sorted(weights, key=lambda d: (-weights[d], d))
        return [{"domain": d, "weight": round(weights[d], 2), "terms": sorted(set(matched[d]))} for d in ranked]

    @staticmethod
    def _relation(raw: str) -> Optional[Dict[str, Any]]:
        for kind, pattern in _REL_PATTERNS:
            match = pattern.search(raw)
            if not match:
                continue
            groups = match.groupdict()
            a = _clean_phrase(groups.get("a") or "")
            b = _clean_phrase(groups.get("b") or "")
            if not (a or b):
                continue
            if kind == "causal" and a and (a == b):
                continue
            return {
                "kind": kind, "a": a or None, "b": b or None,
                "verb": (groups.get("v") or "").lower() or None,
                "direction": "a_to_b" if kind == "causal" and a and b else ("unknown_cause" if kind == "causal" else "undirected"),
                "pattern_matched": match.group(0).strip()[:120],
            }
        return None

    def _comparison(self, raw: str) -> Optional[Dict[str, Any]]:
        if not _COMPARE_KW.search(raw):
            return None

        items: List[str] = []
        qty = _QTY.search(raw)
        requested = NUMBER_WORDS.get(qty.group("n").lower(), 2) if qty else 2

        vs = re.search(r"(?P<a>.+?)\s+(?:vs\.?|versus)\s+(?P<b>.+?)(?=[?.!,;]|$)", raw, _I)
        diff = re.search(r"differences?\s+between\s+(?P<a>.+?)\s+and\s+(?P<b>.+?)(?=[?.!,;]|$)", raw, _I)
        comp = re.search(r"\bcompar(?:e|ing)\s+(?:and\s+contrast\s+)?(?P<rest>.+?)(?=[?.!;]|$)", raw, _I)

        if diff:
            items = [diff.group("a"), diff.group("b")]
        elif vs:
            items = [vs.group("a"), vs.group("b")]
        elif comp:
            rest = comp.group("rest")
            if not re.match(rf"^\s*(?:the\s+)?(?:{'|'.join(NUMBER_WORDS)})\s", rest, _I):
                items = [p for p in re.split(r"\s*(?:,|\s+and\s+|\s+with\s+|\s+to\s+|\s+against\s+)\s*", rest) if p.strip()]

        cleaned = []
        for item in items:
            phrase = _clean_phrase(re.sub(r"^(?:compare|contrast)\s+", "", item, flags=_I))
            if phrase and not _QTY.search(phrase) and phrase not in ("each other", "them", "these", "those"):
                cleaned.append(phrase)
        cleaned = list(dict.fromkeys(cleaned))[:5]

        return {
            "requested_count": requested if (qty or not cleaned) else max(2, len(cleaned)),
            "named_items": cleaned,
            "named_count": len(cleaned),
            "unspecified": len(cleaned) < max(2, requested if qty else 2),
            "kind_requested": qty.group("noun").lower() if qty else None,
        }

    @staticmethod
    def _time(raw: str, analysis: "QuestionAnalysis") -> Dict[str, Any]:
        markers: List[str] = []
        current = _CURRENT.search(raw)
        future = _FUTURE.search(raw)
        historical = _HIST_WORDS.search(raw) or _HIST_PAST_Q.search(raw) or bool(extract_dates(raw))
        soft_present = False
        if current and historical and analysis.has_intent("ANALOGY") and _SOFT_PRESENT.fullmatch(current.group(0).strip()):
            # "lessons from 2008 for today": the present is what the past is compared TO, not a request for live data
            current, soft_present = None, True
        if current:
            markers.append(f"current: {current.group(0).strip()}")
        if future and not (analysis.has_intent("ANALOGY") and not re.search(r"\b(?:forecast|predict|outlook|next\s+\w+|by\s+20\d\d)\b", raw, _I)):
            markers.append(f"future: {future.group(0).strip()}")
        if historical:
            hit = _HIST_WORDS.search(raw) or _HIST_PAST_Q.search(raw)
            markers.append(f"historical: {hit.group(0).strip() if hit else 'dated reference'}")

        if any(m.startswith("current") for m in markers):
            sensitivity = Sensitivity.CURRENT
        elif any(m.startswith("future") for m in markers):
            sensitivity = Sensitivity.FUTURE
        elif any(m.startswith("historical") for m in markers):
            sensitivity = Sensitivity.HISTORICAL
        else:
            sensitivity = Sensitivity.TIMELESS

        live_domains = {"finance", "economics", "energy_environment"}
        in_live_domain = any(d["domain"] in live_domains for d in analysis.domains)
        needs_live = sensitivity == Sensitivity.CURRENT or (sensitivity == Sensitivity.FUTURE and in_live_domain)
        return {
            "sensitivity": sensitivity, "markers": markers, "needs_live_data": bool(needs_live),
            "horizon_stated": bool(_HORIZON.search(raw)),
            "present_day_reference": soft_present or bool(re.search(r"\b(?:modern|today's|contemporary|present[- ]day)\b", raw, _I)),
        }

    def _entities(self, raw: str, analysis: "QuestionAnalysis") -> List[Dict[str, str]]:
        found: List[Tuple[str, str]] = []
        if analysis.relation:
            for side in ("a", "b"):
                if analysis.relation.get(side):
                    found.append((analysis.relation[side], "relation"))
        if analysis.comparison:
            for item in analysis.comparison["named_items"]:
                found.append((item, "compare"))
        for quoted in re.findall(r"\"([^\"]{2,60})\"|“([^”]{2,60})”", raw):
            found.append((next(q for q in quoted if q), "quoted"))

        words = raw.replace("?", " ").replace(",", " ").split()
        run: List[str] = []
        for index, word in enumerate(words):
            bare = word.strip(".;:!()\"'")
            capitalised = bool(bare) and bare[0].isupper() and bare.lower() not in _NOT_ENTITY and (index > 0 or bare.isupper())
            if capitalised or (bare.isupper() and len(bare) >= 2):
                run.append(bare)
            else:
                if run:
                    found.append((" ".join(run), "capitalised"))
                run = []
        if run:
            found.append((" ".join(run), "capitalised"))

        for term, pattern in self._term_patterns:
            if " " in term and pattern.search(raw):
                found.append((term, "domain_term"))

        seen, out = set(), []
        for text, source in found:
            key = text.lower().strip()
            if key and key not in seen and key not in _NOT_ENTITY and len(key) > 1:
                seen.add(key)
                out.append({"text": key if source != "capitalised" else text, "source": source})
        return out[:10]

    def _gaps(self, raw: str, tokens: List[str], a: "QuestionAnalysis") -> List[Dict[str, Any]]:
        gaps: List[Dict[str, Any]] = []
        comp = a.comparison
        if comp and comp["unspecified"]:
            kind = comp["kind_requested"] or "items"
            gaps.append(self._gap(
                "COMPARE_ITEMS_UNSPECIFIED",
                f"the question asks to compare {comp['requested_count']} {kind} but names {comp['named_count']}",
                material=True, resolve=f"ask which {kind} to compare, or have the caller choose and state them",
                detail={"requested": comp["requested_count"], "named": comp["named_items"]},
            ))

        no_content = not a.entities and not a.domains and len([t for t in a.terms if t not in _COND_QUESTION_WORDS]) < 3
        if _DEICTIC.search(raw) and len(tokens) < 9 and no_content:
            gaps.append(self._gap("AMBIGUOUS_REFERENT", "the question refers to 'it/this/that' with nothing to resolve it against",
                                  material=True, resolve="ask what the user is referring to"))

        if len(a.terms) < 2 and not a.intents:
            gaps.append(self._gap("QUESTION_TOO_SHORT", "there is too little content to analyse", material=True,
                                  resolve="ask the user to say more"))

        if a.has_intent("FORECAST") and not a.time.get("horizon_stated"):
            gaps.append(self._gap("FORECAST_HORIZON_UNSPECIFIED", "no time horizon is stated for the forecast", material=False,
                                  resolve="state the horizon (for example 'over the next year')"))

        if a.relation and a.relation["kind"] == "causal" and (not a.relation.get("a") or not a.relation.get("b")):
            gaps.append(self._gap("CAUSAL_SIDE_UNSPECIFIED", "only one side of the causal relationship is stated", material=False,
                                  resolve="state both the suspected cause and the effect of interest"))
        return gaps

    @staticmethod
    def _gap(kind: str, description: str, *, material: bool, resolve: str, detail: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        return {"kind": kind, "label": "UNKNOWN", "description": description, "material": material,
                "how_to_resolve": resolve, **({"detail": detail} if detail else {}), "origin": "question analysis"}

    @staticmethod
    def _guidance(a: "QuestionAnalysis") -> None:
        needed: List[Dict[str, str]] = []
        for intent in a.intents:
            for text in INTENT_EVIDENCE.get(intent["type"], []):
                needed.append({"evidence": text, "because": f"question type {intent['type']}", "origin": "methodology guidance"})
        top = [d["domain"] for d in a.domains[:2]]
        pitfalls, confounders = list(GENERIC_GUIDANCE["pitfalls"]), list(GENERIC_GUIDANCE["confounders"])
        for domain in top:
            guide = DOMAIN_GUIDANCE.get(domain, {})
            for text in guide.get("evidence_types", []):
                needed.append({"evidence": text, "because": f"domain {domain}", "origin": "methodology guidance"})
            pitfalls = list(dict.fromkeys(pitfalls + guide.get("pitfalls", [])))
            confounders = list(dict.fromkeys(confounders + guide.get("confounders", [])))
        seen, unique = set(), []
        for item in needed:
            if item["evidence"] not in seen:
                seen.add(item["evidence"])
                unique.append(item)
        a.evidence_types_needed = unique[:10]
        a.methodology = {"pitfalls": pitfalls[:10], "candidate_confounders": confounders[:10],
                         "origin": "methodology guidance, not evidence about this question"}

    @staticmethod
    def _confidence(a: "QuestionAnalysis") -> float:
        score = 0.25
        score += 0.2 if a.intents else 0.0
        score += 0.15 if a.domains else 0.0
        score += 0.15 if a.entities else 0.0
        score += 0.15 if (a.relation or a.comparison) else 0.0
        if a.language != "en":
            score = min(score, 0.3)
        if not a.analysable:
            score = min(score, 0.2)
        return min(score, 0.9)


__all__ = ["QuestionAnalysis", "QuestionAnalyzer", "content_terms", "stem", "tokenize"]
