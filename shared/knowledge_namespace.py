"""Namespace kanonik korpus knowledge index (Fase 1, 2026-12-03).

Sumber kebenaran mesin: ``config/knowledge-namespaces.json`` (Tier 1).
Doktrin: ``docs/04-operations/12-namespace-korpus-knowledge.md``.
Batas platform/domain/arsip mengikuti
``docs/09-proposals/25-rencana-konsolidasi-repo-dan-single-source-of-truth.md``.

Aturan:
- Namespace kanonik: ``puu:{domain}:{agent}``, ``ghs:{domain}:{agent}``,
  ``shared_{scope}`` (selaras ``servers/memory/namespace.py``).
- Namespace ``test_*`` hanya untuk probe/uji dan wajib dibersihkan setelah selesai.
- Namespace kanonik wajib terdaftar di manifest. Escape hatch darurat:
  ``KNOWLEDGE_ALLOW_UNREGISTERED_PROJECT=1``.
- Bila namespace terdaftar, ``root`` indeksasi wajib berada di dalam root manifest
  (mencegah namespace sah dipakai mengindeks direktori lain).
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Dict, Optional

from shared.paths import REPO_ROOT

REGISTRY_PATH = REPO_ROOT / "config" / "knowledge-namespaces.json"

# Selaras dengan regex kanonik MemForge (servers/memory/namespace.py).
_CANONICAL_RE = re.compile(
    r"^(?:puu|ghs):[a-z0-9][a-z0-9_\-]{0,38}:[a-z0-9][a-z0-9_\-]{0,38}$"
    r"|^shared_[a-z0-9][a-z0-9_\-]{0,38}$"
)
_TEST_RE = re.compile(r"^test_[a-z0-9][a-z0-9_\-]{0,38}$")
_CHARSET_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:\-]{0,63}$")

FORBIDDEN_NAMESPACES: frozenset[str] = frozenset({"", "default", "public", "knowledge"})

_TRUTHY = {"1", "true", "yes", "on"}
_CACHE: Dict[str, Any] = {"mtime": None, "corpora": {}}
_RAW_CACHE: Dict[str, Any] = {"mtime": None, "data": {}}

# Ambang anomali default (TASK-352 Fase D). Nilai efektif dibaca dari
# ``anomaly_thresholds`` pada manifest; konstanta ini hanya fallback aman.
DEFAULT_ANOMALY_THRESHOLDS: Dict[str, Any] = {
    "default_absolute": 5000.0,
    "relative_multiplier": 2.0,
    "min_baseline": 100.0,
    "per_namespace": {},
}



class NamespaceError(ValueError):
    """Kesalahan namespace dengan kode stabil untuk dipetakan ke respons MCP."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def normalize(project: Optional[str]) -> str:
    """Bersihkan spasi pada nama project/namespace."""
    return (project or "").strip()


def _load(force: bool = False) -> Dict[str, Dict[str, Any]]:
    """Muat manifest namespace (di-cache berdasarkan mtime)."""
    try:
        mtime = REGISTRY_PATH.stat().st_mtime
    except OSError:
        _CACHE["mtime"] = None
        _CACHE["corpora"] = {}
        return {}

    if not force and _CACHE["mtime"] == mtime:
        return _CACHE["corpora"]

    try:
        data = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        _CACHE["mtime"] = mtime
        _CACHE["corpora"] = {}
        return {}

    corpora = {
        str(item["namespace"]): item
        for item in data.get("corpora", [])
        if isinstance(item, dict) and item.get("namespace")
    }
    _CACHE["mtime"] = mtime
    _CACHE["corpora"] = corpora
    return corpora


def registry(force: bool = False) -> Dict[str, Dict[str, Any]]:
    """Seluruh korpora terdaftar (namespace -> entri manifest)."""
    return _load(force)


def entry(project: Optional[str]) -> Optional[Dict[str, Any]]:
    """Entri manifest untuk satu namespace (``None`` bila tidak terdaftar)."""
    return _load().get(normalize(project))


def is_test(project: Optional[str]) -> bool:
    """True bila namespace khusus uji/probe (``test_*``)."""
    return bool(_TEST_RE.match(normalize(project)))


def is_canonical(project: Optional[str]) -> bool:
    """True bila namespace mengikuti grammar kanonik (belum tentu terdaftar)."""
    return bool(_CANONICAL_RE.match(normalize(project)))


def is_registered(project: Optional[str]) -> bool:
    """True bila namespace terdaftar di manifest."""
    return entry(project) is not None


def _allow_unregistered() -> bool:
    return os.getenv("KNOWLEDGE_ALLOW_UNREGISTERED_PROJECT", "0").strip().lower() in _TRUTHY


def validate_project(project: Optional[str]) -> str:
    """Validasi namespace untuk operasi tulis (index/reindex).

    Raise :class:`NamespaceError` dengan kode ``INVALID_PROJECT`` atau
    ``UNREGISTERED_PROJECT``.
    """
    clean = normalize(project)
    if clean.lower() in FORBIDDEN_NAMESPACES or not _CHARSET_RE.match(clean):
        raise NamespaceError(
            "INVALID_PROJECT",
            "Nama project tidak valid (gunakan [A-Za-z0-9._:-], maks 64 karakter)",
        )
    if is_test(clean) or is_registered(clean):
        return clean
    if not is_canonical(clean):
        raise NamespaceError(
            "INVALID_PROJECT",
            f"Namespace '{clean}' bukan konvensi resmi (puu:*, ghs:*, shared_*, test_*)",
        )
    if _allow_unregistered():
        return clean
    raise NamespaceError(
        "UNREGISTERED_PROJECT",
        f"Namespace '{clean}' belum terdaftar di config/knowledge-namespaces.json",
    )


