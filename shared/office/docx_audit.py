"""Pemeriksaan format DOCX naskah dinas (logika murni, tanpa dependensi MCP).

Modul ini adalah satu-satunya sumber aturan audit (``shared/office/docx_audit.py``).
Dipakai oleh:

- ``scripts/ops/lint_naskah_docx.py`` (CLI pra-serah)
- ``scripts/ops/docx_diff_harness.py`` (diff & matriks penyandingan)
- tool MCP ``docx_inspect`` pada ``servers/office/tools/docx_tools.py``

Aturan yang diperiksa mengikuti cacat berulang template naskah dinas Ditjen Bina
Bangda: placeholder tersisa, kata sapaan, huruf tebal/garis bawah, font di luar
Arial, paragraf kosong pembawa page break, media tak terpakai, nomor yang diketik
manual, dan penanda nomor naskah yang belum diisi.
"""
from __future__ import annotations

import asyncio
import difflib
import re
import shutil
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import docx
from docx.oxml.ns import qn

SAPAAN = re.compile(r"\b(bapak|ibu|saudara)\b", re.I)
PLACEHOLDER = re.compile(r"\{\{[^}]*\}\}")
NOMOR_MANUAL = re.compile(r"^(?:\d{1,2}\.|[a-z]\.)\s+\S")
PENANDA_NOMOR = re.compile(r"/\s{2,}/")
MEDIA_REL = re.compile(r'Target="media/([^"]+)"')
TEMA_FONT = re.compile(r'w:asciiTheme="([^"]+)"')

TINGKAT_ERROR = "ERROR"
TINGKAT_WARN = "WARN"
TINGKAT_NOTE = "NOTE"


def _teks_paragraf(par) -> str:
    return par.text.strip()


def _runs(document):
    for par in document.paragraphs:
        for run in par.runs:
            yield par, run
    for tabel in document.tables:
        for baris in tabel.rows:
            for sel in baris.cells:
                for par in sel.paragraphs:
                    for run in par.runs:
                        yield par, run


def _punya_numpr(par) -> bool:
    pPr = par._p.pPr
    return pPr is not None and pPr.find(qn("w:numPr")) is not None


def _page_break_kosong(par) -> bool:
    if _teks_paragraf(par):
        return False
    for br in par._p.findall(".//" + qn("w:br")):
        if br.get(qn("w:type")) == "page":
            return True
    return False


def _num_info(par) -> tuple[str | None, str | None]:
    pPr = par._p.pPr
    if pPr is None:
        return None, None
    numpr = pPr.find(qn("w:numPr"))
    if numpr is None:
        return None, None
    num_id = numpr.find(qn("w:numId"))
    ilvl = numpr.find(qn("w:ilvl"))
    return (
        num_id.get(qn("w:val")) if num_id is not None else None,
        ilvl.get(qn("w:val")) if ilvl is not None else None,
    )


def detail_paragraf(dokumen, teks_maks: int | None = 200) -> list[dict]:
    """Ringkasan properti tiap paragraf untuk perbandingan format.

    ``teks_maks`` membatasi panjang teks (default 200 karakter untuk tampilan
    inspeksi); ``teks_maks=None`` mempertahankan teks utuh agar ``docx_diff``
    tidak melaporkan selisih yang terpotong.
    """
    hasil = []
    for indeks, par in enumerate(dokumen.paragraphs):
        pf = par.paragraph_format
        num_id, ilvl = _num_info(par)
        isi = [r for r in par.runs if r.text.strip()]
        pertama = isi[0] if isi else None
        teks = par.text.strip()
        if teks_maks is not None:
            teks = teks[:teks_maks]
        hasil.append({
            "indeks": indeks,
            "teks": teks,
            "gaya": par.style.name if par.style is not None else None,
            "left_pt": round(pf.left_indent.pt, 1) if pf.left_indent is not None else None,
            "first_pt": (round(pf.first_line_indent.pt, 1)
                         if pf.first_line_indent is not None else None),
            "num_id": num_id,
            "ilvl": ilvl,
            "align": str(pf.alignment).split(".")[-1] if pf.alignment is not None else None,
            "tebal": any(bool(r.bold) for r in isi),
            "garis_bawah": any(bool(r.underline) for r in isi),
            "font": pertama.font.name if pertama is not None else None,
            "ukuran_pt": (pertama.font.size.pt
                          if pertama is not None and pertama.font.size is not None else None),
        })
    return hasil


