"""
VALE MARCO - Lexicon and Methodology Guidance

File:
    MARCO/engine/lexicon.py

Purpose:
    Data MARCO uses to SCOPE a question and to know which METHODOLOGICAL
    cautions apply to it.

What this is NOT:
    This file contains no facts about the world. MARCO has no language model
    and no built-in world knowledge. It holds:

      * vocabularies that route a question to a domain (lexical matching), and
      * for each domain / question type, the kinds of evidence that would
        answer it and the standard METHODOLOGICAL pitfalls and candidate
        confounders to check (the kind found in any research-methods text).

    Everything derived from this file is labelled "methodology guidance, not
    evidence" wherever it appears in MARCO's output.
"""

from __future__ import annotations

from typing import Dict, List, Tuple

STOPWORDS = frozenset("""
a about above after again against all also am an and any are aren't as at be because been before being below between
both but by can can't cannot could couldn't did didn't do does doesn't doing don't down during each few for from
further had hadn't has hasn't have haven't having he her here hers herself him himself his how i if in into is isn't
it its itself just let's me more most mustn't my myself no nor not of off on once only or other ought our ours
ourselves out over own same shan't she should shouldn't so some such than that the their theirs them themselves then
there these they this those through to too under until up very was wasn't we were weren't what when where which while
who whom why will with won't would wouldn't you your yours yourself yourselves please tell give me explain describe
whether really actually maybe much many may might also still even ever one two three
""".split())

# domain -> lexical terms (single words and short phrases, lower case)
DOMAIN_TERMS: Dict[str, Tuple[str, ...]] = {
    "economics": (
        "inflation", "deflation", "gdp", "recession", "monetary", "fiscal", "interest rate", "interest rates",
        "central bank", "unemployment", "trade", "tariff", "tariffs", "supply", "demand", "currency", "currencies",
        "exchange rate", "exchange rates", "economy", "economic", "economics", "economist", "growth", "productivity",
        "wage", "wages", "price", "prices", "stimulus", "austerity", "debt", "deficit", "subsidy", "labor", "labour",
        "keynesian", "monetarist", "purchasing power", "money supply", "housing", "consumption", "investment",
    ),
    "finance": (
        "stock", "stocks", "bond", "bonds", "equity", "equities", "yield", "portfolio", "volatility", "bitcoin",
        "crypto", "cryptocurrency", "market", "markets", "liquidity", "hedge", "derivative", "derivatives", "forex",
        "trading", "trader", "valuation", "dividend", "etf", "commodity", "commodities", "leverage", "credit",
        "bank", "banking", "asset", "assets", "return", "returns", "risk premium", "fund",
        "financial", "finance", "investor", "investors",
    ),
    "technology": (
        "software", "hardware", "ai", "artificial intelligence", "machine learning", "algorithm", "algorithms",
        "semiconductor", "chip", "chips", "internet", "cloud", "blockchain", "network", "cybersecurity", "encryption",
        "data center", "robotics", "automation", "platform", "startup", "innovation", "technology", "digital",
        "quantum", "satellite", "telecom", "5g", "battery", "processor",
    ),
    "science": (
        "physics", "chemistry", "biology", "experiment", "climate", "genetics", "evolution", "molecule", "cell",
        "particle", "quantum", "astronomy", "planet", "ecosystem", "species", "theory", "hypothesis", "scientific",
        "research", "study", "laboratory", "energy", "gravity", "atom", "dna", "protein", "geology", "neuroscience",
    ),
    "history": (
        "empire", "war", "revolution", "ancient", "century", "dynasty", "medieval", "colonial", "renaissance",
        "history", "historical", "civilization", "civilisation", "republic", "kingdom", "treaty", "crusade",
        "industrial revolution", "cold war", "world war", "fall of", "collapse of", "roman", "ottoman", "byzantine",
    ),
    "politics": (
        "election", "elections", "sanctions", "treaty", "government", "governments", "policy", "policies", "nato",
        "geopolitics", "geopolitical", "diplomacy", "parliament", "congress", "president", "regime", "coup",
        "political", "politics", "legislation", "war", "conflict", "alliance", "opec", "embargo", "military",
    ),
    "society": (
        "behavior", "behaviour", "culture", "psychology", "social", "society", "trust", "bias", "emotion",
        "emotions", "motivation", "demographic", "demographics", "inequality", "migration", "education", "family",
        "community", "norm", "norms", "attitude", "population", "urbanization", "religion",
    ),
    "law": (
        "law", "laws", "regulation", "regulations", "court", "compliance", "regulator", "license", "licence",
        "lawsuit", "legal", "legislation", "contract", "liability", "patent", "copyright", "antitrust", "sec",
        "constitution", "jurisdiction",
    ),
    "health": (
        "disease", "vaccine", "vaccines", "immune", "immune system", "virus", "bacteria", "medicine", "medical",
        "health", "patient", "clinical", "drug", "therapy", "symptom", "infection", "epidemic", "pandemic",
        "nutrition", "mental health", "hospital", "cancer", "diagnosis",
    ),
    "energy_environment": (
        "oil", "gas", "renewable", "renewables", "emissions", "carbon", "solar", "wind power", "nuclear", "coal",
        "electricity", "grid", "pollution", "environment", "environmental", "climate", "energy", "fuel", "opec",
        "pipeline", "refinery", "crude", "lng", "biodiversity", "drought",
    ),
    "systems": (
        "feedback", "network effect", "complexity", "resilience", "system", "systems", "emergence", "cascade",
        "bottleneck", "dependency", "supply chain", "equilibrium", "tipping point", "nonlinear", "incentive",
        "incentives", "institution", "institutions",
    ),
}

