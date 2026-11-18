"""
Pustaka Bersama: Ekstraksi Teks dan Informasi PDF
Murni logika tanpa dependensi server MCP.
"""
from pathlib import Path
from typing import Dict, Optional, Tuple, Any


def extract_text_pdf(
    file_path: str,
    page_range: Optional[Tuple[int, int]] = None
) -> Dict[str, Any]:
    """
    Mengekstrak teks dari dokumen PDF (Tier 0).
    Mendukung PyPDF2 dengan fallback pdfplumber.
    
    Args:
        file_path: Jalur berkas PDF
        page_range: Tuple opsional (halaman_mulai, halaman_selesai) berbasis 1-indexed
        
    Returns:
        Status dan hasil ekstraksi teks
    """
    try:
        # Coba PyPDF2 terlebih dahulu
        try:
            from PyPDF2 import PdfReader
            
            reader = PdfReader(file_path)
            num_pages = len(reader.pages)
            
            start_page = page_range[0] - 1 if page_range else 0
            end_page = page_range[1] if page_range else num_pages

            max_pages = 50
            start_page = max(0, start_page)
            end_page = min(num_pages, end_page, start_page + max_pages)
            
            extracted_text = []
            for page_num in range(start_page, end_page):
                page = reader.pages[page_num]
                text = page.extract_text()
                if text:
                    extracted_text.append(f'--- Page {page_num + 1} ---\n{text}')
            
            full_text = '\n\n'.join(extracted_text)
            
            return {
                'success': True,
                'file_path': file_path,
                'total_pages': num_pages,
                'pages_extracted': end_page - start_page,
                'text': full_text,
                'method': 'PyPDF2'
            }
            
        except ImportError:
            # Fallback ke pdfplumber
            try:
                import pdfplumber
                
                with pdfplumber.open(file_path) as pdf:
                    num_pages = len(pdf.pages)
                    
                    start_page = page_range[0] - 1 if page_range else 0
                    end_page = page_range[1] if page_range else num_pages

                    max_pages = 50
                    start_page = max(0, start_page)
                    end_page = min(num_pages, end_page, start_page + max_pages)
                    
                    extracted_text = []
                    for page_num in range(start_page, end_page):
                        page = pdf.pages[page_num]
                        text = page.extract_text()
                        if text:
                            extracted_text.append(f'--- Page {page_num + 1} ---\n{text}')
                    
                    full_text = '\n\n'.join(extracted_text)
                    
                    return {
                        'success': True,
                        'file_path': file_path,
                        'total_pages': num_pages,
                        'pages_extracted': end_page - start_page,
                        'text': full_text,
                        'method': 'pdfplumber'
                    }
            except ImportError:
                return {
                    'success': False,
                    'error': 'Pustaka PDF (PyPDF2/pdfplumber) belum terpasang.'
                }
                
    except Exception as e:
        return {
            'success': False,
            'error': str(e),
            'file_path': file_path
        }


def _compress_pdf_fallback_pypdf(src_path: Path, dst_path: Path, orig_size: int) -> Dict[str, Any]:
    """Fallback kompresi struktural sederhana bila PyMuPDF/PIL tidak terpasang."""
    try:
        from pypdf import PdfReader, PdfWriter

        reader = PdfReader(str(src_path))
        writer = PdfWriter()
        for page in reader.pages:
            writer.add_page(page)
        writer.compress_identical_objects(remove_identicals=True, remove_orphans=True)
        for page in writer.pages:
            page.compress_content_streams()
        with open(dst_path, "wb") as f:
            writer.write(f)
        comp_size = dst_path.stat().st_size
        return {
            "success": True,
            "input_path": str(src_path),
            "output_path": str(dst_path),
            "original_size_bytes": orig_size,
            "compressed_size_bytes": comp_size,
            "original_size_mb": round(orig_size / (1024 * 1024), 2),
            "compressed_size_mb": round(comp_size / (1024 * 1024), 2),
            "reduction_ratio_percent": round((1 - comp_size / orig_size) * 100, 2),
            "pages": len(reader.pages),
            "images_optimized": 0,
            "mode_used": "pypdf_fallback",
        }
    except Exception as e:
        return {
            "success": False,
            "error": f"Fallback kompresi pypdf gagal: {e}",
            "file_path": str(src_path),
        }


