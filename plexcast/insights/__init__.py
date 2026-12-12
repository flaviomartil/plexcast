"""Pluggable LLM-powered trivia nuggets ('Insightful Nuggets').

Drop a new module into ``plexcast/insights/`` decorated with
``@register_insights_provider(...)`` to add a provider without editing core files.
"""

from plexcast.insights.registry import (
    InsightsProvider,
    ProviderSpec,
    all_registered_providers,
    discover_providers,
    generate_vh1_bubbles,
    parse_bubbles,
    register_insights_provider,
    resolve_insights_provider,
    resolve_insights_providers,
)

__all__ = [
    "InsightsProvider",
    "ProviderSpec",
    "all_registered_providers",
    "discover_providers",
    "generate_vh1_bubbles",
    "parse_bubbles",
    "register_insights_provider",
    "resolve_insights_provider",
    "resolve_insights_providers",
]