# Methodology guidance, by domain. NOT facts about the world.
DOMAIN_GUIDANCE: Dict[str, Dict[str, List[str]]] = {
    "economics": {
        "evidence_types": ["official statistics with their definitions and revision history",
                           "peer-reviewed or institutional empirical studies",
                           "time series long enough to cover more than one regime"],
        "pitfalls": ["published statistics are revised and are defined differently by different agencies",
                     "effects appear with lags, so timing mismatches can hide or fake a relationship",
                     "policy or institutional regime changes can break a historical relationship",
                     "aggregates hide distributional differences",
                     "base effects can make a change look larger or smaller than it is"],
        "confounders": ["monetary and fiscal policy stance", "expectations of future conditions",
                        "global or commodity shocks", "changes in measurement or definition"],
        "dimensions": ["core assumptions", "proposed mechanism", "testable predictions", "empirical support",
                       "known limitations or critics", "scope and time horizon"],
    },
    "finance": {
        "evidence_types": ["timestamped market data from a named venue", "regulatory filings or official disclosures",
                           "independent research with stated methodology"],
        "pitfalls": ["data go stale in minutes: age must be stated", "survivorship and look-ahead bias in back-tests",
                     "past performance and correlation are unstable across regimes",
                     "reported figures may differ by venue, currency or adjustment"],
        "confounders": ["market-wide risk appetite", "liquidity conditions", "scheduled events and announcements",
                        "common exposure to the same factor"],
        "dimensions": ["instrument or entity", "time window", "data source and timestamp", "risk and uncertainty"],
    },
    "technology": {
        "evidence_types": ["primary technical documentation or standards", "reproducible benchmarks with stated setup",
                           "independent expert analysis"],
        "pitfalls": ["vendor claims are not independent evidence", "benchmarks are workload-specific",
                     "technology timelines are routinely over- or under-estimated"],
        "confounders": ["adoption incentives and market power", "regulation", "complementary technologies"],
        "dimensions": ["capabilities and limits", "maturity and adoption", "costs and constraints", "dependencies"],
    },
    "science": {
        "evidence_types": ["peer-reviewed studies and their replications", "systematic reviews or meta-analyses",
                           "primary data with stated methods"],
        "pitfalls": ["small samples and publication bias", "association reported as causation",
                     "results that do not replicate", "findings extrapolated beyond the studied conditions"],
        "confounders": ["uncontrolled variables", "selection of the sample", "measurement error"],
        "dimensions": ["study design", "sample and conditions", "effect size and uncertainty", "replication status"],
    },
    "history": {
        "evidence_types": ["primary sources with dating and provenance", "scholarly secondary sources that disagree openly",
                           "archaeological or documentary corroboration"],
        "pitfalls": ["sources are partial, later, and written with purposes",
                     "monocausal explanations of complex events", "hindsight makes outcomes look inevitable",
                     "analogies carry over similarities but also hide differences"],
        "confounders": ["contemporaneous events", "source survival bias", "later reinterpretation"],
        "dimensions": ["chronology", "contributing factors and their evidence", "historiographical debate",
                       "differences from the present case"],
    },
    "politics": {
        "evidence_types": ["official texts, votes and statements with dates", "independent reporting from several outlets",
                           "peer-reviewed political science where available"],
        "pitfalls": ["partisan framing of the same facts", "stated intentions differ from outcomes",
                     "single events are over-read as trends"],
        "confounders": ["domestic politics", "concurrent economic conditions", "third-party actors"],
        "dimensions": ["actors and interests", "constraints and incentives", "timeline", "range of credible outcomes"],
    },
    "society": {
        "evidence_types": ["surveys with stated sampling", "longitudinal or experimental studies",
                           "official demographic data"],
        "pitfalls": ["self-report bias", "selection effects in who is studied", "cultural context limits generalisation",
                     "no individual may be diagnosed from group-level evidence"],
        "confounders": ["socioeconomic status", "cohort and period effects", "self-selection"],
        "dimensions": ["population studied", "method", "effect and uncertainty", "generalisability"],
    },
    "law": {
        "evidence_types": ["the primary legal text in force, with date and jurisdiction", "case law and official guidance",
                           "qualified legal commentary"],
        "pitfalls": ["law differs by jurisdiction and changes over time", "summaries omit conditions and exceptions",
                     "this is not legal advice"],
        "confounders": ["jurisdiction", "effective dates", "pending amendments or appeals"],
        "dimensions": ["jurisdiction", "applicable text", "conditions and exceptions", "current status"],
    },
    "health": {
        "evidence_types": ["systematic reviews and clinical guidelines", "peer-reviewed trials with stated populations",
                           "official public-health data"],
        "pitfalls": ["results for one population do not transfer to another", "association is not treatment effect",
                     "this is not medical advice and individuals must not be diagnosed"],
        "confounders": ["age and comorbidity", "healthy-user effects", "reporting practices"],
        "dimensions": ["population", "intervention or exposure", "outcome and effect size", "quality of evidence"],
    },
    "energy_environment": {
        "evidence_types": ["official energy or environmental statistics with units and dates",
                           "peer-reviewed studies", "operator or regulator disclosures"],
        "pitfalls": ["units and system boundaries differ between sources", "short-run and long-run effects differ",
                     "supply disruptions and demand shifts are easily confused"],
        "confounders": ["weather and seasonality", "policy and subsidy changes", "inventory and storage effects"],
        "dimensions": ["quantity and unit", "time window", "system boundary", "short- versus long-run effect"],
    },
    "systems": {
        "evidence_types": ["empirical data on the interacting parts", "documented mechanisms with their conditions",
                           "model assumptions stated explicitly"],
        "pitfalls": ["feedback loops make 'cause' and 'effect' symmetric", "delays hide causal links",
                     "models are simplifications and are not the system"],
        "confounders": ["unobserved interacting factors", "delays", "nonlinear thresholds"],
        "dimensions": ["components", "interactions and feedback", "delays", "boundary conditions"],
    },
}

