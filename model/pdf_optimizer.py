"""
Internal optimizer implementation for `檔案 > 另存為最佳化的副本`.

Design constraints:
- Latency-first: preset `平衡` must be fast for large PDFs.
- Never mutate the live active `fitz.Document` in-place; always operate on a disposable working document.
- Avoid cloning live bytes for clean file-backed sessions (reopen from path instead).
- Image rewrite is the dominant cost; parallelize when safe, otherwise fall back to serial mode.
- Post-save packaging (linearize/object streams) is optional and only run when requested.

`PDFModel` is the public facade; it re-exports the schema types and delegates to this module.
"""

from __future__ import annotations

import io
import json
import logging
import os
import secrets
import shutil
import sys
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

import fitz

from model.doc_bytes import isolated_copy
from model.ocr_layer import without_layer
from utils.path_staging import replace_file, staging_sibling
from utils.pdf_object_source import exact_set_key

if TYPE_CHECKING:
    from model.pdf_model import PDFModel

logger = logging.getLogger(__name__)
logging.getLogger("PIL").setLevel(logging.INFO)
logging.getLogger("PIL.PngImagePlugin").setLevel(logging.INFO)


def _pil_image():
    try:
        from PIL import Image
        return Image
    except ImportError:
        return None


def _pikepdf():
    try:
        import pikepdf
        return pikepdf
    except ImportError:
        return None


_IMAGE_REWRITE_WORKER_DOC: fitz.Document | None = None
_MIN_PARALLEL_IMAGE_REWRITES = 4
_MAX_PARALLEL_IMAGE_WORKERS = 4
_LARGE_OPTIMIZE_BYTES = 20 * 1024 * 1024
_LARGE_OPTIMIZE_IMAGE_COUNT = 40


@dataclass(frozen=True)
class PdfOptimizeOptions:
    preset: str = "平衡"
    optimize_images: bool = True
    image_dpi_target: int = 150
    image_dpi_threshold: int = 225
    image_jpeg_quality: int = 60
    optimize_color_images: bool = True
    optimize_gray_images: bool = True
    optimize_bitonal_images: bool = True
    optimize_fonts: bool = True
    subset_fonts: bool = True
    remove_metadata: bool = False
    remove_xml_metadata: bool = False
    content_cleanup: bool = True
    garbage_level: int = 1
    deflate_streams: bool = True
    deflate_images: bool = True
    deflate_fonts: bool = True
    use_object_streams: bool = True
    linearize: bool = False
    compression_effort: int = 6


@dataclass(frozen=True)
class PdfAuditItem:
    label: str
    count: int
    bytes_used: int
    percent: float


@dataclass(frozen=True)
class PdfAuditReport:
    pdf_version: str
    compatibility: str
    total_bytes: int
    items: list[PdfAuditItem]


@dataclass(frozen=True)
class PdfOptimizationResult:
    output_path: str
    original_bytes: int
    optimized_bytes: int
    bytes_saved: int
    percent_saved: float
    applied_preset: str
    applied_summary: list[str]


@dataclass(frozen=True)
class PdfOptimizeExecutionProfile:
    run_content_cleanup: bool
    run_subset_fonts: bool
    allow_extracted_parallel_fallback: bool


class PdfOptimizeError(RuntimeError):
    """User-facing domain error from the PDF optimize pipeline.

    Raised when a requested optimization capability is unavailable (e.g. linearize
    without pikepdf) or when a fatal pipeline failure occurs. The message string is
    already user-readable Chinese text; callers should not re-wrap it.
    """


@dataclass(frozen=True)
class OptimizeOutputCredentials:
    """Immutable credentials chosen for an encrypted optimized copy."""

    owner_password: str
    user_password: str

    def __post_init__(self) -> None:
        if not self.owner_password and not self.user_password:
            raise PdfOptimizeError("owner and user passwords cannot both be blank")


@dataclass(frozen=True)
class OptimizeSourceSnapshot:
    """Source identity and data frozen on the caller (GUI) thread.

    Exactly one of ``source_path`` and ``source_bytes`` is populated.  A path snapshot
    includes its stat identity and authentication descriptor; a memory snapshot already
    contains all pending document/tool changes and therefore needs no live model reads.
    """

    session_id: str
    source_path: str | None
    source_size: int
    source_mtime_ns: int | None
    source_bytes: bytes | None
    overlay_metadata: tuple[str, ...]
    encryption: EncryptionDescriptor | None
    secure_save_required: bool
    # Canonical paths the source session protects because it is latched
    # damaged (``PDFModel.damaged_protected_paths``, F14-DMG-1), frozen here so
    # the worker never reads live session state.  The copy may not target them.
    damaged_protected_paths: frozenset[str] = frozenset()


def _init_image_rewrite_worker(source_path: str) -> None:
    global _IMAGE_REWRITE_WORKER_DOC
    _IMAGE_REWRITE_WORKER_DOC = fitz.open(source_path)


def _classify_worker_pil_image_mode(mode: str) -> str:
    normalized = (mode or "").upper()
    if normalized == "1":
        return "bitonal"
    if normalized in {"L", "LA"}:
        return "gray"
    return "color"


def _transcode_image_payload(
    image_bytes: bytes,
    max_dpi: float,
    settings: dict[str, int | bool],
) -> bytes | None:
    if not image_bytes:
        return None
    Image = _pil_image()
    if Image is None:
        raise RuntimeError("PIL not available in image rewrite worker; install Pillow")
    # The bytes are an untrusted PDF image stream and Pillow sniffs their format, so
    # PostScript ones (bare, or nested in a container such as IPTC that reopens its
    # payload unrestricted) reach the EPS plugin, whose load() runs Ghostscript on
    # them.  Switch Pillow's Ghostscript rasterizer off: such an image then fails with
    # the OSError Pillow raises when gs is not installed, and the caller skips it.
    # Set on every call so the serial path and every pool worker process are covered.
    from PIL import EpsImagePlugin

    EpsImagePlugin.gs_binary = False
    image = Image.open(io.BytesIO(image_bytes))
    try:
        image.load()
        family = _classify_worker_pil_image_mode(getattr(image, "mode", ""))
        if family == "color" and not settings["optimize_color_images"]:
            return None
        if family == "gray" and not settings["optimize_gray_images"]:
            return None
        if family == "bitonal" and not settings["optimize_bitonal_images"]:
            return None

        rewritten = image
        dpi_threshold = max(int(settings["image_dpi_threshold"]), 1)
        dpi_target = max(int(settings["image_dpi_target"]), 1)
        if max_dpi > dpi_threshold:
            scale = min(1.0, dpi_target / max_dpi)
            new_size = (
                max(1, int(round(image.width * scale))),
                max(1, int(round(image.height * scale))),
            )
            rewritten = image.resize(new_size, Image.Resampling.LANCZOS)

        buf = io.BytesIO()
        has_alpha = "A" in ((rewritten.mode or "").upper())
        if family == "bitonal" or has_alpha:
            rewritten.save(buf, format="PNG", optimize=True)
        else:
            target_mode = "L" if family == "gray" else "RGB"
            rewritten.convert(target_mode).save(
                buf,
                format="JPEG",
                quality=int(settings["image_jpeg_quality"]),
                optimize=True,
            )
        return buf.getvalue()
    finally:
        try:
            image.close()
        except Exception:
            pass


