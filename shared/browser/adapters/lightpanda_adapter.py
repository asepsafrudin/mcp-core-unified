"""
Lightpanda Pure-Headless Browser Adapter (Zig + V8 Engine)
==========================================================
Adapter untuk eksekusi JavaScript cepat dan ekstraksi DOM/Markdown berkecepatan tinggi
menggunakan engine Lightpanda (`bin/lightpanda`) via CLI Direct & CDP WebSocket (`:9222`).

Fitur Utama:
1. Reader-Mode Markdown Fetch (`--dump markdown --strip-mode clutter --dump-max-bytes`)
   yang setara dengan `@mozilla/readability` namun ~10x lebih hemat RAM dan tanpa cold-start Chromium.
2. Multi-URL Batch Fetch dalam 1 proses (`lightpanda fetch <url1> <url2> ... --json`).
3. Playwright CDP Connection via `ws://127.0.0.1:9222/` dengan auto-start daemon.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

from shared.paths import REPO_ROOT

logger = logging.getLogger("lightpanda_adapter")

DEFAULT_BIN = REPO_ROOT / "bin" / "lightpanda"
DEFAULT_CDP_URL = os.getenv("LIGHTPANDA_CDP_URL", "ws://127.0.0.1:9222/")
RUNNER_SCRIPT = REPO_ROOT / "scripts" / "run_lightpanda_daemon.sh"


class LightpandaAdapter:
    """Adapter untuk berkomunikasi dengan Lightpanda Headless Browser (V8 Zig)."""

    def __init__(self, bin_path: Optional[Path] = None, cdp_url: str = DEFAULT_CDP_URL):
        self.bin_path = Path(bin_path) if bin_path else DEFAULT_BIN
        self.cdp_url = cdp_url
        self.playwright = None
        self.browser = None
        self.context = None
        self.page = None

    def is_available(self) -> bool:
        """Mengecek apakah biner Lightpanda tersedia dan executable."""
        return self.bin_path.exists() and os.access(str(self.bin_path), os.X_OK)

    def ensure_daemon_running(self) -> bool:
        """Memastikan daemon CDP aktif di port 9222."""
        if not RUNNER_SCRIPT.exists():
            return False
        try:
            res = subprocess.run(
                [str(RUNNER_SCRIPT), "status"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=5,
            )
            if res.returncode == 0:
                return True
            logger.info("Memulai Lightpanda CDP Daemon di port 9222...")
            start_res = subprocess.run(
                [str(RUNNER_SCRIPT), "start"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=10,
            )
            return start_res.returncode == 0
        except Exception as e:
            logger.debug(f"Gagal memeriksa/menjalankan daemon Lightpanda: {e}")
            return False

    async def fetch_markdown_async(
        self,
        url: str,
        timeout: int = 15,
        strip_clutter: bool = True,
        max_bytes: int = 12000,
    ) -> Dict[str, Any]:
        """
        Mengekstrak konten halaman web langsung menjadi Markdown bersih menggunakan V8 runtime Lightpanda.
        Menggunakan `--strip-mode clutter` (reader-mode heuristic) dan `--json` untuk memeriksa status halaman.
        """
        if not self.is_available():
            return {"success": False, "error": f"Biner Lightpanda tidak ditemukan di {self.bin_path}", "url": url}

        cmd = [
            str(self.bin_path),
            "fetch",
            "--dump", "markdown",
            "--dump-max-bytes", str(max_bytes),
            "--log-filter", "-all",
            "--log-level", "fatal",
            "--json",
        ]
        if strip_clutter:
            cmd.extend(["--strip-mode", "clutter", "--strip-mode", "js", "--strip-mode", "css"])
        cmd.append(url)

        proc = None
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
            raw_out = stdout.decode("utf-8", errors="ignore").strip()

            if raw_out:
                try:
                    data = json.loads(raw_out)
                    content = (data.get("content") or "").strip()
                    err_msg = data.get("error")
                    http_status = data.get("http_status", 200)
                    bot_challenge = data.get("bot_challenge")
                    if content and not err_msg and (http_status is None or http_status < 400):
                        return {
                            "success": True,
                            "url": data.get("url") or url,
                            "http_status": http_status,
                            "markdown": content,
                            "chars_count": len(content),
                            "bot_challenge": bot_challenge,
                            "engine": "lightpanda-v8-clutter" if strip_clutter else "lightpanda-v8",
                        }
                    return {
                        "success": False,
                        "url": url,
                        "http_status": http_status,
                        "bot_challenge": bot_challenge,
                        "error": err_msg or f"HTTP {http_status} atau konten kosong",
                    }
                except json.JSONDecodeError:
                    if proc.returncode == 0:
                        return {
                            "success": True,
                            "url": url,
                            "markdown": raw_out,
                            "chars_count": len(raw_out),
                            "engine": "lightpanda-v8",
                        }

            return {
                "success": False,
                "error": stderr.decode("utf-8", errors="ignore").strip() or "Output kosong",
                "url": url,
            }
        except asyncio.TimeoutError:
            if proc and proc.returncode is None:
                try:
                    proc.kill()
                    await proc.wait()
                except Exception:
                    pass
            return {"success": False, "error": f"Timeout {timeout}s saat fetching {url}", "url": url}
        except Exception as e:
            return {"success": False, "error": str(e), "url": url}

    async def fetch_batch_markdown_async(
        self,
        urls: List[str],
        timeout: int = 20,
        strip_clutter: bool = True,
        max_bytes: int = 10000,
    ) -> List[Dict[str, Any]]:
        """
        Mengekstrak beberapa URL sekaligus dalam satu proses Lightpanda (`lightpanda fetch url1 url2 ... --json`).
        Jauh lebih efisien dibanding memanggil subprocess terpisah untuk tiap URL.
        """
        valid_urls = [u for u in urls if u and u.startswith("http")]
        if not valid_urls:
            return []
        if len(valid_urls) == 1:
            return [await self.fetch_markdown_async(valid_urls[0], timeout=timeout, strip_clutter=strip_clutter, max_bytes=max_bytes)]

        if not self.is_available():
            return [{"success": False, "url": u, "error": "Lightpanda binary tidak tersedia"} for u in valid_urls]

        cmd = [
            str(self.bin_path),
            "fetch",
            "--dump", "markdown",
            "--dump-max-bytes", str(max_bytes),
            "--log-filter", "-all",
            "--log-level", "fatal",
            "--json",
        ]
        if strip_clutter:
            cmd.extend(["--strip-mode", "clutter", "--strip-mode", "js", "--strip-mode", "css"])
        cmd.extend(valid_urls)

        proc = None
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
            raw_out = stdout.decode("utf-8", errors="ignore").strip()
            if raw_out:
                payload = json.loads(raw_out)
                raw_results = payload.get("results", []) if isinstance(payload, dict) else []
                parsed_list: List[Dict[str, Any]] = []
                for idx, item in enumerate(raw_results):
                    orig_url = valid_urls[idx] if idx < len(valid_urls) else item.get("url", "")
                    content = (item.get("content") or "").strip()
                    err_msg = item.get("error")
                    http_status = item.get("http_status", 200)
                    ok = bool(content and not err_msg and (http_status is None or http_status < 400))
                    parsed_list.append({
                        "success": ok,
                        "url": item.get("url") or orig_url,
                        "original_url": orig_url,
                        "http_status": http_status,
                        "markdown": content if ok else "",
                        "chars_count": len(content) if ok else 0,
                        "bot_challenge": item.get("bot_challenge"),
                        "error": err_msg if not ok else None,
                        "engine": "lightpanda-v8-batch",
                    })
                if parsed_list:
                    return parsed_list
        except asyncio.TimeoutError:
            if proc and proc.returncode is None:
                try:
                    proc.kill()
                    await proc.wait()
                except Exception:
                    pass
        except Exception as e:
            logger.debug(f"Lightpanda batch fetch fallback ke paralel: {e}")

        # Fallback jika batch gagal: jalankan individual secara paralel
        return list(
            await asyncio.gather(
                *[self.fetch_markdown_async(u, timeout=max(8, timeout // 2), strip_clutter=strip_clutter, max_bytes=max_bytes) for u in valid_urls]
            )
        )

    def fetch_markdown(self, url: str, timeout: int = 15) -> Dict[str, Any]:
        """Versi sinkron untuk fetch_markdown_async."""
        try:
            asyncio.get_running_loop()
            import concurrent.futures
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
                return ex.submit(asyncio.run, self.fetch_markdown_async(url, timeout=timeout)).result()
        except RuntimeError:
            return asyncio.run(self.fetch_markdown_async(url, timeout=timeout))


# Singleton instance
lightpanda_adapter = LightpandaAdapter()
