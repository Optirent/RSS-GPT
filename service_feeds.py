"""Build 25 search-specific feeds from the portal RSS link."""
from urllib.parse import urlencode
from ted import terms_from_urls

FEED_BASE = 'https://service.bund.de/export/tender.rss'


def urls(configured_urls):
    # No procedureType filter: even selecting every offered type excludes
    # notices with missing or unmapped types in the new service.bund portal.
    base = FEED_BASE.split('?', 1)[0]
    return [base + "?" + urlencode({"q": term}) for term in terms_from_urls(configured_urls)]
