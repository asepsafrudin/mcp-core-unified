# shared/__init__.py
"""
MCP Hub Shared Components

Import dari sini untuk akses ke portable client:
    from shared import MCPClient, ContextInjector
    from shared import discover_hub, detect_namespace
"""
from pathlib import Path as _Path

from shared.paths import REPO_ROOT

from .mcp_client import MCPClient
from .context_injector import ContextInjector
from .discovery import discover_hub, detect_namespace

# Extend __path__ with services/ai-orchestrator/shared so `shared.*` resolves both
# core/shared (legal, office, browser) and services/ai-orchestrator/shared (tool_adapter, llm_provider, maf_harness)
_orch_shared = _Path(REPO_ROOT) / "services" / "ai-orchestrator" / "shared"
if _orch_shared.is_dir() and str(_orch_shared) not in __path__:
    __path__.append(str(_orch_shared))

__all__ = ["MCPClient", "ContextInjector", "discover_hub", "detect_namespace"]
