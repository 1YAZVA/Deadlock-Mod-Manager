# -*- coding: utf-8 -*-
"""Графические компоненты: карточка мода и диалог скачивания."""
from __future__ import annotations

import time

from PyQt6.QtCore import QPoint, QRect, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from dlmm.api.gamebanana import ModRecord
from dlmm.core.system import open_url


class FlowLayout(QLayout):
    """Раскладка «в строку с переносом» — для чипов категорий и героев."""

    def __init__(self, parent=None, margin=0, h_spacing=8, v_spacing=8) -> None:
        super().__init__(parent)
        self._items = []
        self._h_spacing = h_spacing
        self._v_spacing = v_spacing
        self.setContentsMargins(margin, margin, margin, margin)

    def addItem(self, item) -> None:  # noqa: N802 (Qt API)
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):  # noqa: N802 (Qt API)
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index: int):  # noqa: N802 (Qt API)
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self):  # noqa: N802 (Qt API)
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:  # noqa: N802 (Qt API)
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802 (Qt API)
        return self._do_layout(QRect(0, 0, width, 0), True)

    def setGeometry(self, rect: QRect) -> None:  # noqa: N802 (Qt API)
        super().setGeometry(rect)
        self._do_layout(rect, False)

    def sizeHint(self) -> QSize:  # noqa: N802 (Qt API)
        return self.minimumSize()

    def minimumSize(self) -> QSize:  # noqa: N802 (Qt API)
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        size += QSize(
            margins.left() + margins.right(), margins.top() + margins.bottom()
        )
        return size

    def _do_layout(self, rect: QRect, test_only: bool) -> int:
        margins = self.contentsMargins()
        effective = rect.adjusted(
            margins.left(), margins.top(), -margins.right(), -margins.bottom()
        )
        x = effective.x()
        y = effective.y()
        line_height = 0
        for item in self._items:
            hint = item.sizeHint()
            next_x = x + hint.width() + self._h_spacing
            if next_x - self._h_spacing > effective.right() and line_height > 0:
                x = effective.x()
                y = y + line_height + self._v_spacing
                next_x = x + hint.width() + self._h_spacing
                line_height = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x = next_x
            line_height = max(line_height, hint.height())
        return y + line_height - rect.y() + margins.bottom()



def human_size(num: float) -> str:
    """9948734 -> «9.5 МБ»."""
    value = float(num)
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if value < 1024 or unit == "ГБ":
            return f"{value:.1f} {unit}".replace(".0 ", " ")
        value /= 1024
    return f"{value:.1f} ГБ"


def human_count(num: int) -> str:
    """34218 -> «34.2K»."""
    if num >= 1_000_000:
        return f"{num / 1_000_000:.1f}M"
    if num >= 1_000:
        return f"{num / 1_000:.1f}K"
    return str(num)


