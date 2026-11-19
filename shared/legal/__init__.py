"""
Shared Legal Module — MCP Unified Hub.

Pustaka manipulasi, analisis regulasi, harmonisasi, dan riset hukum kanonik.
Decoupled dari runtime MCP transport.
"""

from .parsers.legal_ast_parser import parse_regulation_text
from .parsers.hierarchy_validator import run_full_hierarchy_audit, classify_instrument_type
from .parsers.jurisdiction_analyzer import detect_portfolio_overlap, generate_skb_framework
from .drafting.harmonization_gatekeeper import HarmonizationGatekeeper
from .counsel.opinion_agent import LegalOpinionAgent, LegalIssue, RuleReference
from .research.vane_connector import VaneConnector, normalize_research_namespace

__all__ = [
    "parse_regulation_text",
    "run_full_hierarchy_audit",
    "classify_instrument_type",
    "detect_portfolio_overlap",
    "generate_skb_framework",
    "HarmonizationGatekeeper",
    "LegalOpinionAgent",
    "LegalIssue",
    "RuleReference",
    "VaneConnector",
    "normalize_research_namespace",
]