def ringkasan_media(media: list[str], tak_terpakai: list[str]) -> dict:
    """Ringkasan media tertanam dan yang tidak dirujuk dokumen."""
    return {"total": len(media), "tidak_terpakai": tak_terpakai}


MEDAN_BANDING = (
    "left_pt",
    "first_pt",
    "num_id",
    "ilvl",
    "align",
    "tebal",
    "garis_bawah",
    "font",
    "ukuran_pt",
)


def _muat_detail(jalur: Path, teks_maks: int | None = 200) -> list[dict]:
    jalur = Path(jalur)
    if not jalur.is_file():
        raise FileNotFoundError(f"berkas tidak ditemukan: {jalur}")
    try:
        dokumen = docx.Document(str(jalur))
    except Exception as exc:  # noqa: BLE001 - permukaan pesan asli ke pengguna
        raise ValueError(f"gagal membuka DOCX: {exc}") from exc
    return detail_paragraf(dokumen, teks_maks=teks_maks)


def bandingkan(path_a: Path, path_b: Path, max_items: int = 50) -> dict:
    """Bandingkan dua DOCX pada tingkat teks dan properti paragraf.

    Paragraf dicocokkan berurutan berdasarkan kemiripan teks (difflib). Paragraf
    yang hanya ada di satu sisi dilaporkan sebagai ``ditambah``/``dihapus``.
    """
    batas = max(1, int(max_items))
    da = _muat_detail(path_a, teks_maks=None)
    db = _muat_detail(path_b, teks_maks=None)

    selisih: list[dict] = []
    paragraf_berbeda: set[int] = set()
    ditambah = dihapus = 0
    sama_teks = True

    def catat(indeks: int, medan: str, nilai_a, nilai_b) -> None:
        selisih.append({
            "indeks": indeks, "medan": medan, "nilai_a": nilai_a, "nilai_b": nilai_b,
        })
        paragraf_berbeda.add(indeks)

    def banding_properti(a: dict, b: dict) -> None:
        for medan in MEDAN_BANDING:
            if a[medan] != b[medan]:
                catat(b["indeks"], medan, a[medan], b[medan])

    pencocok = difflib.SequenceMatcher(
        None, [p["teks"] for p in da], [p["teks"] for p in db], autojunk=False
    )
    for tag, i1, i2, j1, j2 in pencocok.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                banding_properti(da[i1 + k], db[j1 + k])
            continue

        pasangan = min(i2 - i1, j2 - j1) if tag == "replace" else 0
        for k in range(pasangan):
            a, b = da[i1 + k], db[j1 + k]
            if a["teks"] != b["teks"]:
                sama_teks = False
                catat(b["indeks"], "teks", a["teks"], b["teks"])
            banding_properti(a, b)
        for a in da[i1 + pasangan:i2]:
            dihapus += 1
            sama_teks = False
            catat(a["indeks"], "dihapus", a["teks"], None)
        for b in db[j1 + pasangan:j2]:
            ditambah += 1
            sama_teks = False
            catat(b["indeks"], "ditambah", None, b["teks"])

    total = len(selisih)
    return {
        "berkas_a": str(path_a),
        "berkas_b": str(path_b),
        "ringkasan": {
            "paragraf_a": len(da),
            "paragraf_b": len(db),
            "selisih_medan": total,
            "paragraf_berbeda": len(paragraf_berbeda),
            "ditambah": ditambah,
            "dihapus": dihapus,
            "sama_teks": sama_teks,
            "dipotong": total > batas,
        },
        "selisih": selisih[:batas],
    }


# ------------------------------------------------------------- geometri PDF
NS_XHTML = "{http://www.w3.org/1999/xhtml}"
BATAS_KELUARAN_BBOX = 30 * 1024 * 1024
TOLERANSI_BARIS_PT = 1.5


class PdfTextMissingError(RuntimeError):
    """Biner ``pdftotext`` (poppler-utils) tidak tersedia."""


class PdfParseError(ValueError):
    """Keluaran ``pdftotext -bbox`` tidak dapat dibaca."""


