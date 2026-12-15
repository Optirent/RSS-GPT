"""Build the 25 search-specific service.bund.de exports from the configured terms.

The RSS export no longer carries contracting authority, place or deadline. The
JSON export of the same search provides these fields in structured form. Detail
pages below /ausschreibungen are excluded for automated clients by robots.txt
and are therefore never fetched.
"""
from urllib.parse import urlencode
from ted import terms_from_urls

FEED_BASE = 'https://service.bund.de/export/tender.rss'
JSON_BASE = 'https://service.bund.de/export/tender.json'
# robots.txt of service.bund.de: "Crawl-delay: 30" for all user agents.
CRAWL_DELAY = 30


def urls(configured_urls):
    # No procedureType filter: even selecting every offered type excludes
    # notices with missing or unmapped types in the new service.bund portal.
    base = FEED_BASE.split('?', 1)[0]
    return [base + "?" + urlencode({"q": term}) for term in terms_from_urls(configured_urls)]


def json_urls(configured_urls):
    """Same 25 searches as the RSS feeds, served as structured JSON."""
    return [(term, JSON_BASE + "?" + urlencode({"q": term})) for term in terms_from_urls(configured_urls)]
