"""Helper subprocess entrypoint for Windows print submission."""

from __future__ import annotations

import io
import json
import os
import sys
import threading
from collections.abc import Callable
from pathlib import Path

import fitz

from model.tools.watermark_tool import WatermarkTool

from .dispatcher import PrintDispatcher
from .errors import PrintingError
from .helper_protocol import PrintHelperJob, encode_helper_event
from .messages import (
    PRINT_HELPER_STARTED_MESSAGE,
    PRINT_PREPARING_MESSAGE,
    PRINT_SUBMITTING_MESSAGE,
)


def _read_stdin_bytes() -> bytes:
    """Read the whole document from the parent's stdin pipe (R5-01 transport)."""
    return sys.stdin.buffer.read()


def _load_job_document(job: PrintHelperJob, stdin_reader: Callable[[], bytes]) -> bytes:
    """Resolve the job's document bytes.

    ``input_pdf_path`` present -> protocol v1, read the file. Absent -> read stdin, so
    the document never exists on disk.
    """
    if job.input_pdf_path:
        return Path(job.input_pdf_path).read_bytes()
    pdf_bytes = stdin_reader()
    if not pdf_bytes:
        raise PrintingError("列印輸入為空：未從標準輸入取得任何 PDF 內容。")
    return pdf_bytes


def _build_snapshot_bytes(
    pdf_bytes: bytes, watermarks: list[dict], password: str | None = None
) -> bytes:
    doc = fitz.open("pdf", pdf_bytes)
    try:
        if doc.needs_pass:
            # Only reachable on the protocol-v1 file path, where the input may be an
            # encrypted PDF. The stdin transport carries already-decrypted bytes
            # (capture_print_snapshot_bytes uses PDF_ENCRYPT_NONE), so no password is
            # needed — and none is put into this process's environment.
            if not password or doc.authenticate(password) == 0:
                raise PrintingError("加密的列印輸入需要有效的密碼才能列印。")
        elif not watermarks:
            # Unencrypted, no overlays: hand the captured bytes back verbatim (unchanged).
            return pdf_bytes
        if watermarks:
            WatermarkTool.apply_watermarks_to_document(doc, watermarks)
        stream = io.BytesIO()
        # pretty: this process does not load ``model.doc_bytes``, and MuPDF's tight writer loses what an empty PDF
        # name refers to (see ``install_spaced_empty_names`` there).  The bytes only live for this print job.
        doc.save(stream, garbage=0, pretty=1)
        return stream.getvalue()
    finally:
        doc.close()


def _force_utf8_stdout() -> None:
    """Events are ensure_ascii=False JSON; the parent decodes UTF-8, so never rely on the
    console code page (cp950/cp1252 would raise or garble non-ASCII messages)."""
    if sys.stdout is not None:
        sys.stdout.reconfigure(encoding="utf-8")


def _stdout_emit(event: dict) -> None:
    sys.stdout.write(json.dumps(event, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _start_heartbeat(
    *,
    job_id: str,
    interval_ms: int,
    emit_event: Callable[[dict], None],
) -> tuple[threading.Event, threading.Thread]:
    stop_event = threading.Event()
    interval_seconds = max(0.1, float(interval_ms) / 1000.0)

    def _heartbeat_loop() -> None:
        while not stop_event.wait(interval_seconds):
            emit_event(encode_helper_event(job_id, "heartbeat", ""))

    thread = threading.Thread(target=_heartbeat_loop, daemon=True)
    thread.start()
    return stop_event, thread


def _stop_heartbeat(stop_event: threading.Event | None, thread: threading.Thread | None) -> None:
    """Stop the heartbeat and wait out an emit already in flight, so the final
    ``succeeded``/``failed`` event is the last line the helper writes (the
    runner reads it as the end of the job).  Idempotent."""
    if stop_event is not None:
        stop_event.set()
    if thread is not None:
        thread.join(timeout=1.0)


def run_print_helper(
    job_path: str,
    *,
    dispatcher: PrintDispatcher | None = None,
    emit: Callable[[dict], None] | None = None,
    stdin_reader: Callable[[], bytes] | None = None,
) -> int:
    emit_event = emit or _stdout_emit
    read_stdin = stdin_reader or _read_stdin_bytes
    try:
        job = PrintHelperJob.read(job_path)
    except Exception as exc:
        # No job id is known yet, so there is no framed "failed" event; the parent sees the
        # exit code and stderr.
        if sys.stderr is not None:
            sys.stderr.write(f"print helper cannot read job file: {exc.__class__.__name__}\n")
        return 1
    dispatcher = dispatcher or PrintDispatcher()
    heartbeat_stop: threading.Event | None = None
    heartbeat_thread: threading.Thread | None = None

    try:
        emit_event(encode_helper_event(job.job_id, "started", PRINT_HELPER_STARTED_MESSAGE))
        emit_event(encode_helper_event(job.job_id, "progress", PRINT_PREPARING_MESSAGE))
        heartbeat_stop, heartbeat_thread = _start_heartbeat(
            job_id=job.job_id,
            interval_ms=job.heartbeat_interval_ms,
            emit_event=emit_event,
        )
        snapshot_bytes = _build_snapshot_bytes(
            _load_job_document(job, read_stdin),
            job.watermarks,
            password=os.environ.get("PDF_EDITOR_PRINT_PASSWORD"),
        )
        emit_event(encode_helper_event(job.job_id, "progress", PRINT_SUBMITTING_MESSAGE))
        result = dispatcher.print_pdf_bytes(snapshot_bytes, job.options)
        _stop_heartbeat(heartbeat_stop, heartbeat_thread)
        emit_event(
            encode_helper_event(
                job.job_id,
                "succeeded",
                result.message,
                route=result.route,
                result_job_id=result.job_id,
            )
        )
        return 0
    except Exception as exc:
        _stop_heartbeat(heartbeat_stop, heartbeat_thread)
        emit_event(
            encode_helper_event(
                job.job_id,
                "failed",
                str(exc),
                error_type=exc.__class__.__name__,
            )
        )
        return 1
    finally:
        _stop_heartbeat(heartbeat_stop, heartbeat_thread)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1:
        sys.stderr.write("usage: python -m src.printing.helper_main <job-file>\n")
        return 2
    _force_utf8_stdout()
    return run_print_helper(args[0])


if __name__ == "__main__":
    raise SystemExit(main())