def urai_bbox(xml_text: str) -> list[dict]:
    """Ubah keluaran ``pdftotext -bbox`` menjadi baris teks berkoordinat."""
    try:
        akar = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise PdfParseError(f"keluaran bbox tidak valid: {exc}") from exc

    halaman: list[dict] = []
    for indeks, page in enumerate(akar.iter(f"{NS_XHTML}page"), start=1):
        kata = []
        for w in page.iter(f"{NS_XHTML}word"):
            teks = (w.text or "").strip()
            if not teks:
                continue
            try:
                kata.append((float(w.get("yMin")), float(w.get("xMin")), teks))
            except (TypeError, ValueError):
                continue
        kata.sort(key=lambda k: (k[0], k[1]))

        baris: list[dict] = []
        for y, x, teks in kata:
            if baris and abs(y - baris[-1]["_y"]) <= TOLERANSI_BARIS_PT:
                baris[-1]["teks"] = f"{baris[-1]['teks']} {teks}"
                continue
            baris.append({"_y": y, "y": round(y, 1), "x": round(x, 1), "teks": teks})
        for b in baris:
            b.pop("_y", None)

        halaman.append({
            "nomor": indeks,
            "lebar": round(float(page.get("width", 0) or 0), 1),
            "tinggi": round(float(page.get("height", 0) or 0), 1),
            "baris": baris,
        })
    return halaman


def cari_kata_kunci(halaman: list[dict], kata_kunci: list[str]) -> list[dict]:
    """Kembalikan baris yang memuat kata kunci (tidak peka huruf besar/kecil)."""
    kunci = [(k.strip(), k.strip().lower()) for k in kata_kunci if k and k.strip()]
    if not kunci:
        return []
    hasil = []
    for hal in halaman:
        for baris in hal["baris"]:
            teks = baris["teks"].lower()
            for asli, kecil in kunci:
                if kecil in teks:
                    hasil.append({
                        "kata_kunci": asli,
                        "halaman": hal["nomor"],
                        "x": baris["x"],
                        "y": baris["y"],
                        "teks": baris["teks"],
                    })
    return hasil