def registered_root(project: Optional[str]) -> Optional[Path]:
    """Root absolut dari manifest, atau ``None`` bila namespace tak terdaftar."""
    item = entry(project)
    if not item or not item.get("root"):
        return None
    return (REPO_ROOT / str(item["root"])).resolve()


def validate_root(project: Optional[str], resolved: Path) -> Optional[str]:
    """Pastikan ``resolved`` berada di dalam root manifest.

    Kembalikan kode ``ROOT_OUTSIDE_NAMESPACE`` bila melanggar, selain itu ``None``.
    Namespace ``test_*``/tak terdaftar tidak dibatasi di sini (sandbox tetap
    ditegakkan oleh ``security_primitives.resolve_safe_path``).
    """
    base = registered_root(project)
    if base is None:
        return None
    try:
        inside = resolved == base or resolved.is_relative_to(base)
    except (OSError, ValueError):
        inside = False
    return None if inside else "ROOT_OUTSIDE_NAMESPACE"


# --- Ambang anomali chunk delta (TASK-352 Fase D) ---------------------------


def _manifest(force: bool = False) -> Dict[str, Any]:
    """Manifest mentah (di-cache per mtime) untuk kunci selain ``corpora``."""
    try:
        mtime = REGISTRY_PATH.stat().st_mtime
    except OSError:
        _RAW_CACHE["mtime"] = None
        _RAW_CACHE["data"] = {}
        return {}

    if not force and _RAW_CACHE["mtime"] == mtime:
        return _RAW_CACHE["data"]

    try:
        data = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    _RAW_CACHE["mtime"] = mtime
    _RAW_CACHE["data"] = data
    return data


def _positive_number(value: Any, default: Any) -> Any:
    """Konversi angka positif; nilai tidak valid memakai ``default``."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if number <= 0 or number != number:  # NaN
        return default
    return number


def anomaly_thresholds(force: bool = False) -> Dict[str, Any]:
    """Ambang anomali efektif dari manifest (divalidasi, fallback aman).

    Manifest rusak/kunci hilang **tidak** menggagalkan indeksasi: nilai turun
    ke :data:`DEFAULT_ANOMALY_THRESHOLDS`. Entri ``per_namespace`` yang tidak
    valid diabaikan (bukan dipakai sebagai ambang 0).
    """
    raw = _manifest(force=force).get("anomaly_thresholds") or {}
    if not isinstance(raw, dict):
        raw = {}

    thresholds: Dict[str, Any] = {
        "default_absolute": _positive_number(
            raw.get("default_absolute"), DEFAULT_ANOMALY_THRESHOLDS["default_absolute"]
        ),
        "relative_multiplier": _positive_number(
            raw.get("relative_multiplier"),
            DEFAULT_ANOMALY_THRESHOLDS["relative_multiplier"],
        ),
        "min_baseline": _positive_number(
            raw.get("min_baseline"), DEFAULT_ANOMALY_THRESHOLDS["min_baseline"]
        ),
        "per_namespace": {},
    }

    mapping = raw.get("per_namespace")
    if isinstance(mapping, dict):
        for name, value in mapping.items():
            if not isinstance(name, str):
                continue
            number = _positive_number(value, None)
            if number is not None:
                thresholds["per_namespace"][normalize(name)] = number
    return thresholds


def absolute_threshold(
    project: Optional[str],
    thresholds: Optional[Dict[str, Any]] = None,
) -> float:
    """Ambang absolut efektif untuk satu namespace."""
    config = thresholds or anomaly_thresholds()
    per_namespace = config.get("per_namespace") or {}
    return float(
        per_namespace.get(normalize(project), config["default_absolute"])
    )


def is_anomaly(
    project: Optional[str],
    chunk_delta: int,
    previous_chunk_count: int,
    thresholds: Optional[Dict[str, Any]] = None,
) -> tuple[bool, Optional[str]]:
    """Deteksi anomali kenaikan chunk -> ``(anomaly, alasan)``.

    Aturan (TASK-352 Fase D):
    1. ``chunk_delta`` harus positif (penurunan bukan anomali);
    2. melampaui ambang absolut namespace, **atau**
    3. melampaui ``relative_multiplier`` x baseline saat baseline memadai.
    """
    if chunk_delta <= 0:
        return False, None

    config = thresholds or anomaly_thresholds()
    absolute = absolute_threshold(project, config)
    if chunk_delta > absolute:
        return True, f"delta {chunk_delta} > ambang absolut {absolute:g}"

    baseline = int(previous_chunk_count or 0)
    multiplier = float(config["relative_multiplier"])
    if baseline >= float(config["min_baseline"]) and chunk_delta > multiplier * baseline:
        return True, f"delta {chunk_delta} > {multiplier:g}x baseline {baseline}"
    return False, None

