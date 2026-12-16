"""
Shared publisher allowlists and tier classification used by news-scraping tools.

`TIER1_PUBLISHERS` is a case-insensitive substring allowlist matched against
publisher display names returned by yfinance, NewsAPI, and similar sources.
Authority tiers are used as a tiebreaker when ranking articles.
"""

TIER1_PUBLISHERS = [
    "reuters",
    "bloomberg",
    "wall street journal",
    "wsj",
    "financial times",
    "barron",
    "seeking alpha",
    "marketwatch",
    "morningstar",
    "investor's business daily",
    "ibd",
]

# Healthcare / biotech / digital-health trade press — relevant for HIMS coverage
# but not generalist financial press.
HEALTHCARE_TIER1 = [
    "stat",
    "fierce",
    "endpoints",
    "biopharma dive",
    "healthcare dive",
    "modern healthcare",
    "fierce healthcare",
    "fierce pharma",
    "fierce biotech",
]

TIER2_PUBLISHERS = [
    "cnbc",
    "yahoo",
    "forbes",
    "fortune",
    "business insider",
    "the information",
    "axios",
    "techcrunch",
    "the motley fool",
    "fool.com",
]


def is_tier1_publisher(publisher):
    """True if publisher name contains a Tier-1 financial press token."""
    if not publisher:
        return False
    p = publisher.lower()
    return any(token in p for token in TIER1_PUBLISHERS)


def publisher_tier(publisher):
    """Return 1, 2, or 3 for ranking. Lower is more authoritative."""
    if not publisher:
        return 3
    p = publisher.lower()
    if any(token in p for token in TIER1_PUBLISHERS):
        return 1
    if any(token in p for token in HEALTHCARE_TIER1):
        return 1
    if any(token in p for token in TIER2_PUBLISHERS):
        return 2
    return 3