def _rewrite_source_image_task(task: tuple[int, float, dict[str, int | bool]]) -> tuple[int, bytes | None, str | None]:
    xref, max_dpi, settings = task
    try:
        if _IMAGE_REWRITE_WORKER_DOC is None:
            raise RuntimeError("image rewrite worker document is not initialized")
        image_info = _IMAGE_REWRITE_WORKER_DOC.extract_image(int(xref))
        image_bytes = image_info.get("image")
        rewritten = _transcode_image_payload(image_bytes, float(max_dpi), settings)
        return int(xref), rewritten, None
    except Exception as exc:
        return int(xref), None, str(exc)


def _rewrite_extracted_image_task(
    task: tuple[int, int, float, bytes, dict[str, int | bool]]
) -> tuple[int, int, bytes | None, str | None]:
    xref, page_index, max_dpi, image_bytes, settings = task
    try:
        rewritten = _transcode_image_payload(image_bytes, float(max_dpi), settings)
        return int(xref), int(page_index), rewritten, None
    except Exception as exc:
        return int(xref), int(page_index), None, str(exc)


def preset_optimize_options(preset: str) -> PdfOptimizeOptions:
    normalized = (preset or "").strip()
    if normalized == "快速":
        return PdfOptimizeOptions(
            preset="快速",
            image_dpi_target=220,
            image_dpi_threshold=300,
            image_jpeg_quality=78,
            remove_metadata=False,
            remove_xml_metadata=False,
            garbage_level=1,
            use_object_streams=True,
            linearize=False,
            compression_effort=3,
        )
    if normalized == "極致壓縮":
        return PdfOptimizeOptions(
            preset="極致壓縮",
            image_dpi_target=110,
            image_dpi_threshold=165,
            image_jpeg_quality=42,
            remove_metadata=True,
            remove_xml_metadata=True,
            garbage_level=4,
            use_object_streams=False,
            linearize=True,
            compression_effort=9,
        )
    return PdfOptimizeOptions()


def clamp_garbage_level(level: int) -> int:
    """Clamp an optimize garbage level to 1..4.

    Level 0 is never offered: it leaves deleted content in the file, so a 0 (or
    negative) value passed programmatically is raised to 1.
    """
    return max(1, min(4, int(level)))


def normalize_optimize_options(options: PdfOptimizeOptions) -> PdfOptimizeOptions:
    if int(options.garbage_level) != clamp_garbage_level(options.garbage_level):
        options = replace(options, garbage_level=clamp_garbage_level(options.garbage_level))
    if options.linearize and options.use_object_streams:
        return replace(options, use_object_streams=False)
    return options


def is_large_optimize_job(original_bytes: int, image_usage: dict[int, dict[str, float | int]]) -> bool:
    return int(original_bytes) >= _LARGE_OPTIMIZE_BYTES or len(image_usage) >= _LARGE_OPTIMIZE_IMAGE_COUNT


def optimize_capabilities() -> dict[str, bool]:
    """Return a capability dict reflecting the current runtime environment.

    Object streams are natively supported by PyMuPDF (``use_objstms=1``).
    Linearization requires the optional pikepdf post-save repack step
    (PyMuPDF 1.24+ removed ``linear=1``).
    """
    has_pikepdf = _pikepdf() is not None
    return {
        "linearize": has_pikepdf,
        "object_streams": True,
    }


def resolve_optimize_execution_profile(
    options: PdfOptimizeOptions,
    *,
    is_large_job: bool,
) -> PdfOptimizeExecutionProfile:
    preset = (options.preset or "").strip()
    if preset == "快速":
        return PdfOptimizeExecutionProfile(
            run_content_cleanup=False,
            run_subset_fonts=False,
            allow_extracted_parallel_fallback=False,
        )
    if preset == "極致壓縮":
        return PdfOptimizeExecutionProfile(
            run_content_cleanup=True,
            run_subset_fonts=True,
            allow_extracted_parallel_fallback=True,
        )
    if is_large_job:
        return PdfOptimizeExecutionProfile(
            run_content_cleanup=False,
            run_subset_fonts=True,
            allow_extracted_parallel_fallback=True,
        )
    return PdfOptimizeExecutionProfile(
        run_content_cleanup=True,
        run_subset_fonts=True,
        allow_extracted_parallel_fallback=True,
    )


def _document_bytes(model: PDFModel, doc: fitz.Document, *, no_new_id: int = 1) -> bytes:
    """``doc.tobytes(garbage=0, no_new_id=...)`` (decrypting, as before) via the native sink.

    Always in memory: the optimizer's working documents are routinely decrypted
    copies of an encrypted source (``capture_optimize_source``), which must never be
    written to a temp file (H10-2 Part B).
    """
    return model.serialize_document_bytes(
        doc, garbage=0, no_new_id=no_new_id, encryption=fitz.PDF_ENCRYPT_NONE, in_memory=True
    )


def _isolated_plain_bytes(model: PDFModel, doc: fitz.Document) -> bytes:
    """Decrypted ``garbage=0`` bytes of a session's LIVE handle, read through a private copy (D15, 1b).

    Never :func:`_document_bytes` on the live handle itself: ``encryption=NONE`` on an
    authenticated encrypted handle rewrites its trailer ``/ID`` and breaks its crypt
    state, so the next KEEP save writes streams that no longer decrypt (blank pages;
    measured 1.27.1, ``test_live_handle_isolation.py``).  The copy is authenticated
    with the owning session's password and closed before this returns.
    """
    with isolated_copy(doc, model.password_for_handle(doc)) as copy:
        return _document_bytes(model, copy, no_new_id=1)


def _session_doc(model: PDFModel, session_id: str | None) -> fitz.Document | None:
    """The fitz.Document bound to ``session_id`` (falling back to the active document).

    The optimize pipeline resolves every document read through here so a background job
    reads the *requested* session even if the active tab changes mid-run (R5-03 — the
    working-doc build, size probe, and source resolution must not read live ``model.doc``).
    """
    if session_id:
        session = model._sessions_by_id.get(session_id)
        if session is not None:
            return session.doc
    return model.doc


