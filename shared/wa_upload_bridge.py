"""Jembatan unggahan lampiran WhatsApp -> ruang kerja pengguna LibreChat (`satria-mcp`).

Menyalin lampiran tervalidasi yang dikirim pengguna melalui WhatsApp ke direktori
terisolasi `storage/satria_uploads/by_user/<canonical_user_id>/` agar langsung
terbaca oleh `ekstrak_dokumen(file_path="latest")` di LibreChat untuk pengguna
yang sama tanpa kebocoran lintas pengguna.
"""

from __future__ import annotations

import logging
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger("shared.wa_upload_bridge")

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SUPPORTED_UPLOAD_EXTS = frozenset(
    {".pdf", ".docx", ".xlsx", ".txt", ".md", ".csv", ".png", ".jpg", ".jpeg", ".webp"}
)
_SAFE_ID_RE = re.compile(r"[^A-Za-z0-9._-]+")


def sanitize_canonical_id(raw_id: str) -> str:
    """Normalisasi canonical_user_id menjadi nama direktori yang aman (anti-traversal)."""
    cleaned = _SAFE_ID_RE.sub("_", (raw_id or "").strip()).strip("._-")
    return cleaned or "unknown"


def _default_profile_resolver(whatsapp_id: str) -> str | None:
    from servers.identity_rbac import resolve_canonical_profile

    profile = resolve_canonical_profile(whatsapp_id=whatsapp_id)
    return profile.canonical_user_id


def mirror_wa_media_to_user_uploads(
    media_path: str | Path,
    *,
    whatsapp_id: str | None = None,
    canonical_user_id: str | None = None,
    repo_root: Path | None = None,
    profile_resolver: Callable[[str], Any] | None = None,
    max_bytes: int = 15 * 1024 * 1024,
) -> Path | None:
    """Salin berkas lampiran WhatsApp ke `storage/satria_uploads/by_user/<canonical_user_id>/`."""
    if not media_path:
        return None

    src = Path(media_path).expanduser()
    if not src.is_file():
        return None

    ext = src.suffix.lower()
    if ext not in _SUPPORTED_UPLOAD_EXTS:
        return None

    try:
        if src.stat().st_size > max_bytes:
            logger.warning("Lampiran WA melebihi batas %d bytes, dilewati: %s", max_bytes, src.name)
            return None
    except OSError:
        return None

    cid = (canonical_user_id or "").strip()
    if not cid and whatsapp_id and whatsapp_id.strip():
        resolver = profile_resolver or _default_profile_resolver
        try:
            resolved = resolver(whatsapp_id.strip())
            if isinstance(resolved, str):
                cid = resolved.strip()
            elif resolved is not None and getattr(resolved, "canonical_user_id", None):
                cid = str(resolved.canonical_user_id).strip()
        except Exception as exc:
            logger.warning("Gagal resolve canonical_user_id untuk WA %s: %s", whatsapp_id, exc)
            return None

    if not cid:
        return None

    root = (repo_root or _REPO_ROOT).resolve()
    by_user_root = (root / "storage" / "satria_uploads" / "by_user").resolve()
    user_dir = (by_user_root / sanitize_canonical_id(cid)).resolve()
    if not user_dir.is_relative_to(by_user_root):
        return None

    user_dir.mkdir(parents=True, exist_ok=True)
    safe_stem = _SAFE_ID_RE.sub("_", src.stem).strip("._-") or "lampiran"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    dest = (user_dir / f"{stamp}_{safe_stem}{ext}").resolve()
    if not dest.is_relative_to(user_dir):
        return None

    shutil.copy2(src, dest)
    return dest
