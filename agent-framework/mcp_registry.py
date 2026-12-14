"""
Dynamic MCP Registry for Microsoft Agent Framework (MAF).

Menyediakan koneksi stdio & HTTP ke suite server MCP modular (``servers.stdio_runner``)
tanpa ketergantungan ke monolit yang sudah dipensiunkan (TASK-314, TASK-345 Fase 4).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from agent_framework import MCPStdioTool, MCPStreamableHTTPTool

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
VENV_PYTHON = REPO_ROOT / ".venv" / "bin" / "python"

MODULAR_DOMAINS = frozenset(
    {
        "core",
        "memory",
        "knowledge",
        "skills",
        "document",
        "bridge",
        "decision",
        "orchestrator",
        "office",
        "ula",
        "legal",
    }
)


class DynamicMCPRegistry:
    """Manages modular MCP tool connections for MAF agents."""

    def __init__(self, repo_root: Optional[Path] = None):
        self.repo_root = Path(repo_root).resolve() if repo_root else REPO_ROOT
        venv_py = self.repo_root / ".venv" / "bin" / "python"
        self.python_bin = str(venv_py if venv_py.exists() else (VENV_PYTHON if VENV_PYTHON.exists() else sys.executable))
        self._tools: Dict[str, Any] = {}

    def _stdio_env(self) -> Dict[str, str]:
        env = dict(os.environ)
        env.setdefault("PYTHONPATH", str(self.repo_root))
        return env

    def get_modular_stdio_tool(
        self,
        domain: str = "core",
        allowed_tools: Optional[List[str]] = None,
        *,
        name: Optional[str] = None,
        description: Optional[str] = None,
    ) -> MCPStdioTool:
        """Buat instance MCPStdioTool yang terhubung ke ``servers.stdio_runner <domain>``."""
        clean_domain = (domain or "").strip().lower()
        if clean_domain not in MODULAR_DOMAINS:
            raise ValueError(f"Domain MCP modular tidak dikenal: {domain!r}")

        tool_name = name or f"mcp-{clean_domain}"
        tool = MCPStdioTool(
            name=tool_name,
            command=self.python_bin,
            args=["-m", "servers.stdio_runner", clean_domain],
            env=self._stdio_env(),
            allowed_tools=allowed_tools,
            description=description or f"Modular MCP {clean_domain} server toolset",
        )
        self._tools[tool_name] = tool
        return tool

    def get_unified_stdio_tool(
        self,
        allowed_tools: Optional[List[str]] = None,
        domain: str = "core",
    ) -> MCPStdioTool:
        """Shim kompatibilitas pemanggil lama → diarahkan ke ``servers.stdio_runner``."""
        return self.get_modular_stdio_tool(
            domain=domain,
            allowed_tools=allowed_tools,
            name="mcp-unified",
            description="Compatibility stdio shim routed to modular servers.stdio_runner",
        )

    def get_unified_http_tool(
        self,
        url: str = "http://127.0.0.1:8002/messages/",
    ) -> MCPStreamableHTTPTool:
        """Buat MCPStreamableHTTPTool ke endpoint HTTP loopback server modular."""
        tool = MCPStreamableHTTPTool(
            name="mcp-core-http",
            url=url,
            description="Loopback HTTP MCP toolset for modular core server",
        )
        self._tools["mcp-core-http"] = tool
        return tool

    def get_tools_for_profile(self, profile: str) -> List[Any]:
        """Kembalikan daftar MCPStdioTool terkurasi sesuai profil agen."""
        if profile in ("legal", "legal_full"):
            return [
                self.get_modular_stdio_tool("legal"),
                self.get_modular_stdio_tool("knowledge", allowed_tools=["knowledge_search"]),
                self.get_modular_stdio_tool(
                    "memory",
                    allowed_tools=["db_select", "db_describe_table", "ltm_search", "memory_search"],
                ),
                self.get_modular_stdio_tool("core", allowed_tools=["read_file"]),
            ]
        if profile == "legal_drafting":
            return [
                self.get_modular_stdio_tool("legal"),
                self.get_modular_stdio_tool("knowledge", allowed_tools=["knowledge_search"]),
                self.get_modular_stdio_tool("memory", allowed_tools=["db_select", "ltm_search"]),
                self.get_modular_stdio_tool("core", allowed_tools=["read_file"]),
            ]
        if profile == "legal_counsel":
            return [
                self.get_modular_stdio_tool("legal"),
                self.get_modular_stdio_tool("knowledge", allowed_tools=["knowledge_search"]),
                self.get_modular_stdio_tool("memory", allowed_tools=["db_select", "ltm_search"]),
                self.get_modular_stdio_tool("core", allowed_tools=["read_file"]),
            ]
        if profile == "coding":
            return [
                self.get_modular_stdio_tool(
                    "core",
                    allowed_tools=[
                        "read_file",
                        "write_file",
                        "grep_files",
                        "list_dir",
                        "copy_file",
                        "move_file",
                        "delete_file",
                        "run_shell",
                        "run_tests",
                        "run_lint",
                    ],
                ),
                self.get_modular_stdio_tool(
                    "memory",
                    allowed_tools=["memory_search", "memory_save", "memory_list", "db_select"],
                ),
            ]
        if profile in ("gdrive-index", "gdrive_index", "gdrive"):
            return [
                self.get_modular_stdio_tool(
                    "core",
                    allowed_tools=[
                        "list_dir",
                        "read_file",
                        "write_file",
                        "run_tests",
                        "run_lint",
                        "gdrive_index_refresh",
                        "gdrive_tree_refresh",
                    ],
                ),
                self.get_modular_stdio_tool("document"),
                self.get_modular_stdio_tool("memory", allowed_tools=["memory_search", "memory_save", "db_select"]),
            ]
        if profile == "satria_kantor":
            return [
                self.get_modular_stdio_tool("legal"),
                self.get_modular_stdio_tool("knowledge", allowed_tools=["knowledge_search"]),
                self.get_modular_stdio_tool("memory", allowed_tools=["memory_search", "db_select"]),
            ]
        if profile == "hasanah_ghs":
            return [
                self.get_modular_stdio_tool("memory", allowed_tools=["memory_search", "memory_save"]),
                self.get_modular_stdio_tool("legal"),
            ]
        if profile == "admin":
            return [
                self.get_modular_stdio_tool(
                    "memory",
                    allowed_tools=["memory_save", "memory_search", "memory_list", "db_select", "db_list_tables"],
                ),
            ]
        return [self.get_modular_stdio_tool("core"), self.get_modular_stdio_tool("memory")]
