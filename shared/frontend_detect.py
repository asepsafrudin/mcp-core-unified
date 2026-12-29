"""
Wrapper deterministik untuk binary `impeccable detect` (anti-AI-slop UI gate).

Dipindahkan dari `tools.frontend` (monolitik lama) ke `core/shared/` agar dapat
digunakan bersama oleh runner dual-audit dan tool MCP tanpa dependensi usang.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any, Dict, List

from core.shared.process_guard import ProcessGuard

WORKSPACE_ROOT = Path(__file__).resolve().parents[2]
IMPECCABLE_BIN = WORKSPACE_ROOT / "vendor" / "impeccable" / "bin" / "impeccable"


def _parse_findings(raw_stdout: str) -> List[Dict[str, Any]]:
    """Parse output JSON dari `impeccable detect --json`."""
    text = raw_stdout.strip()
    if not text:
        return []
    parsed = json.loads(text)
    if isinstance(parsed, list):
        return parsed
    if isinstance(parsed, dict):
        return parsed.get("findings", []) or []
    return []


def _summarize(findings: List[Dict[str, Any]], parsed_json: bool) -> Dict[str, Any]:
    by_rule: Dict[str, int] = {}
    by_severity: Dict[str, int] = {}
    by_category: Dict[str, int] = {}
    for item in findings:
        rule = str(item.get("rule") or item.get("id") or "unknown")
        sev = str(item.get("severity") or "warning")
        cat = str(item.get("category") or "general")
        by_rule[rule] = by_rule.get(rule, 0) + 1
        by_severity[sev] = by_severity.get(sev, 0) + 1
        by_category[cat] = by_category.get(cat, 0) + 1
    return {
        "total": len(findings),
        "by_rule": by_rule,
        "by_severity": by_severity,
        "by_category": by_category,
        "parsed_json": parsed_json,
    }


def frontend_detect_sync(target: str, timeout: int = 120) -> Dict[str, Any]:
    """Jalankan `impeccable detect --json` secara sinkron dengan DO_NOT_TRACK=1."""
    if not IMPECCABLE_BIN.exists():
        raise FileNotFoundError(f"Binary impeccable tidak ditemukan: {IMPECCABLE_BIN}")

    env = {**os.environ, "DO_NOT_TRACK": "1"}
    proc = ProcessGuard.run_sync(
        [str(IMPECCABLE_BIN), "detect", "--json", target],
        timeout=float(timeout),
        env=env,
        shell=False,
    )
    if proc.timed_out:
        raise TimeoutError(f"impeccable detect timeout setelah {timeout}s")

    parsed_json = False
    findings: List[Dict[str, Any]] = []
    try:
        findings = _parse_findings(proc.stdout)
        parsed_json = True
    except json.JSONDecodeError:
        findings = []

    return {
        "success": proc.returncode in (0, 2),
        "exit_code": proc.returncode,
        "target": target,
        "findings": findings,
        "summary": _summarize(findings, parsed_json),
        "stderr": proc.stderr[:2000],
        "raw_stdout_truncated": proc.stdout[:2000],
    }


async def frontend_detect(target: str, timeout: int = 120) -> Dict[str, Any]:
    """Antarmuka async untuk `impeccable detect --json`."""
    return await asyncio.to_thread(frontend_detect_sync, target, timeout)
