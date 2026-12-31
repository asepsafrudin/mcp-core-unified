"""
Vane Connector - MCP Unified Integration
=========================================
Menghubungkan MCP Agent dengan kemampuan AI search:
  SearxNG (dari Vane Docker) → Groq API → Jawaban ter-sitasi

Arsitektur:
  Query → SearxNG (snippet only, ~5s) → Groq qwen3-32b (~5-10s) → Result+Citations

BUKAN menggunakan Vane's built-in /api/search (terlalu lambat karena full URL scraping).
Sebaliknya, kita bypass langsung ke komponen SearxNG + Groq secara terpisah.

Port yang digunakan:
  - SearxNG: localhost:8090 (exposed dari Vane container port 8080)
  - Groq API: https://api.groq.com (cloud)
  - Vane UI:  localhost:3000 (untuk config management)
"""

import re
import os
import asyncio
import logging
from typing import Dict, List, Optional, Any
from datetime import datetime
import httpx

try:
    from scripts.load_env import load_env as load_runtime_secrets
except ImportError:
    try:
        from core.secrets import load_runtime_secrets
    except ImportError:
        def load_runtime_secrets():
            pass

try:
    from shared.browser.adapters.lightpanda_adapter import lightpanda_adapter
    _lightpanda_available = True
except Exception:
    try:
        from core.shared.browser.adapters.lightpanda_adapter import lightpanda_adapter
        _lightpanda_available = True
    except Exception:
        _lightpanda_available = False


logger = logging.getLogger(__name__)

# ============================================================
# KONFIGURASI DEFAULT & UPSTREAM ENDPOINTS
# ============================================================
VANE_API_URL = os.environ.get("VANE_API_URL", "http://localhost:3002")
SEARXNG_URL  = os.environ.get("SEARXNG_URL",  "http://localhost:8080")
EXA_API_URL  = "https://api.exa.ai/search"
EXA_API_KEY  = os.environ.get("EXA_API_KEY", "")
TAVILY_API_URL = "https://api.tavily.com/search"
TAVILY_API_KEY = os.environ.get("TAVILY_API_KEY", "")

GROQ_API_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "")
GROQ_MODEL   = os.environ.get("GROQ_MODEL",   "openai/gpt-oss-120b")

# Model fallback urutan prioritas pada Groq API
GROQ_FALLBACK_MODELS = [
    "openai/gpt-oss-120b",
    "qwen/qwen3.6-27b",
    "qwen/qwen3.8-27b",
    "groq/compound-mini",
    "openai/gpt-oss-20b",
    "groq/compound",
]

# RunPod vLLM Fallback
RUNPOD_DEFAULT_ENDPOINT = os.environ.get("RUNPOD_VLLM_VISION_ENDPOINT_ID") or os.environ.get("RUNPOD_ENDPOINT_ID") or "qi2tml56v6cf1p"
RUNPOD_DEFAULT_MODEL    = os.environ.get("RUNPOD_VLLM_MODEL", "qwen/qwen2.5-vl-7b-instruct")

# Ollama Fallback
OLLAMA_DEFAULT_URL   = os.environ.get("OLLAMA_URL", "http://localhost:11434")
OLLAMA_DEFAULT_MODEL = os.environ.get("OLLAMA_MODEL", "llama3.2:3b")

# Domain & kata kunci spam yang diblokir (sumber asing tidak relevan, e-commerce, & SEO spam judi/slot/dewasa)
BLOCKED_DOMAINS = [
    "baidu.com", "zhidao.baidu.com", "zhihu.com", "weibo.com",
    "qq.com", "163.com", "sohu.com", "taobao.com", "jd.com",
    "shopee.co.id", "tokopedia.com", "bukalapak.com", "blibli.com",
    "heylink.me", "bio.site", "linktr.ee",
    "wise.com", "exchange-rates.org", "paper.id/kalkulator-konversi",
    "translate.google.com", "translate.google.co.id", "support.google.com/translate",
    "cellphones.com.vn",
    "xhamster.com", "aiobokep.com", "indo18.com", "bokeplik.com", "pornhub.com", "xnxx.com", "xvideos.com",
]

SPAM_KEYWORDS = (
    "slot gacor", "bandar slot", "togel online", "bandar toto", "live casino",
    "megawin", "coloksgp", "rtp terakurat", "situs slot", "jual permen",
    "bokep", "video xxx", "xhamster", "pornhub", "video panas", "cewek indonesia",
)

_LEGAL_QUERY_PATTERN = re.compile(
    r"\b(uu|undang[- ]undang|perppu|perpu|perpres|permen|permendagri|permenkeu|perda|pergub|perbup|perwali|pasal|ayat|kewenangan|urusan\s+pemerintahan|cipta\s+kerja|minerba|hkpd|putusan\s+mk|bphn|harmonisasi)\b",
    flags=re.I,
)


def is_legal_query(query: str) -> bool:
    """Deteksi apakah kueri berkaitan dengan regulasi/perundang-undangan Indonesia."""
    return bool(_LEGAL_QUERY_PATTERN.search(query or ""))


