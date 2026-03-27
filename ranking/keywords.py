"""
ranking/keywords.py
===================
Finance, business, and market-moving keyword lexicon.

Each keyword has an associated weight reflecting its potential market impact.
Higher weights = more likely to move markets or indicate important news.

Categories:
- URGENT: Breaking events, emergencies, policy changes (weight: 1.0)
- MARKET_MOVERS: Direct financial impact terms (weight: 0.9)
- POLICY: Government/regulatory actions (weight: 0.85)
- CORPORATE: M&A, earnings, company actions (weight: 0.8)
- ECONOMIC: Macro indicators (weight: 0.75)
- GEOPOLITICAL: International relations (weight: 0.7)
- ENTITIES: Important people/organizations (weight: 0.65)
- GENERAL_FINANCE: Common financial terms (weight: 0.5)
"""

from __future__ import annotations

import re
from typing import Dict, List, Tuple

# ──────────────────────────────────────────────────────────────────────────────
# KEYWORD LEXICON WITH WEIGHTS
# ──────────────────────────────────────────────────────────────────────────────

URGENT_KEYWORDS: Dict[str, float] = {
    # Breaking news indicators
    "breaking": 1.0, "just in": 1.0, "alert": 0.95, "urgent": 0.95,
    "developing": 0.9, "exclusive": 0.85, "confirmed": 0.85,
    "announced": 0.8, "reports": 0.7, "sources say": 0.8,

    # Crisis/emergency
    "crash": 1.0, "collapsed": 1.0, "crisis": 0.95, "emergency": 0.95,
    "war": 1.0, "invasion": 1.0, "attack": 0.9, "explosion": 0.9,
    "shutdown": 0.85, "default": 0.95, "bankruptcy": 0.9,
    "recession": 0.9, "depression": 0.95,
}

MARKET_MOVERS: Dict[str, float] = {
    # Direct market terms
    "stocks": 0.8, "shares": 0.8, "market": 0.75, "trading": 0.7,
    "nasdaq": 0.85, "dow jones": 0.85, "s&p 500": 0.85, "s&p500": 0.85,
    "ftse": 0.8, "nikkei": 0.8, "dax": 0.8, "sensex": 0.85, "nifty": 0.85,

    # Price movements
    "rally": 0.85, "surge": 0.9, "soar": 0.9, "spike": 0.85,
    "plunge": 0.95, "tumble": 0.9, "drop": 0.75, "fall": 0.7,
    "rise": 0.7, "gain": 0.7, "decline": 0.75, "volatile": 0.8,
    "all-time high": 0.95, "record high": 0.95, "record low": 0.95,
    "bull market": 0.85, "bear market": 0.85, "correction": 0.8,

    # Commodities
    "gold": 0.75, "silver": 0.7, "oil": 0.85, "crude": 0.85,
    "natural gas": 0.8, "copper": 0.7, "bitcoin": 0.85, "crypto": 0.8,
    "brent": 0.8, "wti": 0.8,

    # Currencies
    "dollar": 0.8, "euro": 0.8, "yen": 0.75, "pound": 0.75,
    "rupee": 0.8, "yuan": 0.8, "forex": 0.75, "exchange rate": 0.8,
    "currency": 0.7, "devaluation": 0.9,
}

POLICY_KEYWORDS: Dict[str, float] = {
    # Central bank actions
    "fed": 0.9, "federal reserve": 0.9, "rate hike": 0.95, "rate cut": 0.95,
    "interest rate": 0.9, "monetary policy": 0.85, "quantitative easing": 0.9,
    "qe": 0.85, "tightening": 0.85, "dovish": 0.8, "hawkish": 0.8,
    "fomc": 0.9, "ecb": 0.85, "boe": 0.8, "rbi": 0.85, "boj": 0.8,
    "powell": 0.9, "yellen": 0.85, "lagarde": 0.8,

    # Government policy
    "tariff": 0.9, "sanction": 0.9, "sanctions": 0.9, "ban": 0.85,
    "executive order": 0.9, "legislation": 0.8, "bill signed": 0.85,
    "regulation": 0.75, "deregulation": 0.8, "antitrust": 0.85,
    "stimulus": 0.9, "bailout": 0.95, "subsidy": 0.75,
    "tax": 0.8, "tax cut": 0.85, "tax hike": 0.85,
    "budget": 0.8, "deficit": 0.8, "debt ceiling": 0.9,
    "trade deal": 0.9, "trade war": 0.95, "embargo": 0.9,
}