def compress_pdf(
    file_path: str,
    output_path: Optional[str] = None,
    max_size_mb: Optional[float] = None,
    mode: str = "auto",
    quality: int = 40,
    scale: float = 0.70,
    grayscale: bool = True,
) -> Dict[str, Any]:
    """
    Mengompresi dan mereduksi ukuran berkas PDF secara kanonikal.

    Mendukung optimasi struktural lossless dan optimasi gambar raster selektif
    dengan downsampling & recompression JPEG/Grayscale, serta penargetan ukuran
    maksimal adaptif (max_size_mb).

    Args:
        file_path: Jalur berkas PDF sumber.
        output_path: Jalur berkas keluaran opsional (default: <nama>_compressed.pdf).
        max_size_mb: Target batas ukuran dalam MB (misal 5.0 atau 2.0).
        mode: Mode kompresi: 'auto', 'lossless', 'balanced', 'aggressive'.
        quality: Kualitas JPEG jika mode manual (10-100, default: 40).
        scale: Faktor penskalaan dimensi gambar (0.3-1.0, default: 0.70).
        grayscale: Ubah gambar raster scan menjadi grayscale untuk efisiensi (default: True).

    Returns:
        Dict berisi status eksekusi, jalur berkas, metrik ukuran, dan rasio reduksi.
    """
    try:
        src_path = Path(file_path).resolve()
        if not src_path.is_file():
            return {
                "success": False,
                "error": f"Berkas tidak ditemukan: {file_path}",
                "file_path": file_path,
            }

        orig_size = src_path.stat().st_size
        if orig_size == 0:
            return {
                "success": False,
                "error": "Berkas PDF kosong (0 byte)",
                "file_path": file_path,
            }

        if not output_path:
            dst_path = src_path.with_name(f"{src_path.stem}_compressed{src_path.suffix}")
        else:
            dst_path = Path(output_path).resolve()

        dst_path.parent.mkdir(parents=True, exist_ok=True)

        try:
            import fitz
            from PIL import Image
        except ImportError:
            return _compress_pdf_fallback_pypdf(src_path, dst_path, orig_size)

        # Susun profil kompresi berdasarkan mode dan batas target max_size_mb
        profiles = []
        if mode == "lossless":
            profiles = [{"lossless_only": True}]
        elif mode == "balanced":
            profiles = [{"scale": scale, "quality": quality, "gray": grayscale}]
        elif mode == "aggressive":
            profiles = [{"scale": 0.60, "quality": 30, "gray": True}]
        else:  # 'auto'
            if max_size_mb is not None:
                profiles = [
                    {"lossless_only": True},
                    {"scale": 0.75, "quality": 45, "gray": grayscale},
                    {"scale": 0.70, "quality": 38, "gray": grayscale},
                    {"scale": 0.65, "quality": 35, "gray": grayscale},
                    {"scale": 0.55, "quality": 28, "gray": True},
                ]
            else:
                profiles = [{"scale": scale, "quality": quality, "gray": grayscale}]

        used_mode = mode
        images_optimized = 0
        page_count = 0

        for idx, prof in enumerate(profiles):
            doc = fitz.open(str(src_path))
            page_count = len(doc)
            images_optimized = 0

            if not prof.get("lossless_only"):
                s_scale = prof.get("scale", 0.70)
                s_quality = prof.get("quality", 40)
                s_gray = prof.get("gray", True)
                processed_xrefs = set()

                for page in doc:
                    for img in page.get_images():
                        xref = img[0]
                        if xref in processed_xrefs:
                            continue
                        processed_xrefs.add(xref)

                        meta = doc.extract_image(xref)
                        raw_bytes = meta.get("image", b"")
                        w, h = meta.get("width", 0), meta.get("height", 0)

                        # Optimasi gambar berukuran signifikan (scan/tabel lampiran)
                        if (w >= 300 or h >= 300) or len(raw_bytes) > 20000:
                            try:
                                import io

                                im = Image.open(io.BytesIO(raw_bytes))
                                nw = max(1, int(w * s_scale))
                                nh = max(1, int(h * s_scale))
                                im_res = im.resize((nw, nh), Image.Resampling.LANCZOS)
                                if s_gray:
                                    im_res = im_res.convert("L")
                                else:
                                    im_res = im_res.convert("RGB")

                                buf = io.BytesIO()
                                im_res.save(buf, format="JPEG", quality=s_quality, optimize=True)
                                new_bytes = buf.getvalue()

                                doc.update_stream(xref, new_bytes, compress=False)
                                doc.xref_set_key(xref, "Width", str(nw))
                                doc.xref_set_key(xref, "Height", str(nh))
                                doc.xref_set_key(xref, "ColorSpace", "/DeviceGray" if s_gray else "/DeviceRGB")
                                doc.xref_set_key(xref, "Filter", "/DCTDecode")
                                images_optimized += 1
                            except Exception:
                                pass

            doc.save(str(dst_path), deflate=True, garbage=4, clean=True)
            doc.close()

            curr_size = dst_path.stat().st_size
            used_mode = "lossless" if prof.get("lossless_only") else f"profile_{idx+1}"

            if max_size_mb is not None:
                if curr_size <= max_size_mb * 1024 * 1024:
                    break
            else:
                break

        comp_size = dst_path.stat().st_size
        return {
            "success": True,
            "input_path": str(src_path),
            "output_path": str(dst_path),
            "original_size_bytes": orig_size,
            "compressed_size_bytes": comp_size,
            "original_size_mb": round(orig_size / (1024 * 1024), 2),
            "compressed_size_mb": round(comp_size / (1024 * 1024), 2),
            "reduction_ratio_percent": round((1 - comp_size / orig_size) * 100, 2),
            "pages": page_count,
            "images_optimized": images_optimized,
            "mode_used": used_mode,
        }
    except Exception as e:
        return {
            "success": False,
            "error": str(e),
            "file_path": file_path,
        }