def resolve_file_backed_optimize_source(model: PDFModel, session_id: str | None) -> Path | None:
    doc = _session_doc(model, session_id)
    if not session_id or doc is None:
        return None
    session = model._sessions_by_id.get(session_id)
    if session is None or model.session_has_unsaved_changes(session_id):
        return None
    # Never read ``doc.needs_pass`` here: ``doc`` is the live handle, usually already
    # authenticated, and the read overwrites its crypt key so its text goes blank
    # (R9 M9-1).  ``auth_level`` records at open time that a user password was needed.
    if doc.is_encrypted or session.auth_level is not None:
        return None
    source_path = Path(session.original_path).resolve()
    doc_name = getattr(doc, "name", "") or ""
    if not doc_name:
        return None
    try:
        if Path(doc_name).resolve() != source_path:
            return None
    except OSError:
        return None
    if not source_path.exists():
        return None
    return source_path


def current_document_size_bytes(model: PDFModel, session_id: str | None) -> int:
    doc = _session_doc(model, session_id)
    if doc is None:
        raise RuntimeError("沒有可最佳化的 PDF")
    source_path = model._resolve_file_backed_optimize_source(session_id)
    if source_path is not None:
        return source_path.stat().st_size
    return len(_isolated_plain_bytes(model, doc))


def build_working_doc_for_optimized_copy(model: PDFModel, session_id: str | None) -> fitz.Document:
    """
    Optimize-copy pipeline:
      live doc -> disposable working doc -> tool save prep
    Prefer reopening the clean source file to avoid cloning the live doc bytes
    (it is already the prepared output: no save prep runs on it).
    """
    doc = _session_doc(model, session_id)
    if doc is None:
        raise RuntimeError("沒有可最佳化的 PDF")
    source_path = model._resolve_file_backed_optimize_source(session_id)
    if source_path is not None:
        # A clean session's file already IS the saved output (its watermarks
        # baked and stored), as ``capture_optimize_source`` treats it; running
        # the save hooks over it again baked a second copy (F17-COH-2).
        return fitz.open(str(source_path))
    working_doc = fitz.open("pdf", _isolated_plain_bytes(model, doc))
    prepared_doc = model.tools.prepare_doc_for_save(session_id, working_doc) if session_id else None
    if prepared_doc is None:
        return working_doc
    if prepared_doc is not working_doc:
        working_doc.close()
    return prepared_doc


def make_active_audit_cache_key(model: PDFModel) -> tuple | None:
    session_id = model.get_active_session_id()
    if not session_id or not model.doc:
        return None
    session = model._sessions_by_id.get(session_id)
    if session is None:
        return None
    # ``write_epoch``, not ``edit_count``: undo and redo never change the count, so a key ending in it
    # served the pre-undo audit after an undo (test_audit_cache_follows_undo).  Not ``content_revision``
    # either: it misses a gated write that records no command (an annotation).
    revision = model.write_gate.write_epoch
    source_path = model._resolve_file_backed_optimize_source(session_id)
    if source_path is not None:
        stat = source_path.stat()
        return ("file", session_id, stat.st_size, stat.st_mtime_ns, len(model.doc), revision)
    return ("memory", session_id, len(model.doc), model.doc.xref_length(), revision)


def blank_metadata_dict(doc: fitz.Document) -> dict[str, str]:
    metadata = doc.metadata or {}
    if not metadata:
        return {
            "author": "",
            "producer": "",
            "creator": "",
            "title": "",
            "subject": "",
            "keywords": "",
            "trapped": "",
            "creationDate": "",
            "modDate": "",
        }
    return {key: "" for key in metadata.keys()}


def xref_size_bytes(doc: fitz.Document, xref: int) -> int:
    size = 0
    try:
        obj = doc.xref_object(xref, compressed=0, ascii=0)
        if obj:
            size += len(obj.encode("utf-8", "ignore"))
    except Exception:
        pass
    try:
        if doc.xref_is_stream(xref):
            size += len(doc.xref_stream_raw(xref) or b"")
    except Exception:
        pass
    return size


def build_pdf_audit_report(model: PDFModel, doc: fitz.Document | None = None) -> PdfAuditReport:
    target_doc = doc if doc is not None else model.doc
    if target_doc is None:
        raise RuntimeError("沒有可審計的 PDF")
    cache_key = None if doc is not None else model._make_active_audit_cache_key()
    if cache_key is not None and cache_key == model._audit_report_cache_key and model._audit_report_cache_value is not None:
        return model._audit_report_cache_value

    source_path = None if doc is not None else model._resolve_file_backed_optimize_source(model.get_active_session_id())
    if source_path is not None:
        total_bytes = source_path.stat().st_size
    else:
        total_bytes = len(_isolated_plain_bytes(model, target_doc))
    image_xrefs: set[int] = set()
    font_xrefs: set[int] = set()
    content_xrefs: set[int] = set()

    for page_index in range(len(target_doc)):
        page = target_doc[page_index]
        try:
            content_xrefs.update(int(xref) for xref in page.get_contents() if int(xref) > 0)
        except Exception:
            pass
        try:
            image_xrefs.update(int(item[0]) for item in page.get_images(full=True) if int(item[0]) > 0)
        except Exception:
            pass
        try:
            font_xrefs.update(int(item[0]) for item in page.get_fonts(full=True) if int(item[0]) > 0)
        except Exception:
            pass

    image_bytes = sum(model._xref_size_bytes(target_doc, xref) for xref in image_xrefs)
    font_bytes = sum(model._xref_size_bytes(target_doc, xref) for xref in font_xrefs)
    content_bytes = sum(model._xref_size_bytes(target_doc, xref) for xref in content_xrefs)
    metadata_payload = json.dumps(target_doc.metadata or {}, ensure_ascii=False).encode("utf-8")
    xml_metadata = target_doc.get_xml_metadata() or ""
    overhead_bytes = len(metadata_payload) + len(xml_metadata.encode("utf-8", "ignore"))

    known_bytes = image_bytes + font_bytes + content_bytes + overhead_bytes
    other_bytes = max(0, total_bytes - known_bytes)
    items = [
        PdfAuditItem(
            label=label,
            count=count,
            bytes_used=bytes_used,
            percent=(bytes_used / total_bytes * 100.0) if total_bytes else 0.0,
        )
        for label, count, bytes_used in [
            ("圖片", len(image_xrefs), image_bytes),
            ("內容串流", len(content_xrefs), content_bytes),
            ("字體", len(font_xrefs), font_bytes),
            ("文件開銷", 1 if overhead_bytes else 0, overhead_bytes),
            ("其他/未分類", 1 if other_bytes else 0, other_bytes),
        ]
    ]
    version = getattr(target_doc, "pdf_version", lambda: "")()
    if not version:
        version = "未知"
    report = PdfAuditReport(
        pdf_version=str(version),
        compatibility="保留現有",
        total_bytes=total_bytes,
        items=items,
    )
    if cache_key is not None:
        model._audit_report_cache_key = cache_key
        model._audit_report_cache_value = report
    return report


