"""Toolbar icon loading and the action-text -> PNG-filename mapping.

Icons live in ``view/resources/function_icons/`` as numbered PNGs. The
toolbar actions are created with Traditional-Chinese labels, so the mapping is
keyed on that label text and :func:`load_icon` takes a label (not a filename).

Qt imports are wrapped in ``try/except ImportError`` so the pure-Python parts
(:data:`ICON_DIR`, :data:`ACTION_ICON_MAP`) stay importable in a headless test
environment that has no PySide6.
"""

from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger(__name__)

_RESOURCES_DIR: Path = Path(__file__).resolve().parent / "resources"

ICON_DIR: Path = _RESOURCES_DIR / "function_icons"

# Application/window icon (title bar, taskbar). A multi-resolution .ico so Qt
# can pick the right size per DPI.
APP_ICON_PATH: Path = _RESOURCES_DIR / "app_icon.ico"

# Action label text -> PNG filename (36 ribbon actions).
ACTION_ICON_MAP: dict[str, str] = {
    "開啟": "01_開啟.png",
    "列印": "02_列印.png",
    "儲存": "03_儲存.png",
    "另存新檔": "04_另存新檔.png",
    "另存為最佳化的副本": "05_另存為最佳化的副本.png",
    "瀏覽模式": "06_瀏覽模式.png",
    "操作物件": "07_操作物件.png",
    "復原": "08_復原.png",
    "重做": "09_重做.png",
    "全螢幕": "10_全螢幕.png",
    "縮圖": "11_縮圖.png",
    "搜尋": "12_搜尋.png",
    "快照": "13_快照.png",
    "編輯文字": "14_編輯文字.png",
    "新增文字框": "15_新增文字框.png",
    "矩形": "16_矩形.png",
    "螢光筆": "17_螢光筆.png",
    "新增註解": "18_新增註解.png",
    "插入圖片": "19_插入圖片.png",
    "貼上圖片": "20_貼上圖片.png",
    "註解列表": "21_註解列表.png",
    "添加浮水印": "22_添加浮水印.png",
    "浮水印列表": "23_浮水印列表.png",
    "顯示/隱藏註解": "24_顯示-隱藏註解.png",
    "刪除頁": "25_刪除頁.png",
    "旋轉頁": "26_旋轉頁.png",
    "匯出頁": "27_匯出頁.png",
    "插入空白頁": "28_插入空白頁.png",
    "從檔案插入頁": "29_從檔案插入頁.png",
    "合併PDF": "30_合併PDF.png",
    "OCR（文字辨識）": "31_OCR（文字辨識）.png",
    # Key is the toolbar action label (拉正頁面); the asset is named 拉正PDF頁面.
    "拉正頁面": "33_拉正PDF頁面.png",
    "適應畫面": "34_適應畫面.png",
    "編輯向量物件": "35_編輯向量物件.png",
    "標記線": "36_標記線.png",
    "文件資訊": "37_文件資訊.png",
}


# Qt is optional at import time so the map above can be tested headless.
try:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QIcon, QPixmap
except ImportError:  # pragma: no cover - exercised only in headless map-only tests
    pass
else:
    _icon_cache: dict[tuple[str, int], QIcon] = {}
    # Decoded source PNG per filename: startup asks for every icon at 32 px and
    # then at 28 px, and a decode costs ~1 ms (PITFALLS "Ribbon icons decoded
    # once per size at startup").
    _source_pixmap_cache: dict[str, QPixmap] = {}

    def _source_pixmap(filename: str) -> QPixmap | None:
        cached = _source_pixmap_cache.get(filename)
        if cached is not None:
            return cached
        path = ICON_DIR / filename
        if not path.is_file():
            return None
        pixmap = QPixmap(str(path))
        if pixmap.isNull():
            return None
        _source_pixmap_cache[filename] = pixmap
        return pixmap

    def load_icon(label: str, size: int = 24) -> QIcon:
        """Return a :class:`QIcon` for a ribbon action ``label``.

        Results are cached by (label, size) so repeated calls (e.g. on
        window-state toggles) skip disk I/O and scaling entirely; each PNG is
        decoded once whatever the number of sizes asked for.
        Returns a null :class:`QIcon` for an unknown label or a missing file.
        """
        key = (label, size)
        cached = _icon_cache.get(key)
        if cached is not None:
            return cached
        filename = ACTION_ICON_MAP.get(label)
        if filename is None:
            return QIcon()
        pixmap = _source_pixmap(filename)
        if pixmap is None:
            return QIcon()
        scaled = pixmap.scaled(
            size,
            size,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        icon = QIcon(scaled)
        _icon_cache[key] = icon
        return icon

    def load_app_icon() -> QIcon:
        """Return the application/window :class:`QIcon` from :data:`APP_ICON_PATH`.

        Loads the multi-resolution ``.ico`` directly (Qt selects the per-DPI
        size). Returns a null :class:`QIcon` when the asset is missing so callers
        can assign the result unconditionally.
        """
        if not APP_ICON_PATH.is_file():
            logger.warning("Application icon is unavailable: %s", APP_ICON_PATH)
            return QIcon()
        icon = QIcon(str(APP_ICON_PATH))
        if icon.isNull():
            return QIcon()
        return icon