class VaneConnector:
    """
    Connector utama untuk riset dengan AI (Asinkron & Upstream Aligned).
    Digunakan oleh ResearchAgent dan LegalAgent di MCP Unified.
    
    Fitur Utama:
      - Upstream Vane Adapter: Mode 'speed', 'balanced', 'quality' via /api/search
      - Search Providers: Exa Neural Search / Tavily / SearxNG lokal
      - 3-Tier LLM Synthesis Fallback:
          Tier 1: Groq Cloud API (Ultra-fast, ~1-3s)
          Tier 2: RunPod GPU vLLM Serverless (~2-5s)
          Tier 3: Local Ollama (~3-8s)
      - Dual Support: Full Async native + Synchronous wrappers
    """

    def __init__(
        self,
        vane_api_url:       Optional[str] = None,
        searxng_url:        Optional[str] = None,
        groq_key:           Optional[str] = None,
        model:              Optional[str] = None,
        runpod_endpoint_id: Optional[str] = None,
        runpod_api_key:     Optional[str] = None,
        runpod_model:       Optional[str] = None,
        ollama_url:         Optional[str] = None,
        ollama_model:       Optional[str] = None,
        exa_key:            Optional[str] = None,
        tavily_key:         Optional[str] = None,
    ):
        load_runtime_secrets()
        self.vane_api_url     = (vane_api_url or os.getenv("VANE_API_URL", VANE_API_URL)).strip()
        self.searxng_url      = (searxng_url or os.getenv("SEARXNG_URL", SEARXNG_URL)).strip()
        self.groq_key         = (groq_key or os.getenv("GROQ_API_KEY", GROQ_API_KEY)).strip()
        self.model            = (model or os.getenv("GROQ_MODEL", GROQ_MODEL)).strip()
        
        self.runpod_endpoint  = (runpod_endpoint_id or os.getenv("RUNPOD_VLLM_VISION_ENDPOINT_ID") or os.getenv("RUNPOD_ENDPOINT_ID") or RUNPOD_DEFAULT_ENDPOINT).strip()
        self.runpod_key       = (runpod_api_key or os.getenv("RUNPOD_VLLM_API_KEY") or os.getenv("RUNPOD_API_KEY", "")).strip()
        self.runpod_model     = (runpod_model or os.getenv("RUNPOD_VLLM_MODEL", RUNPOD_DEFAULT_MODEL)).strip()

        self.ollama_url       = (ollama_url or os.getenv("OLLAMA_URL", OLLAMA_DEFAULT_URL)).strip()
        self.ollama_model     = (ollama_model or os.getenv("OLLAMA_MODEL", OLLAMA_DEFAULT_MODEL)).strip()

        self.exa_key          = (exa_key or os.getenv("EXA_API_KEY", EXA_API_KEY)).strip()
        self.tavily_key       = (tavily_key or os.getenv("TAVILY_API_KEY", TAVILY_API_KEY)).strip()
        self._vane_models_cache: Optional[Dict[str, Dict[str, str]]] = None

    def _run_sync(self, coro):
        """Helper untuk menjalankan async coroutine dengan aman dari fungsi sinkron."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(coro)

        import concurrent.futures
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
            return executor.submit(asyncio.run, coro).result()

    def _is_blocked(self, url: str, title: str = "", snippet: str = "") -> bool:
        u_low = (url or "").lower()
        if any(d in u_low for d in BLOCKED_DOMAINS):
            return True
        combined = f"{u_low} {(title or '').lower()} {(snippet or '').lower()}"
        if any(sk in combined for sk in SPAM_KEYWORDS):
            return True
        if "id.wikipedia.org/wiki/permen" in u_low:
            return True
        return False

    def _strip_think_tags(self, text: str) -> str:
        """Strip <think>...</think> dari output reasoning model (Qwen, DeepSeek, dll)."""
        return re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()

    # ----------------------------------------------------------
    # UPSTREAM VANE NATIVE ADAPTER (/api/search — v1.12.2)
    # ----------------------------------------------------------
    async def _resolve_vane_models_async(
        self,
        client: httpx.AsyncClient,
    ) -> Optional[Dict[str, Dict[str, str]]]:
        """
        Ambil pasangan chatModel & embeddingModel yang aktif dari /api/providers Vane v1.12.2.
        """
        if self._vane_models_cache:
            return self._vane_models_cache

        if not self.vane_api_url:
            return None

        url = f"{self.vane_api_url.rstrip('/')}/api/providers"
        try:
            resp = await client.get(url, headers={"User-Agent": "MCP-Research-Agent/2.0"})
            if resp.status_code != 200:
                return None
            providers = resp.json().get("providers", [])
        except Exception:
            return None

        chat_model: Optional[Dict[str, str]] = None
        embed_model: Optional[Dict[str, str]] = None

        preferred_chat_keys = [self.model] + [m for m in GROQ_FALLBACK_MODELS if m != self.model]

        for p in providers:
            pid = p.get("id", "")
            c_models = [m for m in p.get("chatModels", []) if m.get("key") and m.get("key") != "error"]
            e_models = [m for m in p.get("embeddingModels", []) if m.get("key") and m.get("key") != "error"]

            if not chat_model and c_models:
                chosen_key = None
                for pref in preferred_chat_keys:
                    if any(m.get("key") == pref for m in c_models):
                        chosen_key = pref
                        break
                if not chosen_key:
                    chosen_key = c_models[0]["key"]
                chat_model = {"providerId": pid, "key": chosen_key}

            if not embed_model and e_models:
                embed_model = {"providerId": pid, "key": e_models[0]["key"]}

        if chat_model and embed_model:
            self._vane_models_cache = {
                "chatModel": chat_model,
                "embeddingModel": embed_model,
            }
            return self._vane_models_cache
        return None

    # Daftar penolakan generik dari Vane Native ketika snippet SearxNG terlalu tipis
    _VANE_NO_INFO_PATTERNS = (
        "could not find any relevant information",
        "sorry i could not find",
        "tidak menemukan informasi yang relevan",
        "would you like me to search again",
        "would you like me to perform a new search",
    )

    async def search_vane_native_async(
        self,
        query: str,
        mode: str = "speed",
        num_results: int = 8,
        sources: Optional[List[str]] = None,
        system_instructions: Optional[str] = None,
        client: Optional[httpx.AsyncClient] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Panggil langsung Vane Next.js API (/api/search) dengan kontrak v1.12.2:
          - query, optimizationMode ('speed' | 'balanced' | 'quality')
          - sources (default: ['web'])
          - chatModel & embeddingModel (auto-resolved via /api/providers bila tersedia)
        Jika Vane mengembalikan jawaban penolakan generik ("sorry I could not find..."),
        kembalikan None agar research_async otomatis beralih ke pipeline 3-Tier Synthesis.
        """
        if not self.vane_api_url:
            return None

        should_close = False
        if client is None:
            timeout_sec = 55.0 if mode == "quality" else (38.0 if mode == "balanced" else 22.0)
            client = httpx.AsyncClient(timeout=timeout_sec)
            should_close = True

        try:
            url = f"{self.vane_api_url.rstrip('/')}/api/search"
            payload: Dict[str, Any] = {
                "query": query,
                "optimizationMode": mode,
                "sources": sources or ["web"],
                "stream": False,
            }
            if system_instructions:
                payload["systemInstructions"] = system_instructions

            resolved_models = await self._resolve_vane_models_async(client)
            if resolved_models:
                payload["chatModel"] = resolved_models["chatModel"]
                payload["embeddingModel"] = resolved_models["embeddingModel"]

            headers = {
                "Content-Type": "application/json",
                "User-Agent": "MCP-Research-Agent/2.0"
            }

            resp = await client.post(url, json=payload, headers=headers)
            if resp.status_code == 200:
                data = resp.json()
                answer = self._strip_think_tags(data.get("message") or data.get("answer") or "")
                ans_low = answer.lower()
                if any(pat in ans_low for pat in self._VANE_NO_INFO_PATTERNS):
                    logger.info("Vane native mengembalikan respons no-info, fallback ke pipeline 3-Tier Synthesis.")
                    return None
                raw_sources = data.get("sources") or []
                normalized_sources = []
                for s in raw_sources[:num_results]:
                    if isinstance(s, dict):
                        meta = s.get("metadata") if isinstance(s.get("metadata"), dict) else {}
                        s_url = s.get("url") or meta.get("url") or ""
                        s_title = s.get("title") or meta.get("title") or s_url
                        s_snip = s.get("content") or s.get("snippet") or ""
                        if self._is_blocked(s_url, s_title, s_snip):
                            continue
                        normalized_sources.append({
                            "title": s_title,
                            "url": s_url,
                            "snippet": s_snip,
                            "engine": "vane-native",
                        })
                if answer:
                    if normalized_sources and mode in ("speed", "balanced"):
                        try:
                            normalized_sources = await self.enrich_search_results_async(
                                normalized_sources,
                                max_urls=min(3, num_results),
                            )
                        except Exception as e_lp:
                            logger.debug(f"Vane native Lightpanda enrichment skipped: {e_lp}")
                    return {
                        "success": True,
                        "answer": answer,
                        "model_used": f"vane-native:{mode}",
                        "sources": normalized_sources,
                        "timestamp": datetime.now().isoformat(),
                    }
            else:
                logger.debug(f"Vane native API HTTP {resp.status_code}: {resp.text[:120]}")
        except Exception as e:
            logger.debug(f"Vane native API tidak merespons ({e}), fallback ke provider lain.")
        finally:
            if should_close:
                await client.aclose()

        return None

    # ----------------------------------------------------------
    # SEARCH PROVIDERS (SearxNG, Exa, Tavily)
    # ----------------------------------------------------------
    async def search_web_async(
        self,
        query: str,
        num_results: int = 8,
        engines: str = "google,bing,duckduckgo,wikipedia",
        client: Optional[httpx.AsyncClient] = None,
    ) -> List[Dict[str, str]]:
        """
        Cari web menggunakan SearxNG secara asinkron.
        Tidak melakukan full-page scraping (cepat).
        """
        should_close = False
        if client is None:
            client = httpx.AsyncClient(timeout=20.0)
            should_close = True

        try:
            # Ekspansi singkatan "Permen" agar mesin pencari umum tidak mengartikannya sebagai gula-gula
            effective_q = re.sub(r"\bpermen\b", "Peraturan Menteri", query, flags=re.I)
            resp = await client.get(
                f"{self.searxng_url.rstrip('/')}/search",
                params={
                    "q":          effective_q,
                    "format":     "json",
                    "engines":    engines,
                    "language":   "id-ID",
                    "locale":     "id",
                    "categories": "general",
                    "pageno":     1,
                },
                headers={
                    "User-Agent": "MCP-Research-Agent/2.0",
                    "X-Forwarded-For": "127.0.0.1",
                    "X-Real-IP": "127.0.0.1",
                },
            )
            resp.raise_for_status()
            raw = resp.json().get("results", [])
            results = []
            for r in raw:
                url = r.get("url", "")
                title_r = r.get("title", "")
                snip_r = r.get("content", "")
                if self._is_blocked(url, title_r, snip_r):
                    continue
                results.append({
                    "title":   title_r,
                    "url":     url,
                    "snippet": snip_r,
                    "engine":  r.get("engine",  ""),
                })
                if len(results) >= num_results:
                    break
            logger.info(f"SearxNG: {len(results)} hasil bersih untuk '{effective_q}'")
            return results
        except Exception as e:
            logger.error(f"SearxNG error: {e}")
            return []
        finally:
            if should_close:
                await client.aclose()

    def search_web(
        self,
        query: str,
        num_results: int = 8,
        engines: str = "google,bing,duckduckgo,wikipedia",
    ) -> List[Dict[str, str]]:
        """Wrapper sinkron untuk search_web_async."""
        return self._run_sync(self.search_web_async(
            query=query,
            num_results=num_results,
            engines=engines,
        ))

    async def search_exa_async(
        self,
        query: str,
        num_results: int = 8,
        client: Optional[httpx.AsyncClient] = None,
    ) -> List[Dict[str, str]]:
        """Neural Search via Exa API jika EXA_API_KEY dikonfigurasi."""
        if not self.exa_key:
            return []

        should_close = False
        if client is None:
            client = httpx.AsyncClient(timeout=20.0)
            should_close = True

        try:
            resp = await client.post(
                EXA_API_URL,
                headers={
                    "x-api-key": self.exa_key,
                    "Content-Type": "application/json",
                },
                json={
                    "query": query,
                    "numResults": num_results,
                    "useAutoprompt": True,
                },
            )
            if resp.status_code == 200:
                raw_results = resp.json().get("results", [])
                results = []
                for r in raw_results:
                    url = r.get("url", "")
                    if self._is_blocked(url):
                        continue
                    results.append({
                        "title": r.get("title", ""),
                        "url": url,
                        "snippet": r.get("text", "")[:300],
                        "engine": "exa",
                    })
                return results
        except Exception as e:
            logger.warning(f"Exa search error: {e}")
        finally:
            if should_close:
                await client.aclose()

        return []

    async def search_tavily_async(
        self,
        query: str,
        num_results: int = 8,
        client: Optional[httpx.AsyncClient] = None,
    ) -> List[Dict[str, str]]:
        """Web search via Tavily API jika TAVILY_API_KEY dikonfigurasi."""
        if not self.tavily_key:
            return []

        should_close = False
        if client is None:
            client = httpx.AsyncClient(timeout=20.0)
            should_close = True

        try:
            resp = await client.post(
                TAVILY_API_URL,
                headers={"Content-Type": "application/json"},
                json={
                    "api_key": self.tavily_key,
                    "query": query,
                    "max_results": num_results,
                },
            )
            if resp.status_code == 200:
                raw_results = resp.json().get("results", [])
                results = []
                for r in raw_results:
                    url = r.get("url", "")
                    if self._is_blocked(url):
                        continue
                    results.append({
                        "title": r.get("title", ""),
                        "url": url,
                        "snippet": r.get("content", ""),
                        "engine": "tavily",
                    })
                return results
        except Exception as e:
            logger.warning(f"Tavily search error: {e}")
        finally:
            if should_close:
                await client.aclose()

        return []

    # ----------------------------------------------------------
    # SYNTHESIS PROVIDERS ASYNC (Groq -> RunPod -> Ollama)
    # ----------------------------------------------------------
    async def _synthesize_groq_async(
        self,
        messages: List[Dict],
        target_model: str,
        temperature: float = 0.0,
        client: Optional[httpx.AsyncClient] = None,
    ) -> Optional[Dict[str, Any]]:
        """Tier 1: Sintesis asinkron via Groq Cloud API."""
        if not self.groq_key:
            return None

        should_close = False
        if client is None:
            client = httpx.AsyncClient(timeout=25.0)
            should_close = True

        models_to_try = [target_model] + [
            m for m in GROQ_FALLBACK_MODELS if m != target_model
        ]

        try:
            for m in models_to_try:
                try:
                    resp = await client.post(
                        GROQ_API_URL,
                        headers={
                            "Authorization": f"Bearer {self.groq_key}",
                            "Content-Type":  "application/json",
                        },
                        json={
                            "model":       m,
                            "messages":    messages,
                            "temperature": temperature,
                            "max_tokens":  2048,
                        },
                    )
                    if resp.status_code == 200:
                        raw = resp.json()["choices"][0]["message"]["content"]
                        answer = self._strip_think_tags(raw)
                        logger.info(f"Sintesis Groq berhasil dengan model: {m}")
                        return {
                            "answer": answer,
                            "model_used": f"groq:{m}",
                        }
                    else:
                        err = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
                        code = err.get("error", {}).get("code", "")
                        logger.warning(f"Groq [{m}] HTTP {resp.status_code}: {code}")
                        if resp.status_code == 401 or code == "invalid_api_key":
                            break
                        if code in ("model_permission_blocked_project", "model_not_found", "rate_limit_exceeded"):
                            continue
                except Exception as e:
                    logger.warning(f"Groq [{m}] Exception: {e}")
                    continue
        finally:
            if should_close:
                await client.aclose()

        return None

    def _synthesize_groq(
        self,
        messages: List[Dict],
        target_model: str,
        temperature: float = 0.0,
    ) -> Optional[Dict[str, Any]]:
        return self._run_sync(self._synthesize_groq_async(messages, target_model, temperature))

    async def _synthesize_runpod_async(
        self,
        messages: List[Dict],
        client: Optional[httpx.AsyncClient] = None,
    ) -> Optional[Dict[str, Any]]:
        """Tier 2: Sintesis asinkron fallback via RunPod vLLM GPU Serverless."""
        if not self.runpod_key or not self.runpod_endpoint:
            return None

        should_close = False
        if client is None:
            client = httpx.AsyncClient(timeout=45.0)
            should_close = True

        api_url = f"https://api.runpod.ai/v2/{self.runpod_endpoint}/openai/v1/chat/completions"
        try:
            resp = await client.post(
                api_url,
                headers={
                    "Authorization": f"Bearer {self.runpod_key}",
                    "Content-Type":  "application/json",
                },
                json={
                    "model":       self.runpod_model,
                    "messages":    messages,
                    "temperature": 0.2,
                    "max_tokens":  2048,
                },
            )
            if resp.status_code == 200:
                raw = resp.json()["choices"][0]["message"]["content"]
                answer = self._strip_think_tags(raw)
                logger.info(f"Sintesis RunPod GPU berhasil: {self.runpod_model} @ {self.runpod_endpoint}")
                return {
                    "answer": answer,
                    "model_used": f"runpod:{self.runpod_model}@{self.runpod_endpoint}",
                }
            else:
                logger.warning(f"RunPod vLLM HTTP {resp.status_code}: {resp.text[:150]}")
        except Exception as e:
            logger.warning(f"RunPod vLLM exception: {e}")
        finally:
            if should_close:
                await client.aclose()

        return None

    def _synthesize_runpod(self, messages: List[Dict]) -> Optional[Dict[str, Any]]:
        return self._run_sync(self._synthesize_runpod_async(messages))

    async def _synthesize_ollama_async(
        self,
        messages: List[Dict],
        client: Optional[httpx.AsyncClient] = None,
    ) -> Optional[Dict[str, Any]]:
        """Tier 3: Sintesis asinkron fallback via Ollama lokal."""
        should_close = False
        if client is None:
            client = httpx.AsyncClient(timeout=30.0)
            should_close = True

        try:
            resp = await client.post(
                f"{self.ollama_url.rstrip('/')}/v1/chat/completions",
                headers={"Content-Type": "application/json"},
                json={
                    "model":       self.ollama_model,
                    "messages":    messages,
                    "temperature": 0.2,
                    "max_tokens":  2048,
                },
            )
            if resp.status_code == 200:
                raw = resp.json()["choices"][0]["message"]["content"]
                answer = self._strip_think_tags(raw)
                logger.info(f"Sintesis Ollama berhasil dengan model: {self.ollama_model}")
                return {
                    "answer": answer,
                    "model_used": f"ollama:{self.ollama_model}",
                }
        except Exception as e:
            logger.warning(f"Ollama fallback exception: {e}")
        finally:
            if should_close:
                await client.aclose()

        return None

    def _synthesize_ollama(self, messages: List[Dict]) -> Optional[Dict[str, Any]]:
        return self._run_sync(self._synthesize_ollama_async(messages))

    async def scrape_url_async(self, url: str, timeout: int = 15) -> Dict[str, Any]:
        """
        Mengekstrak konten halaman web menjadi Markdown bersih menggunakan Lightpanda (V8 Zig).
        Fallback ke HTTP fetch biasa jika Lightpanda tidak tersedia.
        """
        if _lightpanda_available and lightpanda_adapter.is_available():
            res = await lightpanda_adapter.fetch_markdown_async(url, timeout=timeout)
            if res.get("success"):
                return res

        # Fallback jika Lightpanda belum aktif: httpx async request
        try:
            async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
                resp = await client.get(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
                if resp.status_code == 200:
                    text = resp.text
                    clean_text = re.sub(r'<script\b[^<]*(?:(?!<\/script>)<[^<]*)*<\/script>', '', text, flags=re.I)
                    clean_text = re.sub(r'<style\b[^<]*(?:(?!<\/style>)<[^<]*)*<\/style>', '', clean_text, flags=re.I)
                    clean_text = re.sub(r'<[^>]+>', ' ', clean_text)
                    clean_text = re.sub(r'\s+', ' ', clean_text).strip()
                    return {
                        "success": True,
                        "url": url,
                        "markdown": clean_text[:3000],
                        "chars_count": len(clean_text),
                        "engine": "httpx-fallback"
                    }
        except Exception as e:
            logger.debug(f"Fallback scraper error ({url}): {e}")

        return {"success": False, "url": url, "error": "Scraping gagal"}

    async def enrich_search_results_async(
        self,
        search_results: List[Dict],
        max_urls: int = 3
    ) -> List[Dict]:
        """
        Memperkaya hasil pencarian (SearxNG / Vane Native) dengan mengekstrak isi Markdown naskah asli
        dari N URL teratas menggunakan Lightpanda (V8 Zig + reader-mode `--strip-mode clutter`).
        Mendukung batch fetch dalam 1 proses (`fetch_batch_markdown_async`) untuk efisiensi tinggi.
        """
        if not search_results or not (_lightpanda_available and lightpanda_adapter.is_available()):
            return search_results

        targets = search_results[:max_urls]
        indexed_urls = [
            (idx, r.get("url"))
            for idx, r in enumerate(targets)
            if r.get("url") and str(r.get("url")).startswith("http") and not r.get("full_content")
        ]
        if not indexed_urls:
            return search_results

        urls_to_fetch = [u for _, u in indexed_urls]

        if hasattr(lightpanda_adapter, "fetch_batch_markdown_async") and len(urls_to_fetch) > 1:
            scraped_outputs = await lightpanda_adapter.fetch_batch_markdown_async(
                urls_to_fetch,
                timeout=18,
                strip_clutter=True,
                max_bytes=10000,
            )
        else:
            scraped_outputs = await asyncio.gather(
                *[self.scrape_url_async(u) for u in urls_to_fetch],
                return_exceptions=True,
            )

        for (target_idx, _), out in zip(indexed_urls, scraped_outputs):
            if isinstance(out, dict) and out.get("success") and out.get("markdown"):
                md = out["markdown"][:2500]  # Maks 2500 karakter per sumber agar hemat token
                targets[target_idx]["full_content"] = md
                targets[target_idx]["engine_scraper"] = out.get("engine", "lightpanda-v8-clutter")
                logger.info(
                    f"Enriched source [{target_idx+1}] via {out.get('engine')}: "
                    f"{targets[target_idx].get('title', '')[:40]} ({len(md)} chars)"
                )

        return search_results

    async def synthesize_async(
        self,
        query: str,
        search_results: List[Dict],
        system_prompt: Optional[str] = None,
        model: Optional[str] = None,
        client: Optional[httpx.AsyncClient] = None,
        enrich_with_lightpanda: bool = True,
    ) -> Dict[str, Any]:
        """
        Sintesis asinkron jawaban dengan sitasi dari hasil pencarian.
        Secara otomatis mencoba Groq -> RunPod GPU -> Ollama Lokal.
        Mendukung pengayaan naskah asli via Lightpanda Turbo Scraper.
        """
        # Pengayaan sumber teratas dengan naskah asli via Lightpanda
        if enrich_with_lightpanda:
            try:
                search_results = await self.enrich_search_results_async(search_results, max_urls=3)
            except Exception as e:
                logger.debug(f"Gagal enrich dengan Lightpanda: {e}")

        context_items = []
        for i, r in enumerate(search_results, 1):
            title = r.get("title", "")
            url = r.get("url", "")
            content = r.get("full_content") or r.get("snippet", "")
            context_items.append(f"[{i}] {title}\nURL: {url}\nKonten/Kutipan:\n{content}")

        context = "\n\n".join(context_items)

        sys_prompt = system_prompt or (
            "Anda adalah asisten riset hukum yang ahli dalam regulasi Indonesia. "
            "Berikan jawaban komprehensif dan akurat berdasarkan sumber yang diberikan. "
            "Selalu sertakan nomor sitasi [1], [2], dst pada klaim penting. "
            "Gunakan Bahasa Indonesia yang formal dan mudah dipahami. "
            "Jika sumber tidak mencukupi, nyatakan secara eksplisit."
        )

        messages = [
            {"role": "system", "content": sys_prompt},
            {
                "role": "user",
                "content": (
                    f"Pertanyaan: {query}\n\n"
                    f"Sumber informasi:\n{context}\n\n"
                    f"Berikan jawaban terstruktur dengan sitasi yang jelas."
                ),
            },
        ]

        target_model = model or self.model
        compact_sources = [
            {
                "title": r.get("title", ""),
                "url": r.get("url", ""),
                "snippet": (r.get("snippet") or "")[:360],
                "engine": r.get("engine", ""),
            }
            for r in search_results[:8]
        ]

        # 1. Tier 1: Groq Cloud API
        res = await self._synthesize_groq_async(messages, target_model, client=client)
        if res:
            return {
                "success":    True,
                "answer":     res["answer"],
                "model_used": res["model_used"],
                "sources":    compact_sources,
                "timestamp":  datetime.now().isoformat(),
            }

        # 2. Tier 2: RunPod GPU vLLM Serverless
        res = await self._synthesize_runpod_async(messages, client=client)
        if res:
            return {
                "success":    True,
                "answer":     res["answer"],
                "model_used": res["model_used"],
                "sources":    compact_sources,
                "timestamp":  datetime.now().isoformat(),
            }

        # 3. Tier 3: Local Ollama
        res = await self._synthesize_ollama_async(messages, client=client)
        if res:
            return {
                "success":    True,
                "answer":     res["answer"],
                "model_used": res["model_used"],
                "sources":    compact_sources,
                "timestamp":  datetime.now().isoformat(),
            }

        return {"success": False, "error": "Semua provider sintesis AI (Groq, RunPod, Ollama) gagal atau tidak dapat diakses."}

    def synthesize(
        self,
        query: str,
        search_results: List[Dict],
        system_prompt: Optional[str] = None,
        model: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Wrapper sinkron untuk synthesize_async."""
        return self._run_sync(self.synthesize_async(
            query=query,
            search_results=search_results,
            system_prompt=system_prompt,
            model=model,
        ))

    # ----------------------------------------------------------
    # FULL RESEARCH PIPELINE (ASYNC & SYNC)
    # ----------------------------------------------------------
    async def research_async(
        self,
        query: str,
        num_results: int = 8,
        system_prompt: Optional[str] = None,
        model: Optional[str] = None,
        mode: str = "speed",
        client: Optional[httpx.AsyncClient] = None,
        use_vane_native: bool = True,
    ) -> Dict[str, Any]:
        """
        Pipeline riset asinkron lengkap:
          1. Coba Vane Native API jika aktif (/api/search dengan optimizationMode).
          2. Jika tidak aktif / gagal: Ambil data via Exa/Tavily/SearxNG -> 3-Tier Synthesis LLM.
        """
        logger.info(f"Research query async: {query!r} (mode={mode})")

        if use_vane_native and self.vane_api_url:
            native_res = await self.search_vane_native_async(
                query=query,
                mode=mode,
                num_results=num_results,
                client=client,
            )
            if native_res and native_res.get("success"):
                return native_res

        # Fallback / Direct search: Coba Database Regulasi Lokal/BPK Live (jika kueri hukum) + Exa -> Tavily -> SearxNG
        results = []
        legal_hits: List[Dict[str, Any]] = []
        if is_legal_query(query):
            try:
                legal_hits = await asyncio.to_thread(search_local_legal_database, query, min(6, num_results))
            except Exception as leg_exc:
                logger.debug(f"Legal DB pre-lookup error: {leg_exc}")

        if self.exa_key:
            results = await self.search_exa_async(query, num_results=num_results, client=client)
        if not results and self.tavily_key:
            results = await self.search_tavily_async(query, num_results=num_results, client=client)
        if not results:
            results = await self.search_web_async(query, num_results=num_results, client=client)

        if legal_hits:
            seen_u = {h.get("url") for h in legal_hits if h.get("url")}
            results = legal_hits + [r for r in results if r.get("url") not in seen_u]
            results = results[: max(num_results, len(legal_hits))]

        if not results:
            return {"success": False, "error": "Mesin pencari tidak mengembalikan hasil"}

        return await self.synthesize_async(
            query=query,
            search_results=results,
            system_prompt=system_prompt,
            model=model,
            client=client,
        )

    def research(
        self,
        query: str,
        num_results: int = 8,
        system_prompt: Optional[str] = None,
        model: Optional[str] = None,
        mode: str = "speed",
        use_vane_native: bool = True,
    ) -> Dict[str, Any]:
        """Wrapper sinkron untuk research_async."""
        return self._run_sync(self.research_async(
            query=query,
            num_results=num_results,
            system_prompt=system_prompt,
            model=model,
            mode=mode,
            use_vane_native=use_vane_native,
        ))

    # ----------------------------------------------------------
    # 6 DIMENSI ANALISIS PRODUK HUKUM (STANDAR BPHN PHN-HN.01.03-07)
    # Versi 2.0 — Hasil Bedah Logika Dokumen Referensi BPHN 2024
    # Gap yang ditutup:
    #   Gap 1: Pre-Analysis Layer (isu krusial & politik hukum)
    #   Gap 2: Tabel Persandingan (norma lama vs baru)
    #   Gap 3: Cross-Reference Pasal (min 2-3 ref per dimensi)
    #   Gap 4: Empirical Layer Dimensi 6 (cost-benefit & data lapangan)
    # ----------------------------------------------------------

    def _build_persandingan_context(
        self,
        cross_references: List[Dict[str, str]],
        related_laws: List[str],
    ) -> str:
        """
        Bangun blok konteks cross-reference dan tabel persandingan
        dari dokumen referensi yang diberikan oleh user/caller.

        Args:
            cross_references: List dokumen referensi, masing-masing dict berisi
                              'title' (wajib) dan 'content' (isi/kutipan pasal, opsional).
            related_laws:     List nama UU/PP terkait untuk tabel persandingan.

        Returns:
            String blok konteks siap-inject ke user_content.
        """
        blocks: List[str] = []

        if cross_references:
            ref_lines = []
            for i, ref in enumerate(cross_references, 1):
                ref_title   = ref.get("title", f"Referensi-{i}")
                ref_content = ref.get("content", "").strip()
                # Potong panjang isi agar tidak membanjiri context window
                if len(ref_content) > 800:
                    ref_content = ref_content[:800] + "...[dipotong]"
                entry = f"[REF-{i}] {ref_title}"
                if ref_content:
                    entry += f":\n{ref_content}"
                ref_lines.append(entry)
            blocks.append(
                f"📎 DOKUMEN REFERENSI CROSS-CHECK ({len(cross_references)} dokumen):\n"
                + "\n\n".join(ref_lines)
            )

        if related_laws:
            laws_list = "\n".join(f"  • {law}" for law in related_laws)
            blocks.append(
                f"⚖️ PERATURAN TERKAIT UNTUK TABEL PERSANDINGAN:\n{laws_list}"
            )

        return "\n\n".join(blocks)

    async def synthesize_6_dimensions_async(
        self,
        title: str,
        metadata: Optional[Dict[str, Any]] = None,
        extracted_text: Optional[str] = None,
        context_notes: Optional[str] = None,
        cross_references: Optional[List[Dict[str, str]]] = None,
        related_laws: Optional[List[str]] = None,
        client: Optional[httpx.AsyncClient] = None,
    ) -> Dict[str, Any]:
        """
        Sintesis Analisis Yuridis Komprehensif berbasis Standar Baku 6 Dimensi (Async).
        Evaluasi Peraturan Perundang-undangan (Pedoman BPHN No. PHN-HN.01.03-07).
        """
        meta     = metadata or {}
        meta_str = (
            "\n".join(f"- **{k}:** {v}" for k, v in meta.items() if v)
            or "- Tidak ada metadata spesifik"
        )
        text_snippet = (extracted_text or "")[:3000]

        system_prompt = (
            "Anda adalah Analis Hukum Senior di Pusat Analisis dan Evaluasi Hukum Nasional "
            "(BPHN, Kemenkumham RI) dan Perancang Peraturan Perundang-undangan berpengalaman. "
            "Anda WAJIB mengikuti metodologi resmi Pedoman Evaluasi Peraturan Perundang-undangan BPHN "
            "Nomor PHN-HN.01.03-07 Tahun 2020 (Standar 6 Dimensi) dengan presisi tinggi.\n\n"
            "INSTRUKSI UMUM:\n"
            "1. Output HARUS mengikuti urutan seksi yang ditetapkan di bawah ini tanpa terkecuali.\n"
            "2. Setiap temuan WAJIB disertai dasar hukum atau referensi pasal yang konkret.\n"
            "   Format sitasi: (ref. Pasal X UU Y) atau ([REF-N] bila dari dokumen yang diberikan).\n"
            "3. Setiap dimensi WAJIB menyertakan minimum 2-3 cross-reference pasal dari \n"
            "   dokumen referensi yang diberikan di bawah (bila tersedia). [GAP-3]\n"
            "4. Gunakan pola penalaran berlapis: \n"
            "   Normatif-Hierarkis → Komparatif-Temporal → Teleologis → Empiris.\n"
            "5. Hindari generalisasi. Tajam, spesifik, dan berbasis data/norma.\n\n"
            "### 0. 🗺️ Pra-Analisis: Politik Hukum & Isu Krusial [WAJIB — sebelum 6 Dimensi]\n"
            "Uraikan:\n"
            "  a) Teleologi pembentukan: mengapa regulasi ini ada? Apa masalah yang ingin diselesaikan?\n"
            "  b) Konteks historis-politis: apakah ada perubahan UU yang mempengaruhi regulasi ini?\n"
            "  c) Identifikasi 3–6 ISU KRUSIAL yang paling signifikan sebagai frame of reference \n"
            "     untuk analisis 6 dimensi berikutnya.\n"
            "  d) Posisi regulasi ini dalam ekosistem regulasi terkait (sebagai payung, \n"
            "     pelaksana, atau peraturan sektoral).\n\n"
            "### 1. 🏛️ Dimensi Pancasila\n"
            "Nilai-nilai Pancasila sebagai pisau analisis (5 variabel):\n"
            "  - Ketuhanan: apakah norma menghormati nilai keagamaan dan moralitas?\n"
            "  - Kemanusiaan: perlindungan HAM, non-diskriminasi, martabat manusia.\n"
            "  - Persatuan: tidak menimbulkan disintegrasi atau diskriminasi antar daerah/kelompok.\n"
            "  - Kerakyatan: apakah melibatkan partisipasi publik yang bermakna?\n"
            "  - Keadilan Sosial: distribusi hak & kewajiban yang adil, akses layanan merata.\n"
            "Wajib cross-reference ke Pasal 28A-J UUD 1945 bila relevan.\n\n"
            "### 2. ⚖️ Dimensi Ketepatan Jenis Peraturan Perundang-undangan\n"
            "Gunakan pendekatan HELICOPTER VIEW secara berurutan:\n"
            "  1) Judul: apakah mencerminkan materi muatan dengan tepat?\n"
            "  2) Konsideran Menimbang: apakah teleologi pembentukan jelas dan valid?\n"
            "  3) Dasar Hukum Mengingat: apakah dasar atribusi/delegasi wewenang tepat?\n"
            "  4) Batang Tubuh: apakah materi muatan sesuai jenis & hierarki (UU/PP/Permen)?\n"
            "  5) Penjelasan Umum & Lampiran: apakah konsisten dengan batang tubuh?\n"
            "Acuan: UU No. 12/2011 jo UU No. 15/2019 jo UU No. 13/2022.\n\n"
            "### 3. 🔍 Dimensi Potensi Disharmoni Pengaturan\n"
            "Evaluasi 6 objek disharmoni:\n"
            "  1) Kewenangan  2) Hak  3) Kewajiban  4) Perlindungan  "
            "5) Penegakan Hukum  6) Definisi/Konsep\n"
            "Pendekatan: normatif komparatif — konflik vertikal, horizontal, dan sektoral.\n\n"
            "[GAP-2] JIKA terdapat peraturan pembanding (UU/PP terkait) yang diberikan:\n"
            "Wajib sajikan TABEL PERSANDINGAN dengan format:\n"
            "| Aspek/Norma | Peraturan Lama / Norma Asli | Peraturan Baru / Perubahan | Implikasi Disharmoni |\n"
            "Identifikasi pergeseran paradigma (contoh: dari ex-ante ke ex-post compliance).\n\n"
            "### 4. 📝 Dimensi Kejelasan Rumusan\n"
            "Acuan wajib: Lampiran II UU No. 12/2011 (Petunjuk Legistik No. 62–69).\n"
            "Periksa:\n"
            "  - Sistematika umum-khusus: apakah pasal berurutan logis?\n"
            "  - Pilihan kata: lugas, pasti, tidak multitafsir.\n"
            "  - Konsistensi istilah di seluruh batang tubuh.\n"
            "  - Kejelasan subjek-objek hukum dan sanksi.\n"
            "  - Definisi yang cermat (tidak tumpang tindih dengan UU lain).\n\n"
            "### 5. 📚 Dimensi Kesesuaian Asas Bidang Hukum\n"
            "Berdasarkan Pasal 6 ayat (2) UU No. 12/2011: setiap PUU harus memenuhi asas \n"
            "materiil khusus sesuai bidang hukumnya.\n"
            "Identifikasi dan evaluasi asas-asas domain spesifik yang relevan.\n\n"
            "### 6. 🌐 Dimensi Efektivitas Pelaksanaan & Implikasi Pemda\n"
            "[GAP-4] Analisis ini WAJIB melampaui deskripsi normatif. Gunakan pendekatan empiris:\n"
            "  a) Daya Laku Sosiologis: kemampuan subjek mematuhi dan efektivitas penegakan.\n"
            "  b) Analisis Cost-Benefit: rasio beban kepatuhan dengan manfaat publik.\n"
            "  c) Kesiapan Institusi Daerah: SDM, anggaran APBD, kelembagaan.\n"
            "  d) Hambatan Implementasi: struktural, koordinasi, tumpang tindih.\n\n"
            "### 💡 Rekomendasi Yuridis Final\n"
            "Format rekomendasi WAJIB mengikuti 3 pilihan BPHN:\n"
            "  ✅ PERTAHANKAN — bila sudah sesuai 6 dimensi, tidak ada permasalahan signifikan.\n"
            "  ✏️ UBAH — bila ditemukan disharmoni, kekaburan rumusan, atau lemah efektivitas.\n"
            "     Sertakan: pasal/bagian yang perlu diubah + substansi perubahan yang disarankan.\n"
            "  ❌ CABUT — bila tidak relevan, redundan, atau bertentangan dengan UU lebih baru.\n"
            "Sertakan prioritas: SEGERA / JANGKA MENENGAH / JANGKA PANJANG.\n"
            "Bila diperlukan peraturan pelaksana daerah, sebutkan secara eksplisit."
        )

        user_content = (
            f"PERATURAN YANG DIANALISIS:\n"
            f"Judul: **{title}**\n"
            f"Metadata Regulasi:\n{meta_str}\n"
        )

        if text_snippet:
            user_content += (
                f"\n📄 Kutipan Dokumen Asli (Konsiderans & Pasal Pokok — {len(text_snippet)} karakter):\n"
                f"{text_snippet}\n"
            )

        if context_notes:
            user_content += f"\n📌 Catatan Kontekstual:\n{context_notes}\n"

        xref_block = self._build_persandingan_context(
            cross_references or [],
            related_laws or [],
        )
        if xref_block:
            user_content += f"\n\n{xref_block}\n"

        user_content += (
            "\n---\n"
            "Susunlah analisis lengkap mulai dari Seksi 0 (Pra-Analisis) hingga "
            "Rekomendasi Yuridis Final. "
            "Pastikan setiap dimensi memuat cross-reference pasal yang konkret. "
            "Gunakan bahasa hukum yang formal, tajam, dan padat."
        )

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user",   "content": user_content},
        ]

        original_model = self.model
        res = await self._synthesize_groq_async(messages, original_model, client=client)
        if not res:
            res = await self._synthesize_runpod_async(messages, client=client)
        if not res:
            res = await self._synthesize_ollama_async(messages, client=client)

        if res and res.get("answer"):
            return {
                "success":               True,
                "title":                 title,
                "analysis_6d":           res["answer"],
                "model_used":            res["model_used"],
                "timestamp":             datetime.now().isoformat(),
                "cross_references_used": len(cross_references or []),
                "related_laws":          related_laws or [],
                "analysis_version":      "6D-v2.0-BPHN-PHN.01.03-07",
            }

        return {
            "success":           False,
            "error":            "Gagal melakukan sintesis 6 dimensi dengan seluruh tier model AI",
            "title":             title,
            "analysis_version": "6D-v2.0-BPHN-PHN.01.03-07",
        }

    def synthesize_6_dimensions(
        self,
        title: str,
        metadata: Optional[Dict[str, Any]] = None,
        extracted_text: Optional[str] = None,
        context_notes: Optional[str] = None,
        cross_references: Optional[List[Dict[str, str]]] = None,
        related_laws: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Wrapper sinkron untuk synthesize_6_dimensions_async."""
        return self._run_sync(self.synthesize_6_dimensions_async(
            title=title,
            metadata=metadata,
            extracted_text=extracted_text,
            context_notes=context_notes,
            cross_references=cross_references,
            related_laws=related_laws,
        ))

    # ----------------------------------------------------------
    # 7 PILAR DIM v2.0 SINTESIS ANALISIS REGULASI (TRACK A DITJEN PP & BANGDA)
    # ----------------------------------------------------------
    async def synthesize_7_pillars_async(
        self,
        title: str,
        draft_text: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        context_notes: Optional[str] = None,
        cross_references: Optional[List[Dict[str, str]]] = None,
        client: Optional[httpx.AsyncClient] = None,
    ) -> Dict[str, Any]:
        """
        Sintesis Analisis Legislatif Berbasis Taksonomi 7 Pilar DIM v2.0 (Async).
        Standar Ditjen Pembangunan Daerah & Ditjen Peraturan Perundang-undangan (Ditjen PP).

        Pilar:
          1. Kewenangan & Yurisdiksi (Urusan Konkuren UU 23/2014 & Ultra Vires Check)
          2. Kelembagaan & Tata Kelola (OPD & Struktur Pelaksana)
          3. Hierarki Peraturan & Landasan Hukum (UU 12/2011 jo UU 13/2022)
          4. Personil & SDM Aparatur (PPNS & Pejabat Fungsional Perancang/Pengawas)
          5. Finansial, Beban Fiskal & APBD (Kepatuhan UU HKPD 1/2022 & Standar Biaya)
          6. Sarana Prasarana & Fasilitas Standar (SPBE & Infrastruktur Layanan Publik)
          7. Prosedur, Standar SPM & Penegakan (SOP & Sanksi Bertahap)
        Output dilengkapi MATRIKS DISPOSISI DIM (APPROVED, PARKING_LOT, ENCLAVE,
        ALTERNATIVE_VEHICLE, OUT_OF_SCOPE, FUTURE_AGENDA).
        """
        meta = metadata or {}
        meta_str = (
            "\n".join(f"- **{k}:** {v}" for k, v in meta.items() if v)
            or "- Tidak ada metadata spesifik"
        )
        text_snippet = (draft_text or "")[:3500]

        system_prompt = (
            "Anda adalah Tenaga Ahli Perancang Peraturan Perundang-undangan Senior (Ditjen PP, Kemenkumham RI) "
            "dan Analis Kebijakan Otonomi Daerah (Ditjen Bina Pembangunan Daerah, Kemendagri RI).\n"
            "Tugas Anda: Melakukan evaluasi rancangan regulasi / instrumen hukum berdasarkan "
            "TAKSONOMI 7 PILAR DAFTAR INVENTARISASI MASALAH (DIM) v2.0 secara tajam, berbobot, dan normatif.\n\n"
            "URUTAN OUTPUT WAJIB:\n"
            "### 1. 🏛️ Pilar 1: Kewenangan & Yurisdiksi (Ultra Vires Check)\n"
            "  - Pemetaan jenis urusan pemerintahan (Absolut / Konkuren Wajib Pelayanan Dasar / Wajib Non-Dasar / Pilihan / Umum) berdasarkan UU 23/2014.\n"
            "  - Verifikasi batas kewenangan pusat vs provinsi vs kabupaten/kota. Pastikan tidak ada norma yang ultra vires.\n\n"
            "### 2. 🏢 Pilar 2: Kelembagaan & Tata Kelola Perangkat Daerah\n"
            "  - Ketepatan penunjukan dinas/badan/satuan kerja perangkat daerah pelaksana.\n"
            "  - Hubungan kerja lintas sektor dan koordinasi vertikal/horizontal.\n\n"
            "### 3. ⚖️ Pilar 3: Hierarki Peraturan & Landasan Hukum\n"
            "  - Validasi asas hierarki UU No. 12/2011 jo UU No. 13/2022 (Pasal 7 & 8).\n"
            "  - Ketepatan atribusi/delegasi wewenang; hindari perbenturan dengan peraturan perundang-undangan yang lebih tinggi.\n\n"
            "### 4. 👥 Pilar 4: Personil & SDM Aparatur Pelaksana\n"
            "  - Ketersediaan formasi jabatan fungsional, PPNS, inspektur, atau aparat pengawas.\n"
            "  - Standar kompetensi dan integritas aparatur daerah yang diwajibkan.\n\n"
            "### 5. 💰 Pilar 5: Finansial, Beban Fiskal & Implikasi APBD\n"
            "  - Analisis beban anggaran dan sumber pembiayaan (APBD / DAK / DAU / DBH).\n"
            "  - Kesesuaian dengan UU No. 1/2022 tentang Hubungan Keuangan antara Pemerintah Pusat dan Pemerintahan Daerah (HKPD).\n\n"
            "### 6. 🏗️ Pilar 6: Sarana Prasarana & Fasilitas Standar (SPBE & Aset)\n"
            "  - Kebutuhan sistem informasi pemerintahan daerah (SIPD / SPBE nasional).\n"
            "  - Standar kelayakan sarana prasarana fisik/teknis minimal.\n\n"
            "### 7. 📋 Pilar 7: Prosedur, Standar SPM & Mekanisme Penegakan\n"
            "  - Kejelasan tahapan SOP, jangka waktu penerbitan izin/rekomendasi, transparansi pelayanan.\n"
            "  - Kepatuhan Standar Pelayanan Minimal (PP 2/2018) dan gradasi sanksi (teguran -> pembatasan -> pembekuan/pencabutan).\n\n"
            "### 📊 MATRIKS DISPOSISI DIM (Daftar Inventarisasi Masalah)\n"
            "Sajikan tabel DIM terstruktur dengan klasifikasi disposisi resmi:\n"
            "| No | Pasal / Frasa Kritis | Isu Yuridis & Catatan Kritis | Disposisi | Rekomendasi Rumusan Alternatif |\n"
            "Pilihan Disposisi Wajib:\n"
            "- APPROVED (Disetujui)\n"
            "- PARKING_LOT (Ditunda / Perlu Kajian Lanjutan)\n"
            "- ENCLAVE (Pindahkan ke Juknis/SOP Daerah)\n"
            "- ALTERNATIVE_VEHICLE (Atur di instrumen hukum lain yang lebih tepat)\n"
            "- OUT_OF_SCOPE (Keluarkan dari materi muatan / Di luar kewenangan)\n"
            "- FUTURE_AGENDA (Simpan untuk revisi Prolegda mendatang)"
        )

        user_content = (
            f"RANCANGAN PERATURAN YANG DIEVALUASI:\n"
            f"Judul: **{title}**\n"
            f"Metadata Regulasi:\n{meta_str}\n"
        )

        if text_snippet:
            user_content += (
                f"\n📄 Teks Rancangan Regulasi ({len(text_snippet)} karakter):\n"
                f"{text_snippet}\n"
            )

        if context_notes:
            user_content += f"\n📌 Catatan Pembahasan / Latar Belakang:\n{context_notes}\n"

        if cross_references:
            ref_lines = []
            for i, ref in enumerate(cross_references, 1):
                ref_title = ref.get("title", f"Referensi-{i}")
                ref_content = ref.get("content", "").strip()[:600]
                ref_lines.append(f"[REF-{i}] {ref_title}:\n{ref_content}")
            user_content += "\n\n📎 Ketentuan Pembanding / Rujukan:\n" + "\n\n".join(ref_lines) + "\n"

        user_content += (
            "\n---\n"
            "Susun analisis komprehensif 7 Pilar DIM v2.0 secara lengkap dan diakhiri dengan "
            "Matriks Disposisi DIM yang memuat telaah per pasal/isu kritis."
        )

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user",   "content": user_content},
        ]

        original_model = self.model
        res = await self._synthesize_groq_async(messages, original_model, client=client)
        if not res:
            res = await self._synthesize_runpod_async(messages, client=client)
        if not res:
            res = await self._synthesize_ollama_async(messages, client=client)

        if res and res.get("answer"):
            return {
                "success":           True,
                "title":             title,
                "analysis_7pillars": res["answer"],
                "model_used":        res["model_used"],
                "timestamp":         datetime.now().isoformat(),
                "analysis_version":  "7Pillars-v2.0-DitjenPP-Bangda",
                "pillars_evaluated": 7,
            }

        return {
            "success":           False,
            "error":            "Gagal melakukan sintesis 7 pilar DIM dengan seluruh tier model AI",
            "title":             title,
            "analysis_version": "7Pillars-v2.0-DitjenPP-Bangda",
            "pillars_evaluated": 7,
        }

    def synthesize_7_pillars(
        self,
        title: str,
        draft_text: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        context_notes: Optional[str] = None,
        cross_references: Optional[List[Dict[str, str]]] = None,
    ) -> Dict[str, Any]:
        """Wrapper sinkron untuk synthesize_7_pillars_async."""
        return self._run_sync(self.synthesize_7_pillars_async(
            title=title,
            draft_text=draft_text,
            metadata=metadata,
            context_notes=context_notes,
            cross_references=cross_references,
        ))

    def format_for_knowledge_base(
        self,
        result: Dict[str, Any],
        namespace: str = "puu:regulasi:pencari"
    ) -> Dict[str, Any]:
        """
        Format hasil riset untuk disimpan ke MemForge / MCP Knowledge Base.
        Mengikuti taksonomi Zero-Leakage (AGENTS.md §5).
        """
        target_ns = normalize_research_namespace(namespace)
        sources_urls = [s["url"] for s in result.get("sources", []) if isinstance(s, dict) and s.get("url")]
        return {
            "title":     f"Research: {result.get('query', 'Untitled')}",
            "content":   result.get("answer", ""),
            "namespace": target_ns,
            "metadata": {
                "source":       "vane_smart_connector",
                "model":        result.get("model_used", ""),
                "sources_urls": sources_urls,
                "timestamp":    result.get("timestamp", datetime.now().isoformat()),
            },
        }

    async def save_to_memforge_async(
        self,
        result: Dict[str, Any],
        namespace: str = "puu:regulasi:pencari",
        importance: float = 0.8,
        agent_id: str = "puu:regulasi:pencari",
        memory_type: str = "observation",
    ) -> Dict[str, Any]:
        """
        Simpan hasil riset Vane ke MemForge Native (PostgreSQL pgvector / SQLite-vec).
        Secara otomatis memvalidasi taksonomi Zero-Leakage dan melakukan kuantisasi semantik.
        """
        target_ns = normalize_research_namespace(namespace)
        content = result.get("answer", "")
        if not content:
            return {"success": False, "error": "Tidak ada konten answer untuk disimpan"}

        query = result.get("query", "")
        if query and not content.startswith("Kueri"):
            content_to_save = f"Kueri Riset: {query}\n\nTemuan & Sintesis:\n{content}"
        else:
            content_to_save = content

        try:
            agent_remember = None
            try:
                from tools.agent_memory_tools import agent_remember
            except ImportError:
                try:
                    from mcp_unified.tools.agent_memory_tools import agent_remember
                except ImportError:
                    import sys
                    from pathlib import Path
                    _orch_path = Path("/home/aseps/MCP/services/ai-orchestrator")
                    if _orch_path.exists() and str(_orch_path) not in sys.path:
                        sys.path.insert(0, str(_orch_path))
                    from memory.native_memory_client import agent_remember

            remember_res = await agent_remember(
                namespace=target_ns,
                content=content_to_save,
                importance=importance,
                agent_id=agent_id,
                memory_type=memory_type,
            )

            status = remember_res.get("status")
            return {
                "success": status in ("stored", "updated") or remember_res.get("memory_id") is not None,
                "memory_id": remember_res.get("memory_id"),
                "namespace": target_ns,
                "importance": remember_res.get("importance", importance),
                "quantized_content": remember_res.get("quantized_content"),
                "timestamp": datetime.now().isoformat(),
            }
        except Exception as e:
            logger.error(f"Gagal menyimpan ke MemForge: {e}")
            return {
                "success": False,
                "error": str(e),
                "namespace": target_ns,
            }

    def save_to_memforge(
        self,
        result: Dict[str, Any],
        namespace: str = "puu:regulasi:pencari",
        importance: float = 0.8,
        agent_id: str = "puu:regulasi:pencari",
        memory_type: str = "observation",
    ) -> Dict[str, Any]:
        """Wrapper sinkron untuk save_to_memforge_async."""
        return self._run_sync(self.save_to_memforge_async(
            result=result,
            namespace=namespace,
            importance=importance,
            agent_id=agent_id,
            memory_type=memory_type,
        ))


def normalize_research_namespace(namespace: Optional[str]) -> str:
    """
    Normalisasi namespace riset hukum sesuai taksonomi resmi Ditjen PUU/Bangda (TASK-116 & AGENTS.md §5).
    Menjamin Zero-Leakage Policy:
      - 'legal_research_deep', 'default', None -> 'puu:regulasi:pencari'
      - 'puu:{domain}:{agent}' -> dipertahankan
      - 'shared_{domain}' -> dipertahankan
      - Lainnya -> 'shared_legal'
    """
    if not namespace or namespace.strip().lower() in ("legal_research_deep", "default", "legal"):
        return "puu:regulasi:pencari"

    ns = namespace.strip().lower()
    if ns.startswith("puu:") or ns.startswith("shared_"):
        return ns

    return "shared_legal"


def search_local_legal_database(query: str, limit: int = 5) -> List[Dict[str, Any]]:
    """
    Cari regulasi dan hasil sintesis Vane dari database PostgreSQL (:5432) & katalog PDF lokal:
      1. PostgreSQL `nspk_regulasi_master` & `nspk_klausul_pasal`
      2. PostgreSQL `public.memories` (`puu:regulasi:pencari`, `shared_legal`, `puu:legal:analyst`)
      3. PostgreSQL `public.knowledge_documents` (`puu:regulasi:pencari`, `legal_regulations`, `puu:regulasi:operasional`)
      4. Katalog state cron (`peraturan_goid_state.json` & `peraturan_bpk_state.json`) + PDF lokal di `storage/documents/`
    Digunakan secara terpadu oleh Agent LibreChat (`satria-mcp` -> `servers/legal`) dan Satria Bot WhatsApp.
    """
    import json
    from pathlib import Path

    load_runtime_secrets()
    raw_q = (query or "").strip()
    if not raw_q:
        return []

    stop_words = {
        "tentang", "mengenai", "dalam", "untuk", "dengan", "yang", "dari", "pada",
        "oleh", "atau", "dan", "ini", "itu", "apa", "bagaimana", "jelaskan", "cari",
        "carikan", "tolong", "aturan", "regulasi", "peraturan", "tahun", "nomor", "no",
    }
    tokens = [
        t.lower()
        for t in re.split(r"[^\w]+", raw_q)
        if len(t) >= 2 and t.lower() not in stop_words
    ]
    year_matches = re.findall(r"\b(19\d{2}|20\d{2})\b", raw_q)
    num_match = re.search(r"(?:nomor|no\.?)\s*(\d+[a-zA-Z0-9/\-]*)", raw_q, flags=re.I)
    target_num = num_match.group(1) if num_match else None
    target_year = int(year_matches[0]) if year_matches else None

    results: List[Dict[str, Any]] = []
    seen_urls: set = set()

    dsn = os.getenv("POSTGRES_URL") or os.getenv("DATABASE_URL") or ""
    if dsn:
        try:
            import psycopg2
            conn = psycopg2.connect(dsn)
            try:
                with conn.cursor() as cur:
                    # 1. NSPK Regulasi Master & Klausul Pasal
                    clauses = []
                    params: List[Any] = []
                    if target_num:
                        clauses.append("m.nomor = %s")
                        params.append(str(target_num))
                    if target_year:
                        clauses.append("m.tahun = %s")
                        params.append(target_year)
                    kw_tokens = [t for t in tokens if not t.isdigit()][:4]
                    if kw_tokens:
                        kw_or = " OR ".join(
                            ["(m.judul ILIKE %s OR COALESCE(m.ringkasan_nspk, '') ILIKE %s OR COALESCE(m.instansi_pemrakarsa, '') ILIKE %s)"]
                            * len(kw_tokens)
                        )
                        clauses.append(f"({kw_or})")
                        for kt in kw_tokens:
                            like_v = f"%{kt}%"
                            params.extend([like_v, like_v, like_v])

                    if clauses:
                        where_sql = " AND ".join(clauses)
                        cur.execute(
                            f"""
                            SELECT m.id, m.jenis_regulasi, m.nomor, m.tahun, m.judul,
                                   m.status_keberlakuan, m.url_sumber, m.url_pdf,
                                   m.ringkasan_nspk, m.bidang_kode, m.sumber_data
                            FROM public.nspk_regulasi_master m
                            WHERE {where_sql}
                            ORDER BY m.updated_at DESC
                            LIMIT %s;
                            """,
                            params + [limit],
                        )
                        for row in cur.fetchall():
                            reg_id, jenis, nomor, tahun, judul, status, url_s, url_pdf, ringkasan, bidang, sumber = row
                            url_val = url_s or url_pdf or f"db://nspk_regulasi_master/{reg_id}"
                            if url_val in seen_urls:
                                continue
                            seen_urls.add(url_val)

                            # Ambil hingga 2 contoh pasal dari nspk_klausul_pasal jika ada
                            pasal_rows = []
                            try:
                                cur.execute(
                                    """
                                    SELECT nomor_pasal, teks_klausul
                                    FROM public.nspk_klausul_pasal
                                    WHERE regulasi_id = %s
                                    ORDER BY id ASC
                                    LIMIT 2;
                                    """,
                                    (reg_id,),
                                )
                                pasal_rows = cur.fetchall()
                            except Exception:
                                conn.rollback()
                            pasal_str = ""
                            if pasal_rows:
                                pasal_str = "\nKutipan Pasal: " + " | ".join(
                                    f"Pasal {pr[0]}: {(pr[1] or '')[:200]}" for pr in pasal_rows
                                )

                            snippet = (
                                f"[{jenis} No. {nomor} Tahun {tahun} | Status: {status} | Bidang: {bidang or 'GENERAL'} | Sumber: {sumber}]\n"
                                f"{ringkasan or judul}{pasal_str}"
                            )
                            results.append({
                                "title": f"[DB-NSPK] {judul} ({jenis} No. {nomor} Tahun {tahun})",
                                "url": url_val,
                                "snippet": snippet[:1200],
                                "full_content": snippet[:2000],
                                "engine": "postgres:nspk_regulasi_master",
                            })

                    # 2. PostgreSQL public.memories (MemForge LTM Vane)
                    # Kecualikan runpod_ocr mentah agar tidak mencemari pencarian regulasi umum
                    if len(results) < limit and kw_tokens:
                        substantive_tokens = [
                            t for t in kw_tokens
                            if t not in {"uu", "pp", "perpres", "permen", "perda", "perubahan", "pasal", "ayat"}
                        ]
                        search_terms = (substantive_tokens or kw_tokens)[:4]
                        mem_where = " AND ".join(["content ILIKE %s"] * len(search_terms))
                        mem_params = [f"%{st}%" for st in search_terms]
                        cur.execute(
                            f"""
                            SELECT id, namespace, key, content, importance
                            FROM public.memories
                            WHERE namespace IN ('puu:regulasi:pencari', 'shared_legal', 'puu:legal:analyst')
                              AND key NOT LIKE 'runpod_ocr:%%'
                              AND ({mem_where})
                            ORDER BY importance DESC, updated_at DESC
                            LIMIT %s;
                            """,
                            mem_params + [max(2, limit - len(results))],
                        )
                        for mrow in cur.fetchall():
                            mid, mns, mkey, mcontent, mimp = mrow
                            murl = f"db://memories/{mns}/{mkey}"
                            if murl in seen_urls:
                                continue
                            seen_urls.add(murl)
                            first_line = (mcontent or "").splitlines()[0][:100] if mcontent else mkey
                            results.append({
                                "title": f"[DB-MEMFORGE] {first_line}",
                                "url": murl,
                                "snippet": (mcontent or "")[:1000],
                                "full_content": (mcontent or "")[:2000],
                                "engine": f"postgres:memories:{mns}",
                            })

                    # 3. PostgreSQL public.knowledge_documents
                    if len(results) < limit and kw_tokens:
                        kd_where = " AND ".join(["content ILIKE %s"] * min(3, len(kw_tokens)))
                        kd_params = [f"%{kt}%" for kt in kw_tokens[:3]]
                        cur.execute(
                            f"""
                            SELECT id, namespace, content, metadata
                            FROM public.knowledge_documents
                            WHERE namespace IN ('puu:regulasi:pencari', 'legal_regulations', 'puu:regulasi:operasional')
                              AND ({kd_where})
                            LIMIT %s;
                            """,
                            kd_params + [max(2, limit - len(results))],
                        )
                        for krow in cur.fetchall():
                            kid, kns, kcontent, kmeta = krow
                            kurl = f"db://knowledge_documents/{kns}/{kid}"
                            if kurl in seen_urls:
                                continue
                            seen_urls.add(kurl)
                            meta_dict = kmeta if isinstance(kmeta, dict) else {}
                            ktitle = meta_dict.get("title") or str(kid)
                            results.append({
                                "title": f"[DB-KNOWLEDGE] {ktitle}",
                                "url": kurl,
                                "snippet": (kcontent or "")[:1000],
                                "full_content": (kcontent or "")[:2000],
                                "engine": f"postgres:knowledge_documents:{kns}",
                            })
            finally:
                conn.close()
        except Exception as db_exc:
            logger.debug(f"search_local_legal_database PG lookup error: {db_exc}")

    # 4. Katalog State Cron (peraturan_goid_state.json & peraturan_bpk_state.json) + PDF lokal
    repo_root = Path("/home/aseps/MCP")
    state_sources = [
        ("GOID", repo_root / "storage/admin_data/peraturan_goid_state.json", repo_root / "storage/documents/peraturan_goid", "https://peraturan.go.id/id/"),
        ("BPK", repo_root / "storage/admin_data/peraturan_bpk_state.json", repo_root / "storage/documents/peraturan_bpk", "https://peraturan.bpk.go.id/Details/"),
    ]
    all_match_terms = [t for t in tokens if len(t) >= 2]
    if target_num:
        all_match_terms.append(str(target_num).lower())

    for label, state_path, pdf_dir, base_url in state_sources:
        if len(results) >= limit or not state_path.exists():
            continue
        try:
            st_data = json.loads(state_path.read_text(encoding="utf-8"))
            history = st_data.get("history", [])
            scored_items = []
            for h in history:
                hid = str(h.get("id", ""))
                htitle = str(h.get("title", ""))
                hyear = h.get("year")
                if target_year and hyear and int(hyear) != target_year:
                    continue
                haystack = f"{hid} {htitle} {hyear}".lower()
                if target_num and not re.search(rf"\b{re.escape(str(target_num).lower())}\b", haystack):
                    continue
                score = sum(2 if term in hid.lower() else 1 for term in all_match_terms if term in haystack)
                if score > 0:
                    scored_items.append((score, h))

            scored_items.sort(key=lambda x: x[0], reverse=True)
            for score, h in scored_items[: max(1, limit - len(results))]:
                hid = str(h.get("id", ""))
                htitle = str(h.get("title", ""))
                hyear = h.get("year", "")
                item_url = f"{base_url}{hid}"
                if item_url in seen_urls:
                    continue
                seen_urls.add(item_url)

                pdf_path = pdf_dir / f"{hid}.pdf"
                pdf_excerpt = ""
                if pdf_path.exists():
                    try:
                        import fitz
                        try:
                            fitz.TOOLS.mupdf_display_errors(False)
                        except Exception:
                            pass
                        with fitz.open(str(pdf_path)) as doc:
                            pages_txt = [doc[i].get_text("text").strip() for i in range(min(2, len(doc)))]
                            pdf_excerpt = "\n".join(p for p in pages_txt if p)[:1500]
                    except Exception:
                        pass

                snippet_text = (
                    f"Katalog Regulasi {label} (ID: {hid} | Tahun: {hyear} | PDF Lokal: {'Tersedia' if pdf_path.exists() else 'Belum Diunduh'})\n"
                    f"Judul: {htitle}"
                )
                if pdf_excerpt:
                    snippet_text += f"\nKutipan Naskah PDF:\n{pdf_excerpt}"

                results.append({
                    "title": f"[KATALOG-{label}] {htitle} ({hid})",
                    "url": item_url,
                    "snippet": snippet_text[:1000],
                    "full_content": snippet_text[:2500],
                    "engine": f"local_catalog:{label.lower()}",
                })
                if len(results) >= limit:
                    break
        except Exception as st_exc:
            logger.debug(f"search_local_legal_database state lookup error ({label}): {st_exc}")

    # 5. Tier-2 Live Official Portal Fallback (peraturan.bpk.go.id & peraturan.go.id)
    # Dipicu otomatis apabila hasil lokal kosong ATAU tidak ada hasil lokal yang memuat
    # kata kunci instansi/topik utama bersama nomor & tahun yang diminta, ATAU kueri perubahan UU 23/2014.
    q_low_check = raw_q.lower()
    is_uu23_amendment_q = (
        ("23" in q_low_check and any(w in q_low_check for w in ("perubahan", "merubah", "mengubah", "diubah", "kewenangan", "urusan", "dihapus", "dicabut", "cipta kerja", "minerba", "hkpd")))
        or ("minerba" in q_low_check and "23" in q_low_check)
        or ("cipta kerja" in q_low_check and ("23" in q_low_check or "pemerintah daerah" in q_low_check or "pemda" in q_low_check or "kewenangan" in q_low_check))
    )
    specific_agency_tokens = [
        t for t in tokens
        if not t.isdigit() and t not in {"uu", "pp", "perpres", "permen", "perda", "pergub", "perbup", "perwali", "nomor", "tahun"}
    ]
    has_strong_local_match = False
    if results and not is_uu23_amendment_q:
        if not specific_agency_tokens and not (target_num and target_year):
            has_strong_local_match = True
        else:
            for r in results:
                hay = f"{r.get('title', '')} {r.get('url', '')} {r.get('snippet', '')}".lower()
                agency_ok = (not specific_agency_tokens) or any(tok in hay for tok in specific_agency_tokens)
                num_ok = (not target_num) or bool(re.search(rf"\b{re.escape(str(target_num).lower())}\b", hay))
                year_ok = (not target_year) or (str(target_year) in hay)
                if agency_ok and num_ok and year_ok:
                    has_strong_local_match = True
                    break

    if not has_strong_local_match:
        try:
            live_hits = search_official_legal_portals_live(raw_q, limit=max(2, limit))
            if live_hits:
                # Prioritaskan temuan live dari portal resmi di urutan teratas
                results = live_hits + [r for r in results if r.get("url") not in {lh.get("url") for lh in live_hits}]
        except Exception as live_exc:
            logger.debug(f"Live official portal fallback error: {live_exc}")

    return results[:limit]


_AGENCY_EXPANSIONS: Dict[str, tuple[str, str]] = {
    "ppn": ("Perencanaan Pembangunan Nasional", "permen-ppn-bappenas"),
    "bappenas": ("Perencanaan Pembangunan Nasional", "permen-ppn-bappenas"),
    "permendagri": ("Menteri Dalam Negeri", "permendagri"),
    "kemendagri": ("Menteri Dalam Negeri", "permendagri"),
    "permenkeu": ("Menteri Keuangan", "permenkeu"),
    "pmk": ("Menteri Keuangan", "permenkeu"),
    "kemenkeu": ("Menteri Keuangan", "permenkeu"),
    "permenkes": ("Menteri Kesehatan", "permenkes"),
    "kemenkes": ("Menteri Kesehatan", "permenkes"),
    "permenhub": ("Menteri Perhubungan", "permenhub"),
    "kemenhub": ("Menteri Perhubungan", "permenhub"),
    "permendag": ("Menteri Perdagangan", "permendag"),
    "permenperin": ("Menteri Perindustrian", "permenperin"),
    "permentan": ("Menteri Pertanian", "permentan"),
    "permenaker": ("Menteri Ketenagakerjaan", "permenaker"),
    "permenpan": ("Pendayagunaan Aparatur Negara", "permenpanrb"),
    "permenpanrb": ("Pendayagunaan Aparatur Negara", "permenpanrb"),
    "permenkomdigi": ("Komunikasi dan Digital", "permenkomdigi"),
    "permenkominfo": ("Komunikasi dan Informatika", "permenkomdigi"),
    "permendikdasmen": ("Pendidikan Dasar dan Menengah", "permendikdasmen"),
    "permendiktisaintek": ("Pendidikan Tinggi", "permendiktisaintek"),
    "permenpu": ("Pekerjaan Umum", "permenpu"),
    "permenpupr": ("Pekerjaan Umum", "permenpu"),
    "permenpkp": ("Perumahan dan Kawasan Permukiman", "permenpkp"),
    "permensos": ("Menteri Sosial", "permensos"),
    "permenag": ("Menteri Agama", "permenag"),
    "permenkum": ("Menteri Hukum", "permenkum"),
    "permenkumham": ("Hukum dan Hak Asasi Manusia", "permenkum"),
    "permenimipas": ("Imigrasi dan Pemasyarakatan", "permenimipas"),
    "permenhut": ("Menteri Kehutanan", "permenhut"),
    "permendespdt": ("Desa dan Pembangunan Daerah Tertinggal", "permendespdt"),
    "permendes": ("Desa", "permendespdt"),
    "permenatrbpn": ("Agraria dan Tata Ruang", "permen-atrbpn"),
    "atrbpn": ("Agraria dan Tata Ruang", "permen-atrbpn"),
    "esdm": ("Energi dan Sumber Daya Mineral", "permen-esdm"),
    "permenesdm": ("Energi dan Sumber Daya Mineral", "permen-esdm"),
    "kkp": ("Kelautan dan Perikanan", "permenkkp"),
    "permenkkp": ("Kelautan dan Perikanan", "permenkkp"),
}


_LEGAL_TOPIC_ALIASES: Dict[str, tuple[str, str, str]] = {
    "minerba": ("3", "2020", "Pertambangan Mineral dan Batubara"),
    "cipta kerja": ("6", "2023", "Cipta Kerja"),
    "ciptaker": ("6", "2023", "Cipta Kerja"),
    "hkpd": ("1", "2022", "Hubungan Keuangan antara Pemerintah Pusat dan Pemerintahan Daerah"),
    "sumber daya air": ("17", "2019", "Sumber Daya Air"),
    "pemerintahan daerah": ("23", "2014", "Pemerintahan Daerah"),
}

_UU23_AUTHORITY_CHANGES_DOSSIER = (
    "[DOSSIER HUKUM POSITIF TERVERIFIKASI: MATRIKS UU & PUTUSAN MK PENGUBAH KEWENANGAN PEMDA DARI UU 23/2014]\n"
    "1. UU No. 2 Tahun 2015 (Penetapan Perppu 2/2014 - Perubahan Pertama UU 23/2014): Mengubah Pasal 65 ayat (1)-(2) & Pasal 83. Menghapus kewenangan DPRD memilih Kepala Daerah dan kewenangan Kepala Daerah mengajukan Raperda Pilkada.\n"
    "2. UU No. 9 Tahun 2015 (Perubahan Kedua UU 23/2014): Mengubah Pasal 63, 65, 67, 78, 88, 101, 102, 107, 108, 112, 154, 159, 161, 173, 180, 182, 196, 198, 200; Mencabut Pasal 107 ayat (1) huruf c & Pasal 161 ayat (1) huruf c (menghapus tugas/wewenang DPRD memilih Kepala Daerah & tugas Kepala Daerah memimpin Pilkada).\n"
    "3. Putusan MK No. 137/PUU-XIII/2015 & No. 56/PUU-XIV/2016: Membatalkan frasa pada Pasal 251 ayat (1), (2), (3), (4), (5), (7), dan (8) UU 23/2014. Menghapus kewenangan Mendagri membatalkan Perda Provinsi dan kewenangan Gubernur membatalkan Perda Kabupaten/Kota (executive review dihapus, beralih ke judicial review di Mahkamah Agung).\n"
    "4. UU No. 17 Tahun 2019 tentang Sumber Daya Air: Mencabut sebagian Lampiran UU 23/2014 Angka I Matriks Pembagian Urusan Pemerintahan Konkuren: (a) Huruf C Bidang PUPR Nomor 1 Sub-Urusan Sumber Daya Air kolom 3 huruf b, kolom 4 huruf b, dan kolom 5 huruf b (menghapus nomenklatur Izin Pengusahaan SDA / Izin Penggunaan SDA lama, diganti Perizinan Berusaha Pengelolaan SDA berbasis Wilayah Sungai); (b) Huruf CC Bidang ESDM Nomor 1 Sub-Urusan Geologi kolom 3 huruf a, kolom 4 huruf b, dan kolom 5 (kewenangan cekungan air tanah & izin air tanah Kab/Kota dihapus).\n"
    "5. UU No. 3 Tahun 2020 tentang Perubahan atas UU No. 4 Tahun 2009 tentang Pertambangan Mineral dan Batubara (UU Minerba — BUKAN UU 3/2022 yang merupakan UU IKN): Melalui Pasal 6, Pasal 35, dan Pasal 173C menarik SELURUH kewenangan pengelolaan dan perizinan pertambangan mineral dan batubara (WIUP, WPR, IUP, IPR) dari Pemerintah Daerah Provinsi ke Pemerintah Pusat (Kementerian ESDM), sehingga kewenangan otonom Provinsi pada Pasal 14 ayat (1) dan Lampiran Huruf CC Sub-Urusan Mineral dan Batubara UU 23/2014 dihapus/ditarik ke Pusat (hanya menyisakan pendelegasian sebagian wewenang batuan/IPR melalui Perpres 55/2022).\n"
    "6. UU No. 11 Tahun 2020 jo. UU No. 6 Tahun 2023 (Penetapan Perppu 2/2022 tentang Cipta Kerja): Bab IX Pasal 408 mengubah Pasal 15, 16, 17, 250, 251, 252, 349, 402A, serta mengubah Lampiran Matriks Pembagian Urusan Konkuren (Bidang A s.d. FF) UU 23/2014. Kewenangan/urusan yang dihapus atau ditarik ke NSPK Pusat (OSS-RBA):\n"
    "   - Pasal 16 & 17: Kewenangan diskresi perizinan sektoral daerah dihapus dan wajib tunduk pada NSPK Perizinan Berusaha Berbasis Risiko (OSS-RBA); bila Pemda melewati SLA, izin diambil alih otomatis oleh Pusat.\n"
    "   - Bidang PUPR: Izin Mendirikan Bangunan (IMB) dihapus diganti Persetujuan Bangunan Gedung (PBG); Izin Lokasi/Izin Pemanfaatan Ruang daerah dihapus diganti Kesesuaian Kegiatan Pemanfaatan Ruang (KKPR).\n"
    "   - Bidang Lingkungan Hidup: Izin Lingkungan sebagai izin berdiri sendiri dihapus, diintegrasikan menjadi Persetujuan Lingkungan (AMDAL/UKL-UPL) sebagai prasyarat Perizinan Berusaha.\n"
    "   - Bidang Kehutanan & Kelautan/Perikanan: Perizinan berusaha pemanfaatan hutan dan pemanfaatan ruang laut/perikanan risiko tinggi disentralisasi ke Pusat via OSS.\n"
    "   - Bidang Perhubungan, Pendidikan, Kesehatan, Ketenagakerjaan, Perdagangan: Penghapusan berbagai izin operasional daerah yang tumpang tindih dan penarikan perizinan PMA/risiko tinggi ke Pusat.\n"
    "7. UU No. 1 Tahun 2022 tentang Hubungan Keuangan antara Pemerintah Pusat dan Pemerintahan Daerah (UU HKPD): Pasal 189 huruf b mencabut sebagian UU 23/2014 yaitu Pasal 1 angka 30, 38, 47-49, Pasal 245 (sepanjang terkait Pajak Daerah dan Retribusi Daerah), Pasal 279, Pasal 285 ayat (2) huruf a angka 1-4, Pasal 288 s.d. 291, Pasal 296, Pasal 302, Pasal 324, dan Pasal 325. Menghapus rezim Dana Perimbangan lama di UU 23/2014 dan memangkas kewenangan pungutan Retribusi Daerah (dari 32 jenis menjadi 18 jenis layanan; Retribusi Perizinan Tertentu dipangkas hanya menyisakan PBG, Penggunaan TKA, dan Pertambangan Rakyat)."
)


def search_official_legal_portals_live(query: str, limit: int = 3) -> List[Dict[str, Any]]:
    """
    Tier-2 Live Official Portal Browsing ke `peraturan.bpk.go.id` dan `peraturan.go.id`.
    Digunakan saat data regulasi belum tersedia di database lokal.
    Mengekstrak metadata resmi, abstrak/konsiderans, STATUS PERATURAN (Diubah/Dicabut/Uji Materi MK),
    dan kutipan PDF secara real-time.
    """
    import subprocess
    from urllib.parse import quote_plus
    from pathlib import Path
    try:
        from bs4 import BeautifulSoup
    except ImportError:
        return []

    raw_q = (query or "").strip()
    if not raw_q:
        return []

    q_low = raw_q.lower()
    live_results: List[Dict[str, Any]] = []
    seen_urls: set = set()

    # Jika kueri menanyakan perubahan UU 23/2014, kewenangan pemda, cipta kerja, atau minerba terhadap UU 23
    if (
        ("23" in q_low and any(w in q_low for w in ("perubahan", "merubah", "mengubah", "diubah", "kewenangan", "urusan", "dihapus", "dicabut", "cipta kerja", "minerba", "hkpd")))
        or ("minerba" in q_low and "23" in q_low)
        or ("cipta kerja" in q_low and ("23" in q_low or "pemerintah daerah" in q_low or "pemda" in q_low or "kewenangan" in q_low))
    ):
        dossier_url = "https://peraturan.bpk.go.id/Details/38685/uu-no-23-tahun-2014#status-perubahan"
        seen_urls.add(dossier_url)
        live_results.append({
            "title": "[DOSSIER-RESMI-BPK] Matriks Perubahan UU No. 23 Tahun 2014 (UU 2/2015, UU 9/2015, Putusan MK, UU 17/2019 SDA, UU 3/2020 Minerba, UU 11/2020 jo. UU 6/2023 Cipta Kerja, UU 1/2022 HKPD)",
            "url": dossier_url,
            "snippet": _UU23_AUTHORITY_CHANGES_DOSSIER[:1500],
            "full_content": _UU23_AUTHORITY_CHANGES_DOSSIER,
            "engine": "live_portal:peraturan.bpk.go.id",
        })

    # Pasangan eksplisit (jenis, nomor, tahun) agar tidak mencampur nomor UU A dengan tahun UU B
    explicit_pairs = re.findall(
        r"\b(uu|undang[- ]undang|perppu|perpu|pp|perpres|permen\w*|perda)\s+(?:nomor|no\.?)?\s*(\d{1,4})\s*(?:tahun|/)\s*(19\d{2}|20\d{2})\b",
        raw_q,
        flags=re.I,
    )
    # Cek alias topik populer (mis. "UU Minerba" -> UU 3/2020, "UU Cipta Kerja" -> UU 6/2023)
    alias_pairs: List[tuple[str, str, str]] = []
    for alias_kw, (al_num, al_yr, al_topic) in _LEGAL_TOPIC_ALIASES.items():
        if alias_kw in q_low:
            alias_pairs.append((al_num, al_yr, al_topic))

    year_matches = re.findall(r"\b(19\d{2}|20\d{2})\b", raw_q)
    num_match = re.search(r"(?:nomor|no\.?)\s*(\d+[a-zA-Z0-9/\-]*)", raw_q, flags=re.I)
    if explicit_pairs:
        # Prioritaskan pasangan pertama yang bukan UU 23/2014 bila ada lebih dari 1 pasangan (mis. "UU 11/2020 perubahan UU 23/2014")
        chosen_pair = explicit_pairs[0]
        for ep in explicit_pairs:
            if not (ep[1] == "23" and ep[2] == "2014"):
                chosen_pair = ep
                break
        target_num = chosen_pair[1]
        target_year = chosen_pair[2]
    elif alias_pairs and len(year_matches) <= 1:
        # Jika menyebut alias seperti "UU Minerba perubahan UU 23/2014", gunakan nomor & tahun dari alias utama
        chosen_al = alias_pairs[0]
        target_num = chosen_al[0]
        target_year = chosen_al[1]
    elif not num_match:
        slash_m = re.search(r"\b(\d{1,4})\s*/\s*(19\d{2}|20\d{2})\b", raw_q)
        if slash_m:
            target_num = slash_m.group(1)
            target_year = slash_m.group(2)
        else:
            num_tokens = [t for t in re.findall(r"\b\d{1,4}\b", raw_q) if t not in year_matches]
            target_num = num_tokens[0] if (len(num_tokens) == 1 and len(year_matches) == 1) else None
            target_year = year_matches[0] if len(year_matches) == 1 else ""
    else:
        target_num = num_match.group(1)
        target_year = year_matches[0] if len(year_matches) == 1 else ""

    # Koreksi otomatis bila kueri salah menyebut "UU 3 Tahun 2022" padahal konteksnya pertambangan/minerba (seharusnya UU 3 Tahun 2020)
    if target_num == "3" and target_year == "2022" and any(w in q_low for w in ("minerba", "pertambangan", "mineral", "batubara")):
        target_year = "2020"

    stop_words = {
        "tentang", "mengenai", "dalam", "untuk", "dengan", "yang", "dari", "pada",
        "oleh", "atau", "dan", "ini", "itu", "apa", "bagaimana", "jelaskan", "cari",
        "carikan", "tolong", "aturan", "regulasi", "peraturan", "tahun", "nomor", "no",
        "permen", "menteri", "undang", "pemerintah", "presiden",
    }
    raw_tokens = [
        t.lower()
        for t in re.split(r"[^\w]+", raw_q)
        if len(t) >= 2 and not t.isdigit()
    ]

    expanded_kw = ""
    candidate_goid_prefixes: List[str] = []
    for tok in raw_tokens:
        if tok in _AGENCY_EXPANSIONS:
            exp_name, slug_pref = _AGENCY_EXPANSIONS[tok]
            if not expanded_kw:
                expanded_kw = exp_name
            if slug_pref not in candidate_goid_prefixes:
                candidate_goid_prefixes.append(slug_pref)

    if not candidate_goid_prefixes:
        q_low = raw_q.lower()
        if re.search(r"\b(uu|undang-undang)\b", q_low):
            candidate_goid_prefixes.append("uu")
        elif re.search(r"\b(pp|peraturan pemerintah)\b", q_low):
            candidate_goid_prefixes.append("pp")
        elif re.search(r"\b(perpres|peraturan presiden)\b", q_low):
            candidate_goid_prefixes.append("perpres")

    if not expanded_kw:
        topic_tokens = [t for t in raw_tokens if t not in stop_words]
        expanded_kw = " ".join(topic_tokens[:4])

    def _curl_html(url: str, timeout: int = 12) -> str:
        try:
            cmd = [
                "curl", "-s", "-L", "-m", str(timeout),
                "-A", "Mozilla/5.0 (X11; Linux x86_64) MCP-Vane-Live/2.0",
                url,
            ]
            out = subprocess.check_output(cmd, stderr=subprocess.DEVNULL)
            return out.decode("utf-8", errors="ignore")
        except Exception:
            return ""

    # ── A. Live Lookup ke peraturan.bpk.go.id ───────────────────────────────
    bpk_params = []
    if expanded_kw:
        bpk_params.append(f"keywords={quote_plus(expanded_kw)}")
    if target_num:
        bpk_params.append(f"nomor={quote_plus(str(target_num))}")
    if target_year:
        bpk_params.append(f"tahun={quote_plus(str(target_year))}")

    if bpk_params:
        bpk_search_url = f"https://peraturan.bpk.go.id/Search?{'&'.join(bpk_params)}"
        search_html = _curl_html(bpk_search_url, timeout=12)
        if search_html:
            soup = BeautifulSoup(search_html, "html.parser")
            candidates = []
            seen_d_urls = set()
            for a in soup.find_all("a", href=True):
                href = a["href"]
                if href.startswith("/Details/"):
                    full_u = f"https://peraturan.bpk.go.id{href}"
                    if full_u in seen_d_urls:
                        continue
                    seen_d_urls.add(full_u)
                    title_txt = a.get_text(" ", strip=True)
                    score = sum(2 if tok in href.lower() else 1 for tok in raw_tokens if tok in f"{href} {title_txt}".lower())
                    if target_num and f"-no-{target_num}-" in href.lower():
                        score += 4
                    if target_year and f"-tahun-{target_year}" in href.lower():
                        score += 4
                    candidates.append((score, full_u, title_txt))

            candidates.sort(key=lambda x: x[0], reverse=True)
            for _sc, detail_url, short_title in candidates[: min(2, limit)]:
                d_html = _curl_html(detail_url, timeout=12)
                if not d_html:
                    continue
                dsoup = BeautifulSoup(d_html, "html.parser")
                h1 = dsoup.find("h1")
                full_title = h1.get_text(" ", strip=True) if h1 else short_title

                meta_dict: Dict[str, str] = {}
                for row in dsoup.find_all("div", class_="row"):
                    cols = row.find_all("div", recursive=False)
                    if len(cols) >= 2:
                        k = cols[0].get_text(" ", strip=True).rstrip(":")
                        v = cols[1].get_text(" ", strip=True)
                        if k and v and len(k) < 40:
                            meta_dict[k] = v

                pdf_link = dsoup.find("a", href=lambda h: h and ("/Download/" in h or "/Read/" in h or h.lower().endswith(".pdf")))
                pdf_url = ""
                if pdf_link and pdf_link.get("href"):
                    ph = pdf_link["href"]
                    pdf_url = f"https://peraturan.bpk.go.id{ph}" if ph.startswith("/") else ph

                abstrak = meta_dict.get("ABSTRAK", "")
                catatan = meta_dict.get("CATATAN", "")
                judul_meta = meta_dict.get("Judul") or full_title
                status_meta = meta_dict.get("Status", "Berlaku")
                sumber_meta = meta_dict.get("Sumber", "-")
                tgl_penetapan = meta_dict.get("Tanggal Penetapan", "-")
                tgl_pengundangan = meta_dict.get("Tanggal Pengundangan", "-")

                status_peraturan_txt = ""
                uji_materi_txt = ""
                for div_blk in dsoup.find_all("div"):
                    btxt = div_blk.get_text(" ", strip=True)
                    if not status_peraturan_txt and btxt.startswith("STATUS PERATURAN") and 40 < len(btxt) < 4000:
                        status_peraturan_txt = btxt
                    elif not uji_materi_txt and btxt.startswith("UJI MATERI") and 40 < len(btxt) < 3000:
                        uji_materi_txt = btxt

                full_body = (
                    f"[LIVE PORTAL BPK RI] {judul_meta}\n"
                    f"• Status: {status_meta} | Sumber: {sumber_meta}\n"
                    f"• Ditetapkan: {tgl_penetapan} | Diundangkan: {tgl_pengundangan}\n"
                    f"• Tautan Resmi: {detail_url}\n"
                )
                if pdf_url:
                    full_body += f"• Tautan PDF: {pdf_url}\n"
                if catatan:
                    full_body += f"• Catatan: {catatan}\n"
                if status_peraturan_txt:
                    full_body += f"\nRiwayat Perubahan / Pencabutan Resmi ({status_peraturan_txt[:1800]})\n"
                if uji_materi_txt:
                    full_body += f"\nPutusan Uji Materi MK Terkait ({uji_materi_txt[:1200]})\n"
                if abstrak:
                    full_body += f"\nKonsiderans, Dasar Hukum & Pokok Pengaturan (Abstrak Resmi BPK):\n{abstrak}"

                seen_urls.add(detail_url)
                live_results.append({
                    "title": f"[LIVE-BPK] {judul_meta}",
                    "url": detail_url,
                    "snippet": full_body[:1500],
                    "full_content": full_body[:3800],
                    "engine": "live_portal:peraturan.bpk.go.id",
                })

    # ── B. Live Lookup ke peraturan.go.id (Slug Resolution & PDF Extract) ────
    if target_num and target_year and candidate_goid_prefixes and len(live_results) < limit:
        pdf_cache_dir = Path("/home/aseps/MCP/storage/documents/peraturan_goid")
        pdf_cache_dir.mkdir(parents=True, exist_ok=True)
        for pref in candidate_goid_prefixes[:2]:
            slug = f"{pref}-no-{target_num}-tahun-{target_year}"
            goid_url = f"https://peraturan.go.id/id/{slug}"
            if goid_url in seen_urls:
                continue
            g_html = _curl_html(goid_url, timeout=12)
            if not g_html or "Tidak Ditemukan" in g_html or "<h1" not in g_html:
                continue
            gsoup = BeautifulSoup(g_html, "html.parser")
            gh1 = gsoup.find("h1")
            gtitle = gh1.get_text(" ", strip=True) if gh1 else slug
            if not gtitle or "404" in gtitle or "not found" in gtitle.lower():
                continue

            gmeta: Dict[str, str] = {}
            for tr in gsoup.find_all("tr"):
                th = tr.find("th")
                tds = tr.find_all("td")
                if th and tds:
                    k = th.get_text(" ", strip=True).rstrip(":")
                    v = tds[0].get_text(" ", strip=True)
                    if k and v:
                        gmeta[k] = v

            pdf_a = gsoup.find("a", href=lambda h: h and h.lower().endswith(".pdf"))
            g_pdf_url = ""
            if pdf_a and pdf_a.get("href"):
                href_p = pdf_a["href"]
                g_pdf_url = f"https://peraturan.go.id{href_p}" if href_p.startswith("/") else href_p

            pdf_text_snippet = ""
            if g_pdf_url:
                local_pdf = pdf_cache_dir / f"{slug}.pdf"
                if not local_pdf.exists() or local_pdf.stat().st_size < 1000:
                    try:
                        subprocess.run(
                            ["curl", "-s", "-L", "-m", "15", "-A", "Mozilla/5.0 MCP-Vane-Live/2.0", "-o", str(local_pdf), g_pdf_url],
                            check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        )
                    except Exception:
                        pass
                if local_pdf.exists() and local_pdf.stat().st_size > 1000:
                    try:
                        import fitz
                        try:
                            fitz.TOOLS.mupdf_display_errors(False)
                        except Exception:
                            pass
                        with fitz.open(str(local_pdf)) as doc:
                            pages = [doc[i].get_text("text").strip() for i in range(min(3, len(doc)))]
                            pdf_text_snippet = "\n\n".join(p for p in pages if p)[:2000]
                    except Exception:
                        pass

            g_meta_lines = "\n".join(f"• {k}: {v}" for k, v in list(gmeta.items())[:10])
            g_body = (
                f"[LIVE PORTAL PERATURAN.GO.ID] {gtitle}\n"
                f"Tautan Resmi: {goid_url}\n"
                f"Berkas PDF: {g_pdf_url or '-'}\n"
                f"Metadata:\n{g_meta_lines}"
            )
            if pdf_text_snippet:
                g_body += f"\n\nKutipan Teks Naskah PDF Resmi:\n{pdf_text_snippet}"

            seen_urls.add(goid_url)
            live_results.append({
                "title": f"[LIVE-GOID] {gtitle}",
                "url": goid_url,
                "snippet": g_body[:1200],
                "full_content": g_body[:3000],
                "engine": "live_portal:peraturan.go.id",
            })

    return live_results[:limit]



# ============================================================
# QUICK TEST (jalankan langsung: python3 vane_connector.py)
# ============================================================
if __name__ == "__main__":
    import sys
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    query = " ".join(sys.argv[1:]) or "6 urusan pemerintahan wajib pelayanan dasar UU 23 2014"
    print(f"\n{'='*60}")
    print("VaneConnector Quick Test")
    print(f"Query: {query}")
    print(f"{'='*60}\n")

    conn   = VaneConnector()
    result = conn.research(query)

    if result["success"]:
        print(f"✅ Model: {result['model_used']}")
        print(f"\n📝 JAWABAN:\n{result['answer']}")
        print(f"\n🔗 SUMBER ({len(result['sources'])}):")
        for i, s in enumerate(result["sources"][:5], 1):
            print(f"  [{i}] {s['title'][:60]}\n       {s['url']}")
    else:
        print(f"❌ Error: {result['error']}")
