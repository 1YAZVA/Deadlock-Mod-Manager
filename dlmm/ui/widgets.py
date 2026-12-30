# -*- coding: utf-8 -*-
"""Графические компоненты: карточка мода/звука и раскладка фильтров."""
from __future__ import annotations

import math
import time

from PyQt6.QtCore import QPoint, QRect, QSize, Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices, QPixmap
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QLayout,
    QPushButton,
    QProgressBar,
    QSizePolicy,
    QStackedLayout,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from dlmm.api.gamebanana import ModRecord, canonical_profile_url
from dlmm.ui.theme import BORDER, CARD, TEXT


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
            if item.isEmpty():
                continue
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
            # Hidden filter chips (e.g. Reset / Hero when Audio is selected)
            # have no geometry. Do not feed invalid/empty hints into Qt.
            if item.isEmpty():
                continue
            hint = item.sizeHint().expandedTo(QSize(0, 0))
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


def open_mod_source(record: ModRecord, parent: QWidget | None = None) -> None:
    url = canonical_profile_url(record)
    if not url or not QDesktopServices.openUrl(QUrl(url)):
        QMessageBox.warning(parent, "GameBanana", "Не удалось открыть страницу мода в браузере.")


class ClickableLabel(QLabel):
    clicked = pyqtSignal()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setToolTip("Открыть страницу мода")

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
            event.accept()
        else:
            super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit()
            event.accept()
        else:
            super().keyPressEvent(event)