def apply_optimize_options(
    model: PDFModel,
    working_doc: fitz.Document,
    options: PdfOptimizeOptions,
    source_path: Path | None = None,
    *,
    original_bytes: int | None = None,
    image_usage: dict[int, dict[str, float | int]] | None = None,
) -> None:
    resolved_image_usage = image_usage if image_usage is not None else (
        collect_image_usage(working_doc) if options.optimize_images else {}
    )
    resolved_original_bytes = int(original_bytes or 0)
    if resolved_original_bytes <= 0:
        resolved_original_bytes = len(_document_bytes(model, working_doc))

    execution_profile = resolve_optimize_execution_profile(
        options,
        is_large_job=is_large_optimize_job(resolved_original_bytes, resolved_image_usage),
    )

    if options.content_cleanup and execution_profile.run_content_cleanup:
        for page_index in range(len(working_doc)):
            with without_layer(working_doc, working_doc.page_xref(page_index)):  # it would melt the OCR layer in (A4)
                try:
                    working_doc[page_index].clean_contents()
                except Exception as exc:
                    logger.warning("clean_contents 失敗（頁面 %s）: %s", page_index + 1, model._safe_exc_message(exc))

    if options.remove_metadata:
        with exact_set_key(working_doc):
            working_doc.set_metadata(model._blank_metadata_dict(working_doc))
    if options.remove_xml_metadata:
        try:
            working_doc.del_xml_metadata()
        except Exception as exc:
            logger.warning("移除 XML metadata 失敗: %s", model._safe_exc_message(exc))

    if options.optimize_fonts and options.subset_fonts and execution_profile.run_subset_fonts:
        try:
            with exact_set_key(working_doc):
                working_doc.subset_fonts()
        except Exception as exc:
            logger.warning("subset_fonts 失敗: %s", model._safe_exc_message(exc))

    if options.optimize_images:
        model._rewrite_images_with_pillow(
            working_doc,
            options,
            source_path=source_path,
            image_usage=resolved_image_usage,
            allow_extracted_parallel_fallback=execution_profile.allow_extracted_parallel_fallback,
        )


def image_rewrite_settings(options: PdfOptimizeOptions) -> dict[str, int | bool]:
    return {
        "image_dpi_target": max(int(options.image_dpi_target), 1),
        "image_dpi_threshold": max(int(options.image_dpi_threshold), max(int(options.image_dpi_target), 1)),
        "image_jpeg_quality": min(max(int(options.image_jpeg_quality), 0), 100),
        "optimize_color_images": bool(options.optimize_color_images),
        "optimize_gray_images": bool(options.optimize_gray_images),
        "optimize_bitonal_images": bool(options.optimize_bitonal_images),
    }


def parallel_image_worker_count(image_count: int) -> int:
    cpu_count = os.cpu_count() or 1
    return max(1, min(image_count, max(cpu_count - 1, 1), _MAX_PARALLEL_IMAGE_WORKERS))


def can_use_parallel_image_rewrite() -> bool:
    if os.name != "nt":
        return True
    main_module = sys.modules.get("__main__")
    main_file = getattr(main_module, "__file__", None)
    candidate_paths = [main_file, sys.argv[0] if sys.argv else None, sys.executable]
    for candidate in candidate_paths:
        if not candidate:
            continue
        try:
            if Path(candidate).exists():
                return True
        except OSError:
            continue
    return False


def rewrite_images_serially(
    model: PDFModel,
    working_doc: fitz.Document,
    image_usage: dict[int, dict[str, float | int]],
    options: PdfOptimizeOptions,
) -> None:
    settings = model._image_rewrite_settings(options)
    for xref, usage in image_usage.items():
        try:
            image_info = working_doc.extract_image(xref)
            image_bytes = image_info.get("image")
            rewritten = _transcode_image_payload(image_bytes, float(usage["max_dpi"]), settings)
            if not rewritten:
                continue
            with exact_set_key(working_doc):
                working_doc[int(usage["page_index"])].replace_image(xref, stream=rewritten)
        except Exception as exc:
            logger.warning("rewrite image 失敗 (xref=%s): %s", xref, model._safe_exc_message(exc))


def collect_extracted_images(
    model: PDFModel,
    working_doc: fitz.Document,
    image_usage: dict[int, dict[str, float | int]],
) -> list[tuple[int, int, float, bytes]]:
    extracted_images: list[tuple[int, int, float, bytes]] = []
    for xref, usage in image_usage.items():
        try:
            image_info = working_doc.extract_image(xref)
            image_bytes = image_info.get("image")
            if not image_bytes:
                continue
            extracted_images.append(
                (
                    int(xref),
                    int(usage["page_index"]),
                    float(usage["max_dpi"]),
                    image_bytes,
                )
            )
        except Exception as exc:
            logger.warning("extract image 失敗 (xref=%s): %s", xref, model._safe_exc_message(exc))
    return extracted_images


def collect_image_usage(working_doc: fitz.Document) -> dict[int, dict[str, float | int]]:
    image_usage: dict[int, dict[str, float | int]] = {}
    for page_index in range(len(working_doc)):
        page = working_doc[page_index]
        for item in page.get_images(full=True):
            xref = int(item[0])
            width = int(item[2])
            height = int(item[3])
            try:
                bbox = page.get_image_bbox(item)
            except Exception:
                continue
            rect_width = max(float(bbox.width), 1.0)
            rect_height = max(float(bbox.height), 1.0)
            max_dpi = max(
                width / (rect_width / 72.0),
                height / (rect_height / 72.0),
            )
            existing = image_usage.get(xref)
            if existing is None:
                image_usage[xref] = {"page_index": page_index, "max_dpi": max_dpi}
            else:
                existing["max_dpi"] = max(float(existing["max_dpi"]), max_dpi)
    return image_usage


