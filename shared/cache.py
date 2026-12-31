# shared/cache.py
"""Wrapper cache Redis untuk layanan MCP.

Membaca URL koneksi, ``default_ttl_seconds``, dan ``max_connections`` dari
``config/redis.yaml`` atau variabel lingkungan ``REDIS_URL``.
"""
import logging
import os
from typing import Any, Optional

import redis  # python-redis client
from .config_loader import load_config

_logger = logging.getLogger(__name__)

# Muat konfigurasi — fallback aman ke localhost jika redis.yaml tidak ditemukan
try:
    _redis_cfg = load_config("redis.yaml") or {}
except FileNotFoundError:
    _redis_cfg = {}

REDIS_URL: str = os.getenv("REDIS_URL") or _redis_cfg.get("redis_url", "redis://localhost:6379/0")
DEFAULT_TTL_SECONDS: Optional[int] = _redis_cfg.get("default_ttl_seconds", 3600)
MAX_CONNECTIONS: int = int(_redis_cfg.get("max_connections", 10))

_pool = redis.ConnectionPool.from_url(REDIS_URL, max_connections=MAX_CONNECTIONS)
_redis_client = redis.Redis(connection_pool=_pool)


def get(key: str) -> Optional[bytes]:
    """Ambil nilai dari Redis; kembalikan ``None`` jika tidak ada atau gagal."""
    try:
        return _redis_client.get(key)
    except redis.RedisError as exc:
        _logger.warning("Redis cache get gagal untuk key=%s: %s", key, exc)
        return None


def set(key: str, value: Any, ttl: Optional[int] = None) -> bool:
    """Simpan nilai ke Redis dengan TTL default dari konfigurasi bila ``ttl is None``.

    Gunakan ``ttl=0`` untuk menyimpan tanpa kedaluwarsa.
    """
    if ttl is None:
        effective_ttl = DEFAULT_TTL_SECONDS
    elif ttl <= 0:
        effective_ttl = None
    else:
        effective_ttl = ttl

    try:
        return bool(_redis_client.set(name=key, value=value, ex=effective_ttl))
    except redis.RedisError as exc:
        _logger.warning("Redis cache set gagal untuk key=%s: %s", key, exc)
        return False


def delete(key: str) -> bool:
    """Hapus key dari Redis."""
    try:
        return bool(_redis_client.delete(key))
    except redis.RedisError as exc:
        _logger.warning("Redis cache delete gagal untuk key=%s: %s", key, exc)
        return False


def ping() -> bool:
    """Periksa kesehatan koneksi Redis."""
    try:
        return bool(_redis_client.ping())
    except redis.RedisError:
        return False