class ModCard(QFrame):
    """Карточка мода в каталоге: превью, категория, автор, статистика, кнопка."""

    details_requested = pyqtSignal(object)  # ModRecord
    install_requested = pyqtSignal(object)  # ModRecord
    favorite_toggled = pyqtSignal(object, bool)  # ModRecord, в избранном ли

    # Карточка подстраивается под ширину колонки (см. set_card_width), чтобы
    # плитки занимали всю ширину каталога, а обложки были крупнее.
    CARD_W, CARD_H = 280, 330
    PREVIEW_W, PREVIEW_H = 264, 149
    PREVIEW_RATIO = 9 / 16
    MIN_CARD_W = 244
    MAX_CARD_W = 390

    def __init__(self, record: ModRecord, installed: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.record = record
        self._card_w = 0
        self._preview_source = QPixmap()
        self.setObjectName("modCard")
        self.setToolTip("Нажмите на обложку или название — описание и скриншоты мода")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(4)

        self.preview = ClickableLabel()
        self.preview.clicked.connect(lambda: self.details_requested.emit(self.record))
        self.preview.setObjectName("preview")
        self.preview.setFixedSize(self.PREVIEW_W, self.PREVIEW_H)
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setText("♪" if record.model.casefold() == "sound" else "…")
        layout.addWidget(self.preview)

        # категория + версия
        top = QHBoxLayout()
        top.setSpacing(4)
        category = record.category or "Мод"
        self.badge_label = QLabel(category.upper())
        self.badge_label.setObjectName("badge")
        self.badge_label.setToolTip(category)
        self.badge_label.setTextFormat(Qt.TextFormat.PlainText)
        self.badge_label.setMaximumWidth(142)
        self.badge_label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        top.addWidget(self.badge_label)
        top.addStretch(1)
        self.favorite_btn = QPushButton("☆")
        self.favorite_btn.setObjectName("favStar")
        self.favorite_btn.setCheckable(True)
        self.favorite_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.favorite_btn.setFixedSize(24, 24)
        self.favorite_btn.setToolTip("Добавить в избранное")
        self.favorite_btn.toggled.connect(self._on_favorite_toggled)
        if record.version:
            version = record.version
            version_label = QLabel(
                version if version.lower().startswith("v") else f"v{version}"
            )
            version_label.setObjectName("dim")
            version_label.setTextFormat(Qt.TextFormat.PlainText)
            version_label.setToolTip(version)
            version_label.setMaximumWidth(76)
            top.addWidget(version_label)
        top.addWidget(self.favorite_btn)
        layout.addLayout(top)

        self.name_label = ClickableLabel(record.name)
        self.name_label.clicked.connect(lambda: self.details_requested.emit(self.record))
        self.name_label.setWordWrap(True)
        self.name_label.setTextFormat(Qt.TextFormat.PlainText)
        self.name_label.setToolTip(record.name)
        self.name_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.name_label.setStyleSheet("font-weight: 700; font-size: 13px;")
        self.name_label.setFixedHeight(36)
        self.name_label.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop
        )
        layout.addWidget(self.name_label)

        is_sound = record.model.casefold() == "sound"
        sub = record.subcategory or "—"
        self.hero_label = QLabel(
            f"Тип звука: {sub}" if is_sound else f"Герой: {sub}"
        )
        self.hero_label.setObjectName("dim")
        self.hero_label.setToolTip(record.subcategory)
        self.hero_label.setTextFormat(Qt.TextFormat.PlainText)
        self.hero_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

        self.author_label = QLabel(f"Автор: {record.author or '—'}")
        self.author_label.setObjectName("dim")
        self.author_label.setToolTip(record.author)
        self.author_label.setTextFormat(Qt.TextFormat.PlainText)
        self.author_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        metadata = QHBoxLayout()
        metadata.setSpacing(8)
        metadata.addWidget(self.hero_label, 1)
        metadata.addWidget(self.author_label, 1)
        layout.addLayout(metadata)

        stats = (
            f"Лайки: {human_count(record.likes)}"
            f"   ·   {human_count(record.views)} просмотров"
        )
        self.stats_label = QLabel(stats)
        self.stats_label.setObjectName("dim")
        self.stats_label.setStyleSheet("font-size: 11px;")
        self.stats_label.setToolTip(stats)
        self.stats_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        layout.addWidget(self.stats_label)

        date = record.date_modified or record.date_added
        label = "Обновлён" if record.date_modified else "Добавлен"
        if record.obsolete is True:
            self.date_label = QLabel("Устаревший мод" + (f" · {time.strftime('%d.%m.%Y', time.localtime(date))}" if date else ""))
            self.date_label.setObjectName("warn")
            self.date_label.setToolTip("На GameBanana мод помечен устаревшим. Совместимость с текущей игрой не гарантируется.")
        elif date and time.time() - date > 30 * 24 * 60 * 60:
            self.date_label = QLabel(f"Давно обновлялся · {time.strftime('%d.%m.%Y', time.localtime(date))}")
            self.date_label.setObjectName("warn")
            self.date_label.setToolTip("На GameBanana не обновлялся более 30 дней. После патчей игры может не работать; это не подтверждение поломки.")
        else:
            self.date_label = QLabel(f"{label} {time.strftime('%d.%m.%Y', time.localtime(date))}" if date else "Дата неизвестна")
            self.date_label.setObjectName("dim")
            self.date_label.setToolTip("Дата по данным GameBanana. Не подтверждает совместимость с патчем игры.")
        self.date_label.setStyleSheet("font-size: 11px;")
        self.date_label.setWordWrap(True)
        layout.addWidget(self.date_label)

        layout.addStretch(1)
        self._download_state = "idle"
        self._download_message = ""
        self._action_stack = QStackedWidget()
        self.install_btn = QPushButton("Установить")
        self.install_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.install_btn.clicked.connect(lambda: self.install_requested.emit(self.record))
        self._action_stack.addWidget(self.install_btn)

        # Полоса занимает то же место, что и кнопка установки; каталог не
        # перестраивается при каждом тике загрузки.
        self._progress_panel = QWidget()
        progress_stack = QStackedLayout(self._progress_panel)
        progress_stack.setContentsMargins(0, 0, 0, 0)
        progress_stack.setStackingMode(QStackedLayout.StackingMode.StackAll)
        self.download_progress = QProgressBar()
        self.download_progress.setRange(0, 100)
        self.download_progress.setTextVisible(False)
        self.download_progress.setAccessibleName("Прогресс загрузки мода")
        # На золоте белый мелкий текст плохо читается. Поэтому заливка
        # приглушённая, надпись светлая, в палитре сайта.
        self.download_progress.setStyleSheet(
            f"QProgressBar {{ background: {CARD}; border: 1px solid {BORDER};"
            " border-radius: 9px; } "
            "QProgressBar::chunk {"
            " background: qlineargradient(x1:0, y1:0, x2:1, y2:0,"
            " stop:0 #51472e, stop:1 #736039); border-radius: 8px; }"
        )
        self.download_label = QLabel()
        self.download_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.download_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.download_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.download_label.setStyleSheet(
            f"color: {TEXT}; background: transparent; font-size: 13px; font-weight: 600;"
        )
        progress_stack.addWidget(self.download_progress)
        progress_stack.addWidget(self.download_label)
        progress_stack.setCurrentWidget(self.download_label)
        self._action_stack.addWidget(self._progress_panel)
        self._action_stack.setMinimumHeight(32)
        layout.addWidget(self._action_stack)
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
        preview_w = width - 16
        preview_h = max(108, int(round(preview_w * self.PREVIEW_RATIO)))
        self.preview.setFixedSize(preview_w, preview_h)
        self._render_preview()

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

    def _render_install_button(self, text: str, enabled: bool, style: str,
                               tooltip: str = "") -> None:
        self.install_btn.setText(text)
        self.install_btn.setEnabled(enabled)
        self.install_btn.setCursor(
            Qt.CursorShape.PointingHandCursor if enabled else Qt.CursorShape.ArrowCursor
        )
        self.install_btn.setToolTip(tooltip)
        if self.install_btn.objectName() != style:
            self.install_btn.setObjectName(style)
            self.install_btn.style().unpolish(self.install_btn)
            self.install_btn.style().polish(self.install_btn)
        self._action_stack.setCurrentWidget(self.install_btn)

    def set_installed(self, installed: bool) -> None:
        self._installed = bool(installed)
        # Каталог может обновлять статус установленного во время работы
        # очереди. Отрисовка активной загрузки принадлежит очереди.
        if self._download_state == "idle":
            self._show_idle()

    def _show_idle(self) -> None:
        if self._installed:
            self._render_install_button(
                "Установлен", True, "",
                "Мод уже установлен — см. страницу «Установленные»",
            )
        else:
            self._render_install_button("Установить", True, "primary")

    @staticmethod
    def _speed_label(speed: float) -> str:
        value = speed / (1024 ** 2) if math.isfinite(speed) and speed > 0 else 0.0
        if 0 < value < 0.01:
            return "<0,01 МБ/с"
        return f"{value:.2f} МБ/с".replace(".", ",")

    def set_download_state(self, state: str, done: int = 0, total: int = 0,
                           speed: float = 0.0, position: int = 0, message: str = "") -> None:
        """Состояние из общей очереди: idle/queued/preparing/downloading/
        installing/failed/cancelled. speed — байт/с, position — место в очереди
        с единицы. При неизвестном total — индикатор без выдуманных процентов.
        """
        if state == "installed":
            # Успех можно передать явно, либо set_installed(True) + idle.
            self._installed = True
            state = "idle"
        if state not in {"idle", "queued", "preparing", "downloading",
                         "installing", "failed", "cancelled"}:
            raise ValueError(f"Unknown download state: {state}")
        self._download_state = state
        self._download_message = message
        if state == "idle":
            self._show_idle()
        elif state == "queued":
            label = f"В очереди · №{position}" if position > 0 else "В очереди"
            self._render_install_button(label, False, "", message or "Ожидает загрузки")
        elif state in {"failed", "cancelled"}:
            label = "Ошибка · Повторить" if state == "failed" else "Отменено · Повторить"
            self._render_install_button(
                label, True, "danger" if state == "failed" else "",
                message or ("Загрузка не завершена. Нажмите для повтора." if state == "failed"
                            else "Загрузка отменена. Нажмите для повтора."),
            )
        else:
            self.install_btn.setEnabled(False)
            if state == "downloading":
                done = max(0, int(done))
                total = max(0, int(total))
                speed_text = self._speed_label(float(speed))
                if total:
                    percent = min(100, done * 100 // total)
                    self.download_progress.setRange(0, 100)
                    self.download_progress.setValue(percent)
                    label = f"{percent}% · {speed_text}"
                    detail = f"{human_size(done)} / {human_size(total)}"
                else:
                    self.download_progress.setRange(0, 0)
                    label = f"{human_size(done)} · {speed_text}"
                    detail = f"Получено {human_size(done)}; общий размер неизвестен"
                tooltip = message or detail
            else:
                self.download_progress.setRange(0, 0)
                label = "Подготовка…" if state == "preparing" else "Установка…"
                tooltip = message or label
            self.download_label.setText(label)
            self.download_progress.setFormat(label)
            self.download_progress.setAccessibleDescription(label)
            self._progress_panel.setToolTip(tooltip)
            self.download_progress.setToolTip(tooltip)
            self._action_stack.setCurrentWidget(self._progress_panel)

    @property
    def is_installed(self) -> bool:
        return self._installed

    def set_preview(self, pixmap: QPixmap) -> None:
        """Храним исходник для повторного масштабирования, не обрезая обложку."""
        if not pixmap.isNull():
            self._preview_source = QPixmap(pixmap)
            self._render_preview()

    def _render_preview(self) -> None:
        if self._preview_source.isNull():
            return
        self.preview.setPixmap(self._preview_source.scaled(
            self.preview.size(),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        ))
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)

    # ------------------------------------------------------------------ мышь
    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802 (Qt API)
        super().mouseDoubleClickEvent(event)