CORPORATE_KEYWORDS: Dict[str, float] = {
    # M&A
    "acquisition": 0.9, "merger": 0.9, "takeover": 0.9, "buyout": 0.85,
    "ipo": 0.9, "listing": 0.8, "delisting": 0.85, "spinoff": 0.8,

    # Financial results
    "earnings": 0.85, "revenue": 0.8, "profit": 0.8, "loss": 0.8,
    "quarterly results": 0.85, "guidance": 0.85, "forecast": 0.8,
    "beat expectations": 0.85, "miss expectations": 0.85,
    "dividend": 0.75, "buyback": 0.8, "share repurchase": 0.8,

    # Corporate events
    "layoff": 0.85, "layoffs": 0.85, "job cuts": 0.85, "restructuring": 0.8,
    "ceo": 0.8, "cfo": 0.75, "resignation": 0.8, "appointed": 0.75,
    "recall": 0.85, "lawsuit": 0.8, "settlement": 0.8, "investigation": 0.85,
}

ECONOMIC_KEYWORDS: Dict[str, float] = {
    # Indicators
    "gdp": 0.85, "inflation": 0.9, "cpi": 0.85, "ppi": 0.8,
    "unemployment": 0.85, "jobs report": 0.9, "nonfarm payroll": 0.9,
    "retail sales": 0.8, "consumer confidence": 0.8, "pmi": 0.8,
    "manufacturing": 0.75, "housing starts": 0.75, "housing market": 0.8,
    "trade balance": 0.8, "current account": 0.75, "import": 0.7,
    "export": 0.7, "supply chain": 0.8, "shortage": 0.8,

    # Growth/contraction
    "growth": 0.75, "expansion": 0.75, "contraction": 0.8,
    "slowdown": 0.8, "recovery": 0.8, "stagflation": 0.9,
}

GEOPOLITICAL_KEYWORDS: Dict[str, float] = {
    # International relations
    "summit": 0.8, "talks": 0.75, "negotiation": 0.75, "agreement": 0.8,
    "alliance": 0.75, "nato": 0.85, "un": 0.75, "g7": 0.85, "g20": 0.85,
    "opec": 0.9, "opec+": 0.9,

    # Conflicts
    "conflict": 0.85, "tension": 0.8, "military": 0.8, "troops": 0.8,
    "missile": 0.9, "nuclear": 0.95, "defense": 0.75,

    # Countries (when in financial context)
    "china": 0.75, "russia": 0.8, "india": 0.75, "ukraine": 0.85,
    "iran": 0.8, "saudi": 0.8, "taiwan": 0.85, "north korea": 0.9,
}

# Important entities (people, companies, organizations)
ENTITY_KEYWORDS: Dict[str, float] = {
    # Tech giants
    "apple": 0.8, "google": 0.8, "microsoft": 0.8, "amazon": 0.8,
    "meta": 0.8, "nvidia": 0.85, "tesla": 0.85, "openai": 0.8,

    # Financial institutions
    "jpmorgan": 0.85, "goldman sachs": 0.85, "morgan stanley": 0.8,
    "blackrock": 0.85, "citadel": 0.8, "berkshire": 0.85,
    "bank of america": 0.8, "citigroup": 0.8, "wells fargo": 0.75,

    # Indian companies
    "reliance": 0.8, "tata": 0.8, "infosys": 0.75, "wipro": 0.7,
    "hdfc": 0.75, "icici": 0.75, "adani": 0.85, "ambani": 0.8,

    # Important figures
    "trump": 0.9, "biden": 0.85, "modi": 0.85, "xi jinping": 0.85,
    "putin": 0.85, "musk": 0.85, "buffett": 0.8, "dimon": 0.8,
    "bezos": 0.8, "zuckerberg": 0.75, "cook": 0.75, "nadella": 0.75,
}

# General finance terms (lower weight)
GENERAL_FINANCE: Dict[str, float] = {
    "investor": 0.5, "investment": 0.5, "fund": 0.5, "portfolio": 0.5,
    "asset": 0.5, "bond": 0.6, "treasury": 0.65, "yield": 0.65,
    "equity": 0.55, "debt": 0.6, "loan": 0.55, "credit": 0.55,
    "hedge fund": 0.65, "mutual fund": 0.55, "etf": 0.6,
    "analyst": 0.5, "rating": 0.6, "upgrade": 0.7, "downgrade": 0.75,
    "outlook": 0.6, "estimate": 0.55, "valuation": 0.6,
}


# ──────────────────────────────────────────────────────────────────────────────
# COMBINED LEXICON
# ──────────────────────────────────────────────────────────────────────────────

def build_lexicon() -> Dict[str, Tuple[float, str]]:
    """
    Build combined keyword lexicon with weights and categories.

    Returns:
        Dict mapping keyword -> (weight, category)
    """
    lexicon: Dict[str, Tuple[float, str]] = {}

    categories = [
        (URGENT_KEYWORDS, "urgent"),
        (MARKET_MOVERS, "market"),
        (POLICY_KEYWORDS, "policy"),
        (CORPORATE_KEYWORDS, "corporate"),
        (ECONOMIC_KEYWORDS, "economic"),
        (GEOPOLITICAL_KEYWORDS, "geopolitical"),
        (ENTITY_KEYWORDS, "entity"),
        (GENERAL_FINANCE, "general"),
    ]

    for keywords, category in categories:
        for kw, weight in keywords.items():
            kw_lower = kw.lower()
            # Keep highest weight if duplicate
            if kw_lower not in lexicon or lexicon[kw_lower][0] < weight:
                lexicon[kw_lower] = (weight, category)

    return lexicon


