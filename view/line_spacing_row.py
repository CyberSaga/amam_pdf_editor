"""The 「行距」 row of the text card (Qt only; values come in as plain numbers)."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

PRESETS = (1.0, 1.15, 1.5, 2.0)
LOWEST, HIGHEST = 0.8, 5.0
CONNECTED_TEXT = "套用到相連的同層段落"
TEXT_CHANGED_HINT = "先套用或取消文字修改，再調整行距"


def _label(multiple: float) -> str:
    return f"{multiple:.2f}".rstrip("0").rstrip(".") + " 倍"


def parse_multiple(text: str) -> float | None:
    """``"1.15"``, ``"1.15 倍"``, ``"1.15x"``; ``None`` for anything else."""
    try:
        value = float(text.strip().rstrip("倍xX").strip())
    except ValueError:
        return None
    return value if LOWEST <= value <= HIGHEST else None


class LineSpacingRow(QWidget):
    apply_requested = Signal(float, bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._shown: str = ""
        self._may_apply = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(QLabel("行距"))
        line = QHBoxLayout()
        self.combo = QComboBox()
        self.combo.setEditable(True)
        self.combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.combo.addItems([_label(value) for value in PRESETS])
        self.combo.setToolTip(f"可直接輸入倍數（{LOWEST:g}–{HIGHEST:g}）")
        self.apply_btn = QPushButton("套用行距")
        self.apply_btn.setFocusPolicy(Qt.TabFocus)
        line.addWidget(self.combo, 1)
        line.addWidget(self.apply_btn)
        layout.addLayout(line)
        self.connected_cb = QCheckBox(CONNECTED_TEXT)
        layout.addWidget(self.connected_cb)
        self.combo.editTextChanged.connect(self._refresh)
        self.connected_cb.toggled.connect(self._refresh)
        self.apply_btn.clicked.connect(self._on_apply)
        self.setHidden(True)

    def show_spacing(self, spacing: tuple[float, int] | None) -> None:
        """``(multiple now, paragraphs of the same level)``; ``None`` hides the row."""
        self.setHidden(spacing is None)
        if spacing is None:
            return
        multiple, paragraphs = spacing
        self._shown = _label(multiple)
        self.combo.setEditText(self._shown)
        self.connected_cb.setChecked(False)
        self.connected_cb.setHidden(paragraphs < 2)
        self._refresh()

    def set_may_apply(self, allowed: bool) -> None:
        self._may_apply = allowed
        self.apply_btn.setToolTip("" if allowed else TEXT_CHANGED_HINT)
        self._refresh()

    def _refresh(self, *_args: object) -> None:
        text = self.combo.currentText()
        self.apply_btn.setEnabled(
            self._may_apply
            and parse_multiple(text) is not None
            # unchanged spacing still matters when it goes to other paragraphs
            and (text != self._shown or self.connected_cb.isChecked())
        )

    def _on_apply(self) -> None:
        multiple = parse_multiple(self.combo.currentText())
        if multiple is not None and self._may_apply:
            self.apply_requested.emit(
                multiple, self.connected_cb.isChecked() and not self.connected_cb.isHidden()
            )
