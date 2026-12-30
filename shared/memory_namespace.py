"""Namespace kanonik MemForge (TASK-333 S2-1).

Satu-satunya sumber kebenaran untuk penamaan namespace memori:
``puu:{domain}:{agent}``, ``ghs:{domain}:{agent}``, atau ``shared_{scope}``.

Aturan:
- ``default``, ``bot:satria:memory`` (legacy), dan ``antigravity`` DILARANG.
- Penulisan baru wajib kanonik; pembacaan masih mengizinkan namespace legacy
  non-terlarang agar histori tetap dapat ditelusuri (lihat ``validate_read``).
"""
from __future__ import annotations

import os
import re

BOT_SATRIA = "puu:satria:memory"
QUARANTINE = "puu:arsip:uncategorized"
LEGACY_ALIASES: dict[str, str] = {"bot:satria:memory": BOT_SATRIA}

FORBIDDEN_NAMESPACES: frozenset[str] = frozenset(
    {"", "default", "bot:satria:memory", "antigravity"}
)

_CANONICAL_RE = re.compile(
    r"^(?:puu|ghs):[a-z0-9][a-z0-9_\-]{0,38}:[a-z0-9][a-z0-9_\-]{0,38}$"
    r"|^shared_[a-z0-9][a-z0-9_\-]{0,38}$"
)
_SLUG_RE = re.compile(r"[^a-z0-9]+")


def normalize(namespace: str | None) -> str:
    """Bersihkan spasi dan terapkan alias legacy yang aman."""
    clean = (namespace or "").strip()
    return LEGACY_ALIASES.get(clean, clean)


def is_shared(namespace: str | None) -> bool:
    """True bila namespace berawalan ``shared_`` (baca bersama, tulis terbatas)."""
    return normalize(namespace).startswith("shared_")


def is_canonical(namespace: str | None) -> bool:
    """True bila namespace mengikuti konvensi resmi."""
    return bool(_CANONICAL_RE.fullmatch(normalize(namespace)))


def _legacy_allowed() -> bool:
    return os.getenv("MEMORY_ALLOW_LEGACY_NAMESPACE", "0").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def validate_read(namespace: str | None) -> str:
    """Validasi pembacaan: tolak yang terlarang, izinkan legacy non-terlarang."""
    clean = normalize(namespace)
    if clean.lower() in FORBIDDEN_NAMESPACES or not clean:
        raise ValueError(
            f"namespace '{namespace}' dilarang; gunakan namespace resmi "
            f"(mis. '{BOT_SATRIA}' atau 'shared_tech')"
        )
    if not is_canonical(clean) and not _legacy_allowed():
        # Legacy lain tetap boleh dibaca demi histori, tetapi ditandai ke pemanggil
        # lewat nilai kembalian yang sama; pembatasan penulisan ada di validate_write.
        return clean
    return clean


def validate_write(namespace: str | None) -> str:
    """Validasi penulisan: wajib kanonik (legacy hanya bila diizinkan eksplisit)."""
    clean = normalize(namespace)
    if clean.lower() in FORBIDDEN_NAMESPACES or not clean:
        raise ValueError(
            f"namespace '{namespace}' dilarang; gunakan '{BOT_SATRIA}' atau 'shared_*'"
        )
    if not is_canonical(clean) and not _legacy_allowed():
        raise ValueError(
            f"namespace '{namespace}' bukan konvensi resmi "
            "(puu:*, ghs:*, shared_*); set MEMORY_ALLOW_LEGACY_NAMESPACE=1 bila darurat"
        )
    return clean


def _require_principal() -> bool:
    return os.getenv("MEMORY_REQUIRE_PRINCIPAL", "0").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def allows(principal: str | None, target: str | None, *, write: bool = False) -> bool:
    """Apakah ``principal`` boleh mengakses ``target``.

    - Principal hanya boleh namespace-nya sendiri.
    - ``shared_*`` boleh dibaca semua; penulisan shared hanya orchestrator.
    - Tanpa principal: baca diizinkan, tulis hanya ke namespace non-shared
      (kecuali ``MEMORY_REQUIRE_PRINCIPAL=1`` yang menolak semua tulis).
    """
    target_ns = normalize(target)
    principal_ns = normalize(principal)
    if not target_ns:
        return False
    if principal_ns and principal_ns == target_ns:
        return True
    if is_shared(target_ns):
        if not write:
            return True
        if principal_ns:
            return principal_ns in {"puu:orchestrator:main", "shared_orchestrator"}
        # Tanpa principal: izinkan selama transisi, kecuali mode ketat aktif.
        return not _require_principal()
    if not principal_ns:
        if write and _require_principal():
            return False
        return True
    return False


def user_namespace(tenant: str | None, user: str | None) -> str:
    """Namespace per-pengguna untuk facade Satria (``puu:satria:{tenant}-{user}``)."""
    raw = f"{tenant or 'retail'}-{user or 'anonymous'}".lower()
    slug = _SLUG_RE.sub("-", raw).strip("-")[:60] or "anonymous"
    return f"puu:satria:{slug}"


def namespace_for(channel: str, agent: str = "memory") -> str:
    """Namespace untuk kanal/agen tertentu (default Satria)."""
    if (channel or "").strip().lower() in {"whatsapp", "wa", "satria"}:
        return BOT_SATRIA
    return f"puu:{channel}:{agent}"
