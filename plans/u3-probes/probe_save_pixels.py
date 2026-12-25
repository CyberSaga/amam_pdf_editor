"""U3 probe: does a save change any page's pixels in the open document?  (Why the thumbnails may be kept.)

Every page is rasterised from ``model.doc`` before and after ``save_as``; the pages the save says it
rewrites (``save_maintenance_pages``) are reported apart.  The file is copied first.
Run: ... probe_save_pixels.py SECONDS FILE [FILE ...]
"""
from __future__ import annotations

import hashlib
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import fitz  # noqa: E402

from model.page_raster import rasterize_thumbnail  # noqa: E402
from model.pdf_model import PDFModel  # noqa: E402

FULL_PAGES = 12


def shots(doc: fitz.Document) -> list[tuple[str, str]]:
    out = []
    for i in range(len(doc)):
        thumb = hashlib.sha256(rasterize_thumbnail(doc, i, "sRGB").samples).hexdigest()
        full = hashlib.sha256(doc[i].get_pixmap().samples).hexdigest() if i < FULL_PAGES else ""
        out.append((thumb, full))
    return out


def main() -> int:
    start = time.perf_counter()
    wrong = files = pages = 0
    for name in sys.argv[2:]:
        if time.perf_counter() - start > float(sys.argv[1]):
            print("BUDGET STOP before", Path(name).name)
            break
        with tempfile.TemporaryDirectory(prefix="u3_", ignore_cleanup_errors=True) as tmp:
            copy = Path(tmp) / "in.pdf"
            shutil.copyfile(name, copy)
            model = PDFModel()
            try:
                model.open_pdf(str(copy))
                before = shots(model.doc)
                rewritten = model.save_maintenance_pages()
                model.save_as(str(Path(tmp) / "out.pdf"))
                after = shots(model.doc)
            except Exception as exc:  # noqa: BLE001
                print(f"  {Path(name).name}: {type(exc).__name__} {str(exc)[:120]}")
                continue
            finally:
                model.close()
            files += 1
            pages += len(before)
            bad = [i + 1 for i, (a, b) in enumerate(zip(before, after, strict=True)) if a != b and i not in rewritten]
            wrong += len(bad)
            if bad or rewritten:
                print(f"  {Path(name).name}: changed={bad[:10]} rewritten={sorted(rewritten)[:10]}")
    print(f"files={files} pages={pages} changed_pages={wrong}")
    return 1 if wrong else 0


if __name__ == "__main__":
    raise SystemExit(main())