def rewrite_images_from_source_in_parallel(
    model: PDFModel,
    working_doc: fitz.Document,
    image_usage: dict[int, dict[str, float | int]],
    options: PdfOptimizeOptions,
    source_path: Path,
) -> None:
    worker_count = model._parallel_image_worker_count(len(image_usage))
    if worker_count <= 1:
        model._rewrite_images_serially(working_doc, image_usage, options)
        return

    settings = model._image_rewrite_settings(options)
    tasks = [(int(xref), float(usage["max_dpi"]), settings) for xref, usage in image_usage.items()]
    try:
        from concurrent.futures import ProcessPoolExecutor

        with ProcessPoolExecutor(
            max_workers=worker_count,
            initializer=_init_image_rewrite_worker,
            initargs=(str(source_path),),
        ) as executor:
            for xref, rewritten, error in executor.map(_rewrite_source_image_task, tasks):
                if error:
                    logger.warning("rewrite image 失敗 (xref=%s): %s", xref, error)
                    continue
                if not rewritten:
                    continue
                owner_page_index = int(image_usage[int(xref)]["page_index"])
                with exact_set_key(working_doc):
                    working_doc[owner_page_index].replace_image(int(xref), stream=rewritten)
    except Exception as exc:
        logger.warning("parallel rewrite image 失敗，改回序列模式: %s", model._safe_exc_message(exc))
        model._rewrite_images_serially(working_doc, image_usage, options)


def rewrite_extracted_images_in_parallel(
    model: PDFModel,
    working_doc: fitz.Document,
    extracted_images: list[tuple[int, int, float, bytes]],
    options: PdfOptimizeOptions,
) -> None:
    worker_count = model._parallel_image_worker_count(len(extracted_images))
    if worker_count <= 1:
        image_usage = {
            int(xref): {"page_index": int(page_index), "max_dpi": float(max_dpi)}
            for xref, page_index, max_dpi, _image_bytes in extracted_images
        }
        model._rewrite_images_serially(working_doc, image_usage, options)
        return

    settings = model._image_rewrite_settings(options)
    tasks = [
        (int(xref), int(page_index), float(max_dpi), image_bytes, settings)
        for xref, page_index, max_dpi, image_bytes in extracted_images
    ]
    try:
        from concurrent.futures import ProcessPoolExecutor

        with ProcessPoolExecutor(max_workers=worker_count) as executor:
            for xref, page_index, rewritten, error in executor.map(_rewrite_extracted_image_task, tasks):
                if error:
                    logger.warning("rewrite image 失敗 (xref=%s): %s", xref, error)
                    continue
                if not rewritten:
                    continue
                with exact_set_key(working_doc):
                    working_doc[int(page_index)].replace_image(int(xref), stream=rewritten)
    except Exception as exc:
        logger.warning("parallel rewrite extracted image 失敗，改回序列模式: %s", model._safe_exc_message(exc))
        image_usage = {
            int(xref): {"page_index": int(page_index), "max_dpi": float(max_dpi)}
            for xref, page_index, max_dpi, _image_bytes in extracted_images
        }
        model._rewrite_images_serially(working_doc, image_usage, options)


def rewrite_images_with_pillow(
    model: PDFModel,
    working_doc: fitz.Document,
    options: PdfOptimizeOptions,
    source_path: Path | None = None,
    *,
    image_usage: dict[int, dict[str, float | int]] | None = None,
    allow_extracted_parallel_fallback: bool = True,
) -> None:
    Image = _pil_image()
    if Image is None:
        raise RuntimeError("圖像最佳化需要 Pillow，請先安裝 optional-requirements.txt。")

    resolved_image_usage = image_usage if image_usage is not None else collect_image_usage(working_doc)

    if not resolved_image_usage:
        return
    # Parallel rewrite is only enabled when we have enough images to amortize overhead,
    # and when the current runtime can safely spawn worker processes (Windows is strict here).
    if (
        source_path is not None
        and len(resolved_image_usage) >= _MIN_PARALLEL_IMAGE_REWRITES
        and model._can_use_parallel_image_rewrite()
    ):
        model._rewrite_images_from_source_in_parallel(working_doc, resolved_image_usage, options, source_path)
        return
    if (
        allow_extracted_parallel_fallback
        and len(resolved_image_usage) >= _MIN_PARALLEL_IMAGE_REWRITES
        and model._can_use_parallel_image_rewrite()
    ):
        extracted_images = model._collect_extracted_images(working_doc, resolved_image_usage)
        if extracted_images:
            model._rewrite_extracted_images_in_parallel(working_doc, extracted_images, options)
            return
    model._rewrite_images_serially(working_doc, resolved_image_usage, options)


def requires_post_save_packaging(options: PdfOptimizeOptions) -> bool:
    return bool(options.linearize)


def fast_save_kwargs(options: PdfOptimizeOptions) -> dict[str, int]:
    return {
        "garbage": clamp_garbage_level(options.garbage_level),
        "clean": 0,
        "deflate": int(bool(options.deflate_streams or options.deflate_images or options.deflate_fonts)),
        "deflate_images": 0,
        "deflate_fonts": 0,
        "linear": 0,
        "use_objstms": int(bool(options.use_object_streams)),
        "compression_effort": 0,
    }


def postprocess_optimized_pdf_with_pikepdf(
    model: PDFModel,
    source_path: Path | io.BytesIO,
    options: PdfOptimizeOptions,
) -> None:
    pikepdf = _pikepdf()
    if pikepdf is None:
        raise PdfOptimizeError("目前環境缺少 pikepdf，無法套用 linearize / object streams。")
    save_kwargs = {
        "compress_streams": bool(options.deflate_streams or options.deflate_images or options.deflate_fonts),
        "object_stream_mode": (
            pikepdf.ObjectStreamMode.generate
            if options.use_object_streams
            else pikepdf.ObjectStreamMode.preserve
        ),
        "linearize": bool(options.linearize),
        "recompress_flate": False,
    }
    if isinstance(source_path, io.BytesIO):
        # F8: a decrypted intermediate is repacked in memory -- no ``.packed`` sibling.
        repacked = io.BytesIO()
        with pikepdf.open(io.BytesIO(source_path.getvalue())) as pdf:
            pdf.save(repacked, **save_kwargs)
        source_path.seek(0)
        source_path.truncate()
        source_path.write(repacked.getvalue())
        return
    repacked_path = staging_sibling(source_path, "packed")
    try:
        with pikepdf.open(str(source_path)) as pdf:
            pdf.save(str(repacked_path), **save_kwargs)
        replace_file(repacked_path, source_path)
    finally:
        if repacked_path.exists():
            try:
                repacked_path.unlink()
            except OSError:
                pass


def _save_target(temp_save: Path | io.BytesIO) -> str | io.BytesIO:
    """``Document.save``'s target: a staging path as ``str``, the in-memory sink as is (F8)."""
    return temp_save if isinstance(temp_save, io.BytesIO) else str(temp_save)


