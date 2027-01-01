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

RUST_HUB_DOMAINS = frozenset(
    {
        "core",
        "memory",
        "knowledge",
        "skills",
        "document",
        "bridge",
        "orchestrator",
        "fs",
        "office",
        "ula",
        "legal",
    }
)

MODULAR_DOMAINS = RUST_HUB_DOMAINS | frozenset({"decision"})


class DynamicMCPRegistry:
    """Manages modular MCP tool connections for MAF agents."""

    def __init__(self, repo_root: Optional[Path] = None):
        self.repo_root = Path(repo_root).resolve() if repo_root else REPO_ROOT
        venv_py = self.repo_root / ".venv" / "bin" / "python"
        self.python_bin = str(venv_py if venv_py.exists() else (VENV_PYTHON if VENV_PYTHON.exists() else sys.executable))
        self._tools: Dict[str, Any] = {}

    def _rust_hub_bin(self) -> Optional[Path]:
        for base in (self.repo_root, REPO_ROOT):
            cand = base / "target" / "release" / "mcp-rust-hub"
            if cand.is_file():
                return cand
        return None

    def _execution_engine_bin(self) -> Optional[Path]:
        for base in (self.repo_root, REPO_ROOT):
            cand = base / "target" / "release" / "mcp-execution-engine"
            if cand.is_file():
                return cand
        return None

    def _stdio_env(self) -> Dict[str, str]:
        env = dict(os.environ)
        env.setdefault("PYTHONPATH", str(self.repo_root))
        return env

    def _rust_stdio_env(self, domain: str) -> Dict[str, str]:
        env = dict(os.environ)
        env.setdefault("MCP_ROOT", str(self.repo_root))
        env.setdefault("MCP_WORKSPACE_ROOT", str(self.repo_root))
        if domain == "memory":
            env.setdefault("MEMORY_DB_PATH", str(self.repo_root / "storage" / "admin_data" / "memory_v2.db"))
            env.setdefault("MCP_MEMORY_POSTGRES_ENABLED", "true")
            env.setdefault("OLLAMA_URL", "http://localhost:11434")
        elif domain == "knowledge":
            env.setdefault("KNOWLEDGE_DB_PATH", str(self.repo_root / "storage" / "admin_data" / "knowledge_v2.db"))
            env.setdefault("WORKSPACE_ROOT", str(self.repo_root / "workspace"))
            env.setdefault("OLLAMA_URL", "http://localhost:11434")
        elif domain == "skills":
            env.setdefault("OLLAMA_URL", "http://localhost:11434")
        elif domain == "fs":
            env.setdefault("ALLOWED_DIRECTORIES", f'["{self.repo_root}","/tmp"]')
        return env

    def get_modular_stdio_tool(
        self,
        domain: str = "core",
        allowed_tools: Optional[List[str]] = None,
        *,
        name: Optional[str] = None,
        description: Optional[str] = None,
    ) -> MCPStdioTool:
        """Buat instance MCPStdioTool ke binary Rust ``mcp-rust-hub`` (fallback ``servers.stdio_runner``)."""
        clean_domain = (domain or "").strip().lower()
        if clean_domain not in MODULAR_DOMAINS:
            raise ValueError(f"Domain MCP modular tidak dikenal: {domain!r}")

        tool_name = name or f"mcp-{clean_domain}"
        runtime_override = os.getenv("MAF_MCP_RUNTIME", "").strip().lower()
        rust_bin = self._rust_hub_bin() if runtime_override != "python" else None

        if clean_domain in RUST_HUB_DOMAINS and rust_bin is not None:
            command = str(rust_bin)
            args = ["--module", clean_domain, "--transport", "stdio"]
            env = self._rust_stdio_env(clean_domain)
        else:
            command = self.python_bin
            args = ["-m", "servers.stdio_runner", clean_domain]
            env = self._stdio_env()

        tool = MCPStdioTool(
            name=tool_name,
            command=command,
            args=args,
            env=env,
            allowed_tools=allowed_tools,
            description=description or f"Modular MCP {clean_domain} server toolset",
        )
        self._tools[tool_name] = tool
        return tool

    def get_execution_engine_stdio_tool(
        self,
        allowed_tools: Optional[List[str]] = None,
    ) -> Optional[MCPStdioTool]:
        """Buat MCPStdioTool untuk ``mcp-execution-engine`` (sandbox JS/TS/Python + tree-sitter)."""
        exec_bin = self._execution_engine_bin()
        if exec_bin is None:
            return None
        sandbox_root = self.repo_root / "storage" / "tmp" / "exec-sandbox"
        env = dict(os.environ)
        env.setdefault("MCP_LOG", "info")
        tool = MCPStdioTool(
            name="mcp-execution-engine",
            command=str(exec_bin),
            args=["--workspace", str(sandbox_root)],
            env=env,
            allowed_tools=allowed_tools,
            description="Sandboxed JS/TS/Python execution & tree-sitter syntax validation (Rust)",
        )
        self._tools["mcp-execution-engine"] = tool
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
            coding_tools: List[Any] = [
                self.get_modular_stdio_tool(
                    "fs",
                    allowed_tools=[
                        "octofs_tree",
                        "octofs_read",
                        "octofs_write",
                        "octofs_edit",
                        "octofs_patch",
                        "octofs_search",
                        "octofs_find",
                        "octofs_git",
                    ],
                ),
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
                        "apply_patch",
                        "git_status",
                    ],
                ),
                self.get_modular_stdio_tool(
                    "memory",
                    allowed_tools=["memory_search", "memory_save", "memory_list", "db_select"],
                ),
            ]
            exec_tool = self.get_execution_engine_stdio_tool(
                allowed_tools=["execute_code", "validate_syntax"]
            )
            if exec_tool is not None:
                coding_tools.append(exec_tool)
            return coding_tools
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