def _compress_pdf_fallback_pypdf(src_path: Path, dst_path: Path, orig_size: int) -> Dict[str, Any]:
    """Fallback kompresi struktural sederhana bila PyMuPDF/PIL tidak terpasang."""
    try:
        from pypdf import PdfReader, PdfWriter

        reader = PdfReader(str(src_path))
        writer = PdfWriter()
        for page in reader.pages:
            writer.add_page(page)
        writer.compress_identical_objects(remove_identicals=True, remove_orphans=True)
        for page in writer.pages:
            page.compress_content_streams()
        with open(dst_path, "wb") as f:
            writer.write(f)
        comp_size = dst_path.stat().st_size
        return {
            "success": True,
            "input_path": str(src_path),
            "output_path": str(dst_path),
            "original_size_bytes": orig_size,
            "compressed_size_bytes": comp_size,
            "original_size_mb": round(orig_size / (1024 * 1024), 2),
            "compressed_size_mb": round(comp_size / (1024 * 1024), 2),
            "reduction_ratio_percent": round((1 - comp_size / orig_size) * 100, 2),
            "pages": len(reader.pages),
            "images_optimized": 0,
            "mode_used": "pypdf_fallback",
        }
    except Exception as e:
        return {
            "success": False,
            "error": f"Fallback kompresi pypdf gagal: {e}",
            "file_path": str(src_path),
        }