def save_optimized_working_doc(
    model: PDFModel,
    working_doc: fitz.Document,
    temp_save: Path | io.BytesIO,
    options: PdfOptimizeOptions,
) -> None:
    if model._requires_post_save_packaging(options) and _pikepdf() is None:
        raise PdfOptimizeError(
            "目前環境缺少 pikepdf，無法套用 linearize 後處理。"
            "請執行 pip install pikepdf 後重試，或取消勾選「最佳化快速網頁檢視」。"
        )
    working_doc.save(_save_target(temp_save), **model._fast_save_kwargs(options))
    if model._requires_post_save_packaging(options):
        model._postprocess_optimized_pdf_with_pikepdf(temp_save, options)


def _encryption_method_for(encryption_meta: str) -> int:
    """Map a PyMuPDF ``metadata['encryption']`` string to a save-time method const.

    AES-128 and AES-256 sources keep their method. Everything else gets AES-256: an RC4
    source (RC4-40, a 40-bit key brute-forceable whatever the password; RC4-128, a broken
    cipher) and an unrecognised string alike, so the copy is never written with RC4 and
    re-encrypting never *weakens* the protection — an unknown method falls back up.
    """
    enc = (encryption_meta or "").upper()
    if "AES" in enc:
        return fitz.PDF_ENCRYPT_AES_128 if "128" in enc else fitz.PDF_ENCRYPT_AES_256
    return fitz.PDF_ENCRYPT_AES_256


# ISO 32000-1 Table 22: (governing bit, extended bit) pairs a revision-2 handler implies.
_R2_IMPLIED_PERMISSIONS = (
    (int(fitz.PDF_PERM_PRINT), int(fitz.PDF_PERM_PRINT_HQ)),  # bit 12 <- bit 3
    (int(fitz.PDF_PERM_COPY), int(fitz.PDF_PERM_ACCESSIBILITY)),  # bit 10 <- bit 5
    (int(fitz.PDF_PERM_MODIFY), int(fitz.PDF_PERM_ASSEMBLE)),  # bit 11 <- bit 4
    (int(fitz.PDF_PERM_ANNOTATE), int(fitz.PDF_PERM_FORM)),  # bit 9 <- bit 6
)


def _permissions_for_reencryption(permissions: int, encryption_meta: str) -> int:
    """Return the /P mask under which the AES copy grants exactly the source's effective
    permissions.

    ISO 32000-1 Table 22: a revision-2 handler (RC4-40) ignores /P bits 9-12 -- form fill,
    accessibility extraction, assembly and high-quality print are implied by bits 6, 5, 4
    and 3. The copy of an RC4 source is AES-256 (revision 6), which obeys bits 9-12, so for
    a revision-2 source each extended bit is set or cleared to match its governing bit. A
    raw bit set here is a grant the source already made, not a widening. Revision 3+ masks
    mean the same under revision 6 and are returned unchanged, as is a mask whose source
    revision cannot be read from the ``R<n>`` token of ``encryption_meta`` (MuPDF formats
    it as e.g. ``"Standard V1 R2 40-bit RC4"``).
    """
    revisions = [
        tok[1:]
        for tok in (encryption_meta or "").split()
        if tok[:1] == "R" and tok[1:].isdecimal()
    ]
    if not revisions or int(revisions[0]) >= 3:
        return permissions
    p = int(permissions)
    for governing, extended in _R2_IMPLIED_PERMISSIONS:
        p = (p | extended) if p & governing else (p & ~extended)
    return p


@dataclass(frozen=True)
class EncryptionDescriptor:
    """Immutable snapshot of a session's encryption state, captured *before* the optimize
    job runs so re-encryption never reads mutable live-model state afterwards (R5-03).

    ``should_encrypt`` is True for every encrypted source, detected from the trailer
    metadata or ``is_encrypted`` (the locked-handle flag; never ``needs_pass``, R9 M9-1),
    an owner-password-only source included so it is never downgraded to an unprotected
    copy (R5-02); only an unencrypted source is copied through unprotected.
    """

    session_id: str | None
    password: str | None
    method: int
    permissions: int
    auth_level: int | None
    is_encrypted: bool = False

    @property
    def should_encrypt(self) -> bool:
        return self.is_encrypted


def _capture_encryption_descriptor(
    model: PDFModel, session_id: str | None
) -> EncryptionDescriptor:
    """Snapshot the encryption state of ``session_id`` (defaults to the active session).

    Read once, up front, binding to the specific session by id so a later active-session
    change cannot redirect the read to another tab's document/password (R5-03).

    Encryption is detected from the trailer metadata as well as ``is_encrypted`` so that an
    owner-password-only source (blank user password — opens without a prompt) is still
    recognised as encrypted and not silently downgraded to an unprotected copy (R5-02).
    """
    session = model._sessions_by_id.get(session_id) if session_id else None
    doc = session.doc if session is not None else model.doc
    if doc is None:
        return EncryptionDescriptor(session_id, None, fitz.PDF_ENCRYPT_NONE, -1, None, False)
    enc_meta = (doc.metadata or {}).get("encryption") or ""
    # ``is_encrypted`` (locked handle), never ``needs_pass``: this is the live handle (R9 M9-1).
    is_encrypted = bool(enc_meta) or bool(doc.is_encrypted)
    if not is_encrypted:
        return EncryptionDescriptor(session_id, None, fitz.PDF_ENCRYPT_NONE, -1, None, False)
    password = session.password if session is not None else model.password
    auth_level = session.auth_level if session is not None else None
    method = _encryption_method_for(enc_meta)
    permissions = _permissions_for_reencryption(int(getattr(doc, "permissions", -1)), enc_meta)
    return EncryptionDescriptor(session_id, password, method, permissions, auth_level, True)


def _freeze_overlay_metadata(model: PDFModel, session_id: str) -> tuple[str, ...]:
    """Return a deep, immutable diagnostic copy of pending save overlays."""
    watermark = getattr(getattr(model, "tools", None), "watermark", None)
    persistable = getattr(watermark, "persistable_watermarks", None)
    values = persistable(session_id) if callable(persistable) else []
    if not isinstance(values, list):
        values = []
    return tuple(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        for value in values
    )