class ModCard(QFrame):
    """Карточка мода в каталоге: превью, категория, автор, статистика, кнопка."""

    install_requested = pyqtSignal(object)  # ModRecord
    favorite_toggled = pyqtSignal(object, bool)  # ModRecord, в избранном ли

    # Карточка подстраивается под ширину колонки (см. set_card_width), чтобы
    # плитки занимали всю ширину каталога, а обложки были крупнее.
    CARD_W, CARD_H = 320, 430
    PREVIEW_W, PREVIEW_H = 296, 178
    PREVIEW_RATIO = 0.6
    MIN_CARD_W = 280
    MAX_CARD_W = 460

    def __init__(self, record: ModRecord, installed: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.record = record
        self._card_w = 0
        self.setObjectName("modCard")
        self.setToolTip("Двойной клик — открыть страницу мода на GameBanana")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(5)

        self.preview = QLabel()
        self.preview.setObjectName("preview")
        self.preview.setFixedSize(self.PREVIEW_W, self.PREVIEW_H)
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setText("…")
        layout.addWidget(self.preview)

        # категория + версия
        top = QHBoxLayout()
        top.setSpacing(6)
        category = record.category or "Мод"
        self.badge_label = QLabel(category.upper())
        self.badge_label.setObjectName("badge")
        self.badge_label.setToolTip(category)
        top.addWidget(self.badge_label)
        top.addStretch(1)
        self.favorite_btn = QPushButton("☆")
        self.favorite_btn.setObjectName("favStar")
        self.favorite_btn.setCheckable(True)
        self.favorite_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.favorite_btn.setFixedWidth(28)
        self.favorite_btn.setToolTip("Добавить в избранное")
        self.favorite_btn.toggled.connect(self._on_favorite_toggled)
        top.addWidget(self.favorite_btn)
        if record.version:
            version = record.version
            version_label = QLabel(
                version if version.lower().startswith("v") else f"v{version}"
            )
            version_label.setObjectName("dim")
            top.addWidget(version_label)
        layout.addLayout(top)

        self.name_label = QLabel(record.name)
        self.name_label.setWordWrap(True)
        self.name_label.setFixedHeight(40)
        self.name_label.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop
        )
        layout.addWidget(self.name_label)

        hero = record.subcategory or "—"
        self.hero_label = QLabel(f"Герой: {hero}")
        self.hero_label.setObjectName("dim")
        self.hero_label.setToolTip(record.subcategory)
        layout.addWidget(self.hero_label)

        self.author_label = QLabel(f"Автор: {record.author or '—'}")
        self.author_label.setObjectName("dim")
        self.author_label.setToolTip(record.author)
        layout.addWidget(self.author_label)

        stats = (
            f"Лайки: {human_count(record.likes)}"
            f"   ·   {human_count(record.views)} просмотров"
        )
        self.stats_label = QLabel(stats)
        self.stats_label.setObjectName("dim")
        layout.addWidget(self.stats_label)

        if record.date_added:
            added = time.strftime("%d.%m.%Y", time.localtime(record.date_added))
            self.date_label = QLabel(f"Добавлен {added}")
        else:
            self.date_label = QLabel("")
        self.date_label.setObjectName("dim")
        layout.addWidget(self.date_label)

        layout.addStretch(1)
        self.install_btn = QPushButton("Установить")
        self.install_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.install_btn.clicked.connect(lambda: self.install_requested.emit(self.record))
        layout.addWidget(self.install_btn)

        self.set_card_width(self.CARD_W)
        self.set_installed(installed)

    # ---------------------------------------------------------------- размеры
    def set_card_width(self, width: int) -> None:
        """Подгоняет карточку под ширину колонки, увеличивая обложку."""
        width = max(self.MIN_CARD_W, min(self.MAX_CARD_W, int(width)))
        if width == self._card_w:
            return
        self._card_w = width
        self.setFixedWidth(width)
        preview_w = width - 24
        preview_h = max(120, int(round(preview_w * self.PREVIEW_RATIO)))
        self.preview.setFixedSize(preview_w, preview_h)

    # ------------------------------------------------------------- состояние
    def set_favorite(self, favorite: bool) -> None:
        """Показывает звёздочку, не порождая повторный сигнал."""
        favorite = bool(favorite)
        self.favorite_btn.blockSignals(True)
        self.favorite_btn.setChecked(favorite)
        self.favorite_btn.setText("★" if favorite else "☆")
        self.favorite_btn.setToolTip(
            "Убрать из избранного" if favorite else "Добавить в избранное"
        )
        self.favorite_btn.blockSignals(False)

    def _on_favorite_toggled(self, checked: bool) -> None:
        self.set_favorite(checked)
        self.favorite_toggled.emit(self.record, bool(checked))

    def set_installed(self, installed: bool) -> None:
        self._installed = installed
        if installed:
            self.install_btn.setText("Установлен")
            self.install_btn.setObjectName("")
            self.install_btn.setEnabled(True)
            self.install_btn.setToolTip("Мод уже установлен — см. страницу «Установленные»")
        else:
            self.install_btn.setText("Установить")
            self.install_btn.setObjectName("primary")
        self.install_btn.style().unpolish(self.install_btn)
        self.install_btn.style().polish(self.install_btn)

    @property
    def is_installed(self) -> bool:
        return self._installed

    def set_preview(self, pixmap: QPixmap) -> None:
        """Превью «обложкой» (обрезка по центру)."""
        target = self.preview.size()
        scaled = pixmap.scaled(
            target,
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )
        if scaled.width() > target.width() or scaled.height() > target.height():
            x = max(0, (scaled.width() - target.width()) // 2)
            y = max(0, (scaled.height() - target.height()) // 2)
            scaled = scaled.copy(x, y, target.width(), target.height())
        self.preview.setPixmap(scaled)
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)

    # ------------------------------------------------------------------ мышь
    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802 (Qt API)
        if self.record.profile_url:
            open_url(self.record.profile_url)
        super().mouseDoubleClickEvent(event)


class DownloadDialog(QDialog):
    """Диалог скачивания: прогресс, скорость, отмена."""

    cancel_requested = pyqtSignal()

    def __init__(self, parent: QWidget | None, file_name: str) -> None:
        super().__init__(parent)
        self.setWindowTitle("Скачивание мода")
        # Не блокируем каталог: пока файл качается, можно открыть другой мод.
        self.setModal(False)
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setFixedWidth(420)
        self._cancelled = False
        self._last_time = time.monotonic()
        self._last_done = 0

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 14)
        layout.setSpacing(10)

        title = QLabel(file_name)
        title.setObjectName("h2")
        title.setWordWrap(True)
        layout.addWidget(title)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setFormat("%p%")
        layout.addWidget(self.progress)

        self.status_label = QLabel("Соединение…")
        self.status_label.setObjectName("dim")
        layout.addWidget(self.status_label)

        self._cancel_btn = QPushButton("Отмена")
        self._cancel_btn.setObjectName("danger")
        self._cancel_btn.clicked.connect(self._on_cancel)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self._cancel_btn)
        layout.addLayout(row)

    # ------------------------------------------------------------ колбэки
    def _on_cancel(self) -> None:
        if self._cancelled:
            return
        self._cancelled = True
        self._cancel_btn.setEnabled(False)
        self.status_label.setText("Отмена…")
        self.cancel_requested.emit()

    def on_progress(self, done: int, total: int) -> None:
        if total > 0:
            if self.progress.maximum() == 0:  # вернулись из «бегущей полосы»
                self.progress.setRange(0, 100)
            percent = min(100, int(done * 100 / total))
            self.progress.setValue(percent)
        now = time.monotonic()
        dt = now - self._last_time
        if dt >= 0.4:
            speed = (done - self._last_done) / dt
            self._last_time, self._last_done = now, done
            suffix = f" из {human_size(total)} · {human_size(speed)}/с" if total else f" · {human_size(speed)}/с"
            self.status_label.setText(f"{human_size(done)}{suffix}")
        if total <= 0 and self.progress.maximum() != 0:
            self.progress.setRange(0, 0)  # «бегущая полоса», размер неизвестен

    def on_error(self, message: str, cancelled: bool = False) -> None:
        if cancelled or self._cancelled:
            self.reject()
            return
        QMessageBox.critical(self, "Ошибка скачивания", message)
        self.reject()