GENERIC_GUIDANCE: Dict[str, List[str]] = {
    "pitfalls": ["a simplified model is not a complete description of reality",
                 "association is not causation; analogy is not proof",
                 "the absence of evidence found here is not evidence of absence"],
    "confounders": ["a third factor driving both", "reverse direction of influence", "coincidence or a shared trend",
                    "differences in definition or measurement"],
}

# Question type -> the kinds of evidence that would settle it.
INTENT_EVIDENCE: Dict[str, List[str]] = {
    "EXPLAIN": ["authoritative descriptions of the mechanism", "independent sources that agree on the mechanism"],
    "CAUSAL": ["a documented mechanism from a reputable source",
               "empirical data that can separate association from cause (timing, controls, natural experiments)",
               "evidence addressing reverse causation and confounders"],
    "COMPARE": ["an authoritative description of each item compared",
                "the same dimensions evidenced for every item"],
    "FORECAST": ["current data with a timestamp", "the assumptions the forecast rests on",
                 "track record of comparable forecasts"],
    "SCENARIO": ["the conditions under which the scenario would hold", "indicators that would signal it is unfolding"],
    "DEFINE": ["a reference definition from an authoritative source"],
    "HISTORICAL": ["primary or scholarly sources with dating", "competing scholarly interpretations"],
    "ANALOGY": ["evidence on how the two cases differ in institutions, incentives, technology and data quality"],
    "EVALUATE": ["current data", "the decision criteria and constraints that matter to the asker"],
    "PATTERN": ["a data series with timestamps and a stated source", "enough observations for the claimed pattern"],
    "HOWTO": ["documented procedures from a reputable source"],
    "PROBLEM": ["the constraints and the success criteria", "evidence of what has been tried"],
    "FACT": ["a reference source"],
}

NUMBER_WORDS = {"two": 2, "three": 3, "four": 4, "five": 5, "2": 2, "3": 3, "4": 4, "5": 5, "both": 2, "a couple of": 2}

COMPARE_NOUNS = (
    "theory", "theories", "model", "models", "approach", "approaches", "method", "methods", "school", "schools",
    "country", "countries", "option", "options", "strategy", "strategies", "system", "systems", "view", "views",
    "perspective", "perspectives", "policy", "policies", "framework", "frameworks", "technology", "technologies",
    "explanation", "explanations", "hypothesis", "hypotheses", "argument", "arguments", "period", "periods",
)

__all__ = [
    "COMPARE_NOUNS", "DOMAIN_GUIDANCE", "DOMAIN_TERMS", "GENERIC_GUIDANCE", "INTENT_EVIDENCE", "NUMBER_WORDS", "STOPWORDS",
]
