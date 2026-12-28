# CyberSagaPDF (PySide6 + PyMuPDF)

Desktop PDF editor written in Python with a Qt UI. The app identity is
**CyberSagaPDF** (taskbar name/icon, settings namespace); preferences from the
older `pdf_editor` namespace migrate automatically on first run.

## Security Relevance

CyberSagaPDF processes local PDF documents and related assets through PyMuPDF,
PySide6, optional OCR dependencies, temporary files, image handling, printing
workflows, and PDF optimization. Because PDFs can contain complex structures and
untrusted inputs, security review is important for file parsing, dependency
usage, document handling, temporary-file safety, and desktop workflow
reliability.

The project is publicly maintained under the CyberSaga GitHub account, and the
repository owner is authorized to administer and scan this repository. See
`SECURITY.md` for the security policy and vulnerability reporting scope.

## 1. Core Capabilities

- Open and save PDFs
- Drag one or more local PDF files onto the app window to open them as tabs (drag-and-drop never merges)
- Page operations: delete, rotate, insert, export, merge
- Objects mode: move/resize/rotate/delete rectangles and images; objects may overlap
- Vector mode: click a drawn line and delete it (undo/redo supported; encrypted files are refused); `PDF_EDITOR_VECTOR_EDIT=0` turns it off
- File-tab optimizer: save an optimized copy with presets (`快速` / `平衡` / `極致壓縮`), on-demand space audit report, and size-reduction summary
- Unified export dialog: current/selected pages, DPI (`72` to `2400`), output as PDF or images (`JPG/PNG/TIFF`)
- Text editing with overlap-safe behavior and WYSIWYG fidelity: the inline editor opens with a frozen PyMuPDF preview frame so glyphs do not jump on click; editor size, wrap width, and line height all match the source PDF span exactly at any zoom and DPI
- Empty inline edit commit deletes the target textbox content (undo/redo supported)
- Dedicated add-text mode
- Text properties commit/discard controls (`套用` / `取消`) with focus-safe inline editing
- Expanded CJK font options with optional Windows font embedding (`Microsoft JhengHei`, `PMingLiU`, `DFKai-SB`)
- Annotations: rectangle, highlight, free-text note
- Watermarks
- Search and jump
- Optional OCR
- Fullscreen viewing: `F5` or `全螢幕` button, hides chrome, contain-fit page, exit via `Esc`/`F5`/`X`
- Windows printing is resilient: snapshot capture starts off-thread after confirmation, raster submission is isolated into a helper subprocess to avoid UI hangs, close is deferred until submission completes, and stalled jobs can be terminated without restarting the main window.
- Print dialog includes native printer properties entry (`屬性`) beside printer selector on supported systems, syncs returned paper/orientation/duplex/color/DPI/copies into dialog controls, and keeps tray/vendor-specific settings inherited from system properties without exposing a tray section in the app UI
- Hardware precedence in print dialog is touch-based: `paper_size`, `orientation`, `duplex`, and `color_mode` inherit native/system defaults until the user explicitly changes them in the app; `copies`, `dpi`, `collate`, page range, and scaling remain app-owned job settings
- Print preview is resilient to invalid temporary input (for example empty custom page range) and shows preview errors inside the dialog instead of crashing the UI event path; full print snapshot generation is deferred until the user confirms printing
- Undo/redo via command history

## 2. Documentation Map

- Feature behavior: `docs/FEATURES.md`
- Architecture and boundaries: `docs/ARCHITECTURE.md`
- Issue history and fixes: `docs/history/solutions.md`
- Security policy: `SECURITY.md`
- Contribution guide: `CONTRIBUTING.md`

## 3. Requirements

- Python 3.11+
- Windows (primary development environment)

Third-party libraries used in this project:
- PySide6
- PyMuPDF (`fitz`)
- Pillow
- surya-ocr (optional)
- torch (optional, strongly recommended for GPU acceleration)

## 4. Install

```text
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
```

Optional dependencies:

```text
.venv\Scripts\python -m pip install -r optional-requirements.txt
```

OCR note: The OCR feature uses Surya and requires `surya-ocr` and (optionally) `torch`. Install via `.venv\Scripts\python -m pip install -r ocr-requirements.txt`. GPU is automatically prioritized (CUDA → MPS → CPU) and is user-configurable in the OCR dialog.

## 5. Run

```text
python main.py
```

Optional Windows `.pdf` association (current user only, no admin; safe
re-registration with snapshot/rollback; `-Unregister` to remove):

```text
powershell -ExecutionPolicy Bypass -File scripts\windows_file_association.ps1
```

## 6. Package (Windows)

Before rebuilding the packaged app, refresh the build environment dependencies so the shipped artifact matches `requirements.txt`:

```text
.venv\Scripts\python -m pip install -U "Pillow>=13.0.0" numpy
```

```text
.venv\Scripts\python -m PyInstaller --noconfirm --clean --onefile --windowed main.py
```

Output:

```text
dist\main.exe
```

## 7. Keyboard Shortcuts

- `Ctrl+O`: Open PDF
- `Ctrl+P`: Open print dialog
- `Ctrl+Alt+L`: Toggle left sidebar
- `Ctrl+Alt+R`: Toggle right sidebar
- `Ctrl+Z`: Undo
- `Ctrl+Y`: Redo
- `Ctrl+S`: Save
- `Ctrl+Shift+S`: Save As
- `F2`: Enter text edit mode
- `F5`: Toggle fullscreen (from any mode, entry cancels in-progress edits/gestures and switches to browse mode)
- `Esc`: Close active editor/dialog first; if none and not in browse mode, switch to browse mode

Close prompts for unsaved changes support:
- `Y`: Save
- `N`: Discard
- `Esc`: Cancel

## 8. License and Credits

This project is licensed under the **GNU General Public License v3.0 (GPLv3)**.

### Third-Party Credits

This project uses **Surya** (by Vik Paruchuri) for OCR functionality.
- **Code:** Licensed under GPLv3.
- **Model Weights:** Licensed under the **AI Pubs Open Rail-M** license. It is free for personal use, research, and startups with under \$5M USD in revenue and under \$5M in lifetime funding. Commercial use beyond these thresholds requires a separate license from the authors (Datalab).

## 9. Disclaimer

This software is provided "as is", without warranty of any kind.
