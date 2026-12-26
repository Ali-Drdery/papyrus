"""Candidate discovery adapters."""

from papyrus.discovery.engine import ProductionDiscovery, extract_followup_terms
from papyrus.discovery.providers import (
    ConfiguredPublicSearchProvider,
    DiscoveryProvider,
    DuckDuckGoHTMLProvider,
    LocalCorpusProvider,
    SearXNGProvider,
    TavilyProvider,
)
from papyrus.discovery.source import (
    ConfiguredSourceSearchAdapter,
    SourceConvention,
    SourceSearchAdapter,
    parse_html_candidates,
    parse_json_candidates,
)
from papyrus.discovery.urls import (
    account_headers_for_origin,
    deduplicate_candidates,
    deduplication_key,
    is_unsafe_ip_literal,
    is_valid_http_url,
    normalize_date,
    origin_of,
    same_origin,
)

__all__ = [
    "ConfiguredPublicSearchProvider",
    "ConfiguredSourceSearchAdapter",
    "DiscoveryProvider",
    "DuckDuckGoHTMLProvider",
    "LocalCorpusProvider",
    "ProductionDiscovery",
    "SearXNGProvider",
    "SourceConvention",
    "SourceSearchAdapter",
    "TavilyProvider",
    "account_headers_for_origin",
    "deduplicate_candidates",
    "deduplication_key",
    "extract_followup_terms",
    "is_unsafe_ip_literal",
    "is_valid_http_url",
    "normalize_date",
    "origin_of",
    "parse_html_candidates",
    "parse_json_candidates",
    "same_origin",
]
