"""Tool dokumen: pdf_read (baca) + doc_write (docx/pptx/xlsx/md) + pdf_write (PDF).

Semua library murni-Python tanpa dependency sistem (pypdf, python-docx, python-pptx,
openpyxl, reportlab) — pengecualian dependency yang disetujui owner, lihat CLAUDE.md §7.
"""

import asyncio
import csv
from pathlib import Path
from xml.sax.saxutils import escape as _xml_escape

from pypdf import PdfReader

from infra.config import CONFIG
from infra.workspace import WorkspaceViolation, resolve_in_current_workspace
from tools.base import Tool

MAX_PDF_CHARS = CONFIG.tool_max_output


def _plain(value) -> str:
    """Teks → aman untuk `reportlab.Paragraph`.

    Audit 2026-09-25: Paragraph menafsirkan mini-markup (`<img src=...>`,
    `<a href=...>`, `<font>`). Konten dari LLM (bisa hasil prompt injection)
    SEBELUMNYA diteruskan mentah — `<img src="/path/di/luar/workspace.png"/>`
    menyematkan file lokal apa pun ke PDF, dan markup rusak menggagalkan render.
    Semua teks kini di-escape (tampil literal)."""
    return _xml_escape(str(value))


# Format dokumen yang didukung doc_write → ekstensi file.
DOC_FORMATS = {"docx", "pptx", "xlsx", "md"}

# Audit produksi 2026-07-30: karakter yang memicu Excel menafsirkan isi cell
# sebagai formula saat file dibuka (CSV/XLSX formula injection, OWASP) — bukan
# hanya CSV, XLSX pun rentan karena Excel men-sniff isi cell string yang
# diawali karakter ini sebagai formula terlepas dari tipe cell di XML.
_FORMULA_TRIGGER_CHARS = ("=", "+", "-", "@", "\t", "\r")


def _escape_formula_cell(value):
    """Cegah formula injection: string yang diawali karakter pemicu formula
    diberi prefix `'` (konvensi Excel sendiri untuk "paksa teks literal").
    Nilai non-string (angka, bool, None, dsb.) diteruskan apa adanya — tak
    boleh dipaksa jadi teks (merusak tipe cell numerik)."""
    if isinstance(value, str) and value.startswith(_FORMULA_TRIGGER_CHARS):
        return "'" + value
    return value


class PdfReadTool(Tool):
    name = "pdf_read"
    requires_approval = False

    async def execute(self, input_data: dict, vault, db=None) -> dict:
        path = (input_data.get("path") or "").strip()
        if not path:
            return {"error": "path wajib diisi"}
        try:
            safe = resolve_in_current_workspace(path, CONFIG.workspace_root)
        except WorkspaceViolation as e:
            return {"error": str(e)}
        if not safe.exists():
            return {"error": f"File tidak ditemukan: {path}"}
        if safe.is_dir():
            return {"error": f"'{path}' adalah direktori, bukan file PDF."}
        try:
            if safe.stat().st_size > 20 * 1024 * 1024:
                return {"error": "File PDF terlalu besar (maks 20 MiB)"}
        except OSError as e:
            return {"error": f"Gagal membaca metadata PDF: {e}"}

        # Audit 2026-09-25: parsing PDF CPU/IO-bound → di thread, bukan event loop.
        return await asyncio.to_thread(self._extract, safe, input_data.get("page"))

    def _extract(self, safe, page_arg) -> dict:
        try:
            reader = PdfReader(str(safe))
        except Exception as e:  # pypdf melempar beragam error parsing — tangani semua
            return {"error": f"Gagal membuka PDF: {e}"}

        # Halaman opsional: 1-indexed agar natural bagi user. Default: semua.
        total = len(reader.pages)
        try:
            if page_arg is not None:
                idx = int(page_arg) - 1
                if idx < 0 or idx >= total:
                    return {"error": f"Halaman {page_arg} di luar rentang (1..{total})"}
                pages = [reader.pages[idx]]
            else:
                pages = reader.pages
            parts: list[str] = []
            acc = 0
            for p in pages:
                chunk = p.extract_text() or ""
                parts.append(chunk)
                acc += len(chunk) + 1
                if acc > MAX_PDF_CHARS:
                    break
            text = "\n".join(parts)
        except Exception as e:
            return {"error": f"Gagal ekstrak teks: {e}"}

        return {
            "pages": total,
            "text": text[:MAX_PDF_CHARS],
            "truncated": len(text) > MAX_PDF_CHARS,
        }

    def schema(self) -> dict:
        return {
            "name": "pdf_read",
            "description": (
                "Ekstrak teks dari file PDF dalam workspace. "
                "Opsional 'page' (1-indexed) untuk satu halaman saja. "
                "Pakai untuk membaca dokumen/laporan/spec berformat PDF."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path PDF relatif ke workspace."},
                    "page": {
                        "type": "integer",
                        "description": "Nomor halaman (1-indexed). Kosong = semua.",
                    },
                },
                "required": ["path"],
            },
        }