def compress_pdf(
    file_path: str,
    output_path: Optional[str] = None,
    max_size_mb: Optional[float] = None,
    mode: str = "auto",
    quality: int = 40,
    scale: float = 0.70,
    grayscale: bool = True,
) -> Dict[str, Any]:
    """
    Mengompresi dan mereduksi ukuran berkas PDF secara kanonikal.

    Mendukung optimasi struktural lossless dan optimasi gambar raster selektif
    dengan downsampling & recompression JPEG/Grayscale, serta penargetan ukuran
    maksimal adaptif (max_size_mb).

    Args:
        file_path: Jalur berkas PDF sumber.
        output_path: Jalur berkas keluaran opsional (default: <nama>_compressed.pdf).
        max_size_mb: Target batas ukuran dalam MB (misal 5.0 atau 2.0).
        mode: Mode kompresi: 'auto', 'lossless', 'balanced', 'aggressive'.
        quality: Kualitas JPEG jika mode manual (10-100, default: 40).
        scale: Faktor penskalaan dimensi gambar (0.3-1.0, default: 0.70).
        grayscale: Ubah gambar raster scan menjadi grayscale untuk efisiensi (default: True).

    Returns:
        Dict berisi status eksekusi, jalur berkas, metrik ukuran, dan rasio reduksi.
    """
    try:
        src_path = Path(file_path).resolve()
        if not src_path.is_file():
            return {
                "success": False,
                "error": f"Berkas tidak ditemukan: {file_path}",
                "file_path": file_path,
            }

        orig_size = src_path.stat().st_size
        if orig_size == 0:
            return {
                "success": False,
                "error": "Berkas PDF kosong (0 byte)",
                "file_path": file_path,
            }

        if not output_path:
            dst_path = src_path.with_name(f"{src_path.stem}_compressed{src_path.suffix}")
        else:
            dst_path = Path(output_path).resolve()

        dst_path.parent.mkdir(parents=True, exist_ok=True)

        try:
            import fitz
            from PIL import Image
        except ImportError:
            return _compress_pdf_fallback_pypdf(src_path, dst_path, orig_size)

        # Susun profil kompresi berdasarkan mode dan batas target max_size_mb
        profiles = []
        if mode == "lossless":
            profiles = [{"lossless_only": True}]
        elif mode == "balanced":
            profiles = [{"scale": scale, "quality": quality, "gray": grayscale}]
        elif mode == "aggressive":
            profiles = [{"scale": 0.60, "quality": 30, "gray": True}]
        else:  # 'auto'
            if max_size_mb is not None:
                profiles = [
                    {"lossless_only": True},
                    {"scale": 0.75, "quality": 45, "gray": grayscale},
                    {"scale": 0.70, "quality": 38, "gray": grayscale},
                    {"scale": 0.65, "quality": 35, "gray": grayscale},
                    {"scale": 0.55, "quality": 28, "gray": True},
                ]
            else:
                profiles = [{"scale": scale, "quality": quality, "gray": grayscale}]

        used_mode = mode
        images_optimized = 0
        page_count = 0

        for idx, prof in enumerate(profiles):
            doc = fitz.open(str(src_path))
            page_count = len(doc)
            images_optimized = 0

            if not prof.get("lossless_only"):
                s_scale = prof.get("scale", 0.70)
                s_quality = prof.get("quality", 40)
                s_gray = prof.get("gray", True)
                processed_xrefs = set()

                for page in doc:
                    for img in page.get_images():
                        xref = img[0]
                        if xref in processed_xrefs:
                            continue
                        processed_xrefs.add(xref)

                        meta = doc.extract_image(xref)
                        raw_bytes = meta.get("image", b"")
                        w, h = meta.get("width", 0), meta.get("height", 0)

                        # Optimasi gambar berukuran signifikan (scan/tabel lampiran)
                        if len(raw_bytes) > 20000 and (w >= 300 or h >= 300):
                            try:
                                import io

                                im = Image.open(io.BytesIO(raw_bytes))
                                nw = max(1, int(w * s_scale))
                                nh = max(1, int(h * s_scale))
                                im_res = im.resize((nw, nh), Image.Resampling.LANCZOS)
                                if s_gray:
                                    im_res = im_res.convert("L")
                                else:
                                    im_res = im_res.convert("RGB")

                                buf = io.BytesIO()
                                im_res.save(buf, format="JPEG", quality=s_quality, optimize=True)
                                new_bytes = buf.getvalue()

                                doc.update_stream(xref, new_bytes, compress=False)
                                doc.xref_set_key(xref, "Width", str(nw))
                                doc.xref_set_key(xref, "Height", str(nh))
                                doc.xref_set_key(xref, "ColorSpace", "/DeviceGray" if s_gray else "/DeviceRGB")
                                doc.xref_set_key(xref, "Filter", "/DCTDecode")
                                images_optimized += 1
                            except Exception:
                                pass

            doc.save(str(dst_path), deflate=True, garbage=4, clean=True)
            doc.close()

            curr_size = dst_path.stat().st_size
            used_mode = "lossless" if prof.get("lossless_only") else f"profile_{idx+1}"

            if max_size_mb is not None:
                if curr_size <= max_size_mb * 1024 * 1024:
                    break
            else:
                break

        comp_size = dst_path.stat().st_size
        return {
            "success": True,
            "input_path": str(src_path),
            "output_path": str(dst_path),
            "original_size_bytes": orig_size,
            "compressed_size_bytes": comp_size,
            "original_size_mb": round(orig_size / (1024 * 1024), 2),
            "compressed_size_mb": round(comp_size / (1024 * 1024), 2),
            "reduction_ratio_percent": round((1 - comp_size / orig_size) * 100, 2),
            "pages": page_count,
            "images_optimized": images_optimized,
            "mode_used": used_mode,
        }
    except Exception as e:
        return {
            "success": False,
            "error": str(e),
            "file_path": file_path,
        }



