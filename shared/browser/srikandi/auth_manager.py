"""
Srikandi Authentication & Multi-Account Profile Manager
Mengelola kredensial multi-akun, state sesi (storageState cookies/localStorage),
serta alur login otomatis (headless) dan interactive seeding (headed) untuk SRIKANDI.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from dataclasses import dataclass, asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, Any, List, Optional

from playwright.async_api import async_playwright, Browser, BrowserContext

from ...paths import REPO_ROOT

try:
    import base64
    import io
    import re
    from PIL import Image
    import pytesseract
except ImportError:
    pytesseract = None

logger = logging.getLogger("srikandi_auth_manager")

# Base URLs
SRIKANDI_BASE_URL = os.getenv("SRIKANDI_BASE_URL", "https://srikandi.arsip.go.id")
SRIKANDI_LOGIN_URL = f"{SRIKANDI_BASE_URL}/auth/login"
SRIKANDI_DASHBOARD_URL = f"{SRIKANDI_BASE_URL}/dashboard"

# Paths
SESSIONS_DIR = REPO_ROOT / "storage" / "admin_data" / "srikandi_sessions"
ACCOUNTS_CONFIG_FILE = REPO_ROOT / "storage" / "admin_data" / "srikandi_accounts.json"
_FERNET_PREFIX = "enc:fernet:"


@dataclass
class SrikandiAccountProfile:
    profile_id: str
    label: str
    username: str
    password: str
    unit_kerja: str = ""
    is_active: bool = True
    session_file: str = ""
    last_verified: Optional[str] = None
    is_session_valid: bool = False
    ttl_hours: Optional[int] = None
    expires_at: Optional[str] = None

    def to_dict(self, mask_secret: bool = True) -> Dict[str, Any]:
        d = asdict(self)
        if mask_secret and d.get("password"):
            d["password"] = "******"
        return d

    def is_expired(self, now: Optional[datetime] = None) -> bool:
        """Memeriksa apakah profil ephemeral telah melewati batas waktu expires_at."""
        if not self.expires_at:
            return False
        try:
            exp = datetime.fromisoformat(self.expires_at)
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=timezone.utc)
            ref = now or datetime.now(timezone.utc)
            return ref >= exp
        except Exception:
            return False


class SrikandiAuthManager:
    """Manages multi-account profiles and persistent browser session storage states for SRIKANDI."""

    def __init__(
        self,
        sessions_dir: Optional[Path] = None,
        accounts_file: Optional[Path] = None,
    ):
        self.sessions_dir = Path(sessions_dir) if sessions_dir else SESSIONS_DIR
        self.sessions_dir.mkdir(parents=True, exist_ok=True)
        self.accounts_file = Path(accounts_file) if accounts_file else ACCOUNTS_CONFIG_FILE
        self._fernet_key_file = self.accounts_file.parent / ".srikandi_fernet.key"
        self._ensure_env_loaded()
        
        # CAPTCHA solving statistics
        self.captcha_stats = {
            "ocr_attempts": 0,
            "ocr_success": 0,
            "vllm_attempts": 0,
            "vllm_success": 0,
            "pytesseract_attempts": 0,
            "pytesseract_success": 0,
            "last_attempt_timestamp": None,
            "last_success_method": None,
            "last_confidence_score": None,
        }

    def _ensure_env_loaded(self):
        """Loads secrets from environment files if available."""
        try:
            from scripts.load_env import load_env

            load_env()
        except Exception:
            pass

    def _get_fernet(self):
        """Mengembalikan instance Fernet dari SRIKANDI_FERNET_KEY atau berkas kunci lokal 0600."""
        from cryptography.fernet import Fernet

        env_key = os.getenv("SRIKANDI_FERNET_KEY", "").strip()
        if env_key:
            return Fernet(env_key.encode("utf-8"))

        if self._fernet_key_file.exists():
            key_bytes = self._fernet_key_file.read_bytes().strip()
            return Fernet(key_bytes)

        self._fernet_key_file.parent.mkdir(parents=True, exist_ok=True)
        key_bytes = Fernet.generate_key()
        self._fernet_key_file.write_bytes(key_bytes)
        try:
            os.chmod(self._fernet_key_file, 0o600)
        except OSError:
            pass
        return Fernet(key_bytes)

    def _encrypt_secret(self, raw: str) -> str:
        if not raw or raw.startswith(_FERNET_PREFIX):
            return raw
        token = self._get_fernet().encrypt(raw.encode("utf-8")).decode("utf-8")
        return f"{_FERNET_PREFIX}{token}"

    def _decrypt_secret(self, stored: str) -> str:
        if not stored or not stored.startswith(_FERNET_PREFIX):
            return stored
        token = stored[len(_FERNET_PREFIX):].encode("utf-8")
        try:
            return self._get_fernet().decrypt(token).decode("utf-8")
        except Exception as e:
            logger.warning(f"Gagal mendekripsi password profil Srikandi: {e}")
            return ""

    def list_profiles(self, mask_secret: bool = True) -> List[Dict[str, Any]]:
        """Mengembalikan daftar semua profil akun SRIKANDI yang terdaftar."""
        profiles = self.get_all_profiles()
        return [p.to_dict(mask_secret=mask_secret) for p in profiles.values()]

    def get_all_profiles(self) -> Dict[str, SrikandiAccountProfile]:
        """Load all profiles from config file and environment variables."""
        profiles: Dict[str, SrikandiAccountProfile] = {}

        # 1. Load from JSON config file in storage/admin_data/ if exists
        if self.accounts_file.exists():
            try:
                with open(self.accounts_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    for item in data.get("profiles", []):
                        pid = item.get("profile_id", "").strip()
                        if pid:
                            sess_file = str(self.sessions_dir / f"session_{pid}.json")
                            profiles[pid] = SrikandiAccountProfile(
                                profile_id=pid,
                                label=item.get("label", pid),
                                username=item.get("username", ""),
                                password=self._decrypt_secret(item.get("password", "")),
                                unit_kerja=item.get("unit_kerja", ""),
                                is_active=item.get("is_active", True),
                                session_file=sess_file,
                                last_verified=item.get("last_verified"),
                                is_session_valid=Path(sess_file).exists(),
                                ttl_hours=item.get("ttl_hours"),
                                expires_at=item.get("expires_at"),
                            )
            except Exception as e:
                logger.error(f"Gagal membaca srikandi_accounts.json: {e}")

        # 2. Check SRIKANDI_ACCOUNTS_JSON env var
        env_accounts_json = os.getenv("SRIKANDI_ACCOUNTS_JSON")
        if env_accounts_json:
            try:
                parsed = json.loads(env_accounts_json)
                items = parsed if isinstance(parsed, list) else parsed.get("profiles", [])
                for item in items:
                    pid = item.get("profile_id", "").strip()
                    if pid:
                        sess_file = str(self.sessions_dir / f"session_{pid}.json")
                        profiles[pid] = SrikandiAccountProfile(
                            profile_id=pid,
                            label=item.get("label", pid),
                            username=item.get("username", ""),
                            password=item.get("password", ""),
                            unit_kerja=item.get("unit_kerja", ""),
                            is_active=item.get("is_active", True),
                            session_file=sess_file,
                            last_verified=item.get("last_verified"),
                            is_session_valid=Path(sess_file).exists(),
                        )
            except Exception as e:
                logger.error(f"Gagal mem-parse SRIKANDI_ACCOUNTS_JSON: {e}")

        # 3. Default account sync/fallback from SRIKANDI_USER / SRIKANDI_PASS (.env.integrations)
        default_user = os.getenv("SRIKANDI_USER")
        default_pass = os.getenv("SRIKANDI_PASS")
        if default_user and self.accounts_file == ACCOUNTS_CONFIG_FILE:
            if "default" in profiles:
                profiles["default"].username = default_user
                if default_pass:
                    profiles["default"].password = default_pass
                unit_kerja_env = os.getenv("SRIKANDI_UNIT_KERJA")
                if unit_kerja_env:
                    profiles["default"].unit_kerja = unit_kerja_env
            else:
                sess_file = str(self.sessions_dir / "session_default.json")
                profiles["default"] = SrikandiAccountProfile(
                    profile_id="default",
                    label="Akun Utama (Default)",
                    username=default_user,
                    password=default_pass or "",
                    unit_kerja=os.getenv("SRIKANDI_UNIT_KERJA", "Ditjen Bina Bangda"),
                    is_active=True,
                    session_file=sess_file,
                    is_session_valid=Path(sess_file).exists(),
                )

        return profiles

    def get_profile(self, profile_id: str = "default") -> Optional[SrikandiAccountProfile]:
        """Mendapatkan detail profil berdasarkan profile_id."""
        profiles = self.get_all_profiles()
        if profile_id in profiles:
            return profiles[profile_id]
        if profiles and profile_id == "default":
            # return first available profile
            return next(iter(profiles.values()))
        return None

    def save_profile(self, profile: SrikandiAccountProfile) -> bool:
        """Menyimpan atau memperbarui profil akun ke srikandi_accounts.json dengan enkripsi Fernet."""
        try:
            if profile.ttl_hours and not profile.expires_at:
                profile.expires_at = (
                    datetime.now(timezone.utc) + timedelta(hours=int(profile.ttl_hours))
                ).isoformat()

            profiles = self.get_all_profiles()
            profiles[profile.profile_id] = profile

            serialized = []
            for p in profiles.values():
                serialized.append({
                    "profile_id": p.profile_id,
                    "label": p.label,
                    "username": p.username,
                    "password": self._encrypt_secret(p.password),
                    "unit_kerja": p.unit_kerja,
                    "is_active": p.is_active,
                    "last_verified": p.last_verified,
                    "ttl_hours": p.ttl_hours,
                    "expires_at": p.expires_at,
                })

            self.accounts_file.parent.mkdir(parents=True, exist_ok=True)
            with open(self.accounts_file, "w", encoding="utf-8") as f:
                json.dump({"profiles": serialized}, f, indent=2)
            try:
                os.chmod(self.accounts_file, 0o600)
            except OSError:
                pass
            return True
        except Exception as e:
            logger.error(f"Gagal menyimpan profil akun Srikandi: {e}")
            return False

    def delete_profile(self, profile_id: str) -> bool:
        """Menghapus profil akun beserta berkas sesinya."""
        try:
            removed = False
            if self.accounts_file.exists():
                with open(self.accounts_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                before = data.get("profiles", [])
                after = [item for item in before if item.get("profile_id") != profile_id]
                if len(after) != len(before):
                    with open(self.accounts_file, "w", encoding="utf-8") as f:
                        json.dump({"profiles": after}, f, indent=2)
                    removed = True

            sess_file = self.get_session_file(profile_id)
            if sess_file.exists():
                sess_file.unlink()
                removed = True
            return removed
        except Exception as e:
            logger.error(f"Gagal menghapus profil '{profile_id}': {e}")
            return False

    def purge_expired_sessions(self, default_orphan_ttl_hours: int = 24) -> Dict[str, Any]:
        """Membersihkan profil ephemeral dan berkas sesi yang telah kedaluwarsa."""
        now = datetime.now(timezone.utc)
        purged_profiles: List[str] = []
        purged_session_files: List[str] = []

        profiles = self.get_all_profiles()
        for pid, prof in list(profiles.items()):
            if prof.is_expired(now=now):
                if self.delete_profile(pid):
                    purged_profiles.append(pid)

        cutoff_ts = (now - timedelta(hours=default_orphan_ttl_hours)).timestamp()
        if self.sessions_dir.exists():
            for sf in self.sessions_dir.glob("session_client_*.json"):
                pid = sf.stem.removeprefix("session_")
                if pid not in profiles or sf.stat().st_mtime < cutoff_ts:
                    try:
                        sf.unlink()
                        purged_session_files.append(sf.name)
                    except OSError:
                        pass

        return {
            "purged_profiles": purged_profiles,
            "purged_session_files": purged_session_files,
        }

    def get_session_file(self, profile_id: str) -> Path:
        """Path session state storage untuk profile_id."""
        return self.sessions_dir / f"session_{profile_id}.json"

    async def create_browser_context(
        self,
        playwright_instance,
        profile_id: str = "default",
        headless: bool = True
    ) -> tuple[Browser, BrowserContext]:
        """
        Membuat Browser & BrowserContext yang diinisialisasi dengan storage_state tersimpan jika ada.
        """
        session_file = self.get_session_file(profile_id)
        storage_state = str(session_file) if session_file.exists() else None

        browser = await playwright_instance.chromium.launch(
            headless=headless,
            args=[
                "--no-sandbox",
                "--disable-setuid-sandbox",
                "--disable-blink-features=AutomationControlled",
                "--disable-gpu",
                "--disable-dev-shm-usage",
            ],
            ignore_default_args=["--enable-automation"]
        )

        context_kwargs: Dict[str, Any] = {
            "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            "viewport": {"width": 1440, "height": 900},
            "accept_downloads": True,
        }
        if storage_state:
            context_kwargs["storage_state"] = storage_state

        context = await browser.new_context(**context_kwargs)

        # Injeksi stealth scripts & localStorage / sessionStorage
        await context.add_init_script("""() => {
            Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
            window.navigator.chrome = { runtime: {} };
        }""")

        # Injeksi eksplisit localStorage dan sessionStorage via init_script untuk memastikan SPA React segera terhidrasi
        if storage_state and Path(storage_state).exists():
            try:
                with open(storage_state, "r", encoding="utf-8") as f:
                    sess_data = json.load(f)

                # 1. Injeksi sessionStorage jika tersimpan
                sess_storage = sess_data.get("sessionStorage", {})
                if sess_storage:
                    sess_stmts = [
                        f"try {{ sessionStorage.setItem({json.dumps(k)}, {json.dumps(v)}); }} catch(e) {{}}"
                        for k, v in sess_storage.items()
                    ]
                    await context.add_init_script(";\n".join(sess_stmts))

                # 2. Injeksi localStorage
                raw_ls = sess_data.get("raw_localStorage", {})
                if raw_ls:
                    ls_stmts = [
                        f"try {{ localStorage.setItem({json.dumps(k)}, {json.dumps(v)}); }} catch(e) {{}}"
                        for k, v in raw_ls.items()
                    ]
                    await context.add_init_script(";\n".join(ls_stmts))
                else:
                    for origin_data in sess_data.get("origins", []):
                        ls_items = origin_data.get("localStorage", [])
                        if ls_items:
                            init_statements = [
                                f"try {{ localStorage.setItem({json.dumps(item['name'])}, {json.dumps(item['value'])}); }} catch(e) {{}}"
                                for item in ls_items
                            ]
                            await context.add_init_script(";\n".join(init_statements))
            except Exception as e:
                logger.debug(f"Gagal injeksi init_script storage: {e}")

        return browser, context

    async def check_session_validity(self, profile_id: str = "default") -> Dict[str, Any]:
        """
        Mengecek apakah session storage aktif masih valid dengan mengakses dashboard Srikandi.
        """
        session_file = self.get_session_file(profile_id)
        if not session_file.exists():
            return {
                "profile_id": profile_id,
                "is_valid": False,
                "reason": f"File session belum ada ({session_file.name}). Butuh login terlebih dahulu."
            }

        async with async_playwright() as p:
            browser, context = await self.create_browser_context(p, profile_id=profile_id, headless=True)
            page = await context.new_page()
            try:
                await page.goto(f"{SRIKANDI_BASE_URL}/dashboard", wait_until="domcontentloaded", timeout=30000)
                await asyncio.sleep(2.5)
                current_url = page.url

                is_login_page = "/auth/login" in current_url or "/login" in current_url
                is_valid = not is_login_page and (
                    "/dashboard" in current_url or 
                    "/beranda" in current_url or 
                    "/surat" in current_url or
                    "/pembuatan-naskah" in current_url or
                    SRIKANDI_BASE_URL in current_url
                )

                title = await page.title()
                return {
                    "profile_id": profile_id,
                    "is_valid": is_valid,
                    "current_url": current_url,
                    "title": title,
                    "session_file": str(session_file),
                }
            except Exception as e:
                return {
                    "profile_id": profile_id,
                    "is_valid": False,
                    "error": str(e)
                }
            finally:
                await context.close()
                await browser.close()

    async def _solve_captcha_openrouter_vlm(self, b64_data: str) -> str:
        """Fallback CAPTCHA via OpenRouter VLM (default: google/gemini-3-flash-preview)."""
        api_key = os.getenv("OPENROUTER_API_KEY", "").strip()
        if not api_key or not b64_data:
            return ""
        base_url = os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1").rstrip("/")
        model = os.getenv("SRIKANDI_OPENROUTER_VLM_MODEL", "google/gemini-3-flash-preview")
        prompt = (
            "ANALISA VISUAL: gambar ini adalah teks CAPTCHA keamanan login "
            "(distorsi, noise, garis silang, latar belakang berisik). "
            "TUGAS: identifikasi dan tulis deretan karakter alphanumeric yang terlihat. "
            "Keluarkan HANYA string teks CAPTCHA — tanpa spasi, tanpa tanda baca, "
            "tanpa penjelasan, tanpa markdown. "
            "Format output: satu string karakter saja."
        )
        try:
            import httpx

            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.post(
                    f"{base_url}/chat/completions",
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "model": model,
                        "messages": [
                            {
                                "role": "user",
                                "content": [
                                    {"type": "text", "text": prompt},
                                    {
                                        "type": "image_url",
                                        "image_url": {"url": f"data:image/png;base64,{b64_data}"},
                                    },
                                ],
                            }
                        ],
                        "max_tokens": 32,
                        "temperature": 0.0,
                    },
                )
                resp.raise_for_status()
                payload = resp.json()
                raw = (
                    payload.get("choices", [{}])[0]
                    .get("message", {})
                    .get("content", "")
                )
                return re.sub(r"[^a-zA-Z0-9]", "", str(raw or "")).strip()
        except Exception as e:
            logger.warning(f"Gagal memecahkan CAPTCHA via OpenRouter VLM ({model}): {e}")
            return ""

    async def login_headless(
        self,
        profile_id: str = "default",
        otp_code: Optional[str] = None,
        wait_for_otp: bool = False,
        otp_timeout: int = 180,
    ) -> Dict[str, Any]:
        """
        Melakukan login otomatis headless menggunakan username & password profil.
        Mendukung pemecahan CAPTCHA otomatis dan injeksi OTP kode (langsung atau mode tunggu two-step).
        Menyimpan session state ke JSON jika berhasil.
        """
        profile = self.get_profile(profile_id)
        if not profile:
            return {"success": False, "error": f"Profil '{profile_id}' tidak ditemukan."}

        if not profile.username or not profile.password:
            return {
                "success": False,
                "error": f"Username atau Password untuk profil '{profile_id}' kosong. Harap isi di .env atau konfigurasi."
            }

        async with async_playwright() as p:
            browser = await p.chromium.launch(
                headless=True,
                args=["--no-sandbox", "--disable-setuid-sandbox", "--disable-gpu"]
            )
            context = await browser.new_context(
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
                viewport={"width": 1440, "height": 900}
            )
            page = await context.new_page()

            try:
                logger.info(f"Membuka halaman login SRIKANDI: {SRIKANDI_LOGIN_URL}")
                await page.goto(SRIKANDI_LOGIN_URL, wait_until="domcontentloaded", timeout=25000)
                
                # Wait for SPA to render the login form inputs
                try:
                    await page.wait_for_selector('input[name="username"], input[type="text"]', state="visible", timeout=10000)
                except Exception:
                    pass
                
                max_attempts = 3
                captcha_found = False
                interactive_login_done = False
                easyocr_consecutive_failures = 0
                for attempt in range(1, max_attempts + 1):
                    logger.info(f"Mencoba login headless (Attempt {attempt}/{max_attempts})...")
                    await asyncio.sleep(2)
    
                    # Target input username / email / NIK (MUI & standard inputs, visible only)
                    user_selectors = [
                        'input[name="username"] >> visible=true',
                        'input[placeholder*="Nama Pengguna" i] >> visible=true',
                        'input[name="email"] >> visible=true',
                        'input[name="nik"] >> visible=true',
                        'input[id="username"] >> visible=true',
                        'input[type="text"] >> visible=true',
                    ]
                    user_filled = False
                    for sel in user_selectors:
                        loc = page.locator(sel).first
                        if await loc.is_visible(timeout=1000):
                            await loc.click()
                            await loc.fill(profile.username)
                            user_filled = True
                            break
    
                    if not user_filled:
                        # Fallback evaluation
                        await page.evaluate(f"""() => {{
                            const inputs = Array.from(document.querySelectorAll('input'));
                            const userInp = inputs.find(i => (i.type === 'text' || i.name.includes('user') || i.id.includes('user')) && i.offsetParent !== null);
                            if (userInp) {{ userInp.value = "{profile.username}"; userInp.dispatchEvent(new Event('input', {{ bubbles: true }})); }}
                        }}""")
    
                    # Target input password (visible only)
                    pass_selectors = [
                        'input[name="password"] >> visible=true',
                        'input[placeholder*="Kata Sandi" i] >> visible=true',
                        'input[id="password"] >> visible=true',
                        'input[type="password"] >> visible=true',
                    ]
                    pass_filled = False
                    for sel in pass_selectors:
                        loc = page.locator(sel).first
                        if await loc.is_visible(timeout=1000):
                            await loc.click()
                            await loc.fill(profile.password)
                            pass_filled = True
                            break
    
                    if not pass_filled:
                        await page.evaluate(f"""() => {{
                            const passInp = Array.from(document.querySelectorAll('input[type="password"]')).find(i => i.offsetParent !== null);
                            if (passInp) {{ passInp.value = "{profile.password}"; passInp.dispatchEvent(new Event('input', {{ bubbles: true }})); }}
                        }}""")
                        
                    # CAPTCHA solving via OCR
                    captcha_input = page.locator('input[placeholder*="Captcha" i] >> visible=true').first
                    if await captcha_input.is_visible():
                        logger.info("CAPTCHA terdeteksi di halaman login. Mengekstrak dari canvas...")
                        captcha_found = True
                        b64_data = await page.evaluate('''() => {
                            const canvases = Array.from(document.querySelectorAll("canvas"));
                            const canvas = canvases.find(c => c.offsetParent !== null) || canvases[0];
                            if (!canvas) return null;
                            const tempCanvas = document.createElement("canvas");
                            tempCanvas.width = canvas.width;
                            tempCanvas.height = canvas.height;
                            const ctx = tempCanvas.getContext("2d");
                            ctx.fillStyle = "#FFFFFF";
                            ctx.fillRect(0, 0, tempCanvas.width, tempCanvas.height);
                            ctx.drawImage(canvas, 0, 0);
                            return tempCanvas.toDataURL("image/png").split(",")[1];
                        }''')
                        captcha_text = ""
                        if b64_data:
                            # Solver utama: EasyOCR lokal; eskalasi adaptif ke OpenRouter VLM Gemini 3.0 setelah 2x gagal beruntun
                            if easyocr_consecutive_failures < 2:
                                try:
                                    from ..captcha_solver import solve_text_captcha
                                    solved = solve_text_captcha(
                                        b64_data,
                                        allowlist="0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
                                    )
                                    if solved:
                                        captcha_text = solved
                                        logger.info(f"Hasil EasyOCR CAPTCHA (Universal Singleton): '{captcha_text}'")
                                        await captcha_input.first.fill(captcha_text)
                                    else:
                                        easyocr_consecutive_failures += 1
                                except Exception as e:
                                    easyocr_consecutive_failures += 1
                                    logger.warning(f"EasyOCR universal solver gagal: {e}")
                            else:
                                logger.info(
                                    f"EasyOCR gagal {easyocr_consecutive_failures}x beruntun; "
                                    "eskalasi adaptif ke fallback OpenRouter VLM (Gemini 3.0)."
                                )

                            # Fallback: OpenRouter VLM Gemini 3.0 (tanpa RunPod)
                            if not captcha_text:
                                logger.info("Mengirim CAPTCHA ke OpenRouter VLM (google/gemini-3-flash-preview)...")
                                solved_vlm = await self._solve_captcha_openrouter_vlm(b64_data)
                                if solved_vlm:
                                    captcha_text = solved_vlm
                                    logger.info(f"Hasil OpenRouter VLM CAPTCHA: '{captcha_text}'")
                                    await captcha_input.first.fill(captcha_text)
                                else:
                                    logger.warning("OpenRouter VLM mengembalikan hasil kosong untuk CAPTCHA.")
                                
                        if not captcha_text and b64_data and pytesseract:
                            try:
                                img_data = base64.b64decode(b64_data)
                                img = Image.open(io.BytesIO(img_data))
                                
                                # Image preprocessing to remove noise/lines
                                img = img.convert('L') # Grayscale
                                # Thresholding (binarization) - pixels > 150 become white, else black
                                img = img.point(lambda x: 0 if x < 150 else 255, '1')
                                
                                # psm 8 assumes a single word
                                captcha_text = pytesseract.image_to_string(img, config='--psm 8 -c tessedit_char_whitelist=ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789').strip()
                                captcha_text = re.sub(r'[^a-zA-Z0-9]', '', captcha_text)
                                logger.info(f"Hasil OCR CAPTCHA (Preprocessed): '{captcha_text}'")
                                await captcha_input.first.fill(captcha_text)
                            except Exception as e:
                                logger.warning(f"Gagal memecahkan CAPTCHA dengan OCR: {e}")
                        elif not captcha_text:
                            logger.warning("Semua OCR method tidak menghasilkan teks untuk CAPTCHA.")
    
                    # Submit button
                    submit_selectors = [
                        'button:has-text("Masuk") >> visible=true',
                        'button[type="submit"] >> visible=true',
                        'button:has-text("Login") >> visible=true',
                        '.btn-primary >> visible=true',
                        '.MuiButton-containedPrimary >> visible=true'
                    ]
                    btn_clicked = False
                    for sel in submit_selectors:
                        if await page.locator(sel).first.is_visible(timeout=1000):
                            await page.locator(sel).first.click()
                            btn_clicked = True
                            break
    
                    if not btn_clicked:
                        await page.keyboard.press("Enter")
    
                    # Wait for navigation after submit
                    await asyncio.sleep(4)
                    try:
                        await page.wait_for_load_state("domcontentloaded", timeout=15000)
                    except Exception:
                        pass
    
                    # Cek apakah akun memerlukan kode OTP (MFA)
                    otp_inp = page.locator('input[placeholder*="Kode OTP" i], input[name="code"] >> visible=true').first
                    if await otp_inp.is_visible(timeout=3000):
                        if not otp_code and wait_for_otp:
                            otp_file = self.get_session_file(profile_id).parent / f"otp_{profile_id}.txt"
                            if otp_file.exists():
                                otp_file.unlink()
                            logger.info(
                                f"WAITING_FOR_OTP: Halaman OTP siap. Menunggu kode OTP di {otp_file} (maks {otp_timeout}s)..."
                            )
                            print(f"WAITING_FOR_OTP:{otp_file}", flush=True)
                            deadline = asyncio.get_event_loop().time() + otp_timeout
                            while asyncio.get_event_loop().time() < deadline:
                                if otp_file.exists():
                                    raw_code = otp_file.read_text(encoding="utf-8").strip()
                                    if raw_code:
                                        otp_code = raw_code
                                        try:
                                            otp_file.unlink()
                                        except OSError:
                                            pass
                                        break
                                await asyncio.sleep(0.5)
                            if not otp_code:
                                return {
                                    "success": False,
                                    "requires_otp": True,
                                    "profile_id": profile_id,
                                    "current_url": page.url,
                                    "error": f"Timeout {otp_timeout}s menunggu input OTP di {otp_file}."
                                }

                        if otp_code:
                            logger.info(f"Mengisi kode OTP ({otp_code}) untuk akun '{profile_id}'...")
                            await otp_inp.click()
                            await otp_inp.press_sequentially(otp_code, delay=40)
                            
                            # Centang checkbox 'Ingat perangkat ini' jika ada
                            try:
                                cb = page.locator('input[type="checkbox"] >> visible=true').first
                                if await cb.is_visible(timeout=1000):
                                    await cb.check()
                            except Exception:
                                pass
                                
                            await asyncio.sleep(0.5)
                            lanjut_btn = page.locator('button:has-text("LANJUTKAN") >> visible=true').first
                            try:
                                await lanjut_btn.click(timeout=3000)
                            except Exception:
                                await page.evaluate("""() => {
                                    const btn = Array.from(document.querySelectorAll('button')).find(b => b.innerText.includes('LANJUTKAN') && b.offsetParent !== null);
                                    if (btn) btn.click();
                                }""")
                                
                            # Poll up to 15 detik untuk verifikasi & redirect penuh ke dashboard (/beranda)
                            for _ in range(15):
                                await asyncio.sleep(1)
                                has_token = await page.evaluate("""() => {
                                    return !!(localStorage.getItem('@secure.s.access_token') || localStorage.getItem('token') || localStorage.getItem('access_token'));
                                }""")
                                if "/auth/" not in page.url and has_token:
                                    try:
                                        await page.wait_for_load_state("networkidle", timeout=10000)
                                    except Exception:
                                        pass
                                    await asyncio.sleep(2)
                                    session_file = self.get_session_file(profile_id)
                                    await context.storage_state(path=str(session_file))
                                    logger.info(f"Login headless dengan OTP berhasil. Sesi tersimpan di: {session_file}")
                                    return {
                                        "success": True,
                                        "profile_id": profile_id,
                                        "current_url": page.url,
                                        "session_file": str(session_file),
                                        "message": f"Login berhasil untuk profil '{profile_id}'."
                                    }
                            
                            otp_err = await page.evaluate("""() => {
                                const el = document.querySelector('.MuiAlert-message, .error, [role="alert"]');
                                return el ? el.innerText : '';
                            }""")
                            logger.warning(f"Gagal verifikasi OTP: {otp_err or 'Timeout menunggu redirect'}")
                            return {
                                "success": False,
                                "requires_otp": True,
                                "profile_id": profile_id,
                                "current_url": page.url,
                                "error": f"Verifikasi OTP gagal atau kedaluwarsa ({otp_err or 'Periksa kembali kode OTP terbaru'})."
                            }

                        logger.warning(f"Akun '{profile_id}' memerlukan verifikasi kode OTP (MFA)!")

                        # Kirim notifikasi real-time via WhatsApp SATRIA ke Super Admin jika kredensial & modul tersedia
                        try:
                            from integrations.whatsapp.client import get_whatsapp_client
                            from integrations.whatsapp.whitelist_guard import get_whitelist_user
                            wa_client = get_whatsapp_client()
                            admin_user = get_whitelist_user("+6285717223889")
                            recipient_jid = "6285717223889@s.whatsapp.net"
                            notif_msg = (
                                f"🔐 *PERINGATAN AUTENTIKASI SRIKANDI (MFA/OTP)*\n\n"
                                f"Halo Pak {admin_user.get('full_name', 'Asep Safrudin') if admin_user else 'Asep'},\n"
                                f"Cron scraper/otomasi Srikandi mendeteksi sesi untuk akun *{profile.label}* ({profile.username}) memerlukan kode verifikasi OTP.\n\n"
                                f"Silakan jalankan perintah berikut untuk mengaktifkan sesi 30 hari ke depan:\n"
                                f"```python3 scripts/scrape_srikandi.py --profile {profile_id} --login --otp <6-digit-otp>```\n\n"
                                f"_(Opsi 'Ingat perangkat ini selama 30 hari' otomatis aktif)_"
                            )
                            await wa_client.send_message(recipient_jid, notif_msg)
                            logger.info(f"Notifikasi kebutuhan OTP berhasil dikirim ke WhatsApp {recipient_jid}.")
                        except Exception as wa_err:
                            logger.warning(f"Gagal mengirim notifikasi OTP via WhatsApp: {wa_err}")

                        return {
                            "success": False,
                            "requires_otp": True,
                            "profile_id": profile_id,
                            "current_url": page.url,
                            "error": "Akun memerlukan kode OTP dari aplikasi autentikator. Masukkan dengan: python3 scripts/scrape_srikandi.py --profile default --otp <6-digit-otp>"
                        }
    
                    current_url = page.url
                    if "/auth/login" not in current_url:
                        # Berhasil login! Simpan storage state
                        session_file = self.get_session_file(profile_id)
                        await context.storage_state(path=str(session_file))
                        logger.info(f"Login headless berhasil. Sesi tersimpan di: {session_file}")
                        return {
                            "success": True,
                            "profile_id": profile_id,
                            "current_url": current_url,
                            "session_file": str(session_file),
                            "message": f"Login berhasil untuk profil '{profile_id}'."
                        }
                    else:
                        easyocr_consecutive_failures += 1
                        logger.warning(f"Attempt {attempt} gagal, url masih di login page.")
                        # Reload page to refresh captcha for next attempt if not the last one
                        if attempt < max_attempts:
                            await page.goto(SRIKANDI_LOGIN_URL, wait_until="domcontentloaded", timeout=25000)

                # Cek pesan error di halaman setelah semua percobaan habis
                error_msg = await page.evaluate("""() => {
                    const alertEl = document.querySelector('.MuiAlert-message, .alert, .error-message, .toast-error');
                    return alertEl ? alertEl.innerText : 'Gagal login (masih di halaman login). Mungkin butuh CAPTCHA atau kredensial salah.';
                }""")

                # Fallback ke login interaktif manual bila CAPTCHA terdeteksi dan semua
                # percobaan headless gagal (OCR/VLLM tidak mampu memecahkan CAPTCHA).
                if captcha_found and not interactive_login_done:
                    logger.warning(
                        "CAPTCHA terdeteksi namun otomatis gagal memecahkannya. "
                        "Mengaktifkan fallback ke login interaktif manual (seed_interactive_session)."
                    )
                    try:
                        interactive_result = await self.seed_interactive_session(profile_id)
                        if interactive_result.get("success"):
                            interactive_login_done = True
                            logger.info("Login interaktif manual SUCCESS, mengembalikan hasil.")
                            return interactive_result
                        else:
                            logger.warning(
                                f"Login interaktif gagal: {interactive_result.get('error', 'Unknown error')}"
                            )
                    except Exception as e:
                        logger.error(f"Gagal fallback ke seed_interactive_session: {e}")

                return {
                    "success": False,
                    "profile_id": profile_id,
                    "current_url": current_url,
                    "error": error_msg
                }
            except Exception as e:
                logger.error(f"Error login headless: {e}")
                return {"success": False, "profile_id": profile_id, "error": str(e)}
            finally:
                await context.close()
                await browser.close()

    async def seed_interactive_session(self, profile_id: str = "default", timeout_seconds: int = 180) -> Dict[str, Any]:
        """
        Membuka browser tampilan visual (headed) agar pengguna dapat login manual
        (misal untuk memasukkan CAPTCHA / 2FA). Begitu login selesai dan masuk dashboard,
        sesi otomatis disimpan ke storageState.json.
        """
        profile = self.get_profile(profile_id)
        pid = profile.profile_id if profile else profile_id

        async with async_playwright() as p:
            # Note: headed requires display environment. If headless only, standard launch.
            try:
                browser = await p.chromium.launch(
                    headless=False,
                    args=["--no-sandbox", "--disable-setuid-sandbox"]
                )
            except Exception:
                # Fallback to headless if no display server is attached
                logger.warning("Display server tidak tersedia. Menggunakan headless mode.")
                browser = await p.chromium.launch(
                    headless=True,
                    args=["--no-sandbox", "--disable-setuid-sandbox", "--disable-gpu"]
                )

            context = await browser.new_context(
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
                viewport={"width": 1440, "height": 900}
            )
            page = await context.new_page()

            try:
                await page.goto(SRIKANDI_LOGIN_URL, wait_until="domcontentloaded")
                logger.info(f"Menunggu login interaktif profil '{pid}' (Timeout: {timeout_seconds}s)...")

                # Pre-fill username if available
                if profile and profile.username:
                    try:
                        await page.locator('input[type="text"]').first.fill(profile.username)
                    except Exception:
                        pass

                start_time = asyncio.get_event_loop().time()
                logged_in = False

                while (asyncio.get_event_loop().time() - start_time) < timeout_seconds:
                    await asyncio.sleep(2)
                    cur_url = page.url

                    # Verifikasi apakah token otentikasi sudah tersimpan di localStorage
                    has_auth_token = await page.evaluate("""() => {
                        const token = localStorage.getItem('@secure.s.access_token') || localStorage.getItem('token') || localStorage.getItem('access_token');
                        const user = localStorage.getItem('@secure.s.users');
                        return Boolean((token && token.length > 20) || (user && user.length > 20));
                    }""")

                    # Harus sudah berada di dashboard/beranda/modul naskah (dan sama sekali BUKAN halaman /auth/ apapun termasuk OTP)
                    is_in_dashboard = (
                        "/auth/" not in cur_url and
                        ("/beranda" in cur_url or "/dashboard" in cur_url or "/pembuatan-naskah" in cur_url or "/surat" in cur_url)
                    )

                    if has_auth_token and is_in_dashboard:
                        logger.info(f"Sesi login & OTP terdeteksi valid di {cur_url}! Menunggu 4 detik untuk stabilisasi cookie...")
                        await asyncio.sleep(4)
                        logged_in = True
                        break

                if logged_in:
                    session_file = self.get_session_file(pid)
                    await context.storage_state(path=str(session_file))

                    # Tangkap juga sessionStorage dan raw localStorage untuk SPAs
                    try:
                        extra_storage = await page.evaluate("""() => {
                            const ss = {};
                            for (let i = 0; i < sessionStorage.length; i++) {
                                const k = sessionStorage.key(i);
                                if (k) ss[k] = sessionStorage.getItem(k);
                            }
                            const ls = {};
                            for (let i = 0; i < localStorage.length; i++) {
                                const k = localStorage.key(i);
                                if (k) ls[k] = localStorage.getItem(k);
                            }
                            return { sessionStorage: ss, raw_localStorage: ls };
                        }""")

                        with open(session_file, "r+", encoding="utf-8") as f:
                            sess_json = json.load(f)
                            sess_json["sessionStorage"] = extra_storage.get("sessionStorage", {})
                            sess_json["raw_localStorage"] = extra_storage.get("raw_localStorage", {})
                            f.seek(0)
                            json.dump(sess_json, f, indent=2)
                            f.truncate()
                    except Exception as e:
                        logger.debug(f"Gagal capture extra storage: {e}")

                    logger.info(f"Session seeding berhasil disimpan di {session_file}")
                    return {
                        "success": True,
                        "profile_id": pid,
                        "session_file": str(session_file),
                        "current_url": page.url,
                        "message": "Sesi interaktif berhasil disimpan."
                    }
                else:
                    return {
                        "success": False,
                        "profile_id": pid,
                        "error": f"Timeout {timeout_seconds} detik terlampaui sebelum login selesai (belum mendeteksi token/dashboard)."
                    }
            finally:
                await context.close()
                await browser.close()


srikandi_auth_manager = SrikandiAuthManager()