class DocWriteTool(Tool):
    """Tulis dokumen terstruktur (docx/pptx/xlsx/md) ke workspace dari `content`.

    Destruktif (menulis ke filesystem) → requires_approval=True, konsisten file_write.
    Library doc di-import LAZY di dalam execute agar dependency opsional yang hilang
    menghasilkan error anggun, bukan menggagalkan import seluruh modul tools (§1.3).
    """

    name = "doc_write"
    requires_approval = True

    async def execute(self, input_data: dict, vault, db=None) -> dict:
        path = (input_data.get("path") or "").strip()
        fmt = (input_data.get("format") or "").strip().lower()
        content = input_data.get("content")
        if not path:
            return {"error": "path wajib diisi"}
        if fmt not in DOC_FORMATS:
            return {"error": f"format harus salah satu: {', '.join(sorted(DOC_FORMATS))}"}
        try:
            safe = resolve_in_current_workspace(path, CONFIG.workspace_root, write=True)
        except WorkspaceViolation as e:
            return {"error": str(e)}
        if safe.suffix.lower() != f".{fmt}":
            return {
                "error": (
                    f"Ekstensi file '{safe.suffix or '(tanpa ekstensi)'}' tidak cocok dengan format '{fmt}'. "
                    f"Gunakan ekstensi '.{fmt}'."
                )
            }
        if safe.is_dir():
            return {"error": f"'{path}' adalah direktori."}
        try:
            safe.parent.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            return {"error": f"Gagal membuat direktori induk untuk '{path}': {e}"}

        writer = {
            "md": self._write_md,
            "docx": self._write_docx,
            "pptx": self._write_pptx,
            "xlsx": self._write_xlsx,
        }[fmt]
        try:
            # Audit 2026-09-25: penulisan dokumen sinkron → thread (tak memblokir loop).
            await asyncio.to_thread(writer, safe, content)
        except ImportError as e:
            return {"error": f"Library untuk format {fmt} tidak terpasang: {e}"}
        except (ValueError, TypeError) as e:
            return {"error": f"Struktur content tidak valid untuk {fmt}: {e}"}
        except Exception as e:  # noqa: BLE001 — penulisan dokumen harus gagal anggun
            return {"error": f"Gagal menulis {fmt}: {e}"}

        return {"path": path, "format": fmt, "ok": True}

    # ── Penulis per-format. content fleksibel: str (md) atau struktur (lainnya). ──

    def _write_md(self, safe, content) -> None:
        """Markdown/teks: content boleh string langsung, atau {title, sections:[{heading,body}]}."""
        if isinstance(content, str):
            text = content
        elif isinstance(content, dict):
            parts = []
            if content.get("title"):
                parts.append(f"# {content['title']}\n")
            sections = content.get("sections", [])
            if not isinstance(sections, list):
                raise TypeError("sections harus berupa list")
            for sec in sections:
                if not isinstance(sec, dict):
                    raise TypeError("setiap item sections harus objek")
                if sec.get("heading"):
                    parts.append(f"## {sec['heading']}")
                if sec.get("body"):
                    parts.append(str(sec["body"]) + "\n")
            text = "\n".join(parts)
        else:
            raise TypeError("content md harus string atau objek {title, sections}")
        safe.write_text(text, encoding="utf-8")

    def _write_docx(self, safe, content) -> None:
        """Word: content = {title?, sections:[{heading?, body?, bullets?[]}]}."""
        from docx import Document

        if not isinstance(content, dict):
            raise TypeError("content docx harus objek {title, sections}")
        doc = Document()
        if content.get("title"):
            doc.add_heading(str(content["title"]), level=0)
        sections = content.get("sections", [])
        if not isinstance(sections, list):
            raise TypeError("sections harus berupa list")
        for sec in sections:
            if not isinstance(sec, dict):
                raise TypeError("setiap item sections harus objek")
            if sec.get("heading"):
                doc.add_heading(str(sec["heading"]), level=1)
            if sec.get("body"):
                doc.add_paragraph(str(sec["body"]))
            for b in sec.get("bullets", []):
                doc.add_paragraph(str(b), style="List Bullet")
        doc.save(str(safe))

    def _write_pptx(self, safe, content) -> None:
        """PowerPoint: content = {title?, slides:[{title, bullets:[]}]}."""
        from pptx import Presentation

        if not isinstance(content, dict):
            raise TypeError("content pptx harus objek {title, slides}")
        prs = Presentation()
        slides = content.get("slides", [])
        if not isinstance(slides, list):
            raise TypeError("slides harus berupa list")
        if content.get("title"):  # slide judul
            layout = prs.slide_layouts[0]
            s = prs.slides.add_slide(layout)
            s.shapes.title.text = str(content["title"])
        for sl in slides:
            if not isinstance(sl, dict):
                raise TypeError("setiap item slides harus objek")
            layout = prs.slide_layouts[1]  # judul + konten
            s = prs.slides.add_slide(layout)
            s.shapes.title.text = str(sl.get("title", ""))
            body = s.placeholders[1].text_frame
            bullets = sl.get("bullets", [])
            for i, b in enumerate(bullets):
                para = body.paragraphs[0] if i == 0 else body.add_paragraph()
                para.text = str(b)
        prs.save(str(safe))

    def _write_xlsx(self, safe, content) -> None:
        """Spreadsheet: content = {sheet?, rows:[[..],[..]]} atau {headers:[], rows:[]}."""
        from openpyxl import Workbook

        if not isinstance(content, dict):
            raise TypeError("content xlsx harus objek {rows} / {headers, rows}")
        wb = Workbook()
        ws = wb.active
        ws.title = str(content.get("sheet", "Sheet1"))[:31]
        if content.get("headers"):
            ws.append([_escape_formula_cell(h) for h in content["headers"]])
        for row in content.get("rows", []):
            if not isinstance(row, list):
                raise TypeError("setiap rows harus list sel")
            ws.append([_escape_formula_cell(cell) for cell in row])
        wb.save(str(safe))

    def schema(self) -> dict:
        return {
            "name": "doc_write",
            "description": (
                "Tulis dokumen ke workspace dalam format docx/pptx/xlsx/md. "
                "content menyesuaikan format: md→string atau {title,sections}; "
                "docx→{title,sections:[{heading,body,bullets}]}; "
                "pptx→{title,slides:[{title,bullets}]}; xlsx→{headers,rows:[[..]]}. "
                "Butuh approval (menulis file)."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path output relatif ke workspace."},
                    "format": {
                        "type": "string",
                        "enum": sorted(DOC_FORMATS),
                        "description": "Format dokumen.",
                    },
                    "content": {
                        "description": "Isi terstruktur sesuai format (lihat description).",
                    },
                },
                "required": ["path", "format", "content"],
            },
        }