async def geometri_pdf(
    jalur: Path,
    halaman: int | list[int] | None = None,
    kata_kunci: list[str] | None = None,
    timeout: float = 20.0,
) -> dict:
    """Ukur posisi baris teks pada PDF melalui ``pdftotext -bbox``."""
    jalur = Path(jalur)
    if not jalur.is_file():
        raise FileNotFoundError(f"berkas tidak ditemukan: {jalur}")

    biner = shutil.which("pdftotext")
    if biner is None:
        raise PdfTextMissingError(
            "pdftotext tidak ditemukan. Pasang poppler-utils (mis. "
            "`sudo apt install poppler-utils`) agar geometri PDF dapat diukur."
        )

    proses = await asyncio.create_subprocess_exec(
        biner, "-bbox", str(jalur), "-",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        keluaran, galat = await asyncio.wait_for(proses.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proses.kill()
        await proses.wait()
        raise

    if proses.returncode != 0:
        pesan = galat.decode("utf-8", "replace").strip()[:300]
        raise PdfParseError(f"pdftotext gagal (exit {proses.returncode}): {pesan}")
    if len(keluaran) > BATAS_KELUARAN_BBOX:
        raise PdfParseError(
            f"keluaran bbox melebihi {BATAS_KELUARAN_BBOX // (1024 * 1024)} MB; "
            "ukur per rentang halaman"
        )

    semua = urai_bbox(keluaran.decode("utf-8", "replace"))
    if isinstance(halaman, int):
        diminta = [halaman]
    elif isinstance(halaman, list):
        diminta = [int(h) for h in halaman]
    else:
        diminta = []
    if any(h < 1 for h in diminta):
        raise PdfParseError("nomor halaman dimulai dari 1")

    dipilih = [h for h in semua if not diminta or h["nomor"] in diminta]
    return {
        "berkas": str(jalur),
        "jumlah_halaman": len(semua),
        "halaman": dipilih,
        "cocok": cari_kata_kunci(dipilih, kata_kunci or []),
    }


def periksa(
    jalur: Path,
    profil: str = "umum",
    sertakan_media: bool = False,
    sertakan_paragraf: bool = False,
) -> dict:
    """Audit satu berkas DOCX dan kembalikan temuan terstruktur.

    ``profil`` bernilai ``"umum"`` atau ``"nota"``. Profil ``nota`` mewajibkan
    gambar kop Garuda (``<w:drawing>``). ``sertakan_media`` dan
    ``sertakan_paragraf`` menambah kunci keluaran tanpa mengubah kunci lama.
    """
    jalur = Path(jalur)
    temuan: list[dict] = []

    def catat(tingkat: str, kode: str, pesan: str) -> None:
        temuan.append({"tingkat": tingkat, "kode": kode, "pesan": pesan})

    if not jalur.is_file():
        raise FileNotFoundError(f"berkas tidak ditemukan: {jalur}")

    try:
        dokumen = docx.Document(str(jalur))
    except Exception as exc:  # noqa: BLE001 - permukaan pesan asli ke pengguna
        raise ValueError(f"gagal membuka DOCX: {exc}") from exc

    with zipfile.ZipFile(jalur) as z:
        if z.testzip() is not None:
            catat(TINGKAT_ERROR, "zip", "arsip DOCX korup (zip test gagal)")
        xml = z.read("word/document.xml").decode()
        try:
            rels = z.read("word/_rels/document.xml.rels").decode()
        except KeyError:
            rels = ""
        media = [n for n in z.namelist() if n.startswith("word/media/")]

    for placeholder in sorted(set(PLACEHOLDER.findall(xml))):
        catat(TINGKAT_ERROR, "placeholder", f"placeholder tersisa: {placeholder}")

    teks = "\n".join(_teks_paragraf(p) for p in dokumen.paragraphs)
    for tabel in dokumen.tables:
        for baris in tabel.rows:
            for sel in baris.cells:
                teks += "\n" + sel.text
    sapaan = sorted({m.group(0).lower() for m in SAPAAN.finditer(teks)})
    if sapaan:
        catat(TINGKAT_ERROR, "sapaan", f"kata sapaan terlarang: {', '.join(sapaan)}")

    if profil == "nota" and not re.search(r"<w:drawing>", xml):
        catat(TINGKAT_WARN, "kop", "tidak ada gambar kop (<w:drawing>) pada dokumen")

    dipakai = set(MEDIA_REL.findall(rels))
    tak_terpakai = [m for m in media if m.split("/")[-1] not in dipakai]
    for m in tak_terpakai:
        catat(TINGKAT_WARN, "media", f"media tidak dirujuk dokumen: {m}")

    for par in dokumen.paragraphs:
        if _page_break_kosong(par):
            catat(TINGKAT_WARN, "page-break",
                  "paragraf kosong membawa page break (risiko halaman yatim)")
        t = _teks_paragraf(par)
        if t and NOMOR_MANUAL.match(t) and not _punya_numpr(par):
            catat(TINGKAT_WARN, "nomor-manual", f"nomor diketik manual: {t[:60]}")

    if PENANDA_NOMOR.search(teks):
        catat(TINGKAT_NOTE, "nomor-kosong",
              "penanda nomor naskah belum diisi (mis. 000.1.5/   /PUU)")

    tebal, garis, tema, font_lain = [], [], [], []
    for par, run in _runs(dokumen):
        if not run.text.strip():
            continue
        if run.bold:
            tebal.append(run.text[:40])
        if run.underline:
            garis.append(run.text[:40])
        if run.font.name and run.font.name != "Arial":
            font_lain.append(f"{run.text[:30]} ({run.font.name})")
        rfonts = run._element.rPr.find(qn("w:rFonts")) if run._element.rPr is not None else None
        if rfonts is not None and rfonts.get(qn("w:asciiTheme")):
            tema.append(run.text[:40])

    for t in tebal[:5]:
        catat(TINGKAT_WARN, "bold", f"teks tebal: {t}")
    for t in garis[:5]:
        catat(TINGKAT_WARN, "underline", f"teks bergaris bawah: {t}")
    for t in tema[:5]:
        catat(TINGKAT_WARN, "font-tema", f"font tema (bukan Arial eksplisit): {t}")
    for t in font_lain[:5]:
        catat(TINGKAT_WARN, "font", f"font selain Arial: {t}")

    hasil = {
        "berkas": str(jalur),
        "paragraf": len(dokumen.paragraphs),
        "tabel": len(dokumen.tables),
        "drawing": xml.count("<w:drawing>"),
        "temuan": temuan,
        "error": sum(1 for t in temuan if t["tingkat"] == TINGKAT_ERROR),
        "peringatan": sum(1 for t in temuan if t["tingkat"] == TINGKAT_WARN),
        "catatan": sum(1 for t in temuan if t["tingkat"] == TINGKAT_NOTE),
    }
    if sertakan_media:
        hasil["media"] = ringkasan_media(media, tak_terpakai)
    if sertakan_paragraf:
        hasil["paragraf_detail"] = detail_paragraf(dokumen)
    return hasil
