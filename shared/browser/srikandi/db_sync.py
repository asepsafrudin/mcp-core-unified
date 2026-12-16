"""
Srikandi Database Sync Adapter
Menyimpan dan menyinkronkan data surat hasil scraping SRIKANDI ke PostgreSQL / SQLite
dengan penandaan profil akun (scraped_by_profile) dan pencegahan duplikasi data (Upsert).
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, Any, List, Optional

from ...paths import REPO_ROOT

logger = logging.getLogger("srikandi_db_sync")

SQLITE_FALLBACK_DB = REPO_ROOT / "storage" / "admin_data" / "srikandi_korespondensi.db"


class SrikandiDbSync:
    """Sinkronisasi data hasil scraping Srikandi ke basis data."""

    def __init__(self, sqlite_db: Optional[Path] = None):
        self._ensure_env()
        self.sqlite_db = Path(sqlite_db) if sqlite_db else SQLITE_FALLBACK_DB
        self.sqlite_db.parent.mkdir(parents=True, exist_ok=True)
        self._init_sqlite_schema()

    def _connect_sqlite(self, read_only: bool = False) -> sqlite3.Connection:
        """Membuka koneksi SQLite dengan WAL mode dan busy_timeout."""
        if read_only:
            conn = sqlite3.connect(f"file:{self.sqlite_db}?mode=ro", uri=True, timeout=10.0)
            conn.execute("PRAGMA busy_timeout=5000;")
            return conn
        conn = sqlite3.connect(str(self.sqlite_db), timeout=10.0)
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _run_sqlite_with_retry(self, fn, max_retries: int = 4, base_delay: float = 0.25):
        """Menjalankan operasi SQLite dengan retry-with-backoff saat database locked."""
        last_err: Optional[Exception] = None
        for attempt in range(max_retries + 1):
            try:
                return fn()
            except sqlite3.OperationalError as e:
                last_err = e
                msg = str(e).lower()
                if ("locked" in msg or "busy" in msg) and attempt < max_retries:
                    delay = base_delay * (2 ** attempt)
                    logger.warning(f"SQLite locked/busy (percobaan {attempt + 1}/{max_retries + 1}), retry dalam {delay:.2f}s...")
                    time.sleep(delay)
                    continue
                raise
        if last_err:
            raise last_err

    def _ensure_env(self):
        try:
            from scripts.load_env import load_env

            load_env()
        except Exception:
            pass

    def _get_pg_connection(self):
        """Mendapatkan koneksi PostgreSQL jika konfigurasi tersedia."""
        try:
            import psycopg2
            from psycopg2.extras import RealDictCursor

            pg_host = os.getenv("POSTGRES_HOST", "localhost")
            pg_port = os.getenv("POSTGRES_PORT", "5433")
            pg_db = os.getenv("POSTGRES_DB", "mcp_knowledge")
            pg_user = os.getenv("POSTGRES_USER", "postgres")
            pg_pass = os.getenv("POSTGRES_PASSWORD", "postgres")

            conn = psycopg2.connect(
                host=pg_host,
                port=pg_port,
                dbname=pg_db,
                user=pg_user,
                password=pg_pass,
                cursor_factory=RealDictCursor,
                connect_timeout=5,
            )
            return conn
        except Exception as e:
            logger.debug(f"PostgreSQL tidak tersedia ({e}), menggunakan SQLite fallback.")
            return None

    def _init_sqlite_schema(self):
        """Membuat tabel lokal SQLite jika belum ada dan mengaktifkan WAL + indeks owner."""
        def _op():
            conn = self._connect_sqlite()
            try:
                cur = conn.cursor()
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS srikandi_surat (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        profile_id TEXT NOT NULL,
                        owner_profile_id TEXT,
                        module_source TEXT NOT NULL,
                        nomor_naskah TEXT,
                        tanggal_naskah TEXT,
                        tanggal_diterima TEXT,
                        pengirim TEXT,
                        penerima TEXT,
                        perihal TEXT,
                        sifat_naskah TEXT,
                        status_disposisi TEXT,
                        lampiran_urls TEXT,
                        detail_url TEXT,
                        detail_metadata TEXT,
                        local_file_path TEXT,
                        raw_text TEXT,
                        scraped_at TEXT,
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        UNIQUE(profile_id, module_source, nomor_naskah, perihal)
                    )
                """)
                for col in ["detail_url TEXT", "detail_metadata TEXT", "owner_profile_id TEXT"]:
                    try:
                        cur.execute(f"ALTER TABLE srikandi_surat ADD COLUMN {col}")
                    except Exception:
                        pass
                cur.execute(
                    "UPDATE srikandi_surat SET owner_profile_id = profile_id "
                    "WHERE owner_profile_id IS NULL OR owner_profile_id = ''"
                )
                cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_srikandi_owner_nomor "
                    "ON srikandi_surat (owner_profile_id, nomor_naskah)"
                )
                conn.commit()
            finally:
                conn.close()

        try:
            self._run_sqlite_with_retry(_op)
        except Exception as e:
            logger.error(f"Gagal inisialisasi skema SQLite Srikandi: {e}")

    def _ensure_pg_schema(self, conn):
        """Memastikan tabel di PostgreSQL siap digunakan."""
        try:
            cur = conn.cursor()
            cur.execute("CREATE SCHEMA IF NOT EXISTS arsip;")
            cur.execute("""
                CREATE TABLE IF NOT EXISTS arsip.srikandi_surat (
                    id SERIAL PRIMARY KEY,
                    profile_id VARCHAR(100) NOT NULL,
                    module_source VARCHAR(100) NOT NULL,
                    nomor_naskah TEXT,
                    tanggal_naskah TEXT,
                    tanggal_diterima TEXT,
                    pengirim TEXT,
                    penerima TEXT,
                    perihal TEXT,
                    sifat_naskah VARCHAR(100),
                    status_disposisi TEXT,
                    lampiran_urls JSONB,
                    detail_url TEXT,
                    detail_metadata JSONB,
                    local_file_path TEXT,
                    raw_text TEXT,
                    scraped_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
                    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
                    CONSTRAINT uq_srikandi_surat UNIQUE (profile_id, module_source, nomor_naskah, perihal)
                );
            """)
            cur.execute("ALTER TABLE arsip.srikandi_surat ADD COLUMN IF NOT EXISTS detail_url TEXT;")
            cur.execute("ALTER TABLE arsip.srikandi_surat ADD COLUMN IF NOT EXISTS detail_metadata JSONB;")
            cur.execute("ALTER TABLE arsip.srikandi_surat ADD COLUMN IF NOT EXISTS owner_profile_id VARCHAR(100);")
            cur.execute(
                "CREATE INDEX IF NOT EXISTS idx_pg_srikandi_owner_nomor "
                "ON arsip.srikandi_surat (owner_profile_id, nomor_naskah);"
            )
            conn.commit()
            cur.close()
        except Exception as e:
            logger.error(f"Gagal inisialisasi skema PostgreSQL arsip.srikandi_surat: {e}")
            conn.rollback()

    def get_existing_nomor_naskah_set(self, profile_id: str = "default", module: Optional[str] = None) -> set[str]:
        """Mengambil set nomor_naskah yang sudah tersimpan di SQLite untuk deduplikasi cepat per profil."""
        existing: set[str] = set()
        if not self.sqlite_db.exists():
            return existing
        try:
            conn = self._connect_sqlite(read_only=True)
            try:
                cur = conn.cursor()
                if module:
                    cur.execute(
                        "SELECT nomor_naskah FROM srikandi_surat "
                        "WHERE nomor_naskah IS NOT NULL AND nomor_naskah != '' "
                        "AND (owner_profile_id = ? OR (owner_profile_id IS NULL AND profile_id = ?)) "
                        "AND (module_source = ? OR module_source IS NULL)",
                        (profile_id, profile_id, module),
                    )
                else:
                    cur.execute(
                        "SELECT nomor_naskah FROM srikandi_surat "
                        "WHERE nomor_naskah IS NOT NULL AND nomor_naskah != '' "
                        "AND (owner_profile_id = ? OR (owner_profile_id IS NULL AND profile_id = ?))",
                        (profile_id, profile_id),
                    )
                for row in cur.fetchall():
                    if row[0]:
                        existing.add(row[0].strip())
            finally:
                conn.close()
        except Exception as e:
            logger.warning(f"Gagal mengambil existing nomor_naskah dari SQLite: {e}")
        return existing

    def sync_records(
        self,
        records: List[Dict[str, Any]],
        profile_id: str = "default",
        module: str = "surat_masuk"
    ) -> Dict[str, Any]:
        """
        Menyimpan daftar record surat hasil scraping ke database.
        Mencoba PostgreSQL terlebih dahulu, dan selalu mencatat ke SQLite lokal.
        """
        if not records:
            return {"success": True, "saved_count": 0, "message": "Tidak ada data untuk disimpan."}

        saved_pg = 0
        saved_sqlite = 0

        # 1. Simpan ke SQLite lokal dengan retry-with-backoff
        def _write_sqlite() -> int:
            count = 0
            conn_sql = self._connect_sqlite()
            try:
                cur_sql = conn_sql.cursor()
                for r in records:
                    prof = r.get("scraped_by_profile", profile_id)
                    owner_prof = r.get("owner_profile_id") or prof
                    detail_meta = json.dumps(r.get("detail_data")) if r.get("detail_data") else None
                    cur_sql.execute("""
                        INSERT INTO srikandi_surat (
                            profile_id, owner_profile_id, module_source, nomor_naskah, tanggal_naskah,
                            tanggal_diterima, pengirim, penerima, perihal, sifat_naskah,
                            status_disposisi, lampiran_urls, detail_url, detail_metadata,
                            local_file_path, raw_text, scraped_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(profile_id, module_source, nomor_naskah, perihal)
                        DO UPDATE SET
                            owner_profile_id=coalesce(excluded.owner_profile_id, srikandi_surat.owner_profile_id),
                            status_disposisi=excluded.status_disposisi,
                            lampiran_urls=excluded.lampiran_urls,
                            detail_url=coalesce(excluded.detail_url, srikandi_surat.detail_url),
                            detail_metadata=coalesce(excluded.detail_metadata, srikandi_surat.detail_metadata),
                            local_file_path=coalesce(excluded.local_file_path, srikandi_surat.local_file_path),
                            scraped_at=excluded.scraped_at
                    """, (
                        prof,
                        owner_prof,
                        r.get("module_source", module),
                        r.get("nomor_naskah", ""),
                        r.get("tanggal_naskah", ""),
                        r.get("tanggal_diterima", ""),
                        r.get("pengirim", ""),
                        r.get("penerima", ""),
                        r.get("perihal", ""),
                        r.get("sifat_naskah", "Biasa"),
                        r.get("status_disposisi", ""),
                        json.dumps(r.get("lampiran_urls", [])),
                        r.get("detail_url", ""),
                        detail_meta,
                        r.get("local_file_path", ""),
                        r.get("raw_text", ""),
                        r.get("extracted_at", datetime.now().isoformat()),
                    ))
                    count += 1

                    # Sinkronkan juga ke tabel srikandi_lampiran jika ada file lokal yang diunduh
                    local_path_val = r.get("local_file_path")
                    if local_path_val and Path(local_path_val).exists():
                        try:
                            fp = Path(local_path_val)
                            fsize = fp.stat().st_size
                            cur_sql.execute("""
                                INSERT OR IGNORE INTO srikandi_lampiran (
                                    nomor_naskah, filename, file_type, file_size, local_path, downloaded_at
                                ) VALUES (?, ?, ?, ?, ?, ?)
                            """, (
                                r.get("nomor_naskah", ""),
                                fp.name,
                                fp.suffix.lstrip("."),
                                fsize,
                                str(fp),
                                datetime.now().isoformat()
                            ))
                        except Exception:
                            pass
                conn_sql.commit()
            finally:
                conn_sql.close()
            return count

        try:
            saved_sqlite = self._run_sqlite_with_retry(_write_sqlite)
        except Exception as e:
            logger.error(f"Gagal sync ke SQLite: {e}")

        # 2. Simpan ke PostgreSQL jika koneksi ada
        pg_conn = self._get_pg_connection()
        if pg_conn:
            try:
                self._ensure_pg_schema(pg_conn)
                cur_pg = pg_conn.cursor()
                for r in records:
                    prof = r.get("scraped_by_profile", profile_id)
                    owner_prof = r.get("owner_profile_id") or prof
                    detail_meta = json.dumps(r.get("detail_data")) if r.get("detail_data") else None
                    cur_pg.execute("""
                        INSERT INTO arsip.srikandi_surat (
                            profile_id, owner_profile_id, module_source, nomor_naskah, tanggal_naskah,
                            tanggal_diterima, pengirim, penerima, perihal, sifat_naskah,
                            status_disposisi, lampiran_urls, detail_url, detail_metadata,
                            local_file_path, raw_text, scraped_at
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT ON CONSTRAINT uq_srikandi_surat
                        DO UPDATE SET
                            owner_profile_id=COALESCE(EXCLUDED.owner_profile_id, arsip.srikandi_surat.owner_profile_id),
                            status_disposisi=EXCLUDED.status_disposisi,
                            lampiran_urls=EXCLUDED.lampiran_urls,
                            detail_url=COALESCE(EXCLUDED.detail_url, arsip.srikandi_surat.detail_url),
                            detail_metadata=COALESCE(EXCLUDED.detail_metadata, arsip.srikandi_surat.detail_metadata),
                            local_file_path=COALESCE(EXCLUDED.local_file_path, arsip.srikandi_surat.local_file_path),
                            scraped_at=EXCLUDED.scraped_at
                    """, (
                        prof,
                        owner_prof,
                        r.get("module_source", module),
                        r.get("nomor_naskah", ""),
                        r.get("tanggal_naskah", ""),
                        r.get("tanggal_diterima", ""),
                        r.get("pengirim", ""),
                        r.get("penerima", ""),
                        r.get("perihal", ""),
                        r.get("sifat_naskah", "Biasa"),
                        r.get("status_disposisi", ""),
                        json.dumps(r.get("lampiran_urls", [])),
                        r.get("detail_url", ""),
                        detail_meta,
                        r.get("local_file_path", ""),
                        r.get("raw_text", ""),
                        r.get("extracted_at", datetime.now().isoformat()),
                    ))
                    saved_pg += 1
                pg_conn.commit()
                cur_pg.close()
                pg_conn.close()
            except Exception as e:
                logger.error(f"Gagal sync ke PostgreSQL: {e}")
                if pg_conn:
                    pg_conn.close()

        return {
            "success": True,
            "profile_id": profile_id,
            "module": module,
            "sqlite_saved": saved_sqlite,
            "postgres_saved": saved_pg,
            "total_records": len(records),
        }


srikandi_db_sync = SrikandiDbSync()