class PdfWriteTool(Tool):
    """Tulis PDF terstruktur ke workspace via reportlab (murni-Python).

    Destruktif (menulis file) → requires_approval=True. reportlab di-import lazy
    agar dependency hilang gagal anggun (§1.3). content = {title?, sections:[{heading?,
    body?, bullets?:[]}]} — sama bentuk dengan doc_write docx untuk konsistensi.
    """

    name = "pdf_write"
    requires_approval = True

    async def execute(self, input_data: dict, vault, db=None) -> dict:
        path = (input_data.get("path") or "").strip()
        content = input_data.get("content")
        if not path:
            return {"error": "path wajib diisi"}
        if not isinstance(content, dict):
            return {"error": "content harus objek {title, sections}"}
        try:
            safe = resolve_in_current_workspace(path, CONFIG.workspace_root, write=True)
        except WorkspaceViolation as e:
            return {"error": str(e)}
        if safe.suffix.lower() != ".pdf":
            return {
                "error": (
                    f"Ekstensi file '{safe.suffix or '(tanpa ekstensi)'}' tidak cocok dengan format 'pdf'. "
                    "Gunakan ekstensi '.pdf'."
                )
            }
        if safe.is_dir():
            return {"error": f"'{path}' adalah direktori."}
        try:
            safe.parent.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            return {"error": f"Gagal membuat direktori induk untuk '{path}': {e}"}

        try:
            await asyncio.to_thread(self._render, str(safe), content)
        except ImportError as e:
            return {"error": f"reportlab tidak terpasang: {e}"}
        except Exception as e:  # noqa: BLE001 — penulisan PDF harus gagal anggun
            return {"error": f"Gagal menulis PDF: {e}"}
        return {"path": path, "format": "pdf", "ok": True}

    def _render(self, out_path: str, content: dict) -> None:
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import getSampleStyleSheet
        from reportlab.platypus import ListFlowable, ListItem, Paragraph, SimpleDocTemplate, Spacer

        styles = getSampleStyleSheet()
        flow = []
        if content.get("title"):
            flow.append(Paragraph(_plain(content["title"]), styles["Title"]))
            flow.append(Spacer(1, 12))
        sections = content.get("sections", [])
        if not isinstance(sections, list):
            raise TypeError("sections harus berupa list")
        for sec in sections:
            if not isinstance(sec, dict):
                raise TypeError("setiap item sections harus objek")
            if sec.get("heading"):
                flow.append(Paragraph(_plain(sec["heading"]), styles["Heading2"]))
            if sec.get("body"):
                flow.append(Paragraph(_plain(sec["body"]), styles["BodyText"]))
            bullets = sec.get("bullets", [])
            if bullets:
                items = [ListItem(Paragraph(_plain(b), styles["BodyText"])) for b in bullets]
                flow.append(ListFlowable(items, bulletType="bullet"))
            flow.append(Spacer(1, 8))
        SimpleDocTemplate(out_path, pagesize=A4).build(flow)

    def schema(self) -> dict:
        return {
            "name": "pdf_write",
            "description": (
                "Tulis dokumen PDF ke workspace dari struktur {title?, sections:[{heading?, "
                "body?, bullets?:[]}]}. Untuk Word pakai doc_write (format docx). "
                "Butuh approval (menulis file)."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path .pdf relatif ke workspace."},
                    "content": {"description": "Struktur {title, sections} (lihat description)."},
                },
                "required": ["path", "content"],
            },
        }