def capture_optimize_source(model: PDFModel, session_id: str | None) -> OptimizeSourceSnapshot:
    """Validate and freeze one exact session before background dispatch."""
    resolved_sid = session_id if session_id is not None else model.get_active_session_id()
    if not resolved_sid:
        raise PdfOptimizeError("optimize source session is missing")
    session = model._sessions_by_id.get(resolved_sid)
    if session is None or session.doc is None or getattr(session.doc, "is_closed", False):
        raise PdfOptimizeError(f"optimize source session is closed or missing: {resolved_sid}")

    doc = session.doc
    encryption = _capture_encryption_descriptor(model, resolved_sid)
    secure_required = bool(getattr(session, "secure_save_required", False))
    protected = model.damaged_protected_paths(resolved_sid)
    overlay_metadata = _freeze_overlay_metadata(model, resolved_sid)
    dirty = bool(model.session_has_unsaved_changes(resolved_sid))
    source_path = Path(session.original_path).resolve()
    doc_name = getattr(doc, "name", "") or ""
    path_matches = False
    try:
        path_matches = bool(doc_name) and Path(doc_name).resolve() == source_path
    except OSError:
        path_matches = False

    if not dirty and path_matches and source_path.is_file():
        stat = source_path.stat()
        return OptimizeSourceSnapshot(
            session_id=resolved_sid,
            source_path=str(source_path),
            source_size=int(stat.st_size),
            source_mtime_ns=int(stat.st_mtime_ns),
            source_bytes=None,
            overlay_metadata=overlay_metadata,
            encryption=encryption,
            secure_save_required=secure_required,
            damaged_protected_paths=protected,
        )

    # Clone first: save preparation may embed overlays and must never touch the live doc.
    cloned = fitz.open("pdf", _isolated_plain_bytes(model, doc))
    prepared: fitz.Document | None = None
    try:
        prepared = model.tools.prepare_doc_for_save(resolved_sid, cloned)
        captured_doc = prepared if prepared is not None else cloned
        payload = _document_bytes(model, captured_doc, no_new_id=1)
    finally:
        if prepared is not None and prepared is not cloned:
            prepared.close()
        cloned.close()
    return OptimizeSourceSnapshot(
        session_id=resolved_sid,
        source_path=None,
        source_size=len(payload),
        source_mtime_ns=None,
        source_bytes=bytes(payload),
        overlay_metadata=overlay_metadata,
        encryption=encryption,
        secure_save_required=secure_required,
        damaged_protected_paths=protected,
    )


def credentials_for_encryption(
    enc: EncryptionDescriptor, counterpart_password: str | None
) -> OptimizeOutputCredentials:
    """Preserve the known role while applying a user-selected counterpart."""
    known = enc.password or ""
    if enc.auth_level == 2:
        return OptimizeOutputCredentials(
            owner_password=counterpart_password or "", user_password=known
        )
    if enc.auth_level == 6:
        return OptimizeOutputCredentials(owner_password=known, user_password=known)
    if enc.auth_level == 4:
        return OptimizeOutputCredentials(
            owner_password=known, user_password=counterpart_password or ""
        )
    return OptimizeOutputCredentials(
        owner_password=counterpart_password or "", user_password=""
    )


def default_output_credentials(enc: EncryptionDescriptor) -> OptimizeOutputCredentials | None:
    """Compatibility default; UI callers should supply an explicitly confirmed choice."""
    if not enc.should_encrypt:
        return None
    generated = secrets.token_urlsafe(24)
    return credentials_for_encryption(enc, generated)


def _open_optimize_snapshot(snapshot: OptimizeSourceSnapshot) -> fitz.Document:
    if snapshot.source_path is not None:
        path = Path(snapshot.source_path)
        try:
            stat = path.stat()
        except OSError as exc:
            raise PdfOptimizeError("captured optimize source file is no longer available") from exc
        if int(stat.st_size) != snapshot.source_size or int(stat.st_mtime_ns) != snapshot.source_mtime_ns:
            raise PdfOptimizeError("captured optimize source file changed after dispatch")
        doc = fitz.open(str(path))
        enc = snapshot.encryption
        if doc.needs_pass:
            password = enc.password if enc is not None else None
            if not password or doc.authenticate(password) == 0:
                doc.close()
                raise PdfOptimizeError("captured optimize source password is invalid")
        return doc
    if snapshot.source_bytes is None:
        raise PdfOptimizeError("captured optimize source contains no data")
    return fitz.open("pdf", snapshot.source_bytes)


def reapply_source_encryption(
    enc: EncryptionDescriptor,
    source_path: str | Path | io.BytesIO,
    dest_path: str | Path,
    credentials: OptimizeOutputCredentials | None = None,
) -> None:
    """Encrypt the (plaintext) optimized document at ``source_path`` into ``dest_path``.

    ``source_path`` is the in-memory sink the pipeline keeps that plaintext in (F8: it
    never touches disk), or a file.

    The optimize pipeline rebuilds the working doc from *decrypted* bytes, so without this
    the optimized copy of a password-protected PDF would be unprotected (R5.5). We re-apply
    the captured method, permissions, and password.

    R5-02 — the auth role is preserved, never promoted:
      * USER auth (2): keep the credential as ``user_pw`` and generate an unguessable
        random ``owner_pw`` so the user cannot elevate to owner / permission control.
      * OWNER / both (4/6): the retained credential is (at least) the owner password.
      * Owner-only source (no password captured): lock the copy with a random ``owner_pw``
        and a blank ``user_pw`` — preserves the permission restrictions and the
        open-without-password model, without inventing a user-password barrier.
    The caller must only invoke this when ``enc.should_encrypt`` is True.

    The save targets a freshly reopened handle of the optimized *output* file, never
    ``model.doc`` (the live doc), so it does not cross the encryption AST guard.
    """
    if not enc.should_encrypt:
        raise PdfOptimizeError("無法保留來源加密：缺少有效的加密描述。")
    selected = credentials or default_output_credentials(enc)
    if selected is None:
        raise PdfOptimizeError("encrypted output credentials are missing")
    owner_pw = selected.owner_password
    user_pw = selected.user_password
    reopened = (
        fitz.open("pdf", source_path.getvalue())
        if isinstance(source_path, io.BytesIO)
        else fitz.open(str(source_path))
    )
    try:
        reopened.save(
            str(dest_path),
            encryption=enc.method,
            owner_pw=owner_pw,
            user_pw=user_pw,
            permissions=enc.permissions,
        )
    finally:
        reopened.close()