KEYWORD_LEXICON = build_lexicon()


# ──────────────────────────────────────────────────────────────────────────────
# KEYWORD MATCHING
# ──────────────────────────────────────────────────────────────────────────────

# Pre-compile regex patterns for performance
_WORD_PATTERN = re.compile(r'\b[\w&\-\']+\b', re.IGNORECASE)
_MULTI_WORD_PATTERNS: Dict[str, re.Pattern] = {}

def _get_multiword_pattern(phrase: str) -> re.Pattern:
    """Get or create compiled regex for multi-word phrase."""
    if phrase not in _MULTI_WORD_PATTERNS:
        escaped = re.escape(phrase)
        _MULTI_WORD_PATTERNS[phrase] = re.compile(
            rf'\b{escaped}\b', re.IGNORECASE
        )
    return _MULTI_WORD_PATTERNS[phrase]


def extract_keywords(text: str) -> List[Tuple[str, float, str]]:
    """
    Extract keywords from text with their weights and categories.

    Args:
        text: Tweet text to analyze

    Returns:
        List of (keyword, weight, category) tuples found
    """
    if not text:
        return []

    text_lower = text.lower()
    found: List[Tuple[str, float, str]] = []
    matched_positions: set = set()

    # Sort by length descending to match longer phrases first
    sorted_keywords = sorted(KEYWORD_LEXICON.keys(), key=len, reverse=True)

    for keyword in sorted_keywords:
        weight, category = KEYWORD_LEXICON[keyword]

        if ' ' in keyword:
            # Multi-word phrase
            pattern = _get_multiword_pattern(keyword)
            for match in pattern.finditer(text_lower):
                start, end = match.start(), match.end()
                # Check if already matched by longer phrase
                if not any(start <= pos < end for pos in matched_positions):
                    found.append((keyword, weight, category))
                    for pos in range(start, end):
                        matched_positions.add(pos)
        else:
            # Single word
            if re.search(rf'\b{re.escape(keyword)}\b', text_lower):
                found.append((keyword, weight, category))

    return found


def calculate_keyword_score(text: str) -> Tuple[float, List[str], Dict[str, int]]:
    """
    Calculate keyword score for a tweet.

    Args:
        text: Tweet text to analyze

    Returns:
        Tuple of (normalized_score, matched_keywords, category_counts)
    """
    matches = extract_keywords(text)

    if not matches:
        return 0.0, [], {}

    # Sum weights with diminishing returns for multiple matches
    total_weight = 0.0
    category_counts: Dict[str, int] = {}
    keywords: List[str] = []

    for keyword, weight, category in matches:
        keywords.append(keyword)
        category_counts[category] = category_counts.get(category, 0) + 1

        # Apply diminishing returns: each additional keyword in same category
        # contributes less
        category_count = category_counts[category]
        diminishing_factor = 1.0 / (1.0 + 0.3 * (category_count - 1))
        total_weight += weight * diminishing_factor

    # Boost for urgent keywords
    if category_counts.get("urgent", 0) > 0:
        total_weight *= 1.3

    # Boost for entity mentions
    if category_counts.get("entity", 0) > 0:
        total_weight *= 1.15

    # Normalize to 0-100 scale
    # Max expected weight is around 5-6 for a very keyword-rich tweet
    normalized = min(100.0, (total_weight / 4.0) * 100)

    return normalized, keywords, category_counts


# ──────────────────────────────────────────────────────────────────────────────
# REFERENCE PHRASES FOR EMBEDDING SIMILARITY
# ──────────────────────────────────────────────────────────────────────────────

REFERENCE_PHRASES = [
    # Market impact
    "stock market crash breaking news",
    "federal reserve interest rate decision announcement",
    "company earnings report quarterly results",
    "major merger acquisition deal announced",
    "oil prices surge global markets",

    # Policy/Government
    "government policy announcement economic impact",
    "trade tariff sanctions imposed",
    "central bank monetary policy decision",
    "regulatory action against company",
    "executive order signed into law",

    # Corporate
    "company layoffs restructuring job cuts",
    "CEO resignation leadership change",
    "bankruptcy filing corporate default",
    "IPO stock market listing debut",

    # Economic indicators
    "inflation data consumer prices rising",
    "unemployment rate jobs report",
    "GDP growth economic expansion",
    "recession economic downturn",
]