_DOC_READ_EXTS = {".docx", ".pptx", ".xlsx", ".csv", ".tsv"}


class DocReadTool(Tool):
    """Baca teks terstruktur dari file .docx/.pptx/.xlsx/.csv/.tsv di workspace."""

    name = "doc_read"
    requires_approval = False

    async def execute(self, input_data: dict, vault, db=None) -> dict:
        path = (input_data.get("path") or "").strip()
        sheet = (input_data.get("sheet") or "").strip() or None
        if not path:
            return {"error": "path wajib diisi"}
        try:
            safe = resolve_in_current_workspace(path, CONFIG.workspace_root)
        except WorkspaceViolation as e:
            return {"error": str(e)}
        if not safe.exists():
            return {"error": f"File tidak ditemukan: {path}"}
        if safe.is_dir():
            return {"error": f"'{path}' adalah direktori, bukan dokumen."}
        try:
            if safe.stat().st_size > 20 * 1024 * 1024:
                return {"error": "File dokumen terlalu besar (maks 20 MiB)"}
        except OSError as e:
            return {"error": f"Gagal membaca metadata dokumen: {e}"}
        ext = safe.suffix.lower()
        if ext not in _DOC_READ_EXTS:
            return {
                "error": f"Ekstensi '{ext}' tidak didukung (dukung: {', '.join(sorted(_DOC_READ_EXTS))})"
            }
        try:
            text = await asyncio.to_thread(self._read_sync, safe, ext, sheet)
        except ImportError as e:
            return {"error": f"Library untuk {ext} tidak terpasang: {e}"}
        except Exception as e:  # noqa: BLE001 — gagal anggun pada dokumen rusak
            return {"error": f"Gagal membaca {path}: {e}"}
        return {
            "path": path,
            "format": ext.lstrip("."),
            "content": text[:MAX_PDF_CHARS],
            "truncated": len(text) > MAX_PDF_CHARS,
        }

    def _read_sync(self, safe: Path, ext: str, sheet: str | None) -> str:
        def _append_bounded(parts: list[str], acc: int, text: str) -> int:
            parts.append(text)
            return acc + len(text) + 1

        if ext == ".docx":
            from docx import Document

            doc = Document(str(safe))
            parts: list[str] = []
            acc = 0
            for p in doc.paragraphs:
                if p.text:
                    acc = _append_bounded(parts, acc, p.text)
                    if acc > MAX_PDF_CHARS:
                        return "\n".join(parts)
            for tbl in doc.tables:
                for row in tbl.rows:
                    acc = _append_bounded(parts, acc, " | ".join(c.text.strip() for c in row.cells))
                    if acc > MAX_PDF_CHARS:
                        return "\n".join(parts)
            return "\n".join(parts)
        if ext == ".pptx":
            from pptx import Presentation

            prs = Presentation(str(safe))
            parts = []
            acc = 0
            for idx, slide in enumerate(prs.slides, 1):
                acc = _append_bounded(parts, acc, f"--- Slide {idx} ---")
                for shape in slide.shapes:
                    if shape.has_text_frame and shape.text_frame.text.strip():
                        acc = _append_bounded(parts, acc, shape.text_frame.text.strip())
                    if shape.has_table:
                        for row in shape.table.rows:
                            acc = _append_bounded(
                                parts, acc, " | ".join(c.text.strip() for c in row.cells)
                            )
                            if acc > MAX_PDF_CHARS:
                                return "\n".join(parts)
                    if acc > MAX_PDF_CHARS:
                        return "\n".join(parts)
            return "\n".join(parts)
        if ext == ".xlsx":
            from openpyxl import load_workbook

            wb = load_workbook(str(safe), read_only=True, data_only=True)
            try:
                names = [sheet] if (sheet and sheet in wb.sheetnames) else wb.sheetnames
                parts = []
                acc = 0
                for name in names:
                    ws = wb[name]
                    acc = _append_bounded(parts, acc, f"=== Sheet: {name} ===")
                    for row in ws.iter_rows(values_only=True):
                        acc = _append_bounded(
                            parts, acc, " | ".join("" if v is None else str(v) for v in row)
                        )
                        if acc > MAX_PDF_CHARS:
                            return "\n".join(parts)
                return "\n".join(parts)
            finally:
                wb.close()
        delim = "\t" if ext == ".tsv" else ","
        parts = []
        acc = 0
        with open(safe, encoding="utf-8", errors="replace", newline="") as f:
            reader = csv.reader(f, delimiter=delim)
            for row in reader:
                acc = _append_bounded(parts, acc, " | ".join(row))
                if acc > MAX_PDF_CHARS:
                    break
        return "\n".join(parts)

    def schema(self) -> dict:
        return {
            "name": "doc_read",
            "description": (
                "Ekstrak teks dari dokumen .docx, .pptx, .xlsx, .csv, atau .tsv di dalam workspace. "
                "Untuk file PDF gunakan pdf_read; untuk file teks biasa gunakan file_read."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path dokumen relatif ke workspace."},
                    "sheet": {
                        "type": "string",
                        "description": "Nama sheet opsional (khusus .xlsx).",
                    },
                },
                "required": ["path"],
            },
        }