def save_optimized_copy_from_snapshot(
    model: PDFModel,
    snapshot: OptimizeSourceSnapshot,
    new_path: str,
    options: PdfOptimizeOptions | None = None,
    credentials: OptimizeOutputCredentials | None = None,
) -> PdfOptimizationResult:
    if snapshot.damaged_protected_paths and (
        model._canonicalize_path(str(new_path)) in snapshot.damaged_protected_paths
    ):
        # A damaged source session's copy may not land on the file it protects
        # (F14-DMG-1): refused before anything is written.  Local import:
        # ``model.pdf_model`` imports this module at load time (a cycle at module level).
        from model.pdf_model import DAMAGED_SESSION_WRITE_MESSAGE, DamagedSessionSaveError

        logger.warning("最佳化副本已取消：來源文件已標記為損壞，不得覆寫原檔: %s", new_path)
        raise DamagedSessionSaveError(DAMAGED_SESSION_WRITE_MESSAGE, path=Path(new_path))
    resolved_options = model._normalize_optimize_options(options or model.preset_optimize_options("平衡"))
    optimize_source_path = Path(snapshot.source_path) if snapshot.source_path else None
    original_bytes = snapshot.source_size
    enc = snapshot.encryption or EncryptionDescriptor(
        snapshot.session_id, None, fitz.PDF_ENCRYPT_NONE, -1, None, False
    )
    working_doc = _open_optimize_snapshot(snapshot)
    image_usage = collect_image_usage(working_doc) if resolved_options.optimize_images else {}
    # F8: an encrypted source's working doc is decrypted, so its optimized intermediate
    # stays in memory and only the re-encrypted copy is ever written; a plaintext
    # source keeps staging it in the model's private temp dir.
    temp_plain: Path | io.BytesIO = (
        io.BytesIO() if enc.should_encrypt else model.private_temp_file("optimized")
    )
    staged_out: Path | None = None
    try:
        model._apply_optimize_options(
            working_doc,
            resolved_options,
            source_path=optimize_source_path,
            original_bytes=original_bytes,
            image_usage=image_usage,
        )
        if snapshot.secure_save_required:
            # Local import: ``model.pdf_model`` imports this module at load time.
            from model.pdf_model import SECURE_SAVE_GARBAGE_LEVEL

            save_kwargs = model._fast_save_kwargs(resolved_options)
            # A latched snapshot honours the chosen level but never drops below
            # the secure-save floor.  F8: an encrypted source's intermediate stays
            # in memory (_save_target), never on disk.
            save_kwargs["garbage"] = max(int(save_kwargs["garbage"]), SECURE_SAVE_GARBAGE_LEVEL)
            working_doc.save(_save_target(temp_plain), **save_kwargs)
            if model._requires_post_save_packaging(resolved_options):
                model._postprocess_optimized_pdf_with_pikepdf(temp_plain, resolved_options)
        else:
            model._save_optimized_working_doc(working_doc, temp_plain, resolved_options)
        Path(new_path).parent.mkdir(parents=True, exist_ok=True)
        out = Path(new_path)
        sibling_stage = staging_sibling(out, "opt")
        if enc.should_encrypt:
            # R5-04 fail-closed: encrypt into a destination-directory staging file and
            # install it atomically — new_path NEVER holds the transient plaintext. The
            # sibling staging keeps the install (replace_file) on the same filesystem
            # (atomic). R5.5: the working doc was rebuilt from decrypted bytes, so this
            # restores protection.
            staged_out = sibling_stage
            reapply_source_encryption(enc, temp_plain, sibling_stage, credentials)
        else:
            # Stage beside the destination, then atomically install.
            shutil.copy2(str(temp_plain), str(sibling_stage))
            staged_out = sibling_stage
        replace_file(sibling_stage, new_path)
        staged_out = None  # consumed by replace_file; do not unlink in finally
        optimized_bytes = Path(new_path).stat().st_size
        bytes_saved = max(0, original_bytes - optimized_bytes)
        summary: list[str] = [resolved_options.preset]
        if resolved_options.optimize_images:
            summary.append(f"圖像 {resolved_options.image_dpi_target}dpi / JPEG {resolved_options.image_jpeg_quality}")
        if resolved_options.subset_fonts:
            summary.append("字體子集化")
        if resolved_options.remove_metadata or resolved_options.remove_xml_metadata:
            summary.append("移除 metadata")
        return PdfOptimizationResult(
            output_path=str(new_path),
            original_bytes=original_bytes,
            optimized_bytes=optimized_bytes,
            bytes_saved=bytes_saved,
            percent_saved=(bytes_saved / original_bytes * 100.0) if original_bytes else 0.0,
            applied_preset=resolved_options.preset,
            applied_summary=summary,
        )
    except PdfOptimizeError:
        # Already a complete user-facing message; re-wrapping would double the prefix.
        raise
    except Exception as exc:
        raise PdfOptimizeError(f"最佳化 PDF 失敗: {model._safe_exc_message(exc)}") from exc
    finally:
        # R5-04: always clean every staging path — the plaintext intermediate and, on a
        # failed/partial encrypt, the staged sibling. (staged_out is None once consumed.)
        # An in-memory intermediate (F8) is released instead.
        for staging in (temp_plain, staged_out):
            if isinstance(staging, io.BytesIO):
                staging.close()
            elif staging is not None and staging.exists():
                try:
                    staging.unlink()
                except OSError:
                    pass
        working_doc.close()


def save_optimized_copy(
    model: PDFModel,
    new_path: str,
    options: PdfOptimizeOptions | None = None,
    session_id: str | None = None,
    credentials: OptimizeOutputCredentials | None = None,
) -> PdfOptimizationResult:
    """Compatibility facade which freezes the exact session synchronously."""
    snapshot = capture_optimize_source(model, session_id)
    canonical_new = model._canonicalize_path(new_path)
    source_canonical = model._canonicalize_path(snapshot.source_path) if snapshot.source_path else None
    if canonical_new == source_canonical or model._path_to_session_id.get(canonical_new) is not None:
        raise RuntimeError("最佳化副本必須使用新的輸出路徑，且不能覆蓋已開啟的檔案。")
    return save_optimized_copy_from_snapshot(
        model, snapshot, new_path, options, credentials=credentials
    )


__all__ = [
    "OptimizeOutputCredentials",
    "OptimizeSourceSnapshot",
    "PdfAuditItem",
    "PdfAuditReport",
    "PdfOptimizationResult",
    "PdfOptimizeError",
    "PdfOptimizeOptions",
    "apply_optimize_options",
    "blank_metadata_dict",
    "build_pdf_audit_report",
    "build_working_doc_for_optimized_copy",
    "can_use_parallel_image_rewrite",
    "capture_optimize_source",
    "collect_extracted_images",
    "current_document_size_bytes",
    "credentials_for_encryption",
    "fast_save_kwargs",
    "image_rewrite_settings",
    "make_active_audit_cache_key",
    "normalize_optimize_options",
    "optimize_capabilities",
    "parallel_image_worker_count",
    "postprocess_optimized_pdf_with_pikepdf",
    "preset_optimize_options",
    "requires_post_save_packaging",
    "resolve_file_backed_optimize_source",
    "rewrite_extracted_images_in_parallel",
    "rewrite_images_from_source_in_parallel",
    "rewrite_images_serially",
    "rewrite_images_with_pillow",
    "save_optimized_copy",
    "save_optimized_copy_from_snapshot",
    "save_optimized_working_doc",
    "xref_size_bytes",
]