def get_pdf_info(file_path: str) -> Dict[str, Any]:
    """
    Mengambil metadata berkas PDF.
    
    Args:
        file_path: Jalur berkas PDF
        
    Returns:
        Metadata PDF
    """
    try:
        from PyPDF2 import PdfReader
        
        reader = PdfReader(file_path)
        metadata = reader.metadata
        
        return {
            'success': True,
            'file_path': file_path,
            'num_pages': len(reader.pages),
            'is_encrypted': reader.is_encrypted,
            'metadata': {
                'title': metadata.title if metadata else None,
                'author': metadata.author if metadata else None,
                'creator': metadata.creator if metadata else None,
                'producer': metadata.producer if metadata else None,
            }
        }
    except Exception as e:
        return {
            'success': False,
            'error': str(e),
            'file_path': file_path
        }


def _compress_pdf_fallback_pypdf(src_path: Path, dst_path: Path, orig_size: int) -> Dict[str, Any]:
    """Fallback kompresi struktural sederhana bila PyMuPDF/PIL tidak terpasang."""
    try:
        from pypdf import PdfReader, PdfWriter

        reader = PdfReader(str(src_path))
        writer = PdfWriter()
        for page in reader.pages:
            writer.add_page(page)
        writer.compress_identical_objects(remove_identicals=True, remove_orphans=True)
        for page in writer.pages:
            page.compress_content_streams()
        with open(dst_path, "wb") as f:
            writer.write(f)
        comp_size = dst_path.stat().st_size
        return {
            "success": True,
            "input_path": str(src_path),
            "output_path": str(dst_path),
            "original_size_bytes": orig_size,
            "compressed_size_bytes": comp_size,
            "original_size_mb": round(orig_size / (1024 * 1024), 2),
            "compressed_size_mb": round(comp_size / (1024 * 1024), 2),
            "reduction_ratio_percent": round((1 - comp_size / orig_size) * 100, 2),
            "pages": len(reader.pages),
            "images_optimized": 0,
            "mode_used": "pypdf_fallback",
        }
    except Exception as e:
        return {
            "success": False,
            "error": f"Fallback kompresi pypdf gagal: {e}",
            "file_path": str(src_path),
        }


