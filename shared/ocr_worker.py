"""
Shared on-demand Rust `ocr-worker` client (oar-ocr PP-OCRv5 + OARStructure).

Single source of truth for Python consumers (`servers/document`, `apps/satria-bot`,
`services/ai-orchestrator`) so all Tier 2 local OCR traffic uses `services/ocr-worker`
with zero idle RAM and graceful fallback to `docTR` HTTP (`:8090`).
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

def _find_repo_root() -> Path:
    """Resolve the workspace root even when `shared/` is symlinked."""
    for base in (Path(__file__).absolute().parent, Path(__file__).resolve().parent):
        for cand in (base, *base.parents):
            if (cand / "Cargo.toml").is_file() and (cand / "storage").is_dir():
                return cand
    return Path(__file__).absolute().parents[1]


_REPO_ROOT = _find_repo_root()
OAR_WORKER_BIN = os.environ.get(
    "OAR_WORKER_BIN",
    str(_REPO_ROOT / "target" / "release" / "ocr-worker"),
)
OAR_OCR_MODEL_DIR = os.environ.get(
    "OAR_OCR_MODEL_DIR",
    str(_REPO_ROOT / "storage" / "models" / "oar-ocr"),
)
OAR_OCR_THREADS = os.environ.get("OAR_OCR_THREADS", "4")
OAR_WORKER_TIMEOUT = int(os.environ.get("OAR_WORKER_TIMEOUT", "120"))


class OarWorkerError(RuntimeError):
    """Raised when the local oar-ocr worker fails or is unavailable."""


def resolve_ort_dylib() -> Optional[str]:
    """Locate `libonnxruntime.so` for `ort` load-dynamic mode."""
    configured = os.environ.get("ORT_DYLIB_PATH")
    if configured and os.path.isfile(configured):
        return configured
    capi_dir = _REPO_ROOT / ".venv" / "lib" / "python3.12" / "site-packages" / "onnxruntime" / "capi"
    if capi_dir.is_dir():
        for cand in sorted(capi_dir.glob("libonnxruntime.so*")):
            if cand.is_file():
                return str(cand)
    return None


def is_oar_worker_available() -> bool:
    """Return True when the compiled `ocr-worker` binary, models, and ORT library exist."""
    model_dir = Path(OAR_OCR_MODEL_DIR)
    return (
        os.path.isfile(OAR_WORKER_BIN)
        and os.access(OAR_WORKER_BIN, os.X_OK)
        and (model_dir / "pp-ocrv5_mobile_det.onnx").is_file()
        and (model_dir / "pp-ocrv5_mobile_rec.onnx").is_file()
        and (model_dir / "ppocrv5_dict.txt").is_file()
        and resolve_ort_dylib() is not None
    )


def run_oar_worker_image(image_path: str, mode: str = "text") -> Dict[str, Any]:
    """Execute `ocr-worker` on a single image and return the parsed JSON payload."""
    ort_dylib = resolve_ort_dylib()
    if not ort_dylib:
        raise OarWorkerError("libonnxruntime.so not found for ocr-worker")

    worker_mode = mode if mode in {"text", "layout", "geometry"} else "text"
    env = os.environ.copy()
    env["ORT_DYLIB_PATH"] = ort_dylib

    try:
        proc = subprocess.run(
            [
                OAR_WORKER_BIN,
                image_path,
                "--model-dir",
                OAR_OCR_MODEL_DIR,
                "--mode",
                worker_mode,
                "--threads",
                str(OAR_OCR_THREADS),
                "--json",
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=OAR_WORKER_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise OarWorkerError(f"ocr-worker execution failed: {exc}") from exc

    if proc.returncode != 0:
        detail = proc.stdout.strip() or proc.stderr.strip() or f"exit {proc.returncode}"
        raise OarWorkerError(f"ocr-worker error: {detail}")

    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise OarWorkerError(f"ocr-worker returned invalid JSON: {exc}") from exc

    if not payload.get("success"):
        raise OarWorkerError(str(payload.get("error", "ocr-worker failed")))

    return payload


def _render_pdf_pages(path: str, max_pages: Optional[int] = None, dpi: int = 200) -> List[str]:
    """Render PDF pages to temporary PNG files via PyMuPDF."""
    tmp_paths: List[str] = []
    import fitz

    scale = dpi / 72.0
    doc = fitz.open(path)
    try:
        limit = len(doc) if max_pages is None else min(len(doc), max_pages)
        for idx in range(limit):
            pix = doc[idx].get_pixmap(matrix=fitz.Matrix(scale, scale))
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
                tmp_path = tmp.name
            pix.save(tmp_path)
            tmp_paths.append(tmp_path)
    finally:
        doc.close()
    return tmp_paths


def extract_with_oar(
    path: str,
    mode: str = "text",
    max_pages: Optional[int] = None,
) -> Tuple[Any, str]:
    """
    Run `ocr-worker` on an image or PDF.

    Returns `(data, engine_label)` where `data` is a string for `text`/`layout`
    or a list of region dicts for `geometry`.
    """
    if not is_oar_worker_available():
        raise OarWorkerError("ocr-worker binary or models are not available")

    is_pdf = path.lower().endswith(".pdf")
    if not is_pdf:
        payload = run_oar_worker_image(path, mode)
        engine = str(payload.get("engine", "oar-ocr:pp-ocrv5_mobile"))
        if mode == "geometry":
            return payload.get("regions", []), engine
        return str(payload.get("text", "")), engine

    tmp_pages = _render_pdf_pages(path, max_pages=max_pages)
    if not tmp_pages:
        raise OarWorkerError("Failed to render PDF pages for ocr-worker")

    try:
        if mode == "geometry":
            all_regions: List[Dict[str, Any]] = []
            engine = "oar-ocr:pp-ocrv5_mobile"
            for page_idx, page_img in enumerate(tmp_pages, start=1):
                payload = run_oar_worker_image(page_img, mode)
                engine = str(payload.get("engine", engine))
                for reg in payload.get("regions", []):
                    reg_copy = dict(reg)
                    reg_copy["page"] = page_idx
                    all_regions.append(reg_copy)
            return all_regions, engine

        chunks: List[str] = []
        engine = "oar-ocr:pp-ocrv5_mobile"
        for page_idx, page_img in enumerate(tmp_pages, start=1):
            payload = run_oar_worker_image(page_img, mode)
            engine = str(payload.get("engine", engine))
            page_text = str(payload.get("text", ""))
            if page_idx == 1:
                chunks.append(page_text)
            else:
                chunks.append(f"--- Page Break ({page_idx}) ---\n\n{page_text}")
        return "\n\n".join(chunks), engine
    finally:
        for tmp in tmp_pages:
            if os.path.exists(tmp):
                os.remove(tmp)