def compress_pdf(
    file_path: str,
    output_path: Optional[str] = None,
    max_size_mb: Optional[float] = None,
    mode: str = "auto",
    quality: int = 40,
    scale: float = 0.70,
    grayscale: bool = True,
) -> Dict[str, Any]:
    """
    Mengompresi dan mereduksi ukuran berkas PDF secara kanonikal.

    Mendukung optimasi struktural lossless dan optimasi gambar raster selektif
    dengan downsampling & recompression JPEG/Grayscale, serta penargetan ukuran
    maksimal adaptif (max_size_mb).

    Args:
        file_path: Jalur berkas PDF sumber.
        output_path: Jalur berkas keluaran opsional (default: <nama>_compressed.pdf).
        max_size_mb: Target batas ukuran dalam MB (misal 5.0 atau 2.0).
        mode: Mode kompresi: 'auto', 'lossless', 'balanced', 'aggressive'.
        quality: Kualitas JPEG jika mode manual (10-100, default: 40).
        scale: Faktor penskalaan dimensi gambar (0.3-1.0, default: 0.70).
        grayscale: Ubah gambar raster scan menjadi grayscale untuk efisiensi (default: True).

    Returns:
        Dict berisi status eksekusi, jalur berkas, metrik ukuran, dan rasio reduksi.
    """
    try:
        src_path = Path(file_path).resolve()
        if not src_path.is_file():
            return {
                "success": False,
                "error": f"Berkas tidak ditemukan: {file_path}",
                "file_path": file_path,
            }

        orig_size = src_path.stat().st_size
        if orig_size == 0:
            return {
                "success": False,
                "error": "Berkas PDF kosong (0 byte)",
                "file_path": file_path,
            }

        if not output_path:
            dst_path = src_path.with_name(f"{src_path.stem}_compressed{src_path.suffix}")
        else:
            dst_path = Path(output_path).resolve()

        dst_path.parent.mkdir(parents=True, exist_ok=True)

        try:
            import fitz
            from PIL import Image
        except ImportError:
            return _compress_pdf_fallback_pypdf(src_path, dst_path, orig_size)

        # Susun profil kompresi berdasarkan mode dan batas target max_size_mb
        profiles = []
        if mode == "lossless":
            profiles = [{"lossless_only": True}]
        elif mode == "balanced":
            profiles = [{"scale": scale, "quality": quality, "gray": grayscale}]
        elif mode == "aggressive":
            profiles = [{"scale": 0.60, "quality": 30, "gray": True}]
        else:  # 'auto'
            if max_size_mb is not None:
                profiles = [
                    {"lossless_only": True},
                    {"scale": 0.75, "quality": 45, "gray": grayscale},
                    {"scale": 0.70, "quality": 38, "gray": grayscale},
                    {"scale": 0.65, "quality": 35, "gray": grayscale},
                    {"scale": 0.55, "quality": 28, "gray": True},
                ]
            else:
                profiles = [{"scale": scale, "quality": quality, "gray": grayscale}]

        used_mode = mode
        images_optimized = 0
        page_count = 0

        for idx, prof in enumerate(profiles):
            doc = fitz.open(str(src_path))
            page_count = len(doc)
            images_optimized = 0

            if not prof.get("lossless_only"):
                s_scale = prof.get("scale", 0.70)
                s_quality = prof.get("quality", 40)
                s_gray = prof.get("gray", True)
                processed_xrefs = set()

                for page in doc:
                    for img in page.get_images():
                        xref = img[0]
                        if xref in processed_xrefs:
                            continue
                        processed_xrefs.add(xref)

                        meta = doc.extract_image(xref)
                        raw_bytes = meta.get("image", b"")
                        w, h = meta.get("width", 0), meta.get("height", 0)

                        # Optimasi gambar berukuran signifikan (scan/tabel lampiran)
                        if len(raw_bytes) > 20000 and (w >= 300 or h >= 300):
                            try:
                                import io

                                im = Image.open(io.BytesIO(raw_bytes))
                                nw = max(1, int(w * s_scale))
                                nh = max(1, int(h * s_scale))
                                im_res = im.resize((nw, nh), Image.Resampling.LANCZOS)
                                if s_gray:
                                    im_res = im_res.convert("L")
                                else:
                                    im_res = im_res.convert("RGB")

                                buf = io.BytesIO()
                                im_res.save(buf, format="JPEG", quality=s_quality, optimize=True)
                                new_bytes = buf.getvalue()

                                doc.update_stream(xref, new_bytes, compress=False)
                                doc.xref_set_key(xref, "Width", str(nw))
                                doc.xref_set_key(xref, "Height", str(nh))
                                doc.xref_set_key(xref, "ColorSpace", "/DeviceGray" if s_gray else "/DeviceRGB")
                                doc.xref_set_key(xref, "Filter", "/DCTDecode")
                                images_optimized += 1
                            except Exception:
                                pass

            doc.save(str(dst_path), deflate=True, garbage=4, clean=True)
            doc.close()

            curr_size = dst_path.stat().st_size
            used_mode = "lossless" if prof.get("lossless_only") else f"profile_{idx+1}"

            if max_size_mb is not None:
                if curr_size <= max_size_mb * 1024 * 1024:
                    break
            else:
                break

        comp_size = dst_path.stat().st_size
        return {
            "success": True,
            "input_path": str(src_path),
            "output_path": str(dst_path),
            "original_size_bytes": orig_size,
            "compressed_size_bytes": comp_size,
            "original_size_mb": round(orig_size / (1024 * 1024), 2),
            "compressed_size_mb": round(comp_size / (1024 * 1024), 2),
            "reduction_ratio_percent": round((1 - comp_size / orig_size) * 100, 2),
            "pages": page_count,
            "images_optimized": images_optimized,
            "mode_used": used_mode,
        }
    except Exception as e:
        return {
            "success": False,
            "error": str(e),
            "file_path": file_path,
        }

